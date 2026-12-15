"""Unit tests for CSV, TXT, and RTF result exporters."""

from __future__ import annotations

import csv
import io

from striprtf.striprtf import rtf_to_text

from src.exporters import export_csv, export_rtf, export_txt
from src.matcher import MatchOccurrence, MatchedCompanyResult, NormalizedRect


def _sample_results() -> tuple[MatchedCompanyResult, ...]:
    occ1 = MatchOccurrence(
        occurrence_id=0,
        page_num=1,
        matched_text="ICICI Securities Limited",
        snippet="...namely, ICICI Securities Limited, Avendus...",
        match_kind="exact",
        score=100.0,
        rects=(NormalizedRect(0.1, 0.2, 0.4, 0.22),),
    )
    occ2 = MatchOccurrence(
        occurrence_id=0,
        page_num=2,
        matched_text="BARODA BNP PARIBAS CHILDRENS FUND",
        snippet="47. BARODA BNP PARIBAS CHILDRENS FUND 78,755",
        match_kind="fuzzy",
        score=98.5,
        rects=(NormalizedRect(0.1, 0.5, 0.4, 0.52),),
    )
    return (
        MatchedCompanyResult(
            query="ICICI Securities Limited",
            total_occurrences=1,
            pages=(1,),
            occurrences=(occ1,),
            best_score=100.0,
            primary_match_kind="exact",
        ),
        MatchedCompanyResult(
            query="BARODA BNP PARIBAS CHILDREN’S {TEST} \\ FUND ₹",
            total_occurrences=1,
            pages=(2,),
            occurrences=(occ2,),
            best_score=98.5,
            primary_match_kind="fuzzy",
        ),
    )


def test_export_csv_format():
    csv_bytes = export_csv(_sample_results())
    text = csv_bytes.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == [
        "Company Name",
        "Occurrences",
        "Pages",
        "Match Type",
        "Max Score (%)",
        "Sample Matched Text",
    ]
    assert rows[1][0] == "ICICI Securities Limited"
    assert rows[1][1] == "1"
    assert rows[1][2] == "1"


def test_export_txt_contains_summary_and_entries():
    txt = export_txt(
        _sample_results(),
        source_name="sample.pdf",
        match_mode="Exact Whole-Word",
    ).decode("utf-8")
    assert "Total Unique Matched Companies: 2" in txt
    assert "ICICI Securities Limited (1 occurrence | Pages: 1)" in txt


def test_export_rtf_is_valid_and_roundtrips_special_chars():
    rtf_bytes = export_rtf(
        _sample_results(),
        source_name="sample.pdf",
        match_mode="Fuzzy",
    )
    rtf_str = rtf_bytes.decode("ascii")
    assert rtf_str.startswith(r"{\rtf1")
    assert rtf_str.endswith("}")

    plain = rtf_to_text(rtf_str)
    assert "ICICI Securities Limited" in plain
    assert "CHILDREN’S {TEST} \\ FUND ₹" in plain
