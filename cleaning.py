import re

import pandas as pd

USPS_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV",
    "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN",
    "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC", "PR",
}

# Header keywords used to auto-suggest a column mapping. Checked in order;
# first match wins.
FIELD_HEADER_HINTS = {
    "street": ["street", "address1", "address_1", "address", "addr"],
    "city": ["city", "town"],
    "state": ["state", "st", "province"],
    "zip": ["zip", "zipcode", "zip_code", "postal"],
    "owner_name": ["ownername", "owner_name", "owner", "fullname", "full_name", "name"],
}


def suggest_column_mapping(columns: list[str]) -> dict[str, str | None]:
    """Best-guess mapping of our required fields to the user's actual headers."""
    normalized = {c: re.sub(r"[^a-z0-9]", "", c.lower()) for c in columns}
    mapping: dict[str, str | None] = {}
    used = set()
    for field, hints in FIELD_HEADER_HINTS.items():
        match = None
        for col, norm in normalized.items():
            if col in used:
                continue
            if any(hint in norm for hint in hints):
                match = col
                break
        mapping[field] = match
        if match:
            used.add(match)
    return mapping


def _normalize_state(value) -> str:
    if pd.isna(value):
        return ""
    value = str(value).strip().upper()
    return value if value in USPS_STATES else value


def _normalize_zip(value) -> str:
    if value is None:
        return ""
    digits = re.sub(r"[^0-9]", "", str(value))
    if not digits:
        return ""
    digits = digits[:5]
    return digits.zfill(5) if digits else ""


def _title_case(value) -> str:
    if pd.isna(value):
        return ""
    return re.sub(r"\s+", " ", str(value).strip()).title()


def _split_owner_name(value, name_format: str = "first_last") -> tuple[str, str]:
    """
    Splits a single full-name field into (first, last).

    name_format: "first_last" (e.g. "John Smith") or "last_first" (e.g. "Smith John",
    common in county-assessor exports). A single-token name only fills the slot implied
    by name_format, leaving the other blank.
    """
    if pd.isna(value):
        return "", ""
    tokens = str(value).replace(",", " ").split()
    if not tokens:
        return "", ""
    if len(tokens) == 1:
        first, last = (tokens[0], "") if name_format == "first_last" else ("", tokens[0])
    elif name_format == "last_first":
        last, first = tokens[0], " ".join(tokens[1:])
    else:
        first, last = tokens[0], " ".join(tokens[1:])
    return _title_case(first), _title_case(last)


def clean_and_validate(
    df: pd.DataFrame, column_map: dict[str, str], name_format: str = "first_last"
) -> pd.DataFrame:
    """
    Normalizes address fields and flags rows that can't be traced.

    column_map maps our field names {"street", "city", "state", "zip", "owner_name"} to
    the user's actual column headers. "zip" and "owner_name" are optional; the rest are
    required. A missing/unusable owner name never invalidates a row — it only affects
    which Tracerfy trace mode the row is routed to downstream.

    Returns a copy of df with added columns:
      row_id, clean_street, clean_city, clean_state, clean_zip,
      clean_owner_first, clean_owner_last, has_name,
      address_key, is_valid, invalid_reason
    """
    out = df.copy()
    if "row_id" not in out.columns:
        out.insert(0, "row_id", range(len(out)))

    street_col = column_map.get("street")
    city_col = column_map.get("city")
    state_col = column_map.get("state")
    zip_col = column_map.get("zip")
    owner_col = column_map.get("owner_name")

    out["clean_street"] = out[street_col].map(_title_case) if street_col else ""
    out["clean_city"] = out[city_col].map(_title_case) if city_col else ""
    out["clean_state"] = out[state_col].map(_normalize_state) if state_col else ""
    out["clean_zip"] = out[zip_col].map(_normalize_zip) if zip_col else ""

    if owner_col:
        split = out[owner_col].map(lambda v: _split_owner_name(v, name_format))
        out["clean_owner_first"] = split.map(lambda t: t[0])
        out["clean_owner_last"] = split.map(lambda t: t[1])
    else:
        out["clean_owner_first"] = ""
        out["clean_owner_last"] = ""
    out["has_name"] = (out["clean_owner_first"] != "") & (out["clean_owner_last"] != "")

    def _invalid_reason(row) -> str:
        missing = []
        if not row["clean_street"]:
            missing.append("street")
        if not row["clean_city"]:
            missing.append("city")
        if not row["clean_state"]:
            missing.append("state")
        elif row["clean_state"] not in USPS_STATES:
            missing.append("state (unrecognized)")
        if missing:
            return "Missing/invalid: " + ", ".join(missing)
        return ""

    out["invalid_reason"] = out.apply(_invalid_reason, axis=1)
    out["is_valid"] = out["invalid_reason"] == ""

    # Deliberately street|city|state only (no zip): Tracerfy echoes back the
    # street/city/state we submit verbatim, but zip is optional on our side and
    # we can't guarantee they'd echo an empty zip back rather than filling in a
    # looked-up one — which would silently break a zip-inclusive join key.
    out["address_key"] = (
        out["clean_street"].str.lower()
        + "|"
        + out["clean_city"].str.lower()
        + "|"
        + out["clean_state"].str.lower()
    )

    return out


def build_unique_address_table(clean_df: pd.DataFrame) -> pd.DataFrame:
    """
    Collapses valid rows sharing the same normalized address into one entry
    per unique address, so we only pay to trace each address once.
    """
    valid = clean_df[clean_df["is_valid"]]
    unique = (
        valid.drop_duplicates(subset="address_key")
        .loc[:, [
            "address_key", "clean_street", "clean_city", "clean_state", "clean_zip",
            "clean_owner_first", "clean_owner_last", "has_name",
        ]]
        .reset_index(drop=True)
    )
    unique.insert(0, "trace_id", range(len(unique)))
    return unique
