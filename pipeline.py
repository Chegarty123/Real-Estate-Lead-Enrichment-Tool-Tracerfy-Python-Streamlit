import re

import pandas as pd

from . import config, tracerfy_client as tc
from .cleaning import build_unique_address_table, clean_and_validate

# Confirmed against a live GET /queue/:id response (Tracerfy's docs don't
# publish a literal column list): rows come back as JSON with fields
# address/city/state/zip (echoed input), first_name/last_name, primary_phone,
# primary_phone_type, plus mobile_1..5/landline_1..3/email_1..5 as backups.
# No carrier field is present on advanced-trace rows.
_PHONE_COL_CANDIDATES = ["primary_phone", "phone_1", "best_phone", "phone1"]
_NAME_COL_CANDIDATES = [
    ("first_name", "last_name"),
    ("owner_first_name", "owner_last_name"),
]
_PHONE_TYPE_COL_CANDIDATES = ["primary_phone_type", "phone_1_type", "phone1_type", "best_phone_type"]
_PHONE_CARRIER_COL_CANDIDATES = ["primary_phone_carrier", "phone_1_carrier", "phone1_carrier", "best_phone_carrier"]


def _find_column(columns, candidates):
    lower = {c.lower(): c for c in columns}
    for cand in candidates:
        if cand in lower:
            return lower[cand]
    return None


def estimate_cost(normal_count: int, advanced_count: int) -> dict:
    total = normal_count + advanced_count
    trace_credits = (
        normal_count * config.NORMAL_TRACE_CREDITS_PER_LEAD
        + advanced_count * config.ADVANCED_TRACE_CREDITS_PER_LEAD
    )
    dnc_credits = total * config.DNC_SCRUB_CREDITS_PER_PHONE
    return {
        "unique_addresses": total,
        "normal_addresses": normal_count,
        "advanced_addresses": advanced_count,
        "trace_credits": trace_credits,
        "trace_cost_usd": round(trace_credits * config.CREDIT_COST_USD, 2),
        "dnc_credits": dnc_credits,
        "dnc_cost_usd": round(dnc_credits * config.CREDIT_COST_USD, 2),
        "total_cost_usd": round(
            (trace_credits + dnc_credits) * config.CREDIT_COST_USD, 2
        ),
    }


def _chunk(df: pd.DataFrame, size: int):
    for start in range(0, len(df), size):
        yield df.iloc[start : start + size].reset_index(drop=True)


def _add_response_address_key(results: pd.DataFrame) -> pd.DataFrame:
    """Rebuilds our address_key from Tracerfy's echoed address/city/state fields."""
    if results.empty:
        results["address_key"] = pd.Series(dtype=str)
        return results
    for col in ("address", "city", "state"):
        if col not in results.columns:
            results[col] = ""
    results["address_key"] = (
        results["address"].fillna("").astype(str).str.lower()
        + "|"
        + results["city"].fillna("").astype(str).str.lower()
        + "|"
        + results["state"].fillna("").astype(str).str.lower()
    )
    return results


def _run_trace_batch(
    subset_df: pd.DataFrame,
    trace_type: str,
    name_columns: tuple[str, str] | None,
    progress_cb=None,
    label: str = "",
) -> pd.DataFrame:
    """Submits every chunk of subset_df, polls each to completion, returns concatenated raw results."""
    all_results = []
    chunks = list(_chunk(subset_df, config.TRACE_BATCH_SIZE))
    for i, chunk_df in enumerate(chunks):
        if progress_cb:
            progress_cb(
                f"Submitting {label} trace batch {i + 1}/{len(chunks)} ({len(chunk_df)} addresses)"
            )
        try:
            queue_id = tc.submit_trace(chunk_df, trace_type=trace_type, name_columns=name_columns)
            tc.poll_queue(queue_id)
            results = tc.get_queue_rows(queue_id)
            results = _add_response_address_key(results)
        except tc.TracerfyError as exc:
            results = pd.DataFrame(
                {"address_key": chunk_df["address_key"], "_api_error": str(exc)}
            )

        results["trace_mode"] = trace_type
        all_results.append(results)

    return pd.concat(all_results, ignore_index=True) if all_results else pd.DataFrame()


def _run_trace(unique_df: pd.DataFrame, progress_cb=None) -> pd.DataFrame:
    """
    Routes each unique address to the right Tracerfy trace_type: rows with a usable
    owner name go through the cheaper name-based "normal" trace, the rest go through
    "advanced" (the only option when there's no name to match against).
    """
    normal_subset = unique_df[unique_df["has_name"]]
    advanced_subset = unique_df[~unique_df["has_name"]]

    results = []
    if not normal_subset.empty:
        results.append(
            _run_trace_batch(
                normal_subset,
                "normal",
                ("clean_owner_first", "clean_owner_last"),
                progress_cb,
                label="normal",
            )
        )
    if not advanced_subset.empty:
        results.append(_run_trace_batch(advanced_subset, "advanced", None, progress_cb, label="advanced"))

    return pd.concat(results, ignore_index=True) if results else pd.DataFrame()


def _run_dnc_scrub(trace_results: pd.DataFrame, progress_cb=None) -> pd.DataFrame:
    phone_col = _find_column(trace_results.columns, _PHONE_COL_CANDIDATES)
    if not phone_col:
        return pd.DataFrame(columns=["phone", "is_clean", "national_dnc", "state_dnc", "litigator"])

    phones = (
        trace_results[phone_col]
        .dropna()
        .astype(str)
        .str.strip()
        .loc[lambda s: s != ""]
        .unique()
        .tolist()
    )
    if not phones:
        return pd.DataFrame(columns=["phone", "is_clean", "national_dnc", "state_dnc", "litigator"])

    if progress_cb:
        progress_cb(f"Submitting {len(phones)} phone numbers for DNC scrub")

    try:
        dnc_queue_id = tc.submit_dnc_scrub(phones)
        dnc_meta = tc.poll_dnc_queue(dnc_queue_id)
        return tc.download_csv(dnc_meta["download_url"])
    except tc.TracerfyError:
        return pd.DataFrame(columns=["phone", "is_clean", "national_dnc", "state_dnc", "litigator"])


def _score_and_assemble(
    clean_df: pd.DataFrame,
    unique_df: pd.DataFrame,
    trace_results: pd.DataFrame,
    dnc_results: pd.DataFrame,
) -> pd.DataFrame:
    phone_col = _find_column(trace_results.columns, _PHONE_COL_CANDIDATES)
    type_col = _find_column(trace_results.columns, _PHONE_TYPE_COL_CANDIDATES)
    carrier_col = _find_column(trace_results.columns, _PHONE_CARRIER_COL_CANDIDATES)
    name_cols = None
    for first, last in _NAME_COL_CANDIDATES:
        if first in trace_results.columns and last in trace_results.columns:
            name_cols = (first, last)
            break

    results_by_address = (
        trace_results.set_index("address_key")
        if "address_key" in trace_results.columns
        else trace_results
    )

    dnc_by_phone = {}
    if not dnc_results.empty and "phone" in dnc_results.columns:
        dnc_by_phone = dnc_results.set_index(dnc_results["phone"].astype(str)).to_dict("index")

    rows = []
    for _, u in unique_df.iterrows():
        address_key = u["address_key"]
        result = {
            "address_key": address_key,
            "owner_name": "",
            "best_phone": "",
            "phone_type": "",
            "carrier": "",
            "confidence_score": "None",
            "match_status": "Unmatched",
            "DNC_flag": "Unknown",
            "national_dnc": "",
            "state_dnc": "",
            "litigator_flag": "",
            "notes": "",
            "trace_mode": "",
        }

        if address_key not in results_by_address.index:
            result["notes"] = "No response row from provider"
            rows.append(result)
            continue

        trow = results_by_address.loc[address_key]
        if isinstance(trow, pd.DataFrame):
            trow = trow.iloc[0]

        result["trace_mode"] = trow.get("trace_mode", "")

        if "_api_error" in trow and pd.notna(trow.get("_api_error")):
            result["match_status"] = "API Error"
            result["notes"] = str(trow["_api_error"])
            rows.append(result)
            continue

        phone = str(trow.get(phone_col, "")).strip() if phone_col else ""
        phone = "" if phone.lower() in ("nan", "none") else phone

        if name_cols:
            first, last = name_cols
            owner = f"{trow.get(first, '') or ''} {trow.get(last, '') or ''}".strip()
            result["owner_name"] = owner

        if phone:
            result["best_phone"] = phone
            result["match_status"] = "Matched"
            result["confidence_score"] = "High"
            if type_col:
                result["phone_type"] = trow.get(type_col, "")
            if carrier_col:
                result["carrier"] = trow.get(carrier_col, "")

            dnc_row = dnc_by_phone.get(phone)
            if dnc_row:
                # Tracerfy's DNC CSV uses "Yes"/"No" strings for is_clean, not booleans.
                is_clean = str(dnc_row.get("is_clean", "")).strip().lower()
                result["national_dnc"] = dnc_row.get("national_dnc", "")
                result["state_dnc"] = dnc_row.get("state_dnc", "")
                result["litigator_flag"] = dnc_row.get("litigator", "")
                if is_clean == "yes":
                    result["DNC_flag"] = "No"
                elif is_clean == "no":
                    result["DNC_flag"] = "Yes"
        else:
            result["notes"] = "No hit from provider"

        rows.append(result)

    per_address = pd.DataFrame(rows)

    merged = clean_df.merge(per_address, on="address_key", how="left")
    invalid_mask = ~clean_df["is_valid"].values
    merged.loc[invalid_mask, "match_status"] = "Invalid Input"
    merged.loc[invalid_mask, "notes"] = clean_df.loc[invalid_mask, "invalid_reason"].values
    merged.loc[invalid_mask, "confidence_score"] = "None"
    merged.loc[invalid_mask, "DNC_flag"] = "Unknown"
    merged.loc[invalid_mask, "trace_mode"] = ""

    return merged


def run_pipeline(
    df: pd.DataFrame,
    column_map: dict,
    progress_cb=None,
    name_format: str = "first_last",
) -> pd.DataFrame:
    """
    Runs the full clean -> trace -> DNC scrub -> score -> merge pipeline.
    Returns the original dataframe with enrichment columns appended.
    """
    clean_df = clean_and_validate(df, column_map, name_format=name_format)
    unique_df = build_unique_address_table(clean_df)

    if unique_df.empty:
        result = clean_df.copy()
        for col in [
            "owner_name", "best_phone", "phone_type", "carrier", "confidence_score",
            "match_status", "DNC_flag", "national_dnc", "state_dnc", "litigator_flag",
            "notes", "trace_mode",
        ]:
            result[col] = ""
        result["match_status"] = "Invalid Input"
        result["notes"] = result["invalid_reason"]
        return result

    if progress_cb:
        progress_cb(f"Tracing {len(unique_df)} unique addresses...")
    trace_results = _run_trace(unique_df, progress_cb)

    if progress_cb:
        progress_cb("Running DNC compliance scrub on matched phone numbers...")
    dnc_results = _run_dnc_scrub(trace_results, progress_cb)

    if progress_cb:
        progress_cb("Merging results...")
    return _score_and_assemble(clean_df, unique_df, trace_results, dnc_results)


def split_needs_retry(result_df: pd.DataFrame) -> pd.DataFrame:
    return result_df[result_df["match_status"].isin(["Unmatched", "API Error"])]
