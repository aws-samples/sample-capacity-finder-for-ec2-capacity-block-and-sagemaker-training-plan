"""MCP server exposing the capacity finder to chat assistants (Kiro, Claude, etc.).

Run (stdio):  uv run --with mcp --with boto3 python mcp_server.py
Uses your normal AWS credentials (env vars / profile). Read-only API calls only.
"""
from datetime import date, datetime, timedelta

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

import capacity as cap

mcp = FastMCP("capacity-finder")


def _region(text):
    code = cap.resolve_region(text)
    if not code:
        raise ValueError(f"Unknown or unsupported region '{text}'. Supported: "
                         + ", ".join(f"{c} ({n})" for c, n in cap.REGION_LABEL.items()))
    return code


def _itype(t):
    t = t.strip().lower().removeprefix("ml.")
    if t not in cap.INSTANCE_TYPES:
        raise ValueError(f"Unsupported instance type '{t}'. Supported: {', '.join(cap.INSTANCE_TYPES)}")
    return t


def _dates(start, end):
    s = date.fromisoformat(start) if start else date.today()
    e = date.fromisoformat(end) if end else None
    return s, e


def _clean(rows):
    out = []
    for r in rows:
        r = dict(r)
        for k in ("Start Date (UTC)", "End Date (UTC)"):
            if isinstance(r.get(k), datetime):
                r[k] = r[k].strftime("%Y-%m-%d %H:%M")
        out.append(r)
    return out


@mcp.tool()
def list_supported() -> dict:
    """List the regions, instance types and valid durations (days) this tool supports."""
    return {"regions": cap.REGION_LABEL, "instance_types": cap.INSTANCE_TYPES,
            "valid_durations_days": cap.VALID_DURATIONS}


@mcp.tool()
def find_longest_duration(region: str, instance_type: str, instance_count: int = 1,
                          source: str = "ec2", start_date: str = "", end_date: str = "") -> dict:
    """Find the LONGEST reservation available for one instance type in one region.

    region: code or city, e.g. 'ap-northeast-1' or 'Tokyo'.
    instance_type: e.g. 'p5.48xlarge'.
    source: 'ec2' (Capacity Blocks for ML) or 'sagemaker' (Training Plans).
    start_date / end_date: optional YYYY-MM-DD search window (start defaults to today).
    Returns the longest duration in days, the offerings at that duration (AZ, dates, fee), and the
    number of offerings found at every duration probed. Only returns offerings in the requested region.
    """
    r, it = _region(region), _itype(instance_type)
    s, e = _dates(start_date, end_date)
    res = cap.longest_duration(r, it, instance_count, s, e, kind=source)
    return {"region": r, "instance_type": it, "instance_count": instance_count, "source": source,
            "longest_duration_days": res["best_days"],
            "offerings": _clean(res["rows"]),
            "offerings_per_duration_days": res["probed"],
            "api_calls": res["calls"],
            "unsupported_durations_days": res["unsupported_durations"],
            "throttled_durations_days": res["throttled_durations"],
            "probe_errors": sorted(set(res["errors"].values()))[:3]}


@mcp.tool()
def find_capacity_blocks(regions: list[str], instance_type: str, instance_count: int = 1,
                         duration_days: int = 7, start_date: str = "", end_date: str = "") -> dict:
    """Search EC2 Capacity Blocks for ML for an exact duration in the given regions (codes or cities).
    Pass an empty list for all supported regions. Never substitutes other regions."""
    rs = [_region(x) for x in regions] or cap.AWS_REGIONS
    s, e = _dates(start_date, end_date)
    rows = cap.run_parallel(cap.search_ec2, rs, [_itype(instance_type)], instance_count, duration_days, s, e)
    ok = [r for r in rows if "Error" not in r]
    return {"offerings": _clean(sorted(ok, key=lambda r: r["Start Date (UTC)"])),
            "errors": [{"Region": r["Region"], "Error": cap.parse_error(r["Error"]) or r["Error"][:200]}
                       for r in rows if "Error" in r]}


@mcp.tool()
def find_training_plans(regions: list[str], instance_type: str, instance_count: int = 1,
                        duration_days: int = 7, target_resource: str = "training-job",
                        start_date: str = "", end_date: str = "") -> dict:
    """Search SageMaker Training Plan offerings for an exact duration in the given regions.
    target_resource: 'training-job', 'hyperpod-cluster' or 'endpoint'. Empty regions = all supported."""
    rs = [_region(x) for x in regions] or cap.AWS_REGIONS
    s, e = _dates(start_date, end_date)
    rows = cap.run_parallel(cap.search_sagemaker, rs, [_itype(instance_type)], instance_count,
                            duration_days, s, e, target_resource=target_resource)
    ok = [r for r in rows if "Error" not in r]
    return {"offerings": _clean(sorted(ok, key=lambda r: r["Start Date (UTC)"])),
            "errors": [{"Region": r["Region"], "Error": cap.parse_error(r["Error"]) or r["Error"][:200]}
                       for r in rows if "Error" in r]}


if __name__ == "__main__":
    mcp.run()
