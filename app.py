"""AnchorScan — Streamlit application for matching company names in searchable & pictured PDFs."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path
from typing import Optional

import streamlit as st

from src import pdf_loader
from src.exceptions import AnchorScanError
from src.exporters import export_csv, export_rtf, export_txt
from src.input_parser import (
    extract_raw_lines_from_file,
    inspect_csv,
    split_companies_and_headings,
)
from src.matcher import MatchedCompanyResult, ScanResult, match_companies
from src.pdf_indexer import PdfDocumentIndex, RenderedPage, extract_pdf_index, render_pages_to_base64
from src.pdf_loader import DEFAULT_DOWNLOAD_DIR
from src.table_analyzer import (
    RankedTableEntry,
    TopAllocationAnalysis,
    extract_top_allocations,
    top_entries_to_highlight_target,
)
from src.viewer import render_pdf_viewer

SAMPLE_PDF_URL = (
    "https://assets.ipopremium.in/images/ipo/"
    "atomberg_technologies_ltd_mainboard_anchor_1796919261.pdf"
)

SAMPLE_COMPANIES_TEXT = "\n".join(
    [
        "“Anchor Investor”",
        "Atomberg Technologies Limited",
        "ICICI Securities Limited",
        "Avendus Capital Private Limited",
        "IIFL Capital Services Limited",
        "BSE Limited",
        "National Stock Exchange of India Limited",
        "FIDELITY FUNDS - INDIA FOCUS FUND",
        "SBI CONSUMPTION OPPORTUNITIES FUND",
        "HDFC MUTUAL FUND - HDFC MANUFACTURING FUND",
        "HDFC MUTUAL FUND-H-SIF HYBRID LONG-SHORT FUND",
        "T. ROWE PRICE INTERNATIONAL SMALL-CAP EQUITY TRUST",
        "360 ONE EQUITY OPPORTUNITY FUND-SERIES 2",
        "EDELWEISS TRUSTEESHIP CO LTD AC - EDELWEISS MF AC - EDELWEISS EQUITY SAVINGS FUND",
        "",
        "“Mutual Fund Scheme”",
        "INTEGRATED CORE STRATEGIES (ASIA) PTE. LTD.",
        "",
        "“Life Insurance Company/Pension Fund”",
        "KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD.",
        "Nonexistent Benchmark Ventures Ltd",
    ]
)

_MAX_INLINE_PAGES = 30
_WINDOW_RADIUS = 12


def _init_session_state() -> None:
    defaults: dict[str, object] = {
        "input_generation": 0,
        "company_text_input": "",
        "pdf_url_input": "",
        "pdf_source_mode": "Public PDF URL",
        "fuzzy_enabled": False,
        "fuzzy_threshold": 90,
        "scan_result": None,
        "top_analysis": None,
        "doc_index": None,
        "pdf_bytes": None,
        "pdf_sha256": None,
        "pdf_label": None,
        "saved_pdf_path": None,
        "skipped_headings": [],
        "selected_company_query": None,
        "selected_top_highlight_key": None,
        "selected_top_highlight": None,
        "active_highlight_source": "company",
        "active_occurrence_idx": 0,
        "click_nonce": 0,
        "side_panel_mode": "Matched List",
        "last_error": None,
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


def _load_sample_companies() -> None:
    st.session_state["company_text_input"] = SAMPLE_COMPANIES_TEXT
    st.session_state["last_error"] = None


def _load_sample_url() -> None:
    st.session_state["pdf_source_mode"] = "Public PDF URL"
    st.session_state["pdf_url_input"] = SAMPLE_PDF_URL
    st.session_state["last_error"] = None


def _clear_results_and_reset() -> None:
    st.session_state["scan_result"] = None
    st.session_state["top_analysis"] = None
    st.session_state["doc_index"] = None
    st.session_state["pdf_bytes"] = None
    st.session_state["pdf_sha256"] = None
    st.session_state["pdf_label"] = None
    st.session_state["saved_pdf_path"] = None
    st.session_state["skipped_headings"] = []
    st.session_state["selected_company_query"] = None
    st.session_state["selected_top_highlight_key"] = None
    st.session_state["selected_top_highlight"] = None
    st.session_state["active_highlight_source"] = "company"
    st.session_state["active_occurrence_idx"] = 0
    st.session_state["click_nonce"] = 0
    st.session_state["side_panel_mode"] = "Matched List"
    st.session_state["company_text_input"] = ""
    st.session_state["pdf_url_input"] = ""
    st.session_state["input_generation"] = int(st.session_state["input_generation"]) + 1
    st.session_state["last_error"] = None


def _select_company(company_query: str, occurrence_idx: int = 0) -> None:
    st.session_state["selected_company_query"] = company_query
    st.session_state["active_highlight_source"] = "company"
    st.session_state["active_occurrence_idx"] = occurrence_idx
    st.session_state["click_nonce"] = int(st.session_state["click_nonce"]) + 1


def _select_top_highlight(
    highlight_key: str,
    label: str,
    entries: tuple[RankedTableEntry, ...] | list[RankedTableEntry],
) -> None:
    target = top_entries_to_highlight_target(label, entries)
    st.session_state["selected_top_highlight_key"] = highlight_key
    st.session_state["selected_top_highlight"] = target
    st.session_state["active_highlight_source"] = "top5"
    st.session_state["active_occurrence_idx"] = 0
    st.session_state["click_nonce"] = int(st.session_state["click_nonce"]) + 1


@st.cache_data(show_spinner=False, max_entries=16)
def _cached_render_pages(
    pdf_sha256: str,
    pdf_bytes: bytes,
    page_numbers: tuple[int, ...],
    dpi: int = 144,
) -> list[RenderedPage]:
    _ = pdf_sha256
    return render_pages_to_base64(pdf_bytes, list(page_numbers), dpi=dpi)


def _compute_visible_pages(
    total_pages: int,
    selected_target: Optional[MatchedCompanyResult],
    active_occurrence_idx: int,
) -> tuple[int, ...]:
    if total_pages <= _MAX_INLINE_PAGES:
        return tuple(range(1, total_pages + 1))

    anchor_page = 1
    if selected_target and selected_target.occurrences:
        clamped = max(0, min(active_occurrence_idx, len(selected_target.occurrences) - 1))
        anchor_page = selected_target.occurrences[clamped].page_num

    start_page = max(1, anchor_page - _WINDOW_RADIUS)
    end_page = min(total_pages, anchor_page + _WINDOW_RADIUS)
    return tuple(range(start_page, end_page + 1))


def _export_top5_csv(top_analysis: TopAllocationAnalysis) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "Table",
            "Rank",
            "Company Name",
            "No. of Equity Shares Allocated",
            "% of Anchor Investor Portion",
            "Page",
        ]
    )
    for tbl in top_analysis.tables:
        for item in tbl.top_entries:
            writer.writerow(
                [
                    tbl.table_title,
                    item.rank,
                    item.entry.company_name,
                    item.entry.shares_text,
                    item.entry.pct_text,
                    item.entry.page_num,
                ]
            )
    return buf.getvalue().encode("utf-8-sig")


def _inject_custom_css() -> None:
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.5rem;
            padding-bottom: 2rem;
            max-width: 1440px;
        }
        div[data-testid="stMetric"] {
            background: rgba(148, 163, 184, 0.08);
            border: 1px solid rgba(148, 163, 184, 0.22);
            border-radius: 10px;
            padding: 10px 14px;
        }
        div[data-testid="stVerticalBlockBorderWrapper"] button[kind="secondary"],
        div[data-testid="stVerticalBlockBorderWrapper"] button[kind="primary"] {
            text-align: left;
            justify-content: flex-start;
            white-space: normal;
            line-height: 1.35;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_inputs_section(error_slot=None) -> None:
    gen = int(st.session_state["input_generation"])
    col_companies, col_pdf = st.columns(2, gap="large")

    uploaded_raw_lines: list[str] = []
    uploaded_pdf_file = None

    with col_companies:
        with st.container(border=True):
            hdr_left, hdr_right = st.columns([0.65, 0.35])
            hdr_left.subheader("1. Company Names")
            hdr_right.button(
                "Load Sample List",
                on_click=_load_sample_companies,
                use_container_width=True,
                help="Fill sample company & anchor investor names (with section headings) for testing.",
            )

            st.text_area(
                "Enter company names (one per line)",
                key="company_text_input",
                height=190,
                placeholder="e.g.\nICICI Securities Limited\nHDFC MUTUAL FUND - HDFC MANUFACTURING FUND\nAtomberg Technologies Limited",
            )

            uploaded_company_file = st.file_uploader(
                "Or upload a company list file (.txt, .csv, .rtf)",
                type=["txt", "csv", "rtf"],
                key=f"company_file_{gen}",
            )

            if uploaded_company_file is not None:
                raw_file_bytes = uploaded_company_file.getvalue()
                ext = Path(uploaded_company_file.name).suffix.lower()
                csv_col_idx: Optional[int] = None
                csv_skip_hdr: Optional[bool] = None

                if ext == ".csv":
                    try:
                        inspection = inspect_csv(raw_file_bytes)
                        if inspection.columns:
                            if len(inspection.columns) > 1:
                                selected_col = st.selectbox(
                                    "CSV column containing company names",
                                    options=list(range(len(inspection.columns))),
                                    index=inspection.suggested_col_idx,
                                    format_func=lambda i: inspection.columns[i],
                                    key=f"csv_col_{gen}",
                                )
                                csv_col_idx = int(selected_col)
                            else:
                                csv_col_idx = 0
                            csv_skip_hdr = st.checkbox(
                                "First CSV row is a header",
                                value=inspection.has_likely_header,
                                key=f"csv_hdr_{gen}",
                            )
                    except AnchorScanError as exc:
                        st.error(str(exc))

                try:
                    uploaded_raw_lines = extract_raw_lines_from_file(
                        uploaded_company_file.name,
                        raw_file_bytes,
                        csv_column_index=csv_col_idx,
                        csv_skip_header=csv_skip_hdr,
                    )
                    file_companies, _ = split_companies_and_headings(uploaded_raw_lines)
                    st.caption(
                        f"Parsed **{len(file_companies)}** company names from `{uploaded_company_file.name}`."
                    )
                except AnchorScanError as exc:
                    st.error(str(exc))

            pasted_raw_lines = st.session_state["company_text_input"].splitlines()
            merged_names, skipped_headings = split_companies_and_headings(
                [*pasted_raw_lines, *uploaded_raw_lines]
            )
            st.caption(f"Total unique company names ready to scan: **{len(merged_names)}**")
            if skipped_headings:
                preview_skipped = ", ".join(skipped_headings[:4])
                if len(skipped_headings) > 4:
                    preview_skipped += f", +{len(skipped_headings) - 4} more"
                st.caption(
                    f"Filtered out **{len(skipped_headings)}** section heading(s): {preview_skipped}"
                )

    with col_pdf:
        with st.container(border=True):
            pdf_hdr_left, pdf_hdr_right = st.columns([0.65, 0.35])
            pdf_hdr_left.subheader("2. PDF Source")
            pdf_hdr_right.button(
                "Load Sample URL",
                on_click=_load_sample_url,
                use_container_width=True,
                help="Use the sample Atomberg IPO Anchor PDF URL.",
            )

            source_mode = st.radio(
                "Choose PDF source",
                options=["Upload Local PDF", "Public PDF URL"],
                key="pdf_source_mode",
                horizontal=True,
            )

            if source_mode == "Upload Local PDF":
                uploaded_pdf_file = st.file_uploader(
                    "Upload a searchable or pictured/scanned PDF file",
                    type=["pdf"],
                    key=f"pdf_upload_{gen}",
                )
                if uploaded_pdf_file is not None:
                    size_kb = len(uploaded_pdf_file.getvalue()) / 1024.0
                    st.caption(f"Selected `{uploaded_pdf_file.name}` ({size_kb:,.1f} KB)")
            else:
                st.text_input(
                    "Public PDF URL",
                    key="pdf_url_input",
                    placeholder="https://example.com/document.pdf",
                )
                st.caption(
                    f"Remote PDFs are downloaded locally to `{DEFAULT_DOWNLOAD_DIR}` before extraction. "
                    "Pictured/scanned PDFs trigger OCR automatically."
                )

            st.divider()
            st.subheader("3. Matching Options")
            fuzzy_enabled = st.toggle(
                "Enable Fuzzy / Contains Matching",
                key="fuzzy_enabled",
                help="Off: case-insensitive whole-word matching. On: adds substring/punctuation-normalized and fuzzy similarity matching (recommended for OCR PDFs with minor typos).",
            )
            if fuzzy_enabled:
                st.slider(
                    "Fuzzy similarity threshold (%)",
                    min_value=70,
                    max_value=98,
                    key="fuzzy_threshold",
                    help="Higher values reduce false positives; lower values catch larger spelling differences.",
                )
            else:
                st.caption(
                    "Mode: **Exact Whole-Word** (case-insensitive, boundary-aware, handles line wraps)."
                )

    run_col, clear_col = st.columns([0.75, 0.25], gap="medium")
    scan_clicked = run_col.button(
        "Scan & Match PDF",
        type="primary",
        use_container_width=True,
    )
    clear_col.button(
        "Reset Inputs",
        on_click=_clear_results_and_reset,
        use_container_width=True,
    )

    if scan_clicked:
        _run_scan_pipeline(
            company_names=merged_names,
            skipped_headings=skipped_headings,
            source_mode=source_mode,
            uploaded_pdf_file=uploaded_pdf_file,
            pdf_url=st.session_state["pdf_url_input"],
            fuzzy_enabled=bool(st.session_state["fuzzy_enabled"]),
            fuzzy_threshold=float(st.session_state["fuzzy_threshold"]),
            error_slot=error_slot,
        )


def _run_scan_pipeline(
    company_names: list[str],
    skipped_headings: list[str],
    source_mode: str,
    uploaded_pdf_file,
    pdf_url: str,
    fuzzy_enabled: bool,
    fuzzy_threshold: float,
    error_slot=None,
) -> None:
    st.session_state["last_error"] = None

    def _report_error(msg: str) -> None:
        st.session_state["last_error"] = msg
        if error_slot is not None:
            error_slot.error(msg)
        else:
            st.error(msg)

    if not company_names:
        _report_error(
            "Please enter at least one valid company name (non-heading) or upload a .txt, .csv, or .rtf file."
        )
        return

    if source_mode == "Upload Local PDF" and uploaded_pdf_file is None:
        _report_error("Please upload a PDF file or switch to Public PDF URL.")
        return

    try:
        with st.status("Processing PDF and running company matcher...", expanded=True) as status:
            if source_mode == "Public PDF URL":
                st.write(f"Downloading PDF to `{DEFAULT_DOWNLOAD_DIR}`...")
                progress_bar = st.progress(0.0, text="Connecting to PDF host...")

                def _on_progress(downloaded: int, total: Optional[int]) -> None:
                    if total and total > 0:
                        pct = min(1.0, downloaded / total)
                        progress_bar.progress(
                            pct,
                            text=f"Downloaded {downloaded / 1024:,.0f} / {total / 1024:,.0f} KB",
                        )
                    else:
                        progress_bar.progress(0.5, text=f"Downloaded {downloaded / 1024:,.0f} KB...")

                local_path = pdf_loader.download_pdf_from_url(
                    pdf_url,
                    download_dir=DEFAULT_DOWNLOAD_DIR,
                    progress_callback=_on_progress,
                )
                progress_bar.progress(1.0, text=f"Saved locally to `{local_path}`")
                pdf_bytes = local_path.read_bytes()
                pdf_label = local_path.name
                saved_path_str = str(local_path)
            else:
                st.write(f"Loading uploaded PDF `{uploaded_pdf_file.name}`...")
                pdf_bytes = uploaded_pdf_file.getvalue()
                pdf_label = uploaded_pdf_file.name
                saved_path_str = None

            st.write("Inspecting PDF pages (automatic OCR triggers on pictured/scanned pages)...")
            extract_progress = st.progress(0.0, text="Analyzing PDF pages...")

            def _on_extract_page(page_num: int, total_pages: int, used_ocr: bool) -> None:
                kind_msg = "running automatic OCR" if used_ocr else "reading text layer"
                extract_progress.progress(
                    min(1.0, page_num / max(total_pages, 1)),
                    text=f"Page {page_num} / {total_pages}: {kind_msg}...",
                )

            doc_index: PdfDocumentIndex = extract_pdf_index(
                pdf_bytes,
                progress_callback=_on_extract_page,
            )
            extract_progress.progress(1.0, text=f"Processed {doc_index.total_pages} page(s).")

            if doc_index.ocr_pages_count > 0:
                st.write(
                    f"Extracted {doc_index.total_non_whitespace_chars:,} characters "
                    f"({doc_index.native_pages_count} native text page(s), "
                    f"{doc_index.ocr_pages_count} OCR page(s))."
                )
            else:
                st.write(
                    f"Extracted {doc_index.total_non_whitespace_chars:,} searchable characters "
                    f"across {doc_index.total_pages} native text page(s)."
                )

            mode_str = "fuzzy" if fuzzy_enabled else "exact"
            st.write(
                f"Matching {len(company_names)} unique company name(s) using "
                f"{'Fuzzy / Contains' if fuzzy_enabled else 'Exact Whole-Word'} mode..."
            )
            scan_result: ScanResult = match_companies(
                doc_index=doc_index,
                queries=company_names,
                mode=mode_str,
                fuzzy_threshold=fuzzy_threshold,
            )

            st.write("Analyzing allocation tables for Top-5 percentage holders (including ties)...")
            top_analysis: TopAllocationAnalysis = extract_top_allocations(doc_index)

            status.update(
                label=(
                    f"Completed! Matched {len(scan_result.matched)} of {scan_result.total_queries} "
                    f"company name(s) ({scan_result.total_occurrences} occurrences)."
                ),
                state="complete",
                expanded=False,
            )

        st.session_state["scan_result"] = scan_result
        st.session_state["top_analysis"] = top_analysis
        st.session_state["doc_index"] = doc_index
        st.session_state["pdf_bytes"] = pdf_bytes
        st.session_state["pdf_sha256"] = hashlib.sha256(pdf_bytes).hexdigest()
        st.session_state["pdf_label"] = pdf_label
        st.session_state["saved_pdf_path"] = saved_path_str
        st.session_state["skipped_headings"] = skipped_headings
        st.session_state["selected_company_query"] = None
        st.session_state["selected_top_highlight_key"] = None
        st.session_state["selected_top_highlight"] = None
        st.session_state["active_highlight_source"] = "company"
        st.session_state["active_occurrence_idx"] = 0
        st.session_state["click_nonce"] = int(st.session_state["click_nonce"]) + 1
        st.rerun()

    except AnchorScanError as exc:
        _report_error(str(exc))
    except Exception as exc:
        _report_error(f"Unexpected error during scan: {exc}")


def _format_extraction_metric(doc_index: PdfDocumentIndex) -> str:
    if doc_index.ocr_pages_count == 0:
        return "Native Text"
    if doc_index.native_pages_count == 0:
        return f"Auto OCR ({doc_index.ocr_pages_count}/{doc_index.total_pages})"
    return f"Hybrid ({doc_index.ocr_pages_count} OCR)"


def _render_matched_side_panel(
    scan_result: ScanResult,
    pdf_label: str,
    mode_label: str,
    selected_company: Optional[MatchedCompanyResult],
) -> None:
    matched_count = len(scan_result.matched)
    st.subheader(f"Matched Companies ({matched_count})")

    if matched_count == 0:
        st.info(
            "No company names matched in this PDF. "
            "Try enabling **Fuzzy / Contains Matching** or adjusting your input list."
        )
    else:
        filter_col, sort_col = st.columns([0.58, 0.42])
        filter_query = filter_col.text_input(
            "Filter matched list",
            placeholder="Filter results...",
            label_visibility="collapsed",
            key="matched_filter_text",
        )
        sort_mode = sort_col.selectbox(
            "Sort matched list",
            options=["Input Order", "Most Hits", "A - Z"],
            label_visibility="collapsed",
            key="matched_sort_mode",
        )

        visible_matches = list(scan_result.matched)
        if filter_query.strip():
            needle = filter_query.strip().casefold()
            visible_matches = [m for m in visible_matches if needle in m.query.casefold()]

        if sort_mode == "Most Hits":
            visible_matches.sort(key=lambda m: (-m.total_occurrences, m.query.casefold()))
        elif sort_mode == "A - Z":
            visible_matches.sort(key=lambda m: m.query.casefold())

        with st.container(height=440, border=True):
            if not visible_matches:
                st.caption("No matched companies match that filter.")
            for item in visible_matches:
                is_selected = (
                    st.session_state.get("active_highlight_source") == "company"
                    and selected_company is not None
                    and selected_company.query == item.query
                )
                occ_word = "hit" if item.total_occurrences == 1 else "hits"
                pages_text = ", ".join(str(p) for p in item.pages)
                extra_badge = ""
                if item.primary_match_kind != "exact":
                    extra_badge = f" • {item.primary_match_kind} {item.best_score:.0f}%"
                btn_label = f"{item.query}\n({item.total_occurrences} {occ_word} • p. {pages_text}{extra_badge})"
                st.button(
                    btn_label,
                    key=f"select_company_btn_{hashlib.sha1(item.query.encode()).hexdigest()[:12]}",
                    type="primary" if is_selected else "secondary",
                    use_container_width=True,
                    on_click=_select_company,
                    args=(item.query, 0),
                )

        if (
            st.session_state.get("active_highlight_source") == "company"
            and selected_company is not None
            and len(selected_company.pages) > 1
        ):
            st.caption(f"Jump to page for **{selected_company.query}**:")
            page_cols = st.columns(min(len(selected_company.pages), 6))
            for col_i, page_num in enumerate(selected_company.pages[:6]):
                first_occ_on_page = next(
                    occ.occurrence_id
                    for occ in selected_company.occurrences
                    if occ.page_num == page_num
                )
                page_cols[col_i].button(
                    f"p. {page_num}",
                    key=f"jump_page_{page_num}",
                    use_container_width=True,
                    on_click=_select_company,
                    args=(selected_company.query, first_occ_on_page),
                )

        st.markdown("##### Export Matched List")
        dl_c1, dl_c2, dl_c3 = st.columns(3)
        stem = Path(pdf_label).stem or "matched_companies"
        dl_c1.download_button(
            "CSV",
            data=export_csv(scan_result.matched),
            file_name=f"{stem}_matches.csv",
            mime="text/csv",
            use_container_width=True,
        )
        dl_c2.download_button(
            "TXT",
            data=export_txt(scan_result.matched, source_name=pdf_label, match_mode=mode_label),
            file_name=f"{stem}_matches.txt",
            mime="text/plain",
            use_container_width=True,
        )
        dl_c3.download_button(
            "RTF",
            data=export_rtf(scan_result.matched, source_name=pdf_label, match_mode=mode_label),
            file_name=f"{stem}_matches.rtf",
            mime="application/rtf",
            use_container_width=True,
        )

    if scan_result.unmatched:
        with st.expander(f"Unmatched Companies ({len(scan_result.unmatched)})", expanded=False):
            for u_name in scan_result.unmatched:
                st.write(f"- {u_name}")


def _render_top5_side_panel(
    top_analysis: TopAllocationAnalysis,
    pdf_label: str,
) -> None:
    st.subheader("Top 5 by Allocation % (3 Tables)")
    if not top_analysis.tables:
        st.info(
            "No Anchor Investor / Mutual Fund / Life Insurance percentage allocation tables "
            "were detected in this PDF."
        )
        return

    all_entries = [entry for tbl in top_analysis.tables for entry in tbl.top_entries]
    active_top_key = (
        st.session_state.get("selected_top_highlight_key")
        if st.session_state.get("active_highlight_source") == "top5"
        else None
    )

    st.button(
        f"Highlight All Top 5 Across {len(top_analysis.tables)} Table(s) ({len(all_entries)} rows)",
        key="btn_highlight_all_top5",
        type="primary" if active_top_key == "ALL_TABLES" else "secondary",
        use_container_width=True,
        on_click=_select_top_highlight,
        args=("ALL_TABLES", "Top 5 Holders (All Tables)", all_entries),
    )

    with st.container(height=470, border=True):
        for tbl in top_analysis.tables:
            tie_note = " (includes ties)" if len(tbl.top_entries) > 5 else ""
            hdr_c, btn_c = st.columns([0.62, 0.38])
            hdr_c.markdown(f"**{tbl.table_title}**")
            tbl_key = f"TABLE_{tbl.table_index}"
            btn_c.button(
                f"Highlight ({len(tbl.top_entries)})",
                key=f"btn_highlight_table_{tbl.table_index}",
                type="primary" if active_top_key == tbl_key else "secondary",
                use_container_width=True,
                on_click=_select_top_highlight,
                args=(tbl_key, tbl.table_title, tbl.top_entries),
            )
            st.caption(
                f"Showing {len(tbl.top_entries)} of {tbl.total_rows} rows • "
                f"Cutoff ≥ {tbl.cutoff_pct:.2f}%{tie_note}"
            )

            for idx_e, ranked in enumerate(tbl.top_entries):
                row = ranked.entry
                row_key = f"ROW_{tbl.table_index}_{idx_e}_{row.page_num}_{row.serial_no}"
                shares_info = f"Shares: {row.shares_text} • " if row.shares_text else ""
                btn_lbl = (
                    f"#{ranked.rank} • {row.pct_text} — {row.company_name}\n"
                    f"({shares_info}p. {row.page_num})"
                )
                st.button(
                    btn_lbl,
                    key=f"btn_top_row_{row_key}",
                    type="primary" if active_top_key == row_key else "secondary",
                    use_container_width=True,
                    on_click=_select_top_highlight,
                    args=(row_key, f"#{ranked.rank} ({row.pct_text}) {row.company_name}", [ranked]),
                )
            st.divider()

    stem = Path(pdf_label).stem or "top5_allocations"
    st.download_button(
        "Export Top-5 Table Summary (CSV)",
        data=_export_top5_csv(top_analysis),
        file_name=f"{stem}_top5_allocations.csv",
        mime="text/csv",
        use_container_width=True,
    )


def _render_results_view(error_slot=None) -> None:
    scan_result: ScanResult = st.session_state["scan_result"]
    top_analysis: TopAllocationAnalysis = st.session_state.get("top_analysis") or TopAllocationAnalysis(tables=())
    doc_index: PdfDocumentIndex = st.session_state["doc_index"]
    pdf_bytes: bytes = st.session_state["pdf_bytes"]
    pdf_sha256: str = st.session_state["pdf_sha256"]
    pdf_label: str = st.session_state["pdf_label"] or "document.pdf"
    saved_pdf_path: Optional[str] = st.session_state["saved_pdf_path"]
    skipped_headings: list[str] = st.session_state.get("skipped_headings") or []

    matched_count = len(scan_result.matched)
    top5_total_entries = sum(len(t.top_entries) for t in top_analysis.tables)

    m1, m2, m3, m4, m_action = st.columns([1.0, 0.9, 1.0, 1.1, 1.0])
    m1.metric("Unique Matched Companies", f"{matched_count} / {scan_result.total_queries}")
    m2.metric("Total Occurrences", str(scan_result.total_occurrences))
    m3.metric(
        "Top-5 Table Entries",
        f"{top5_total_entries} ({len(top_analysis.tables)} tables)" if top_analysis.tables else "0",
    )
    m4.metric("PDF Extraction", _format_extraction_metric(doc_index))
    with m_action:
        st.write("")
        st.button(
            "New Search / Clear",
            on_click=_clear_results_and_reset,
            type="secondary",
            use_container_width=True,
        )

    mode_label = (
        f"Fuzzy/Contains ({int(scan_result.fuzzy_threshold)}%)"
        if scan_result.mode == "fuzzy"
        else "Exact Whole-Word"
    )
    meta_parts = [f"PDF: `{pdf_label}` ({doc_index.total_pages} pages)", f"Mode: **{mode_label}**"]
    if saved_pdf_path:
        meta_parts.append(f"Saved: `{saved_pdf_path}`")
    if skipped_headings:
        meta_parts.append(f"Skipped {len(skipped_headings)} section heading(s)")
    st.caption(" • ".join(meta_parts))

    with st.expander("Modify Inputs / Re-run Search", expanded=False):
        _render_inputs_section(error_slot=error_slot)

    selected_query: Optional[str] = st.session_state.get("selected_company_query")
    selected_company: Optional[MatchedCompanyResult] = next(
        (m for m in scan_result.matched if m.query == selected_query),
        None,
    )

    if st.session_state.get("active_highlight_source") == "top5":
        active_highlight_target: Optional[MatchedCompanyResult] = st.session_state.get(
            "selected_top_highlight"
        )
    else:
        active_highlight_target = selected_company

    left_col, right_col = st.columns([0.38, 0.62], gap="large")

    with left_col:
        panel_mode = st.radio(
            "Side panel view",
            options=["Matched List", "Top 5 by Allocation %"],
            horizontal=True,
            label_visibility="collapsed",
            key="side_panel_mode",
        )
        if panel_mode == "Matched List":
            _render_matched_side_panel(
                scan_result=scan_result,
                pdf_label=pdf_label,
                mode_label=mode_label,
                selected_company=selected_company,
            )
        else:
            _render_top5_side_panel(top_analysis=top_analysis, pdf_label=pdf_label)

    with right_col:
        st.subheader("Interactive PDF Preview")
        visible_page_nums = _compute_visible_pages(
            total_pages=doc_index.total_pages,
            selected_target=active_highlight_target,
            active_occurrence_idx=int(st.session_state["active_occurrence_idx"]),
        )
        if doc_index.total_pages > _MAX_INLINE_PAGES:
            st.caption(
                f"Showing pages {visible_page_nums[0]}–{visible_page_nums[-1]} of "
                f"{doc_index.total_pages} around the active match for fast rendering."
            )

        rendered_pages = _cached_render_pages(
            pdf_sha256=pdf_sha256,
            pdf_bytes=pdf_bytes,
            page_numbers=visible_page_nums,
            dpi=144,
        )
        render_pdf_viewer(
            rendered_pages=rendered_pages,
            total_pages=doc_index.total_pages,
            selected_company=active_highlight_target,
            active_occurrence_idx=int(st.session_state["active_occurrence_idx"]),
            click_nonce=int(st.session_state["click_nonce"]),
            viewport_height=690,
        )


def main() -> None:
    st.set_page_config(
        page_title="AnchorScan — PDF Company Matcher",
        page_icon="🔎",
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    _init_session_state()
    _inject_custom_css()

    st.title("AnchorScan — PDF Company Name Matcher")
    st.caption(
        "Match company names across searchable and pictured PDFs (automatic OCR), filter section headings, "
        "inspect Top-5 allocation % holders across all 3 tables, and click to highlight inside the PDF preview."
    )

    error_slot = st.empty()
    if st.session_state.get("last_error"):
        error_slot.error(st.session_state["last_error"])

    if st.session_state.get("scan_result") is None:
        _render_inputs_section(error_slot=error_slot)
    else:
        _render_results_view(error_slot=error_slot)


if __name__ == "__main__":
    main()
