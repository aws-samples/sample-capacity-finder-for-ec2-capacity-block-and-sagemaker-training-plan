import streamlit as st
import pandas as pd
import concurrent.futures as cf
from datetime import datetime, timedelta

from capacity import (
    INSTANCE_TYPES, AWS_REGIONS, VALID_DURATIONS, REGION_LABEL, SAGEMAKER_TARGET_RESOURCES,
    RESULT_COLS, search_ec2, search_sagemaker, longest_duration, process_results, search_window,
)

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

DATE_COL_CONFIG = {
    "Start Date (UTC)": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
    "End Date (UTC)": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
}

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

duration_days = st.sidebar.selectbox("Duration (days)", VALID_DURATIONS, index=6,
                                     help="Used by 'Find offerings'. 'Find longest duration' ignores it.")
start_date = st.sidebar.date_input("Start Date", datetime.today(), format="DD/MM/YYYY")
use_end_date = st.sidebar.checkbox("Specify End Date", value=False)
end_date = st.sidebar.date_input("End Date", datetime.today() + timedelta(days=14), format="DD/MM/YYYY") if use_end_date else None

selected_target_resource = st.sidebar.selectbox("SageMaker Target Resource", list(SAGEMAKER_TARGET_RESOURCES.keys()))


# ----------------- Account search window -----------------
@st.cache_data(ttl=3600, show_spinner=False)
def _window():
    try:
        return search_window()
    except Exception:
        return {}


win = _window()
if win:
    st.sidebar.info("EC2 Capacity Block search window for this account (set by AWS):\n\n"
                    f"- Start no later than **{win.get('latest_start', '?')}**\n"
                    f"- End no later than **{win.get('latest_end', '?')}**")

# ----------------- Validation -----------------
if use_end_date and start_date > end_date:
    st.sidebar.error("Start date must be before end date.")

scan_regions = AWS_REGIONS if "All Regions" in selected_regions else selected_regions
end_arg = end_date if use_end_date else None
tr = SAGEMAKER_TARGET_RESOURCES[selected_target_resource]

# ----------------- Buttons: one row per service, same two actions each -----------------
c_label, c_find, c_long, _ = st.columns([1.3, 1, 1, 3])
c_label.markdown("**EC2 Capacity Block**")
ec2_find = c_find.button("Find offerings", key="ec2_find", width="stretch")
ec2_long = c_long.button("Find longest duration", key="ec2_long", width="stretch")

c_label, c_find, c_long, _ = st.columns([1.3, 1, 1, 3])
c_label.markdown("**SageMaker Training Plan**")
sm_find = c_find.button("Find offerings", key="sm_find", width="stretch")
sm_long = c_long.button("Find longest duration", key="sm_long", width="stretch")

st.caption(f"**Find offerings** searches the {duration_days}-day duration from the sidebar. "
           "**Find longest duration** finds the longest block available in each selected region.")


# ----------------- Runners -----------------
def show(success, errors):
    if not success.empty:
        st.dataframe(success, width='stretch', column_config=DATE_COL_CONFIG)
    if not errors.empty:
        st.warning("⚠️ Some regions returned errors:")
        st.dataframe(errors, width='stretch')


def per_region(fn):
    """EC2/SageMaker throttle per account per region: regions run in parallel,
    instance types inside one region run one after another."""
    with cf.ThreadPoolExecutor(max_workers=min(16, len(scan_regions))) as ex:
        return [x for part in ex.map(lambda r: [fn(r, it) for it in selected_instance_types], scan_regions)
                for x in part]


def run_find(kind):
    label = "EC2 capacity blocks" if kind == "ec2" else "SageMaker offerings"
    with st.spinner(f"Searching {len(scan_regions)} region(s)..."):
        if kind == "ec2":
            parts = per_region(lambda r, it: search_ec2(r, it, instance_count, duration_days, start_date, end_arg))
        else:
            parts = per_region(lambda r, it: search_sagemaker(r, it, instance_count, duration_days, start_date,
                                                              end_arg, target_resource=tr))
        success, errors = process_results([row for p in parts for row in p], RESULT_COLS)
    if success.empty:
        st.info(f"ℹ️ No {duration_days}-day {label} in the selected region(s). "
                "Try **Find longest duration** to see what is available there.")
    else:
        st.success(f"✅ {label[0].upper() + label[1:]} found!")
    show(success, errors)


def run_longest(kind):
    label = "EC2 Capacity Block" if kind == "ec2" else "SageMaker Training Plan"
    with st.spinner(f"Finding longest {label} duration in {len(scan_regions)} region(s)..."):
        results = per_region(lambda r, it: (r, it, longest_duration(r, it, instance_count, start_date, end_arg,
                                                                     kind=kind, target_resource=tr)))
    summary = []
    for region, itype, res in results:
        rows = res["rows"]
        summary.append({
            "Region": region, "Region Name": REGION_LABEL.get(region, ""), "Instance Type": itype,
            "Longest Duration (days)": res["best_days"],
            "Start Date (UTC)": rows[0]["Start Date (UTC)"] if rows else None,
            "End Date (UTC)": rows[-1]["End Date (UTC)"] if rows else None,
            "Availability Zone": rows[0]["Availability Zone"] if rows else None,
            "Upfront Fee": rows[0]["Upfront Fee"] if rows else None,
            "API calls": res["calls"],
        })
    df = pd.DataFrame(summary).sort_values("Longest Duration (days)", ascending=False, na_position="last")
    if df["Longest Duration (days)"].notna().any():
        st.success(f"✅ Longest {label} duration found!")
    else:
        st.info(f"ℹ️ No {label} capacity at any duration in the selected region(s).")
    st.dataframe(df, width='stretch', hide_index=True, column_config=DATE_COL_CONFIG)
    for region, itype, res in results:
        if res["rows"]:
            with st.expander(f"Offerings: {itype} · {region} · {res['best_days']} days"):
                ok, _ = process_results(res["rows"], RESULT_COLS)
                st.dataframe(ok, width='stretch', column_config=DATE_COL_CONFIG)


if ec2_find: run_find("ec2")
if sm_find: run_find("sagemaker")
if ec2_long: run_longest("ec2")
if sm_long: run_longest("sagemaker")
