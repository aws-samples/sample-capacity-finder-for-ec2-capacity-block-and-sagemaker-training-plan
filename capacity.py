"""Capacity search logic shared by the Streamlit app (app.py) and the MCP server (mcp_server.py).

No Streamlit imports here, so it can be used from scripts, tests and servers.
"""
import concurrent.futures
import re
from datetime import date, datetime, timedelta

import boto3
from botocore.config import Config

INSTANCE_TYPES = [
    "p7-rubin.48xlarge",  # us-west-2 only (checked 2026-12-02)
    "p6-b200.48xlarge", "p6-b300.48xlarge",
    "p5.4xlarge", "p5.48xlarge", "p5e.48xlarge", "p5en.48xlarge",
    "p4d.24xlarge", "p4de.24xlarge",
    "trn1.32xlarge", "trn2.48xlarge", "trn2.3xlarge",
]

AWS_REGIONS = [
    "us-east-1", "us-east-2", "us-west-1", "us-west-2",
    "eu-north-1", "eu-west-2", "eu-west-3", "eu-south-2",
    "ap-northeast-1", "ap-northeast-2", "ap-south-1", "ap-south-2",
    "ap-southeast-2", "ap-southeast-3", "ap-southeast-4",
    "sa-east-1",
]

REGION_LABEL = {
    "us-east-1": "N. Virginia", "us-east-2": "Ohio",
    "us-west-1": "N. California", "us-west-2": "Oregon",
    "eu-north-1": "Stockholm", "eu-west-2": "London", "eu-west-3": "Paris", "eu-south-2": "Spain",
    "ap-northeast-1": "Tokyo", "ap-northeast-2": "Seoul",
    "ap-south-1": "Mumbai", "ap-south-2": "Hyderabad",
    "ap-southeast-2": "Sydney", "ap-southeast-3": "Jakarta", "ap-southeast-4": "Melbourne",
    "sa-east-1": "São Paulo",
}

SAGEMAKER_TARGET_RESOURCES = {
    "Training Job": "training-job",
    "HyperPod Cluster": "hyperpod-cluster",
    "Endpoint (Inference)": "endpoint",
}

VALID_DURATIONS = list(range(1, 15)) + list(range(21, 183, 7))
MAX_WORKERS = 8
PROBE_WORKERS = 3  # EC2 DescribeCapacityBlockOfferings throttles hard

RESULT_COLS = [
    "Offering ID", "Region", "Region Name", "Instance Type", "Instance Count",
    "Part", "Duration (days)", "Start Date (UTC)", "End Date (UTC)",
    "Upfront Fee", "Number of Parts", "Availability Zone", "Zone ID",
]

_BOTO_CFG = Config(retries={"max_attempts": 8, "mode": "adaptive"})


# ----------------- helpers -----------------
def resolve_region(text):
    """Accept 'ap-northeast-1', 'Tokyo', 'tokyo (ap-northeast-1)'; return region code or None."""
    t = (text or "").strip().lower()
    if t in AWS_REGIONS:
        return t
    for code, label in REGION_LABEL.items():
        if t == label.lower() or t == f"{label.lower()} ({code})":
            return code
    return None


def parse_iso_date(v):
    if isinstance(v, str):
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    return v


def fmt_date(dt):
    if dt is not None and getattr(dt, "tzinfo", None) is not None:
        dt = dt.replace(tzinfo=None)
    return dt


_az_zone_id_cache = {}


def get_az_zone_id(az_name):
    """Map AZ name (us-east-1a) to Zone ID (use1-az1). Handles Local Zones."""
    if not az_name or az_name == "N/A":
        return "N/A"
    if az_name in _az_zone_id_cache:
        return _az_zone_id_cache[az_name]
    try:
        m = re.match(r"^[a-z]{2}-[a-z]+-\d+", az_name)
        region = m.group(0) if m else az_name[:-1]
        resp = boto3.client("ec2", region_name=region, config=_BOTO_CFG).describe_availability_zones(
            ZoneNames=[az_name], AllAvailabilityZones=True)
        azs = resp.get("AvailabilityZones", [])
        zone_id = "N/A"
        if azs:
            zone_id = azs[0]["ZoneId"]
            if azs[0].get("ZoneType") == "local-zone":
                zone_id += " (Local Zone)"
    except Exception:
        zone_id = "N/A"
    _az_zone_id_cache[az_name] = zone_id
    return zone_id


def parse_error(full_error):
    """Short friendly message for a raw AWS error string."""
    if "CapacityBlockDescribeLimitExceeded" in full_error:
        return "This account's service limits don't allow Capacity Block search for this instance type. Ask AWS Support / your account team to enable it."
    if "AuthFailure" in full_error:
        return "Authentication failure — validate credentials and check the region is enabled"
    if "UnknownOperationException" in full_error and "not supported in the called region" in full_error:
        return "Not supported in this region"
    if "ResourceLimitExceeded" in full_error and "instance quota is not sufficient" in full_error:
        m = re.search(r"reserved-capacity ([^\s]+) instance quota", full_error)
        if m:
            return f"'{m.group(1)}' instance quota is not sufficient"
    if "ValidationException" in full_error:
        m = re.search(r"Invalid instance count (\d+) for instance type ([^\s]+)", full_error)
        if m:
            return f"Invalid instance count {m.group(1)} for instance type {m.group(2)}"
        m = re.search(r"Invalid instance type ([^\s]+)", full_error)
        if m:
            return f"'{m.group(1)}' is not supported in this region"
    if "InvalidParameterValue" in full_error:
        m = re.search(r"must be before (\w{3} \w{3} \d{2} [\d:]+ UTC \d{4})", full_error)
        if "start date is not valid" in full_error and m:
            return f"AWS only allows a start date before {m.group(1)} for this account. Pick an earlier start date."
        m = re.search(r"must not be later than (\w{3} \w{3} \d{2} [\d:]+ UTC \d{4})", full_error)
        if "end date is not valid" in full_error and m:
            return f"AWS only allows the block to end by {m.group(1)} for this account. Use a shorter duration or earlier dates."
        if "start date is not valid" in full_error:
            return "Start date is not valid"
        if "duration is not valid" in full_error:
            return "Invalid duration"
        m = re.search(r"'([^']+)' is not supported", full_error)
        if m:
            return f"'{m.group(1)}' is not supported in this region"
        return "Instance type is not supported in this region"
    return ""


def fmt_fee(v):
    try:
        return f"${float(v):,.2f}"
    except (TypeError, ValueError):
        return f"${v}"


def _midnight(d):
    return d if isinstance(d, datetime) else datetime.combine(d, datetime.min.time())


# ----------------- searches (each returns a list of row dicts, or [{"Region", "Error"}]) -----------------
def search_ec2(region, itype, count, duration_days, start_date, end_date=None):
    try:
        ec2 = boto3.client("ec2", region_name=region, config=_BOTO_CFG)
        params = {
            "InstanceType": itype,
            "InstanceCount": int(count),
            "CapacityDurationHours": int(duration_days * 24),
            "StartDateRange": _midnight(start_date),
            "AllAvailabilityZones": True,
            "MaxResults": 100,
        }
        if end_date:
            params["EndDateRange"] = _midnight(end_date)
        offerings = []
        while True:  # paginate
            try:
                resp = ec2.describe_capacity_block_offerings(**params)
            except Exception as e:  # older boto3 has no AllAvailabilityZones
                if "AllAvailabilityZones" not in str(e) or "AllAvailabilityZones" not in params:
                    raise
                params.pop("AllAvailabilityZones")
                resp = ec2.describe_capacity_block_offerings(**params)
            offerings += resp.get("CapacityBlockOfferings", [])
            if not resp.get("NextToken"):
                break
            params["NextToken"] = resp["NextToken"]

        rows = []
        for o in offerings:
            fee = fmt_fee(o.get('UpfrontFee', '0'))
            dur_h = o["CapacityBlockDurationHours"]
            parts = o.get("ReservedCapacityOfferings") or []
            n = len(parts) or 1
            oid = o.get("CapacityBlockOfferingId", "")[-8:]
            az = o.get("AvailabilityZone", "N/A")
            base = {"Region": region, "Region Name": REGION_LABEL.get(region, ""), "Instance Type": itype,
                    "Instance Count": str(o.get("InstanceCount", 0)), "Offering ID": oid,
                    "Number of Parts": str(n), "Availability Zone": az, "Zone ID": get_az_zone_id(az)}
            if n > 1:
                for i, r in enumerate(parts):
                    ph = r.get("CapacityBlockDurationHours", dur_h)
                    rows.append({**base, "Part": f"{i+1} of {n}",
                                 "Duration (days)": f"{ph/24:.2f} of {dur_h/24:.2f}",
                                 "Start Date (UTC)": fmt_date(parse_iso_date(r.get("StartDate", o["StartDate"]))),
                                 "End Date (UTC)": fmt_date(parse_iso_date(r.get("EndDate", o["EndDate"]))),
                                 "Upfront Fee": fee if i == 0 else ""})
            else:
                rows.append({**base, "Part": "1 of 1", "Duration (days)": f"{dur_h/24:.2f}",
                             "Start Date (UTC)": fmt_date(parse_iso_date(o["StartDate"])),
                             "End Date (UTC)": fmt_date(parse_iso_date(o["EndDate"])),
                             "Upfront Fee": fee})
        return rows
    except Exception as e:
        return [{"Region": region, "Error": str(e)}]


def search_sagemaker(region, itype, count, duration_days, start_date, end_date=None,
                     target_resource="training-job"):
    try:
        sm = boto3.client("sagemaker", region_name=region, config=_BOTO_CFG)
        params = {
            "TargetResources": [target_resource],
            "InstanceType": f"ml.{itype}",
            "InstanceCount": int(count),
            "StartTimeAfter": _midnight(start_date),
            "DurationHours": int(duration_days * 24),
        }
        if end_date:
            params["EndTimeBefore"] = _midnight(end_date)
        offerings = sm.search_training_plan_offerings(**params).get("TrainingPlanOfferings", [])
        rows = []
        for o in offerings:
            fee = fmt_fee(o.get('UpfrontFee', '0'))
            parts = o.get("ReservedCapacityOfferings", [])
            n = len(parts)
            total_days = o.get("DurationHours", 0) / 24
            oid = o.get("TrainingPlanOfferingId", "")[-8:]
            for i, r in enumerate(parts):
                pd_days = (r.get("DurationHours", 0) + r.get("DurationMinutes", 0) / 60) / 24
                az = r.get("AvailabilityZone", "N/A")
                rows.append({
                    "Region": region, "Region Name": REGION_LABEL.get(region, ""),
                    "Instance Type": r.get("InstanceType", itype),
                    "Instance Count": str(r.get("InstanceCount", 0)), "Offering ID": oid,
                    "Part": f"{i+1} of {n}",
                    "Duration (days)": f"{pd_days:.2f} of {total_days:.2f}" if n > 1 else f"{total_days:.2f}",
                    "Start Date (UTC)": fmt_date(parse_iso_date(r.get("StartTime"))),
                    "End Date (UTC)": fmt_date(parse_iso_date(r.get("EndTime"))),
                    "Upfront Fee": fee if i == 0 else "", "Number of Parts": str(n),
                    "Availability Zone": az, "Zone ID": get_az_zone_id(az),
                })
        return rows
    except Exception as e:
        return [{"Region": region, "Error": str(e)}]


def run_parallel(fn, regions, instance_types, *args, **kwargs):
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = [ex.submit(fn, r, it, *args, **kwargs) for r in regions for it in instance_types]
        for f in concurrent.futures.as_completed(futs):
            results.extend(f.result())
    return results


# ----------------- longest duration -----------------
def longest_duration(region, itype, count, start_date, end_date=None, kind="ec2",
                     target_resource="training-job", durations=None):
    """Binary-search the longest duration with an offering for ONE region + instance type.

    Assumes availability is monotonic (if N days is available, shorter durations are too).
    Checks the longest duration first (1 call if it hits), then binary-searches the sorted
    duration list: about log2(38) ~ 6 calls instead of 38.

    Returns dict:
      best_days      longest duration (days) with an offering, or None
      probed         {days: number_of_offerings} for the durations actually called
      rows           offerings (row dicts) at best_days
      calls          number of API calls made
      unsupported_durations / throttled_durations / errors   durations the API rejected / still
                     throttled / other errors (each treated as "no offering" for the search)
    """
    import time
    durations = sorted(durations or VALID_DURATIONS)
    fn = search_ec2 if kind == "ec2" else (
        lambda *a: search_sagemaker(*a, target_resource=target_resource))
    probed, by_day, unsupported, throttled, errors = {}, {}, [], [], {}
    calls = 0

    def has_offering(d):
        nonlocal calls
        for attempt in range(4):
            calls += 1
            rows = fn(region, itype, count, d, start_date, end_date)
            if rows and "Error" in rows[0] and "RequestLimitExceeded" in rows[0]["Error"]:
                time.sleep(2 * (attempt + 1))
                continue
            break
        if rows and "Error" in rows[0]:
            err = rows[0]["Error"]
            if "duration is not valid" in err or "end date is not valid" in err:
                unsupported.append(d)
            elif "RequestLimitExceeded" in err:
                throttled.append(d)
            else:
                errors[d] = err
            return False
        probed[d] = len({r["Offering ID"] for r in rows})
        by_day[d] = rows
        return probed[d] > 0

    best = None
    if has_offering(durations[-1]):          # longest first
        best = durations[-1]
    else:
        lo, hi = 0, len(durations) - 2       # search below the longest
        while lo <= hi:
            mid = (lo + hi) // 2
            if has_offering(durations[mid]):
                best, lo = durations[mid], mid + 1
            else:
                hi = mid - 1
    return {"best_days": best, "probed": dict(sorted(probed.items())), "rows": by_day.get(best, []),
            "calls": calls, "errors": errors,
            "unsupported_durations": sorted(unsupported), "throttled_durations": sorted(throttled)}


def search_window(region="us-east-1", itype="p5.48xlarge"):
    """Ask EC2 for this account's Capacity Block search window by sending dates far in the future
    and reading the limits from the error messages. Returns {"latest_start", "latest_end"} (strings, UTC) or {}."""
    ec2 = boto3.client("ec2", region_name=region, config=_BOTO_CFG)
    far = datetime.utcnow() + timedelta(days=400)
    out = {}
    for key, params, pat in (
        ("latest_start", {"StartDateRange": far}, r"must be before (\w{3} \w{3} \d{2} [\d:]+ UTC \d{4})"),
        ("latest_end", {"EndDateRange": far}, r"must not be later than (\w{3} \w{3} \d{2} [\d:]+ UTC \d{4})"),
    ):
        try:
            ec2.describe_capacity_block_offerings(InstanceType=itype, InstanceCount=1,
                                                  CapacityDurationHours=24, **params)
        except Exception as e:
            m = re.search(pat, str(e))
            if m:
                out[key] = m.group(1)
    return out


def process_results(results, expected_cols=RESULT_COLS):
    """Split into (success_df, error_df). Imported lazily so capacity.py works without pandas."""
    import pandas as pd
    if not results:
        return pd.DataFrame(), pd.DataFrame()
    df = pd.DataFrame(results)
    if "Error" in df.columns:
        ok = df[df["Error"].isna()].drop(columns=["Error"])
        err = df[df["Error"].notna()][["Region", "Error"]].rename(columns={"Error": "Full Error"})
        err["Error"] = err["Full Error"].apply(parse_error)
        err = err[["Region", "Error", "Full Error"]]
    else:
        ok, err = df, pd.DataFrame()
    if not ok.empty:
        if "Start Date (UTC)" in ok.columns:
            ok = ok.sort_values("Start Date (UTC)").reset_index(drop=True)
        ok = ok[[c for c in expected_cols if c in ok.columns]]
    return ok, err
