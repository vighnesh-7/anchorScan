"""Streamlit dashboard for viewing and filtering Investorgain IPO GMP report GET endpoints.

Run on a dedicated port (default 8502, separate from AnchorScan on 8501):
    streamlit run ipo_gmp_dashboard.py --server.port 8502
Or directly:
    python ipo_gmp_dashboard.py
"""

from __future__ import annotations

import html
import re
import subprocess
import sys
from datetime import date
from typing import Any, Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import pandas as pd
import requests
import streamlit as st

DEFAULT_PORT = 8502
DEFAULT_GET_URL = (
    "https://webnodejs.investorgain.com/cloud/v2/report/data-read/"
    "331/1/12/2026/2026-27/0/all?search=&v=1998076"
)

_STATUS_LABELS: dict[str, str] = {
    "U": "Upcoming",
    "O": "Open",
    "C": "Closed",
    "L": "Listed",
    "LP": "Listed (Positive)",
    "LN": "Listed (Negative)",
}

_TAG_RE = re.compile(r"<[^>]+>")
_BADGE_RE = re.compile(r'<span[^>]*class="[^"]*badge[^"]*"[^>]*>(.*?)</span>', re.IGNORECASE | re.DOTALL)
_LISTED_INFO_RE = re.compile(r"<b>\s*(L@[^<]+?)\s*</b>", re.IGNORECASE)
_ANCHOR_TEXT_RE = re.compile(r"<a[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")

_REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.investorgain.com/",
}


def strip_html(raw_value: Any) -> str:
    """Decode HTML entities and strip HTML tags into clean plain text."""
    if raw_value is None:
        return ""
    text = html.unescape(str(raw_value))
    text = _TAG_RE.sub(" ", text)
    return " ".join(text.split())


def parse_number(raw_value: Any) -> Optional[float]:
    """Parse the first floating-point number from a plain or HTML-formatted string."""
    cleaned = strip_html(raw_value).replace(",", "")
    if not cleaned or cleaned in ("-", "--", "NA", "N/A", "TBA"):
        return None
    match = _NUM_RE.search(cleaned)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def parse_iso_date(raw_value: Any) -> Optional[date]:
    """Parse YYYY-MM-DD strings safely into datetime.date."""
    text = strip_html(raw_value)
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def extract_board_badge(name_html: str, fallback_category: str) -> str:
    """Extract exchange/board badge (e.g. 'NSE SME', 'BSE SME', 'IPO') from the Name HTML."""
    badges = [strip_html(m) for m in _BADGE_RE.findall(name_html or "")]
    for badge in badges:
        if badge and badge not in _STATUS_LABELS:
            return badge
    return fallback_category


def extract_listed_info(name_html: str) -> str:
    """Extract listing gain badge text (e.g. 'L@509.00 (19.76%)') if present in Name HTML."""
    match = _LISTED_INFO_RE.search(name_html or "")
    return strip_html(match.group(1)) if match else "—"


def extract_ipo_name(row: dict[str, Any]) -> str:
    """Extract clean IPO name from '~ipo_name' or anchor text in 'Name'."""
    direct = strip_html(row.get("~ipo_name"))
    if direct:
        return direct
    name_html = str(row.get("Name") or "")
    anchor_match = _ANCHOR_TEXT_RE.search(name_html)
    if anchor_match:
        return strip_html(anchor_match.group(1))
    return strip_html(name_html)


def parse_route_components(url: str) -> dict[str, str]:
    """Decompose an Investorgain report/data-read URL into editable route parts."""
    defaults = {
        "base": "https://webnodejs.investorgain.com/cloud/v2/report/data-read",
        "report_id": "331",
        "page": "1",
        "month": "12",
        "year": "2026",
        "fy": "2026-27",
        "filter_id": "0",
        "ipo_type": "all",
        "search": "",
        "v": "1998076",
    }
    try:
        parsed = urlparse(url.strip())
        qs = parse_qs(parsed.query, keep_blank_values=True)
        defaults["search"] = qs.get("search", [defaults["search"]])[0]
        defaults["v"] = qs.get("v", [defaults["v"]])[0]

        marker = "/report/data-read/"
        if marker in parsed.path:
            prefix, tail = parsed.path.split(marker, 1)
            defaults["base"] = f"{parsed.scheme}://{parsed.netloc}{prefix}{marker.rstrip('/')}"
            segs = [s for s in tail.split("/") if s != ""]
            keys = ("report_id", "page", "month", "year", "fy", "filter_id", "ipo_type")
            for k, val in zip(keys, segs):
                defaults[k] = val
    except Exception:
        pass
    return defaults


def build_route_url(parts: dict[str, str]) -> str:
    """Reassemble an Investorgain GET endpoint URL from route components."""
    base = parts["base"].rstrip("/")
    path = "/".join(
        [
            base,
            parts["report_id"].strip() or "331",
            parts["page"].strip() or "1",
            parts["month"].strip() or "12",
            parts["year"].strip() or "2026",
            parts["fy"].strip() or "2026-27",
            parts["filter_id"].strip() or "0",
            parts["ipo_type"].strip() or "all",
        ]
    )
    query = urlencode({"search": parts.get("search", ""), "v": parts.get("v", "")})
    return f"{path}?{query}"


def validate_get_url(url: str) -> str:
    """Validate that the user-supplied GET endpoint is a well-formed HTTP/HTTPS URL."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("Please enter a GET route URL.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("GET route URL cannot contain whitespace.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("GET route must be a valid http:// or https:// URL.")
    return cleaned


def _with_page_number(url: str, page_num: int) -> str:
    """Return URL modified to request a specific page number when using data-read routes."""
    parsed = urlparse(url)
    marker = "/report/data-read/"
    if marker not in parsed.path:
        return url
    prefix, tail = parsed.path.split(marker, 1)
    segs = tail.split("/")
    if len(segs) >= 2:
        segs[1] = str(page_num)
    new_path = f"{prefix}{marker}{'/'.join(segs)}"
    return urlunparse(parsed._replace(path=new_path))


@st.cache_data(ttl=120, show_spinner=False)
def fetch_report_json(url: str, fetch_all_pages: bool = False) -> dict[str, Any]:
    """Fetch JSON payload from the configured GET route (optionally collecting all pages)."""
    validated_url = validate_get_url(url)
    resp = requests.get(validated_url, headers=_REQUEST_HEADERS, timeout=20)
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, dict):
        raise ValueError("Unexpected JSON response format (expected a JSON object).")

    if "reportTableData" not in payload or not isinstance(payload["reportTableData"], list):
        raise ValueError(
            "JSON response does not contain a 'reportTableData' list. "
            "Check that the GET route points to a valid report endpoint."
        )

    if fetch_all_pages:
        total_pages = int(payload.get("totalPages") or 1)
        current_page = int(payload.get("iPageNo") or 1)
        if total_pages > 1 and current_page == 1:
            combined = list(payload["reportTableData"])
            for p_num in range(2, min(total_pages + 1, 25)):
                next_url = _with_page_number(validated_url, p_num)
                if next_url == validated_url:
                    break
                next_resp = requests.get(next_url, headers=_REQUEST_HEADERS, timeout=20)
                next_resp.raise_for_status()
                next_payload = next_resp.json()
                combined.extend(next_payload.get("reportTableData", []))
            payload = dict(payload)
            payload["reportTableData"] = combined

    return payload


def normalize_report_rows(raw_rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Convert raw Investorgain reportTableData objects into a structured, sortable DataFrame."""
    records: list[dict[str, Any]] = []
    for row in raw_rows:
        name_html = str(row.get("Name") or "")
        ipo_name = extract_ipo_name(row)
        category = strip_html(row.get("~IPO_Category") or row.get("~ipo_category1"))
        board = extract_board_badge(name_html, category)

        status_code = strip_html(row.get("~ipo_status1")).upper()
        status_label = _STATUS_LABELS.get(status_code, status_code or "Unknown")

        rating_key = next((k for k in row if "Rating" in k), "&#128293;Rating")
        rating_text = strip_html(row.get(rating_key))
        rating_count = rating_text.count("🔥")

        price_val = parse_number(row.get("Price (₹)"))
        max_gmp_val = parse_number(row.get("~max_gmp1") if "~max_gmp1" in row else row.get("GMP"))
        gmp_pct_val = parse_number(row.get("~gmp_percent_calc"))
        if gmp_pct_val is None and price_val and max_gmp_val is not None and price_val > 0:
            gmp_pct_val = round((max_gmp_val / price_val) * 100.0, 2)

        est_listing = (
            round(price_val * (1.0 + gmp_pct_val / 100.0), 2)
            if (price_val is not None and gmp_pct_val is not None)
            else None
        )
        listed_info = extract_listed_info(name_html)

        sub_raw = strip_html(row.get("Sub"))
        sub_val = parse_number(sub_raw)

        ipo_size_text = strip_html(row.get("IPO Size"))
        ipo_size_cr = parse_number(ipo_size_text)

        lot_val = parse_number(row.get("Lot"))
        pe_val = parse_number(row.get("~P/E"))

        anchor_raw = strip_html(row.get("Anchor"))
        has_anchor = "✅" in anchor_raw or "yes" in anchor_raw.lower()
        anchor_label = "✅ Yes" if has_anchor else ("❌ No" if "❌" in anchor_raw else anchor_raw or "—")

        rel_path = strip_html(row.get("~urlrewrite_folder_name"))
        details_url = (
            f"https://www.investorgain.com{rel_path}"
            if rel_path.startswith("/")
            else (rel_path if rel_path.startswith("http") else "")
        )

        records.append(
            {
                "IPO Name": ipo_name,
                "Board": board,
                "Category": category or "—",
                "Status": status_label,
                "Status Code": status_code,
                "Rating Score": rating_count,
                "Rating": "🔥" * rating_count if rating_count > 0 else "—",
                "Price (₹)": price_val,
                "Max GMP (₹)": max_gmp_val,
                "GMP (%)": gmp_pct_val,
                "Est. Listing (₹)": est_listing,
                "Listed At": listed_info,
                "Sub (x)": sub_val,
                "IPO Size (₹ Cr)": ipo_size_cr,
                "Lot": int(lot_val) if lot_val is not None else None,
                "P/E": pe_val,
                "Anchor": anchor_label,
                "Has Anchor": has_anchor,
                "Open": strip_html(row.get("Open")) or "—",
                "Close": strip_html(row.get("Close")) or "—",
                "BoA Dt": strip_html(row.get("BoA Dt")) or "—",
                "Listing": strip_html(row.get("Listing")) or "—",
                "Updated On": strip_html(row.get("Updated-On")) or "—",
                "Open Date": parse_iso_date(row.get("~Srt_Open")),
                "Close Date": parse_iso_date(row.get("~Srt_Close")),
                "BoA Date": parse_iso_date(row.get("~Srt_BoA_Dt")),
                "Listing Date": parse_iso_date(row.get("~Str_Listing")),
                "Details URL": details_url,
            }
        )

    return pd.DataFrame(records)


def build_raw_cleaned_dataframe(raw_rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Build a generic HTML-cleaned fallback table across all JSON keys returned by any route."""
    cleaned_rows = [
        {html.unescape(str(k)): strip_html(v) for k, v in row.items()}
        for row in raw_rows
    ]
    return pd.DataFrame(cleaned_rows)


def _init_state() -> None:
    if "get_route_url" not in st.session_state:
        st.session_state["get_route_url"] = DEFAULT_GET_URL
    if "fetch_all_pages" not in st.session_state:
        st.session_state["fetch_all_pages"] = False
    if "filter_reset_nonce" not in st.session_state:
        st.session_state["filter_reset_nonce"] = 0


def _apply_route_builder(parts: dict[str, str]) -> None:
    st.session_state["get_route_url"] = build_route_url(parts)


def _reset_filters() -> None:
    st.session_state["filter_reset_nonce"] = int(st.session_state["filter_reset_nonce"]) + 1


def _render_route_controls() -> tuple[str, bool]:
    with st.container(border=True):
        st.subheader("GET Endpoint Configuration")
        url_col, btn_col = st.columns([0.82, 0.18], gap="small")
        route_url = url_col.text_input(
            "GET Route URL",
            key="get_route_url",
            placeholder="https://webnodejs.investorgain.com/cloud/v2/report/data-read/...",
        )
        with btn_col:
            st.write("")
            st.write("")
            refresh_clicked = st.button("Fetch GET Route", type="primary", use_container_width=True)

        opt_col1, opt_col2 = st.columns([0.35, 0.65])
        fetch_all = opt_col1.checkbox(
            "Fetch all pages automatically (if totalPages > 1)",
            key="fetch_all_pages",
        )
        if refresh_clicked:
            fetch_report_json.clear()

        with st.expander("Modify GET Route Parameters (Route Builder)", expanded=False):
            parsed_parts = parse_route_components(route_url)
            c1, c2, c3, c4 = st.columns(4)
            report_id = c1.text_input("Report ID", value=parsed_parts["report_id"])
            page_no = c2.text_input("Page", value=parsed_parts["page"])
            month = c3.text_input("Month (1-12)", value=parsed_parts["month"])
            year = c4.text_input("Year", value=parsed_parts["year"])

            c5, c6, c7, c8 = st.columns(4)
            fy = c5.text_input("Financial Year", value=parsed_parts["fy"])
            filter_id = c6.text_input("Filter ID", value=parsed_parts["filter_id"])
            ipo_type = c7.selectbox(
                "Type Segment",
                options=["all", "ipo", "sme"],
                index=["all", "ipo", "sme"].index(parsed_parts["ipo_type"])
                if parsed_parts["ipo_type"] in ("all", "ipo", "sme")
                else 0,
            )
            version_param = c8.text_input("Version (v)", value=parsed_parts["v"])

            search_param = st.text_input("Search Query Param (?search=...)", value=parsed_parts["search"])
            new_parts = {
                "base": parsed_parts["base"],
                "report_id": report_id,
                "page": page_no,
                "month": month,
                "year": year,
                "fy": fy,
                "filter_id": filter_id,
                "ipo_type": ipo_type,
                "search": search_param,
                "v": version_param,
            }
            preview_url = build_route_url(new_parts)
            st.caption(f"Built Route: `{preview_url}`")
            st.button(
                "Apply Route & Fetch",
                on_click=_apply_route_builder,
                args=(new_parts,),
            )

    return route_url, fetch_all


def _numeric_slider_filter(
    label: str,
    series: pd.Series,
    step: float,
    key: str,
    include_missing: bool = True,
) -> Optional[tuple[float, float, bool]]:
    valid = series.dropna()
    if valid.empty:
        return None
    min_v = float(valid.min())
    max_v = float(valid.max())
    if min_v >= max_v:
        st.sidebar.caption(f"{label}: constant ({min_v:g})")
        return None
    selected = st.sidebar.slider(
        label,
        min_value=min_v,
        max_value=max_v,
        value=(min_v, max_v),
        step=step,
        key=key,
    )
    keep_na = include_missing
    if series.isna().any() and (selected[0] > min_v or selected[1] < max_v):
        keep_na = st.sidebar.checkbox(
            f"Include missing {label}",
            value=False,
            key=f"{key}_na",
        )
    return selected[0], selected[1], keep_na


def _apply_sidebar_filters(df: pd.DataFrame) -> pd.DataFrame:
    nonce = int(st.session_state["filter_reset_nonce"])
    st.sidebar.header("Filters")
    st.sidebar.button("Reset All Filters", on_click=_reset_filters, use_container_width=True)

    search_q = st.sidebar.text_input(
        "Search IPO Name / Board",
        placeholder="e.g. Conceptia, Oswal, SME...",
        key=f"flt_search_{nonce}",
    )

    cat_opts = sorted(df["Category"].dropna().unique().tolist())
    sel_cats = st.sidebar.multiselect(
        "Category",
        options=cat_opts,
        default=cat_opts,
        key=f"flt_cat_{nonce}",
    )

    board_opts = sorted(df["Board"].dropna().unique().tolist())
    sel_boards = st.sidebar.multiselect(
        "Board / Exchange",
        options=board_opts,
        default=board_opts,
        key=f"flt_board_{nonce}",
    )

    status_opts = sorted(df["Status"].dropna().unique().tolist())
    sel_statuses = st.sidebar.multiselect(
        "IPO Status",
        options=status_opts,
        default=status_opts,
        key=f"flt_status_{nonce}",
    )

    anchor_choice = st.sidebar.radio(
        "Anchor Investor",
        options=["All", "With Anchor (✅)", "Without Anchor (❌)"],
        key=f"flt_anchor_{nonce}",
    )

    min_rating = st.sidebar.slider(
        "Minimum Rating (🔥)",
        min_value=0,
        max_value=5,
        value=0,
        step=1,
        key=f"flt_rating_{nonce}",
    )

    gmp_pct_rng = _numeric_slider_filter(
        "GMP (%) Range",
        df["GMP (%)"],
        step=0.5,
        key=f"flt_gmp_pct_{nonce}",
    )
    gmp_rs_rng = _numeric_slider_filter(
        "Max GMP (₹) Range",
        df["Max GMP (₹)"],
        step=1.0,
        key=f"flt_gmp_rs_{nonce}",
    )
    price_rng = _numeric_slider_filter(
        "Price (₹) Range",
        df["Price (₹)"],
        step=1.0,
        key=f"flt_price_{nonce}",
    )
    size_rng = _numeric_slider_filter(
        "IPO Size (₹ Cr) Range",
        df["IPO Size (₹ Cr)"],
        step=1.0,
        key=f"flt_size_{nonce}",
    )

    valid_sub = df["Sub (x)"].dropna()
    min_sub = 0.0
    if not valid_sub.empty and float(valid_sub.max()) > 0:
        min_sub = st.sidebar.number_input(
            "Min Subscription (x)",
            min_value=0.0,
            max_value=float(valid_sub.max()),
            value=0.0,
            step=1.0,
            key=f"flt_sub_{nonce}",
        )

    valid_pe = df["P/E"].dropna()
    max_pe_val: Optional[float] = None
    if not valid_pe.empty:
        pe_hi = float(valid_pe.max())
        pe_lo = float(valid_pe.min())
        if pe_hi > pe_lo:
            use_pe = st.sidebar.checkbox("Filter by Max P/E", value=False, key=f"flt_pe_on_{nonce}")
            if use_pe:
                max_pe_val = st.sidebar.slider(
                    "Max P/E",
                    min_value=pe_lo,
                    max_value=pe_hi,
                    value=pe_hi,
                    step=0.5,
                    key=f"flt_pe_{nonce}",
                )

    valid_open_dates = df["Open Date"].dropna()
    open_date_range: Optional[tuple[date, date]] = None
    if not valid_open_dates.empty:
        d_min = min(valid_open_dates)
        d_max = max(valid_open_dates)
        if d_min < d_max:
            picked = st.sidebar.date_input(
                "Open Date Window",
                value=(d_min, d_max),
                min_value=d_min,
                max_value=d_max,
                key=f"flt_open_date_{nonce}",
            )
            if isinstance(picked, tuple) and len(picked) == 2:
                open_date_range = (picked[0], picked[1])

    # Apply masks
    mask = pd.Series(True, index=df.index)
    if search_q.strip():
        needle = search_q.strip().lower()
        mask &= (
            df["IPO Name"].str.lower().str.contains(needle, na=False)
            | df["Board"].str.lower().str.contains(needle, na=False)
        )
    if sel_cats:
        mask &= df["Category"].isin(sel_cats)
    else:
        mask &= False
    if sel_boards:
        mask &= df["Board"].isin(sel_boards)
    else:
        mask &= False
    if sel_statuses:
        mask &= df["Status"].isin(sel_statuses)
    else:
        mask &= False

    if anchor_choice == "With Anchor (✅)":
        mask &= df["Has Anchor"]
    elif anchor_choice == "Without Anchor (❌)":
        mask &= ~df["Has Anchor"]

    if min_rating > 0:
        mask &= df["Rating Score"] >= min_rating

    for rng, col in (
        (gmp_pct_rng, "GMP (%)"),
        (gmp_rs_rng, "Max GMP (₹)"),
        (price_rng, "Price (₹)"),
        (size_rng, "IPO Size (₹ Cr)"),
    ):
        if rng is not None:
            lo, hi, keep_na = rng
            col_mask = (df[col] >= lo) & (df[col] <= hi)
            if keep_na:
                col_mask |= df[col].isna()
            mask &= col_mask

    if min_sub > 0:
        mask &= df["Sub (x)"].fillna(-1.0) >= min_sub

    if max_pe_val is not None:
        mask &= df["P/E"].notna() & (df["P/E"] <= max_pe_val)

    if open_date_range is not None:
        d0, d1 = open_date_range
        mask &= df["Open Date"].isna() | ((df["Open Date"] >= d0) & (df["Open Date"] <= d1))

    return df.loc[mask].copy()


def main() -> None:
    st.set_page_config(
        page_title="IPO GMP Explorer — Tabular Dashboard",
        page_icon="📊",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _init_state()

    st.title("IPO GMP Report Explorer")
    st.caption(
        "Live tabular viewer for Investorgain report GET endpoints with editable route parameters and multi-criteria filtering."
    )

    route_url, fetch_all = _render_route_controls()

    try:
        with st.spinner("Fetching JSON data from GET endpoint..."):
            payload = fetch_report_json(route_url, fetch_all_pages=fetch_all)
    except Exception as exc:
        st.error(f"Failed to fetch GET endpoint: {exc}")
        return

    raw_rows = payload.get("reportTableData", [])
    if not raw_rows:
        st.warning("The endpoint returned 0 records in `reportTableData`.")
        return

    df = normalize_report_rows(raw_rows)
    filtered_df = _apply_sidebar_filters(df)

    # Top summary metrics
    total_api = payload.get("totalRecords", len(df))
    avg_gmp_pct = filtered_df["GMP (%)"].dropna().mean()
    max_gmp_pct = filtered_df["GMP (%)"].dropna().max()
    anchor_cnt = int(filtered_df["Has Anchor"].sum())

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Showing IPOs", f"{len(filtered_df)} / {len(df)}")
    m2.metric("API Total Records", str(total_api))
    m3.metric("With Anchor (✅)", str(anchor_cnt))
    m4.metric("Avg GMP (%)", f"{avg_gmp_pct:.2f}%" if pd.notna(avg_gmp_pct) else "—")
    m5.metric("Highest GMP (%)", f"{max_gmp_pct:.2f}%" if pd.notna(max_gmp_pct) else "—")

    if payload.get("currentTime"):
        st.caption(
            f"Server Timestamp: `{payload['currentTime']}` • "
            f"Page `{payload.get('iPageNo', 1)}` of `{payload.get('totalPages', 1)}` • "
            f"Cache Key: `{payload.get('cacheKey', '')}`"
        )

    tab_structured, tab_raw = st.tabs(["Structured IPO Table", "Raw Cleaned JSON Table"])

    with tab_structured:
        display_cols = [
            "IPO Name",
            "Board",
            "Category",
            "Status",
            "Rating",
            "Price (₹)",
            "Max GMP (₹)",
            "GMP (%)",
            "Est. Listing (₹)",
            "Listed At",
            "Sub (x)",
            "IPO Size (₹ Cr)",
            "Lot",
            "P/E",
            "Anchor",
            "Open",
            "Close",
            "BoA Dt",
            "Listing",
            "Updated On",
            "Details URL",
        ]
        st.dataframe(
            filtered_df[display_cols],
            use_container_width=True,
            height=560,
            hide_index=True,
            column_config={
                "IPO Name": st.column_config.TextColumn("IPO Name", width="medium"),
                "Board": st.column_config.TextColumn("Board", width="small"),
                "Category": st.column_config.TextColumn("Category", width="small"),
                "Status": st.column_config.TextColumn("Status", width="small"),
                "Rating": st.column_config.TextColumn("Rating", width="small"),
                "Price (₹)": st.column_config.NumberColumn("Price (₹)", format="₹%.2f"),
                "Max GMP (₹)": st.column_config.NumberColumn("Max GMP (₹)", format="₹%.2f"),
                "GMP (%)": st.column_config.NumberColumn("GMP (%)", format="%.2f%%"),
                "Est. Listing (₹)": st.column_config.NumberColumn("Est. Listing (₹)", format="₹%.2f"),
                "Listed At": st.column_config.TextColumn("Listed At", width="small"),
                "Sub (x)": st.column_config.NumberColumn("Sub (x)", format="%.2fx"),
                "IPO Size (₹ Cr)": st.column_config.NumberColumn("IPO Size", format="₹%.2f Cr"),
                "Lot": st.column_config.NumberColumn("Lot", format="%d"),
                "P/E": st.column_config.NumberColumn("P/E", format="%.2f"),
                "Details URL": st.column_config.LinkColumn("Report Link", display_text="Open"),
            },
        )

        st.download_button(
            "Download Filtered Table (CSV)",
            data=filtered_df[display_cols].to_csv(index=False).encode("utf-8-sig"),
            file_name="ipo_gmp_filtered.csv",
            mime="text/csv",
        )

    with tab_raw:
        raw_clean_df = build_raw_cleaned_dataframe(raw_rows)
        st.dataframe(raw_clean_df, use_container_width=True, height=560, hide_index=True)


if __name__ == "__main__":
    # When invoked directly with `python ipo_gmp_dashboard.py`, launch Streamlit on port 8502.
    if st.runtime.exists():
        main()
    else:
        raise SystemExit(
            subprocess.call(
                [
                    sys.executable,
                    "-m",
                    "streamlit",
                    "run",
                    __file__,
                    "--server.port",
                    str(DEFAULT_PORT),
                ]
            )
        )
