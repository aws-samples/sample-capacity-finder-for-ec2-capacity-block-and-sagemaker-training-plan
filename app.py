import streamlit as st
import boto3
from botocore.config import Config
import pandas as pd
import concurrent.futures
import inspect
import re
import time
from datetime import datetime, timedelta

# ----------------- Config -----------------
st.set_page_config(page_title="EC2 Capacity Block & SageMaker Training Plan Finder", layout="wide")
st.header("🔎 EC2 Capacity Block & SageMaker Training Plan Finder")

# ----------------- Styling -----------------
st.markdown("""
<style>
.stDataFrame table th, .stDataFrame table td {
    text-align: left !important;
}
.stButton > button {
    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
    color: white;
    border: none;
    border-radius: 8px;
    padding: 0.5rem 1rem;
    font-weight: 600;
    box-shadow: 0 4px 12px rgba(102, 126, 234, 0.3);
    transition: all 0.2s ease;
}
.stButton > button:hover {
    transform: translateY(-2px);
    box-shadow: 0 6px 16px rgba(102, 126, 234, 0.4);
}
.stButton > button:active {
    transform: translateY(0px);
    box-shadow: 0 2px 8px rgba(102, 126, 234, 0.3);
}
</style>
""", unsafe_allow_html=True)

# ----------------- Constants -----------------
INSTANCE_TYPES = [
    "p7-rubin.48xlarge",
    "p6-b200.48xlarge", "p6-b300.48xlarge",
    "p5.4xlarge","p5.48xlarge","p5e.48xlarge","p5en.48xlarge",
    "p4d.24xlarge","p4de.24xlarge",
    "trn1.32xlarge","trn2.48xlarge", "trn2.3xlarge"
]

AWS_REGIONS = [
    "us-east-1","us-east-2",
    "us-west-1","us-west-2",
    "eu-north-1","eu-west-2","eu-west-3","eu-south-2",
    "ap-northeast-1","ap-northeast-2",
    "ap-south-1","ap-south-2",
    "ap-southeast-2","ap-southeast-3", "ap-southeast-4",
    "sa-east-1"
]

VALID_DURATIONS = [1,2,3,4,5,6,7,8,9,10,11,12,13,14] + [i for i in range(21,183,7)]

# Human-readable region names (location only, no airport codes)
REGION_LABEL = {
    "us-east-1": "N. Virginia", "us-east-2": "Ohio",
    "us-west-1": "N. California", "us-west-2": "Oregon",
    "eu-north-1": "Stockholm", "eu-west-2": "London", "eu-west-3": "Paris", "eu-south-2": "Spain",
    "ap-northeast-1": "Tokyo", "ap-northeast-2": "Seoul",
    "ap-south-1": "Mumbai", "ap-south-2": "Hyderabad",
    "ap-southeast-2": "Sydney",
    "ap-southeast-3": "Jakarta", "ap-southeast-4": "Melbourne",
    "sa-east-1": "São Paulo",
}

SAGEMAKER_TARGET_RESOURCES = {
    "Training Job": "training-job",
    "HyperPod Cluster": "hyperpod-cluster",
    "Endpoint (Inference)": "endpoint",
}

MAX_WORKERS = 8
BOTO_CONFIG = Config(retries={"max_attempts": 8, "mode": "adaptive"})

# ----------------- Helpers -----------------
def log_msg(msg, region=None, instance_type=None):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    func_name = inspect.currentframe().f_back.f_code.co_name
    parts = [timestamp, func_name]
    if region: parts.append(f"region={region}")
    if instance_type: parts.append(f"instance_type={instance_type}")
    print(f"[{' | '.join(parts)}] {msg}")

def parse_iso_date(date_val):
    """Convert AWS string/datetime to datetime"""
    if isinstance(date_val, str):
        if date_val.endswith("Z"):
            return datetime.fromisoformat(date_val.replace("Z", "+00:00"))
        return datetime.fromisoformat(date_val)
    return date_val

def fmt_date(dt):
    """Return timezone-naive datetime for DataFrame display"""
    if dt is None:
        return None
    if hasattr(dt, 'tzinfo') and dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt

_az_zone_id_cache = {}

def get_az_zone_id(az_name):
    """Map AZ name (e.g. us-east-1a) to physical Zone ID (e.g. use1-az1)"""
    if not az_name or az_name == "N/A":
        return "N/A"
    if az_name in _az_zone_id_cache:
        return _az_zone_id_cache[az_name]
    try:
        # Parent region: handles standard AZs (us-east-1a -> us-east-1) AND
        # Local Zones (us-east-1-atl-2a -> us-east-1). Stripping the last char
        # would wrongly give 'us-east-1-atl-2' for Local Zones.
        m = re.match(r"^[a-z]{2}-[a-z]+-\d+", az_name)
        region = m.group(0) if m else az_name[:-1]
        resp = boto3.client("ec2", region_name=region).describe_availability_zones(
            ZoneNames=[az_name], AllAvailabilityZones=True)
        azs = resp.get("AvailabilityZones", [])
        if azs:
            zone_id = azs[0]["ZoneId"]
            if azs[0].get("ZoneType") == "local-zone":
                zone_id += " (Local Zone)"
        else:
            zone_id = "N/A"
        _az_zone_id_cache[az_name] = zone_id
        return zone_id
    except Exception:
        _az_zone_id_cache[az_name] = "N/A"
        return "N/A"

def parse_error(full_error):
    """Turn a raw AWS error string into a short, friendly message"""
    if "CapacityBlockDescribeLimitExceeded" in full_error:
        return "Account service limits don't allow Capacity Block search for this instance type"
    if "AuthFailure" in full_error:
        return "Authentication failure — validate credentials and check the region is enabled"
    if "UnknownOperationException" in full_error and "not supported in the called region" in full_error:
        return "Not supported in this region"
    if "ResourceLimitExceeded" in full_error and "instance quota is not sufficient" in full_error:
        match = re.search(r"reserved-capacity ([^\s]+) instance quota", full_error)
        if match:
            return f"'{match.group(1)}' instance quota is not sufficient"
    if "ValidationException" in full_error:
        if "Invalid instance count" in full_error:
            match = re.search(r"Invalid instance count (\d+) for instance type ([^\s]+)", full_error)
            if match:
                return f"Invalid instance count {match.group(1)} for instance type {match.group(2)}"
        if "Invalid instance type" in full_error:
            match = re.search(r"Invalid instance type ([^\s]+)", full_error)
            if match:
                return f"'{match.group(1)}' is not supported in this region"
    if "InvalidParameterValue" in full_error:
        match = re.search(r"(?:must be before|must not be later than) (.+? UTC \d{4})", full_error)
        if ("start date is not valid" in full_error or "end date is not valid" in full_error) and match:
            return f"Outside this account's search window (latest allowed: {match.group(1)})"
        if "start date is not valid" in full_error:
            return "Start date is not valid"
        if "duration is not valid" in full_error:
            return "Invalid duration"
        match = re.search(r"'([^']+)' is not supported", full_error)
        if match:
            return f"'{match.group(1)}' is not supported in this region"
        return "Instance type is not supported in this region"
    return ""

def process_results(results, expected_cols):
    """Split errors from results, sort by start date, and order columns cleanly"""
    if not results:
        return pd.DataFrame(), pd.DataFrame()
    df = pd.DataFrame(results)
    if "Error" in df.columns:
        success_df = df[df["Error"].isna()].drop(columns=["Error"])
        error_df = df[df["Error"].notna()][["Region", "Error"]].rename(columns={"Error": "Full Error"})
        error_df["Error"] = error_df["Full Error"].apply(parse_error)
        error_df = error_df[["Region", "Error", "Full Error"]]
    else:
        success_df, error_df = df, pd.DataFrame()
    if not success_df.empty:
        if "Start Date (UTC)" in success_df.columns:
            success_df = success_df.sort_values("Start Date (UTC)").reset_index(drop=True)
        cols = [c for c in expected_cols if c in success_df.columns]
        success_df = success_df[cols]
    return success_df, error_df

DATE_COL_CONFIG = {
    "Start Date (UTC)": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
    "End Date (UTC)": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
}

RESULT_COLS = [
    "Offering ID", "Region", "Region Name", "Instance Type", "Instance Count",
    "Part", "Duration (days)", "Start Date (UTC)", "End Date (UTC)",
    "Upfront Fee", "Number of Parts", "Availability Zone", "Zone ID"
]

# ----------------- Sidebar Inputs -----------------
st.sidebar.header("Search Parameters")
selected_instance_types = st.sidebar.multiselect("Select Instance Types", INSTANCE_TYPES, default=["p5.48xlarge"])
# Max 64 instances per Capacity Block (256 is the account-wide total across blocks).
instance_count = st.sidebar.number_input("Instance Count", min_value=1, max_value=64, value=1)

region_options = ["All Regions"] + AWS_REGIONS
selected_regions = st.sidebar.multiselect(
    "Select Regions", region_options, default=["All Regions"],
    format_func=lambda r: r if r == "All Regions" else f"{REGION_LABEL.get(r, r)} ({r})"
)

duration_days = st.sidebar.selectbox("Duration (days)", VALID_DURATIONS, index=6)
start_date = st.sidebar.date_input("Start Date", datetime.today(), format="DD/MM/YYYY")
use_end_date = st.sidebar.checkbox("Specify End Date", value=False)
end_date = st.sidebar.date_input("End Date", datetime.today() + timedelta(days=14), format="DD/MM/YYYY") if use_end_date else None

selected_target_resource = st.sidebar.selectbox("SageMaker Target Resource", list(SAGEMAKER_TARGET_RESOURCES.keys()))

# ----------------- Validation -----------------
if use_end_date and start_date > end_date:
    st.sidebar.error("Start date must be before end date.")

@st.cache_data(ttl=3600, show_spinner=False)
def get_search_window():
    """AWS limits how far ahead each account can search. Ask for a far-future date and read the limits from the errors."""
    ec2, far, window = boto3.client("ec2", region_name="us-east-1"), datetime.today() + timedelta(days=400), {}
    for key, param, pattern in (("start", "StartDateRange", r"must be before (.+? UTC \d{4})"),
                                ("end", "EndDateRange", r"must not be later than (.+? UTC \d{4})")):
        try:
            ec2.describe_capacity_block_offerings(InstanceType="p5.48xlarge", InstanceCount=1, CapacityDurationHours=24, **{param: far})
        except Exception as e:
            match = re.search(pattern, str(e))
            if match:
                window[key] = match.group(1)
    return window

search_window = get_search_window()
if search_window:
    st.sidebar.info(f"EC2 search window for this account: start before **{search_window.get('start', '?')}**, "
                    f"end by **{search_window.get('end', '?')}**")

# ----------------- AWS EC2 Scan -----------------
def scan_region(region, itype, count, duration, fallback=False):
    try:
        ec2 = boto3.client("ec2", region_name=region, config=BOTO_CONFIG)
        params = {
            "InstanceType": itype,
            "InstanceCount": int(count),
            "CapacityDurationHours": int(duration * 24),
            "StartDateRange": datetime.combine(start_date, datetime.min.time()),
            "AllAvailabilityZones": True,
            "MaxResults": 100
        }
        if use_end_date and end_date:
            params["EndDateRange"] = datetime.combine(end_date, datetime.min.time())
        log_msg(f"EC2 params: {params}", region, itype)

        resp = ec2.describe_capacity_block_offerings(**params)
        offerings = resp.get("CapacityBlockOfferings", [])
        while resp.get("NextToken"):
            resp = ec2.describe_capacity_block_offerings(**params, NextToken=resp["NextToken"])
            offerings += resp.get("CapacityBlockOfferings", [])
        log_msg(f"EC2 offerings={len(offerings)}", region, itype)
        results = []
        for o in offerings:
            upfront_fee = f"${o.get('UpfrontFee', '0')}"
            duration_hours = o["CapacityBlockDurationHours"]
            reserved_offerings = o.get("ReservedCapacityOfferings", []) or []
            parts_count = len(reserved_offerings) if reserved_offerings else 1
            offering_id = o.get("CapacityBlockOfferingId", "")[-8:]

            if reserved_offerings and parts_count > 1:
                total_days = duration_hours / 24
                for idx, r in enumerate(reserved_offerings):
                    start_dt = parse_iso_date(r.get("StartDate", o["StartDate"]))
                    end_dt = parse_iso_date(r.get("EndDate", o["EndDate"]))
                    part_duration = r.get("CapacityBlockDurationHours", duration_hours)
                    part_days = part_duration / 24
                    results.append({
                        "Region": region, "Region Name": REGION_LABEL.get(region, ""), "Instance Type": itype,
                        "Instance Count": str(o.get("InstanceCount", 0)),
                        "Offering ID": offering_id,
                        "Part": f"{idx+1} of {parts_count}",
                        "Duration (days)": f"{part_days:.2f} of {total_days:.2f}",
                        "Start Date (UTC)": fmt_date(start_dt),
                        "End Date (UTC)": fmt_date(end_dt),
                        "Upfront Fee": upfront_fee if idx == 0 else "",
                        "Number of Parts": str(parts_count),
                        "Availability Zone": o.get("AvailabilityZone", "N/A"),
                        "Zone ID": get_az_zone_id(o.get("AvailabilityZone", "N/A"))
                    })
            else:
                start_dt, end_dt = parse_iso_date(o["StartDate"]), parse_iso_date(o["EndDate"])
                results.append({
                    "Region": region, "Region Name": REGION_LABEL.get(region, ""), "Instance Type": itype,
                    "Instance Count": str(o.get("InstanceCount", 0)),
                    "Offering ID": offering_id,
                    "Part": "1 of 1",
                    "Duration (days)": f"{duration_hours / 24:.2f}",
                    "Start Date (UTC)": fmt_date(start_dt),
                    "End Date (UTC)": fmt_date(end_dt),
                    "Upfront Fee": upfront_fee,
                    "Number of Parts": str(parts_count),
                    "Availability Zone": o.get("AvailabilityZone", "N/A"),
                    "Zone ID": get_az_zone_id(o.get("AvailabilityZone", "N/A"))
                })
        return results
    except Exception as e:
        log_msg(f"scan_region error: {e}", region, itype)
        return [{"Region": region, "Error": str(e)}]

# ----------------- SageMaker Scan -----------------
def scan_sagemaker_region(region, itype, count, duration):
    try:
        sm = boto3.client("sagemaker", region_name=region, config=BOTO_CONFIG)
        params = {
            "TargetResources": [SAGEMAKER_TARGET_RESOURCES[selected_target_resource]],
            "InstanceType": f"ml.{itype}",
            "InstanceCount": int(count),
            "StartTimeAfter": datetime.combine(start_date, datetime.min.time()),
            "DurationHours": int(duration * 24)
        }
        if use_end_date and end_date:
            params["EndTimeBefore"] = datetime.combine(end_date, datetime.min.time())
        log_msg(f"SageMaker params: {params}", region, itype)

        resp = sm.search_training_plan_offerings(**params)
        offerings = resp.get("TrainingPlanOfferings", [])
        log_msg(f"SageMaker offerings={len(offerings)}", region, itype)
        results = []
        for o in offerings:
            upfront_fee = f"${o.get('UpfrontFee','0')}"
            reserved_offerings = o.get("ReservedCapacityOfferings", [])
            parts_count = len(reserved_offerings)
            duration_hours = o.get("DurationHours", 0)

            if reserved_offerings:
                offering_id = o.get("TrainingPlanOfferingId", "")[-8:]
                total_days = duration_hours / 24
                for idx, r in enumerate(reserved_offerings):
                    start_dt, end_dt = parse_iso_date(r.get("StartTime")), parse_iso_date(r.get("EndTime"))
                    part_duration = r.get("DurationHours", 0) + r.get("DurationMinutes", 0) / 60
                    part_days = part_duration / 24
                    duration_str = f"{part_days:.2f} of {total_days:.2f}" if parts_count > 1 else f"{total_days:.2f}"
                    results.append({
                        "Region": region, "Region Name": REGION_LABEL.get(region, ""),
                        "Instance Type": r.get("InstanceType", itype),
                        "Instance Count": str(r.get("InstanceCount", 0)),
                        "Offering ID": offering_id,
                        "Part": f"{idx+1} of {parts_count}",
                        "Duration (days)": duration_str,
                        "Start Date (UTC)": fmt_date(start_dt),
                        "End Date (UTC)": fmt_date(end_dt),
                        "Upfront Fee": upfront_fee if idx == 0 else "",
                        "Number of Parts": str(parts_count),
                        "Availability Zone": r.get("AvailabilityZone","N/A"),
                        "Zone ID": get_az_zone_id(r.get("AvailabilityZone", "N/A"))
                    })
        return results
    except Exception as e:
        if "InvalidAction" in str(e) or "AuthFailure" in str(e):
            return []
        log_msg(f"scan_sagemaker error: {e}", region, itype)
        return [{"Region": region, "Error": str(e)}]

# ----------------- Longest Duration -----------------
def find_longest_duration(scan_fn, region, itype, count):
    """Longest duration with an offering: try the longest first, then binary-search the
    sorted durations (~6 calls instead of 38). Assumes shorter durations are available
    whenever a longer one is."""
    calls = 0
    def offerings(days):
        nonlocal calls
        for attempt in range(3):  # throttled calls would otherwise look like "no capacity"
            calls += 1
            rows = scan_fn(region, itype, count, days)
            if not (rows and "Error" in rows[0] and ("RequestLimitExceeded" in rows[0]["Error"] or "Throttling" in rows[0]["Error"])):
                break
            time.sleep(2 * (attempt + 1))
        return [] if rows and "Error" in rows[0] else rows
    best, rows = None, offerings(VALID_DURATIONS[-1])
    if rows:
        best, best_rows = VALID_DURATIONS[-1], rows
    else:
        best_rows, lo, hi = [], 0, len(VALID_DURATIONS) - 2
        while lo <= hi:
            mid = (lo + hi) // 2
            rows = offerings(VALID_DURATIONS[mid])
            if rows:
                best, best_rows, lo = VALID_DURATIONS[mid], rows, mid + 1
            else:
                hi = mid - 1
    return {"Region": region, "Region Name": REGION_LABEL.get(region, ""), "Instance Type": itype,
            "Longest Duration (days)": best, "API calls": calls, "rows": best_rows}

def run_longest(scan_fn, regions, instance_types):
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = [ex.submit(find_longest_duration, scan_fn, r, it, instance_count) for r in regions for it in instance_types]
        results = [f.result() for f in futures]
    summary = pd.DataFrame([{k: v for k, v in r.items() if k != "rows"} for r in results])
    summary = summary.sort_values("Longest Duration (days)", ascending=False, na_position="last")
    if summary["Longest Duration (days)"].notna().any():
        st.success("✅ Longest durations found!")
    else:
        st.info("ℹ️ No capacity at any duration in the selected region(s).")
    st.dataframe(summary, width='stretch', hide_index=True)
    for r in results:
        if r["rows"]:
            with st.expander(f"{r['Instance Type']} · {r['Region']} · {r['Longest Duration (days)']} days"):
                st.dataframe(process_results(r["rows"], RESULT_COLS)[0], width='stretch', column_config=DATE_COL_CONFIG)

# ----------------- Run Scans -----------------
col1, col2, col3, col4 = st.columns([1.2, 1, 1, 3])
col1.markdown("**EC2 Capacity Block**")
with col2: do_capacity = st.button("Find offerings", key="ec2_find")
with col3: do_capacity_longest = st.button("Find longest duration", key="ec2_longest")
col1, col2, col3, col4 = st.columns([1.2, 1, 1, 3])
col1.markdown("**SageMaker Training Plan**")
with col2: do_sagemaker = st.button("Find offerings", key="sm_find")
with col3: do_sagemaker_longest = st.button("Find longest duration", key="sm_longest")
st.caption("**Find offerings** uses the sidebar duration. **Find longest duration** ignores it.")

def run_parallel(scan_fn, regions, instance_types, *args):
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = [ex.submit(scan_fn, r, it, *args) for r in regions for it in instance_types]
        for f in concurrent.futures.as_completed(futures):
            results.extend(f.result())
    return results

# EC2 capacity search
if do_capacity:
    scan_regions = AWS_REGIONS if "All Regions" in selected_regions else selected_regions
    with st.spinner(f"Scanning {len(scan_regions)} region(s)..."):
        results = run_parallel(scan_region, scan_regions, selected_instance_types, instance_count, duration_days)
        success, errors = process_results(results, RESULT_COLS)
        if success.empty:
            st.info("ℹ️ No capacity found for this duration. Try **Find longest duration**.")
        else:
            st.success("✅ Capacity blocks found!")
            st.dataframe(success, width='stretch', column_config=DATE_COL_CONFIG)
        if not errors.empty:
            st.warning("⚠️ Some regions returned errors:")
            st.dataframe(errors, width='stretch')

# SageMaker training plan
if do_sagemaker:
    scan_regions = AWS_REGIONS if "All Regions" in selected_regions else selected_regions
    with st.spinner(f"Scanning SageMaker in {len(scan_regions)} region(s)..."):
        results = run_parallel(scan_sagemaker_region, scan_regions, selected_instance_types, instance_count, duration_days)
        success, errors = process_results(results, RESULT_COLS)
        if success.empty:
            st.info("ℹ️ No SageMaker offerings found.")
        else:
            st.success("✅ SageMaker offerings found!")
            st.dataframe(success, width='stretch', column_config=DATE_COL_CONFIG)
        if not errors.empty:
            st.warning("⚠️ Some regions returned errors:")
            st.dataframe(errors, width='stretch')

if do_capacity_longest or do_sagemaker_longest:
    scan_regions = AWS_REGIONS if "All Regions" in selected_regions else selected_regions
    with st.spinner(f"Finding longest duration in {len(scan_regions)} region(s)..."):
        run_longest(scan_region if do_capacity_longest else scan_sagemaker_region, scan_regions, selected_instance_types)
