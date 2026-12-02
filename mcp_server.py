"""MCP server for EC2 Capacity Blocks for ML and SageMaker Training Plans.

Read-only: only calls DescribeCapacityBlockOfferings and SearchTrainingPlanOfferings.
Run: uv run --python 3.13 --with mcp --with "boto3>=1.43.36" python mcp_server.py
"""
import concurrent.futures
import time
from datetime import date, datetime

import boto3
from botocore.config import Config

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

REGION_LABEL = {
    "us-east-1": "N. Virginia", "us-east-2": "Ohio", "us-west-1": "N. California", "us-west-2": "Oregon",
    "eu-north-1": "Stockholm", "eu-west-2": "London", "eu-west-3": "Paris", "eu-south-2": "Spain",
    "ap-northeast-1": "Tokyo", "ap-northeast-2": "Seoul", "ap-south-1": "Mumbai", "ap-south-2": "Hyderabad",
    "ap-southeast-2": "Sydney", "ap-southeast-3": "Jakarta", "ap-southeast-4": "Melbourne", "sa-east-1": "São Paulo",
}
INSTANCE_TYPES = [
    "p7-rubin.48xlarge", "p6-b200.48xlarge", "p6-b300.48xlarge",
    "p5.4xlarge", "p5.48xlarge", "p5e.48xlarge", "p5en.48xlarge",
    "p4d.24xlarge", "p4de.24xlarge", "trn1.32xlarge", "trn2.48xlarge", "trn2.3xlarge",
]
VALID_DURATIONS = list(range(1, 15)) + list(range(21, 183, 7))
BOTO_CONFIG = Config(retries={"max_attempts": 8, "mode": "adaptive"})

mcp = FastMCP("capacity-finder")


def _region(text):
    t = text.strip().lower()
    for code, name in REGION_LABEL.items():
        if t in (code, name.lower()):
            return code
    raise ValueError(f"Unsupported region '{text}'. Supported: {', '.join(f'{c} ({n})' for c, n in REGION_LABEL.items())}")


def _itype(text):
    t = text.strip().lower().removeprefix("ml.")
    if t not in INSTANCE_TYPES:
        raise ValueError(f"Unsupported instance type '{text}'. Supported: {', '.join(INSTANCE_TYPES)}")
    return t


def _day(text, default=None):
    return datetime.combine(date.fromisoformat(text), datetime.min.time()) if text else default


def _fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M UTC") if isinstance(dt, datetime) else str(dt)


def search(source, region, itype, count, days, start, end=None, target_resource="training-job"):
    """One API call (with throttling retries). Returns (offerings, error)."""
    for attempt in range(3):
        try:
            if source == "ec2":
                ec2 = boto3.client("ec2", region_name=region, config=BOTO_CONFIG)
                params = {"InstanceType": itype, "InstanceCount": count, "CapacityDurationHours": days * 24,
                          "StartDateRange": start, "AllAvailabilityZones": True, "MaxResults": 100}
                if end:
                    params["EndDateRange"] = end
                resp = ec2.describe_capacity_block_offerings(**params)
                found = resp.get("CapacityBlockOfferings", [])
                while resp.get("NextToken"):
                    resp = ec2.describe_capacity_block_offerings(**params, NextToken=resp["NextToken"])
                    found += resp.get("CapacityBlockOfferings", [])
                return [{"availability_zone": o.get("AvailabilityZone"), "instance_count": o.get("InstanceCount"),
                         "start": _fmt(o["StartDate"]), "end": _fmt(o["EndDate"]),
                         "duration_days": o["CapacityBlockDurationHours"] / 24,
                         "upfront_fee": f"{o.get('UpfrontFee')} {o.get('CurrencyCode', 'USD')}"} for o in found], None
            sm = boto3.client("sagemaker", region_name=region, config=BOTO_CONFIG)
            params = {"TargetResources": [target_resource], "InstanceType": f"ml.{itype}", "InstanceCount": count,
                      "StartTimeAfter": start, "DurationHours": days * 24}
            if end:
                params["EndTimeBefore"] = end
            found = sm.search_training_plan_offerings(**params).get("TrainingPlanOfferings", [])
            return [{"upfront_fee": f"{o.get('UpfrontFee')} {o.get('CurrencyCode', 'USD')}",
                     "duration_days": o.get("DurationHours", 0) / 24,
                     "parts": [{"availability_zone": r.get("AvailabilityZone"), "instance_count": r.get("InstanceCount"),
                                "start": _fmt(r.get("StartTime")), "end": _fmt(r.get("EndTime"))}
                               for r in o.get("ReservedCapacityOfferings", [])]} for o in found], None
        except Exception as e:
            if ("RequestLimitExceeded" in str(e) or "Throttling" in str(e)) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            return [], str(e)


@mcp.tool()
def list_supported() -> dict:
    """List the regions, instance types and valid durations (days) this tool supports."""
    return {"regions": REGION_LABEL, "instance_types": INSTANCE_TYPES, "valid_durations_days": VALID_DURATIONS}


@mcp.tool()
def find_longest_duration(region: str, instance_type: str, instance_count: int = 1, source: str = "ec2",
                          start_date: str = "", end_date: str = "", target_resource: str = "training-job") -> dict:
    """Find the LONGEST reservation available for one instance type in one region.

    region: code or city ('ap-northeast-1' or 'Tokyo'). source: 'ec2' (Capacity Blocks) or 'sagemaker'
    (Training Plans; target_resource 'training-job', 'hyperpod-cluster' or 'endpoint').
    start_date / end_date: optional YYYY-MM-DD (start defaults to today). Tries the longest duration first,
    then binary-searches the valid durations. Only returns offerings in the requested region.
    """
    r, it = _region(region), _itype(instance_type)
    start, end = _day(start_date, datetime.combine(date.today(), datetime.min.time())), _day(end_date)
    tried, errors = {}, set()

    def has(days):
        found, err = search(source, r, it, instance_count, days, start, end, target_resource)
        tried[days] = len(found)
        if err:
            errors.add(err[:300])
        return found

    best, offerings = None, has(VALID_DURATIONS[-1])
    if offerings:
        best = VALID_DURATIONS[-1]
    else:
        lo, hi = 0, len(VALID_DURATIONS) - 2
        while lo <= hi:
            mid = (lo + hi) // 2
            found = has(VALID_DURATIONS[mid])
            if found:
                best, offerings, lo = VALID_DURATIONS[mid], found, mid + 1
            else:
                hi = mid - 1
    return {"region": r, "instance_type": it, "instance_count": instance_count, "source": source,
            "longest_duration_days": best, "offerings": offerings, "offerings_per_duration_tried": tried,
            "api_calls": len(tried), "errors": sorted(errors)}


def _exact(source, regions, instance_type, instance_count, duration_days, start_date, end_date, target_resource):
    if duration_days not in VALID_DURATIONS:
        raise ValueError(f"duration_days must be one of {VALID_DURATIONS}")
    rs, it = [_region(x) for x in regions] or list(REGION_LABEL), _itype(instance_type)
    start, end = _day(start_date, datetime.combine(date.today(), datetime.min.time())), _day(end_date)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        results = ex.map(lambda r: (r, *search(source, r, it, instance_count, duration_days, start, end, target_resource)), rs)
    out = {"offerings": {}, "errors": {}}
    for r, found, err in results:
        if found:
            out["offerings"][r] = found
        if err:
            out["errors"][r] = err[:300]
    return out


@mcp.tool()
def find_capacity_blocks(regions: list[str], instance_type: str, instance_count: int = 1, duration_days: int = 7,
                         start_date: str = "", end_date: str = "") -> dict:
    """EC2 Capacity Block offerings for an exact duration in the given regions (codes or cities; empty = all).
    Never substitutes other regions."""
    return _exact("ec2", regions, instance_type, instance_count, duration_days, start_date, end_date, None)


@mcp.tool()
def find_training_plans(regions: list[str], instance_type: str, instance_count: int = 1, duration_days: int = 7,
                        target_resource: str = "training-job", start_date: str = "", end_date: str = "") -> dict:
    """SageMaker Training Plan offerings for an exact duration in the given regions (empty = all).
    target_resource: 'training-job', 'hyperpod-cluster' or 'endpoint'."""
    return _exact("sagemaker", regions, instance_type, instance_count, duration_days, start_date, end_date, target_resource)


if __name__ == "__main__":
    mcp.run()
