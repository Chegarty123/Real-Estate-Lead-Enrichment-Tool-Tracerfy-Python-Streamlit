import pandas as pd
import streamlit as st

from enrichment import config
from enrichment.cleaning import suggest_column_mapping, clean_and_validate, build_unique_address_table
from enrichment.pipeline import estimate_cost, run_pipeline, split_needs_retry

st.set_page_config(page_title="Lead Enrichment (Tracerfy)", layout="wide")
st.title("Real Estate Lead Enrichment")
st.caption("Upload addresses, trace owner + phone via Tracerfy, scrub for DNC compliance.")

if not config.TRACERFY_API_KEY:
    st.error("TRACERFY_API_KEY is not set. Add it to real_estate_enrichment/.env and restart.")
    st.stop()

st.success(f"API key loaded ({config.masked_key()})")

if "result_df" not in st.session_state:
    st.session_state.result_df = None

uploaded = st.file_uploader("Upload CSV or Excel file", type=["csv", "xlsx", "xls"])

if uploaded:
    if uploaded.name.lower().endswith(".csv"):
        raw_df = pd.read_csv(uploaded)
    else:
        raw_df = pd.read_excel(uploaded)

    st.write(f"Loaded **{len(raw_df)}** rows.")
    st.dataframe(raw_df.head(5), use_container_width=True)

    st.subheader("Map your columns")
    suggestion = suggest_column_mapping(list(raw_df.columns))
    cols = st.columns(5)
    column_map = {}
    field_labels = {
        "street": "Street",
        "city": "City",
        "state": "State",
        "zip": "ZIP (optional)",
        "owner_name": "Owner Name (optional)",
    }
    options = ["(none)"] + list(raw_df.columns)
    for i, field in enumerate(["street", "city", "state", "zip", "owner_name"]):
        with cols[i]:
            default = suggestion.get(field)
            idx = options.index(default) if default in options else 0
            choice = st.selectbox(field_labels[field], options, index=idx, key=f"map_{field}")
            column_map[field] = None if choice == "(none)" else choice

    name_format = "first_last"
    if column_map.get("owner_name"):
        choice = st.radio(
            "Owner name format (check the preview above)",
            ["First Last", "Last First"],
            horizontal=True,
        )
        name_format = "first_last" if choice == "First Last" else "last_first"

    required_ok = all(column_map[f] for f in ["street", "city", "state"])
    if not required_ok:
        st.warning("Street, City, and State must all be mapped to a column before continuing.")
    else:
        preview_clean = clean_and_validate(raw_df, column_map, name_format=name_format)
        unique_df = build_unique_address_table(preview_clean)
        invalid_count = (~preview_clean["is_valid"]).sum()

        normal_count = int(unique_df["has_name"].sum())
        advanced_count = len(unique_df) - normal_count

        cost = estimate_cost(normal_count, advanced_count)
        st.subheader("Cost estimate")
        c1, c2, c3 = st.columns(3)
        c1.metric("Unique traceable addresses", cost["unique_addresses"])
        c2.metric("Estimated trace cost", f"${cost['trace_cost_usd']}")
        c3.metric("Estimated DNC scrub cost", f"${cost['dnc_cost_usd']}")
        st.caption(
            f"{normal_count} addresses via cheaper name-based trace (1 credit each), "
            f"{advanced_count} via owner-identification trace (2 credits each). "
            f"Total estimated cost: **${cost['total_cost_usd']}** "
            f"({invalid_count} rows will be skipped for missing/invalid address fields)."
        )

        if st.button("Run Enrichment", type="primary"):
            status = st.empty()
            progress_log = st.container()

            def progress_cb(msg):
                status.info(msg)
                progress_log.write(msg)

            with st.spinner("Running enrichment pipeline..."):
                result_df = run_pipeline(raw_df, column_map, progress_cb=progress_cb, name_format=name_format)
            st.session_state.result_df = result_df
            status.success("Done.")

if st.session_state.result_df is not None:
    result_df = st.session_state.result_df
    st.subheader("Results")
    st.dataframe(result_df.head(20), use_container_width=True)

    status_counts = result_df["match_status"].value_counts()
    st.write(status_counts)

    st.download_button(
        "Download full results CSV",
        result_df.to_csv(index=False).encode("utf-8"),
        file_name="enriched_leads.csv",
        mime="text/csv",
    )

    retry_df = split_needs_retry(result_df)
    if not retry_df.empty:
        st.warning(f"{len(retry_df)} rows need retry (Unmatched or API Error).")
        st.download_button(
            "Download unmatched/error rows",
            retry_df.to_csv(index=False).encode("utf-8"),
            file_name="needs_retry.csv",
            mime="text/csv",
        )
        if st.button("Retry Unmatched Records"):
            status = st.empty()

            def progress_cb(msg):
                status.info(msg)

            with st.spinner("Retrying unmatched records..."):
                retried = run_pipeline(retry_df.drop(columns=[
                    "owner_name", "best_phone", "phone_type", "carrier", "confidence_score",
                    "match_status", "DNC_flag", "national_dnc", "state_dnc", "litigator_flag",
                    "notes", "trace_mode",
                ]), column_map, progress_cb=progress_cb, name_format=name_format)

            merged = result_df.set_index("row_id")
            merged.update(retried.set_index("row_id"))
            st.session_state.result_df = merged.reset_index()
            st.rerun()
