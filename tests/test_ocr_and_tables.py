"""Tests for automatic OCR triggering, pictured PDF matching, and 3-table Top-5 ties."""

from __future__ import annotations

import fitz

from src.input_parser import parse_multiline_text
from src.matcher import attach_table_pct_highlights, match_companies
from src.pdf_indexer import (
    PageTextIndex,
    PageWord,
    PdfDocumentIndex,
    extract_pdf_index,
    render_pages_to_base64,
)
from src.table_analyzer import extract_top_allocations, top_entries_to_highlight_target
from src.viewer import build_viewer_html


def _render_doc_as_pictured_pdf(src_doc: fitz.Document, watermark_text: str | None = None) -> bytes:
    pic_doc = fitz.open()
    for page in src_doc:
        pix = page.get_pixmap(dpi=190, alpha=False)
        new_p = pic_doc.new_page(width=page.rect.width, height=page.rect.height)
        new_p.insert_image(new_p.rect, stream=pix.tobytes("png"))
        if watermark_text:
            new_p.insert_text((180, 680), watermark_text, fontsize=14, color=(0.8, 0.8, 0.8))
    data = pic_doc.tobytes()
    pic_doc.close()
    return data


def _build_three_table_ipo_doc(seven_way_tie_table1: bool = False) -> fitz.Document:
    """Create a realistic 3-table anchor PDF matching the SEBI / Orient Cables layout."""
    doc = fitz.open()

    def _draw_header(p: fitz.Page, y: float, name_hdr: str) -> None:
        p.insert_text((45, y), "S.", fontsize=8.5)
        p.insert_text((45, y + 10), "No.", fontsize=8.5)
        p.insert_text((85, y), name_hdr, fontsize=8.5)
        p.insert_text((345, y), "No. of", fontsize=8.5)
        p.insert_text((345, y + 10), "Equity", fontsize=8.5)
        p.insert_text((345, y + 20), "Shares", fontsize=8.5)
        p.insert_text((405, y), "No. of Equity", fontsize=8.5)
        p.insert_text((405, y + 10), "Shares Allocated", fontsize=8.5)
        p.insert_text((405, y + 20), "as a % of Portion", fontsize=8.5)
        p.insert_text((480, y), "Bid", fontsize=8.5)
        p.insert_text((480, y + 10), "Price", fontsize=8.5)
        p.insert_text((525, y), "Total Amount", fontsize=8.5)

    def _draw_rows(p: fitz.Page, start_y: float, rows: list[tuple[str, list[str], str, str]]) -> float:
        y = start_y
        for sr, name_lines, shares, pct in rows:
            p.insert_text((47, y), sr, fontsize=8.5)
            for li, line in enumerate(name_lines):
                p.insert_text((85, y + li * 11), line, fontsize=8.5)
            p.insert_text((345, y), shares, fontsize=8.5)
            p.insert_text((412, y), pct, fontsize=8.5)
            p.insert_text((480, y), "272.00", fontsize=8.5)
            p.insert_text((525, y), "10,00,00,000.00", fontsize=8.5)
            y += max(16, len(name_lines) * 11 + 6)
        return y

    # Page 1: Table 1 (Anchor Investors)
    p1 = doc.new_page(width=612, height=792)
    p1.insert_text((50, 60), "Re: Initial public offering of Orient Cables (India) Limited", fontsize=10)
    p1.insert_text((50, 82), "finalized allocation to Anchor Investors in the following manner:", fontsize=9.5)
    _draw_header(p1, 105, "Name of the Anchor Investor")

    if seven_way_tie_table1:
        t1_rows = [
            ("1", ["ALPHA CAPITAL INDIA FUND"], "4,00,000", "8.00%"),
            ("2", ["BETA EQUITY TRUST"], "4,00,000", "8.00%"),
            ("3", ["GAMMA GROWTH OPPORTUNITIES"], "4,00,000", "8.00%"),
            ("4", ["DELTA INFRASTRUCTURE FUND"], "4,00,000", "8.00%"),
            ("5", ["EPSILON SMALL CAP SCHEME"], "4,00,000", "8.00%"),
            ("6", ["ZETA EMERGING MARKETS FUND"], "4,00,000", "8.00%"),
            ("7", ["ETA INDIA DISCOVERY TRUST"], "4,00,000", "8.00%"),
            ("8", ["THETA BALANCED FUND"], "2,00,000", "4.00%"),
            ("9", ["IOTA VALUE FUND"], "1,00,000", "2.00%"),
        ]
    else:
        t1_rows = [
            ("1", ["NIPPON LIFE INDIA TRUSTEE LTD-A/C NIPPON", "POWER & INFRA FUND"], "2,40,240", "3.95%"),
            ("2", ["ASHOKA WHITEOAK ICAV - ASHOKA", "WHITEOAK EMERGING MARKETS EQUITY FUND"], "5,14,745", "8.45%"),
            ("3", ["ADITYA BIRLA SUN LIFE MUTUAL FUND -", "ADITYA BIRLA SUN LIFE MIDCAP FUND"], "4,41,210", "7.25%"),
            ("4", ["MOTILAL OSWAL MANUFACTURING FUND"], "5,14,745", "8.45%"),
            ("5", ["SUNDARAM MUTUAL FUND A/C SUNDARAM", "SMALL CAP FUND"], "5,14,745", "8.45%"),
            ("6", ["360 ONE EQUITY OPPORTUNITY FUND-SERIES 2"], "5,14,745", "8.45%"),
            ("7", ["EDELWEISS BUSINESS CYCLE FUND"], "3,67,620", "6.04%"),
            ("8", ["BORDER TO COAST ALPHA FUND"], "1,83,865", "3.02%"),
        ]
    y1 = _draw_rows(p1, 145, t1_rows)
    p1.insert_text((85, y1 + 4), "Total", fontsize=9)
    p1.insert_text((345, y1 + 4), "60,88,233", fontsize=9)
    p1.insert_text((412, y1 + 4), "100.00%", fontsize=9)

    # Page 2: Table 2 (Mutual Fund Schemes) + Table 3 (Life Insurance Companies)
    p2 = doc.new_page(width=612, height=792)
    p2.insert_text((50, 65), "Set forth below is a scheme-wise detail of allocation to such mutual funds:", fontsize=9.5)
    _draw_header(p2, 85, "Name of the Mutual fund scheme")
    t2_rows = [
        ("1", ["NIPPON LIFE INDIA TRUSTEE LTD-A/C", "NIPPON POWER & INFRA FUND"], "2,40,240", "3.95%"),
        ("2", ["ADITYA BIRLA SUN LIFE MUTUAL FUND -", "ADITYA BIRLA SUN LIFE MIDCAP FUND"], "4,41,210", "7.25%"),
        ("3", ["MOTILAL OSWAL MANUFACTURING FUND"], "5,14,745", "8.45%"),
        ("4", ["INVESCO INDIA MANUFACTURING FUND"], "3,67,675", "6.04%"),
        ("5", ["BANDHAN BUSINESS CYCLE FUND"], "3,30,880", "5.43%"),
        ("6", ["SUNDARAM MUTUAL FUND A/C", "SUNDARAM SMALL CAP FUND"], "5,14,745", "8.45%"),
        ("7", ["EDELWEISS BUSINESS CYCLE FUND"], "3,67,620", "6.04%"),
        ("8", ["BANDHAN INFRASTRUCTURE FUND"], "1,83,865", "3.02%"),
    ]
    y2 = _draw_rows(p2, 125, t2_rows)
    p2.insert_text((85, y2 + 4), "TOTAL", fontsize=9)
    p2.insert_text((345, y2 + 4), "41,17,960", fontsize=9)
    p2.insert_text((412, y2 + 4), "67.64%", fontsize=9)

    y3_hdr = y2 + 36
    p2.insert_text((50, y3_hdr), "allocated to 2 Life Insurance Companies, whose details are set forth below:", fontsize=9.5)
    _draw_header(p2, y3_hdr + 18, "Name of the Life Insurance Company")
    t3_rows = [
        ("1", ["ADITYA BIRLA SUN LIFE INSURANCE", "COMPANY LIMITED"], "2,13,133", "3.50%"),
        ("2", ["EDELWEISS LIFE INSURANCE COMPANY LIMITED"], "2,12,905", "3.50%"),
    ]
    y3 = _draw_rows(p2, y3_hdr + 58, t3_rows)
    p2.insert_text((85, y3 + 4), "TOTAL", fontsize=9)
    p2.insert_text((345, y3 + 4), "4,26,038", fontsize=9)
    p2.insert_text((412, y3 + 4), "7.00%", fontsize=9)

    return doc


def test_pictured_pdf_triggers_ocr_even_with_watermark_and_matches_companies():
    src_doc = _build_three_table_ipo_doc(seven_way_tie_table1=False)
    pictured_bytes = _render_doc_as_pictured_pdf(src_doc, watermark_text="IPO PREMIUM")
    src_doc.close()

    doc_index = extract_pdf_index(pictured_bytes)
    assert doc_index.ocr_pages_count == 2
    assert doc_index.native_pages_count == 0

    # Input includes section headings, footnote '*', homoglyph 'А', and space inside 'EDEL WEISS'
    raw_input = """
    “Anchor Investor”
    ASHOKA WHITEOAK ICAV - ASHOK\u0410 WHITEOAK EMERGING MARKETS EQUITY FUND
    MOTILAL OSWAL MANUFACTURING FUND
    EDEL WEISS BUSINESS CYCLE FUND
    “Mutual Fund Scheme”
    ADITYA BIRLA SUN LIFE MUTUAL FUND - ADITYA BIRLA SUN LIFE MIDCAP FUND
    “Life Insurance Company/Pension Fund”
    ADITYA BIRLA SUN LIFE INSURANCE COMPANY LIMITED *
    """
    queries = parse_multiline_text(raw_input)
    assert "Anchor Investor" not in queries
    assert "Mutual Fund Scheme" not in queries
    assert len(queries) == 5

    res = match_companies(doc_index, queries, mode="fuzzy", fuzzy_threshold=88.0)
    matched_names = {m.query for m in res.matched}
    assert matched_names == set(queries)

    top_analysis = extract_top_allocations(doc_index)
    assert len(top_analysis.tables) == 3

    t1, t2, t3 = top_analysis.tables
    assert t1.table_index == 1
    assert len(t1.top_entries) == 5
    assert t1.cutoff_pct == 7.25

    assert t2.table_index == 2
    assert len(t2.top_entries) == 5
    assert t2.cutoff_pct == 6.04

    assert t3.table_index == 3
    assert len(t3.top_entries) == 2

    all_top = [e for tbl in top_analysis.tables for e in tbl.top_entries]
    hl_target = top_entries_to_highlight_target("All Tables Top 5", all_top)
    assert hl_target is not None
    assert hl_target.total_occurrences == 12
    assert all(occ.pct_rects and occ.pct_text for occ in hl_target.occurrences)

    enriched = attach_table_pct_highlights(res, top_analysis.all_rows)
    assert all(
        occ.pct_rects and occ.pct_text
        for comp in enriched.matched
        for occ in comp.occurrences
    )

    rendered = render_pages_to_base64(pictured_bytes, [1, 2], dpi=96)
    viewer_html = build_viewer_html(rendered, total_pages=2, selected_company=enriched.matched[0])
    assert "hl-pct-box" in viewer_html
    assert "Shares Allocated %" in viewer_html


def test_top5_includes_all_seven_companies_when_seven_tie_at_8_percent():
    src_doc = _build_three_table_ipo_doc(seven_way_tie_table1=True)
    pdf_bytes = src_doc.tobytes()
    src_doc.close()

    doc_index = extract_pdf_index(pdf_bytes)
    assert doc_index.native_pages_count == 2
    assert doc_index.ocr_pages_count == 0

    analysis = extract_top_allocations(doc_index)
    t1 = analysis.tables[0]
    assert t1.cutoff_pct == 8.0
    assert len(t1.top_entries) == 7
    assert all(item.rank == 1 and item.entry.pct_value == 8.0 for item in t1.top_entries)


def test_ocr_exact_and_fuzzy_match_short_company_prefix_like_bandhan():
    src_doc = _build_three_table_ipo_doc(seven_way_tie_table1=False)
    pictured_bytes = _render_doc_as_pictured_pdf(src_doc, watermark_text="IPO PREMIUM")
    src_doc.close()

    doc_index = extract_pdf_index(pictured_bytes)
    assert doc_index.ocr_pages_count == 2

    # In RapidOCR pictured PDFs, "BANDHAN BUSINESS CYCLE FUND" may lose spaces ("BANDHANBUSINESSCYCLEFUND").
    # Exact mode must still match "BANDHAN" while not matching "UTI" inside "SOLUTIONS".
    res_exact = match_companies(doc_index, ["BANDHAN", "UTI"], mode="exact")
    by_q = {m.query: m for m in res_exact.matched}
    assert "BANDHAN" in by_q
    assert by_q["BANDHAN"].total_occurrences == 2
    assert by_q["BANDHAN"].pages == (2,)
    assert "UTI" in res_exact.unmatched

    res_fuzzy = match_companies(doc_index, ["BANDHAN"], mode="fuzzy", fuzzy_threshold=85.0)
    assert res_fuzzy.matched[0].query == "BANDHAN"
    assert res_fuzzy.matched[0].total_occurrences == 2


def test_header_with_standalone_total_word_and_stacked_lines():
    # Header has "Total" and "amount" separated by a column gap (like Anjali Labtech),
    # plus a vertically tight 2-line wrapped cell ("EDELWEISS LIFE INSURANCE" / "COMPANY LIMITED").
    words = (
        PageWord(0.15, 0.05, 0.18, 0.06, "Sr."),
        PageWord(0.20, 0.05, 0.43, 0.06, "Name of Life Insurance Company"),
        PageWord(0.45, 0.05, 0.50, 0.06, "No. of"),
        PageWord(0.54, 0.05, 0.60, 0.06, "No of"),
        PageWord(0.70, 0.05, 0.74, 0.06, "Total"),
        PageWord(0.80, 0.05, 0.85, 0.06, "amount"),
        PageWord(0.45, 0.07, 0.51, 0.08, "Equity"),
        PageWord(0.54, 0.07, 0.60, 0.08, "Equity"),
        PageWord(0.54, 0.09, 0.60, 0.10, "Shares"),
        PageWord(0.54, 0.11, 0.60, 0.12, "(%)"),
        PageWord(0.16, 0.18, 0.17, 0.19, "1"),
        PageWord(0.19, 0.18, 0.28, 0.19, "EDELWEISS"),
        PageWord(0.29, 0.18, 0.43, 0.19, "LIFE INSURANCE"),
        PageWord(0.19, 0.194, 0.34, 0.204, "COMPANY LIMITED"),
        PageWord(0.46, 0.185, 0.51, 0.195, "92,767"),
        PageWord(0.55, 0.185, 0.59, 0.195, "1.52%"),
        PageWord(0.15, 0.23, 0.21, 0.24, "TOTAL"),
        PageWord(0.46, 0.23, 0.51, 0.24, "92,767"),
        PageWord(0.55, 0.23, 0.59, 0.24, "1.52%"),
    )
    page = PageTextIndex(
        page_num=1,
        rect_x0=0.0,
        rect_y0=0.0,
        width=596.0,
        height=842.0,
        canonical_text="EDELWEISS LIFE INSURANCE COMPANY LIMITED",
        char_bboxes=(),
        char_line_ids=(),
        non_whitespace_count=40,
        words=words,
        extraction_source="ocr",
        ocr_backend="rapidocr",
    )
    doc_index = PdfDocumentIndex(
        total_pages=1,
        total_non_whitespace_chars=40,
        pages=(page,),
        native_pages_count=0,
        ocr_pages_count=1,
        ocr_backends=("rapidocr",),
    )
    analysis = extract_top_allocations(doc_index)
    assert len(analysis.tables) == 1
    tbl = analysis.tables[0]
    assert tbl.table_index == 3
    assert tbl.total_rows == 1
    assert tbl.top_entries[0].entry.company_name == "EDELWEISS LIFE INSURANCE COMPANY LIMITED"
    assert tbl.top_entries[0].entry.pct_value == 1.52
    assert len(tbl.top_entries[0].entry.pct_rects) == 1
    pct_r = tbl.top_entries[0].entry.pct_rects[0]
    assert 0.54 <= pct_r.x0 < pct_r.x1 <= 0.61
