"""Tests for the Streamlit IPO GMP dashboard script."""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from gmp import (
    DEFAULT_GET_URL,
    build_raw_cleaned_dataframe,
    build_route_url,
    extract_board_badge,
    extract_ipo_name,
    normalize_report_rows,
    parse_number,
    parse_route_components,
    strip_html,
    validate_get_url,
)

SAMPLE_PAYLOAD = {
    "msg": 1,
    "reportTableData": [
        {
            "~orderby1": 8260,
            "~ipo_status1": "U",
            "~ipo_category1": "SME",
            "~max_gmp1": "50",
            "Name": '<a href="/gmp/conceptia-technologies-ipo/2488/" title="Conceptia Technologies">Conceptia Technologies</a> <span class="badge">NSE SME</span><span class="badge">U</span>',
            "&#128293;Rating": "<span>&#128293;&#128293;&#128293;&#128293;&#128293;</span>",
            "Sub": "-",
            "Price (₹)": "81",
            "IPO Size": "&#8377;21.07 Cr",
            "Lot": "1600",
            "~P/E": "9.45",
            "Open": "28-Dec",
            "Close": "30-Dec",
            "BoA Dt": "31-Dec",
            "Listing": "4-Jan",
            "Updated-On": "<small><b>26-Dec 12:02</b></small>",
            "Anchor": "<span>✅</span>",
            "~Srt_Open": "2026-12-28",
            "~Srt_Close": "2026-12-30",
            "~Srt_BoA_Dt": "2026-12-31",
            "~Str_Listing": "2027-01-04",
            "~urlrewrite_folder_name": "/gmp/conceptia-technologies-ipo/2488/",
            "~IPO_Category": "SME",
            "~gmp_percent_calc": "61.73",
            "~ipo_name": "Conceptia Technologies",
        },
        {
            "~orderby1": 8240,
            "~ipo_status1": "LP",
            "~ipo_category1": "IPO",
            "~max_gmp1": "15",
            "Name": '<a href="/gmp/supreet-chemicals-ipo/1882/" title="Supreet Chemicals">Supreet Chemicals</a> <span class="badge">IPO</span><span class="text-success"><small><b>L@150.00 (5.63%)</b></small></span>',
            "&#128293;Rating": "<span>&#128293;</span>",
            "Sub": "45.24x",
            "Price (₹)": "142",
            "IPO Size": "&#8377;400.00 Cr",
            "Lot": "105",
            "~P/E": "17.19",
            "Open": "22-Dec",
            "Close": "24-Dec",
            "BoA Dt": "28-Dec",
            "Listing": "30-Dec",
            "Updated-On": "<small><b>26-Dec 12:02</b></small>",
            "Anchor": "<span>❌</span>",
            "~Srt_Open": "2026-12-22",
            "~Srt_Close": "2026-12-24",
            "~Srt_BoA_Dt": "2026-12-28",
            "~Str_Listing": "2026-12-30",
            "~urlrewrite_folder_name": "/gmp/supreet-chemicals-ipo/1882/",
            "~IPO_Category": "IPO",
            "~gmp_percent_calc": "5.63",
            "~ipo_name": "Supreet Chemicals",
        },
    ],
    "totalRecords": 40,
    "totalPages": 1,
    "iPageNo": "1",
    "currentTime": "2026-12-26 12:18:14",
}


def test_html_and_numeric_helpers():
    assert strip_html("&#8377;21.07 Cr") == "₹21.07 Cr"
    assert strip_html("<small><b>26-Dec 12:02</b></small>") == "26-Dec 12:02"
    assert parse_number("45.24x") == 45.24
    assert parse_number("&#8377;21.07 Cr") == 21.07
    assert parse_number("-") is None
    assert extract_board_badge(SAMPLE_PAYLOAD["reportTableData"][0]["Name"], "SME") == "NSE SME"
    assert extract_ipo_name({"Name": '<a href="/x">Oswal Cables</a>'}) == "Oswal Cables"


def test_route_parse_and_rebuild_roundtrip():
    parts = parse_route_components(DEFAULT_GET_URL)
    assert parts["report_id"] == "331"
    assert parts["month"] == "12"
    assert parts["year"] == "2026"
    assert parts["fy"] == "2026-27"
    assert parts["ipo_type"] == "all"

    parts["month"] = "11"
    parts["ipo_type"] = "sme"
    parts["search"] = "Conceptia"
    rebuilt = build_route_url(parts)
    assert "/331/1/11/2026/2026-27/0/sme?" in rebuilt
    assert "search=Conceptia" in rebuilt
    assert validate_get_url(rebuilt) == rebuilt


def test_normalize_report_rows_and_raw_fallback():
    df = normalize_report_rows(SAMPLE_PAYLOAD["reportTableData"])
    assert len(df) == 2

    row0 = df.iloc[0]
    assert row0["IPO Name"] == "Conceptia Technologies"
    assert row0["Board"] == "NSE SME"
    assert row0["Status"] == "Upcoming"
    assert row0["Rating Score"] == 5
    assert row0["Max GMP (₹)"] == 50.0
    assert row0["GMP (%)"] == 61.73
    assert row0["Est. Listing (₹)"] == 131.0
    assert row0["IPO Size (₹ Cr)"] == 21.07
    assert bool(row0["Has Anchor"]) is True
    assert row0["Open Date"] == date(2026, 12, 28)
    assert row0["Details URL"] == "https://www.investorgain.com/gmp/conceptia-technologies-ipo/2488/"

    row1 = df.iloc[1]
    assert row1["Status"] == "Listed (Positive)"
    assert row1["Listed At"] == "L@150.00 (5.63%)"
    assert row1["Sub (x)"] == 45.24
    assert bool(row1["Has Anchor"]) is False

    raw_df = build_raw_cleaned_dataframe(SAMPLE_PAYLOAD["reportTableData"])
    assert "🔥Rating" in raw_df.columns
    assert raw_df.iloc[0]["IPO Size"] == "₹21.07 Cr"


def test_streamlit_app_renders_table_filters_and_route_modification():
    with patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.raise_for_status.return_value = None
        mock_get.return_value.json.return_value = SAMPLE_PAYLOAD

        at = AppTest.from_file("ipo_gmp_dashboard.py", default_timeout=20)
        at.run()
        assert not at.exception
        assert len(at.metric) == 5
        assert at.metric[0].value == "2 / 2"
        assert len(at.dataframe) == 2

        # Filter by Anchor = With Anchor (✅)
        anchor_radio = next(r for r in at.sidebar.radio if "Anchor" in r.label)
        anchor_radio.set_value("With Anchor (✅)").run()
        assert not at.exception
        assert at.metric[0].value == "1 / 2"

        # Modify GET route URL directly
        url_input = next(t for t in at.text_input if t.key == "get_route_url")
        new_url = "https://webnodejs.investorgain.com/cloud/v2/report/data-read/331/1/11/2026/2026-27/0/ipo?search=&v=1998076"
        url_input.set_value(new_url).run()
        assert not at.exception
        assert any(call.args[0] == new_url for call in mock_get.call_args_list)
