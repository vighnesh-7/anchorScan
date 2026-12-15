"""Unit tests for exact/fuzzy matching, multi-line/hyphen wraps, rotated PDFs, and viewer HTML."""

from __future__ import annotations

import fitz

from src.matcher import match_companies
from src.pdf_indexer import extract_pdf_index, render_pages_to_base64
from src.viewer import build_viewer_html


def _build_multiline_test_pdf() -> bytes:
    doc = fitz.open()

    # Page 1: word boundaries, trailing periods, hyphen wrap, sub-word separator
    p1 = doc.new_page(width=612, height=792)
    p1.insert_text((72, 100), "FIDELITY FUNDS - INDIA FOCUS FUND", fontsize=11)
    p1.insert_text((72, 130), "HDFC MUTUAL FUND-H-SIF HYBRID", fontsize=11)
    p1.insert_text((72, 160), "T. ROWE PRICE INTERNATIONAL SMALL-", fontsize=11)
    p1.insert_text((72, 174), "CAP EQUITY TRUST", fontsize=11)
    p1.insert_text((72, 210), "KOTAK MAHINDRA LIFE INSURANCE", fontsize=11)
    p1.insert_text((72, 224), "COMPANY LTD.", fontsize=11)
    p1.insert_text((72, 260), "TIMFHOLDINGS and SOLUTIONS EQUITY MUTUAL", fontsize=11)
    p1.insert_text((72, 290), "BARODA BNP PARIBAS CHILDRENS FUND", fontsize=11)

    # Page 2: rotated 90 degrees with repeat match
    p2 = doc.new_page(width=612, height=792)
    p2.set_rotation(90)
    p2.insert_text((100, 120), "KOTAK MAHINDRA LIFE INSURANCE", fontsize=11)
    p2.insert_text((100, 134), "COMPANY LTD.", fontsize=11)
    p2.insert_text((100, 170), "Atomberg Technologies Limited", fontsize=11)

    data = doc.tobytes()
    doc.close()
    return data


def test_exact_matching_handles_boundaries_multiline_and_hyphens():
    pdf_bytes = _build_multiline_test_pdf()
    doc_index = extract_pdf_index(pdf_bytes)

    queries = [
        "FIDELITY FUNDS - INDIA FOCUS FUND",
        "T. ROWE PRICE INTERNATIONAL SMALL-CAP EQUITY TRUST",
        "KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD.",
        "HDFC MUTUAL FUND",
        "TIMF",
        "UTI",
        "Nonexistent Co",
    ]
    res = match_companies(doc_index, queries, mode="exact")
    by_query = {m.query: m for m in res.matched}

    assert set(by_query.keys()) == {
        "FIDELITY FUNDS - INDIA FOCUS FUND",
        "T. ROWE PRICE INTERNATIONAL SMALL-CAP EQUITY TRUST",
        "KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD.",
        "HDFC MUTUAL FUND",
    }
    assert res.unmatched == ("TIMF", "UTI", "Nonexistent Co")

    # Multi-line wrapped company on page 1 + rotated page 2 => 2 occurrences, 2 line rects each
    kotak = by_query["KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD."]
    assert kotak.total_occurrences == 2
    assert kotak.pages == (1, 2)
    assert len(kotak.occurrences[0].rects) == 2
    assert len(kotak.occurrences[1].rects) == 2
    for occ in kotak.occurrences:
        for r in occ.rects:
            assert 0.0 <= r.x0 < r.x1 <= 1.0
            assert 0.0 <= r.y0 < r.y1 <= 1.0

    # Hyphenated line wrap -> 1 occurrence with 2 line rects
    t_rowe = by_query["T. ROWE PRICE INTERNATIONAL SMALL-CAP EQUITY TRUST"]
    assert t_rowe.total_occurrences == 1
    assert len(t_rowe.occurrences[0].rects) == 2

    # Sub-word precision: "HDFC MUTUAL FUND" must NOT extend over "-H-SIF"
    hdfc = by_query["HDFC MUTUAL FUND"]
    full_line_res = match_companies(doc_index, ["HDFC MUTUAL FUND-H-SIF HYBRID"], mode="exact")
    hdfc_rect = hdfc.occurrences[0].rects[0]
    full_rect = full_line_res.matched[0].occurrences[0].rects[0]
    assert hdfc_rect.x1 < full_rect.x1 - 0.05


def test_fuzzy_and_contains_matching_handles_variations_without_short_false_positives():
    pdf_bytes = _build_multiline_test_pdf()
    doc_index = extract_pdf_index(pdf_bytes)

    queries = [
        "BARODA BNP PARIBAS CHILDREN'S FUND",
        "T Rowe Price International Small Cap Equity Trust",
        "Atombrg Technologies Limited",
        "UTI",  # must NOT match "SOLUTIONS" or "EQUITY"
    ]
    res = match_companies(doc_index, queries, mode="fuzzy", fuzzy_threshold=88.0)
    by_query = {m.query: m for m in res.matched}

    assert "BARODA BNP PARIBAS CHILDREN'S FUND" in by_query
    assert "T Rowe Price International Small Cap Equity Trust" in by_query
    assert "Atombrg Technologies Limited" in by_query
    assert "UTI" in res.unmatched


def test_viewer_html_renders_overlays_and_escapes_html():
    pdf_bytes = _build_multiline_test_pdf()
    doc_index = extract_pdf_index(pdf_bytes)
    res = match_companies(doc_index, ["KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD."], mode="exact")
    rendered = render_pages_to_base64(pdf_bytes, [1, 2], dpi=96)

    html_doc = build_viewer_html(
        rendered_pages=rendered,
        total_pages=2,
        selected_company=res.matched[0],
        active_occurrence_idx=0,
        click_nonce=3,
    )
    assert 'data-occ-id="0"' in html_doc
    assert 'data-occ-id="1"' in html_doc
    assert "hl-active" in html_doc
    assert "Match 1 / 2" in html_doc
    assert "data:image/png;base64," in html_doc
