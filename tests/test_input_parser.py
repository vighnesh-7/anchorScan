"""Unit tests for company name input parsing and deduplication."""

from __future__ import annotations

import pytest

from src.exceptions import InputParseError
from src.input_parser import (
    inspect_csv,
    is_section_heading,
    merge_and_deduplicate,
    parse_company_file,
    parse_csv,
    parse_multiline_text,
    parse_rtf,
    parse_txt,
    split_companies_and_headings,
)


def test_parse_multiline_text_cleans_whitespace():
    raw = "\n  ICICI   Securities Limited  \n\n  BSE Limited\r\n  \n"
    assert parse_multiline_text(raw) == ["ICICI Securities Limited", "BSE Limited"]


def test_parse_txt_handles_utf8_bom():
    payload = "\ufeffHDFC Mutual Fund\n\nSBI Consumption Opportunities Fund\n".encode("utf-8")
    assert parse_txt(payload) == [
        "HDFC Mutual Fund",
        "SBI Consumption Opportunities Fund",
    ]


def test_parse_csv_single_column_with_and_without_header():
    with_hdr = b"company_name\nAlpha Ltd\nBeta Corp\n"
    assert parse_csv(with_hdr) == ["Alpha Ltd", "Beta Corp"]

    without_hdr = b"Alpha Ltd\nBeta Corp\n"
    assert parse_csv(without_hdr) == ["Alpha Ltd", "Beta Corp"]


def test_parse_csv_multi_column_auto_detects_investor_column():
    csv_bytes = (
        "Sr. No.,Name of the Anchor Investor,Shares\n"
        "1,FIDELITY FUNDS - INDIA FOCUS FUND,3937070\n"
        "2,SBI CONSUMPTION OPPORTUNITIES FUND,2677184\n"
    ).encode("utf-8")
    inspection = inspect_csv(csv_bytes)
    assert inspection.has_likely_header is True
    assert inspection.suggested_col_idx == 1
    assert parse_csv(csv_bytes) == [
        "FIDELITY FUNDS - INDIA FOCUS FUND",
        "SBI CONSUMPTION OPPORTUNITIES FUND",
    ]


def test_parse_rtf_supports_macos_textedit_linebreaks_and_apostrophes():
    rtf = (
        r"""{\rtf1\ansi\ansicpg1252\cocoartf2761
{\fonttbl\f0\fswiss\fcharset0 Helvetica;}
\f0\fs24 \cf0 Atomberg Technologies Limited\
T. ROWE PRICE INTERNATIONAL SMALL-CAP EQUITY TRUST\
BARODA BNP PARIBAS CHILDREN\'92S FUND}"""
    ).encode("latin-1")
    parsed = parse_rtf(rtf)
    assert parsed == [
        "Atomberg Technologies Limited",
        "T. ROWE PRICE INTERNATIONAL SMALL-CAP EQUITY TRUST",
        "BARODA BNP PARIBAS CHILDREN'S FUND",
    ]


def test_parse_rtf_rejects_invalid_payload():
    with pytest.raises(InputParseError):
        parse_rtf(b"plain text masquerading as rtf")


def test_parse_company_file_rejects_unknown_extension():
    with pytest.raises(InputParseError):
        parse_company_file("companies.xlsx", b"dummy")


def test_merge_and_deduplicate_preserves_order_case_insensitively():
    merged = merge_and_deduplicate(
        [
            ["HDFC Mutual Fund", "BSE Limited"],
            ["hdfc  mutual fund", "ICICI Securities Limited"],
        ]
    )
    assert merged == ["HDFC Mutual Fund", "BSE Limited", "ICICI Securities Limited"]


def test_filters_section_headings_footnote_markers_and_homoglyphs():
    sample_lines = [
        "“Anchor Investor”",
        "NIPPON LIFE INDIA TRUSTEE LTD-A/C NIPPON INDIA SMALL CAP FUND",
        "PUBLIC SECTOR PENSION INVESTMENT BOARD - IIFL ASSET MANAGEMENT LIMITED *",
        "ASHOKA WHITEOAK ICAV - ASHOK\u0410 WHITEOAK EMERGING MARKETS EQUITY FUND",
        "“Mutual Fund Scheme”",
        "SBI RESURGENT INDIA OPPORTUNITIES SCHEME",
        "“Life Insurance Company/Pension Fund”",
        "HDFC LIFE INSURANCE COMPANY LIMITED *",
        "Anchor Investors:",
        "Mutual Fund Schemes",
    ]
    companies, skipped = split_companies_and_headings(sample_lines)
    assert len(companies) == 5
    assert "PUBLIC SECTOR PENSION INVESTMENT BOARD - IIFL ASSET MANAGEMENT LIMITED" in companies
    assert "HDFC LIFE INSURANCE COMPANY LIMITED" in companies
    assert "ASHOKA WHITEOAK ICAV - ASHOKA WHITEOAK EMERGING MARKETS EQUITY FUND" in companies
    assert len(skipped) == 5
    assert is_section_heading("“Anchor Investor”")
    assert is_section_heading("“Mutual Fund Scheme”")
    assert is_section_heading("“Life Insurance Company/Pension Fund”")
    assert not is_section_heading("ICICI Securities Limited")
