"""Company name matching engine (exact whole-word & fuzzy/contains) with exact PDF highlight boxes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from rapidfuzz import fuzz

from src.pdf_indexer import PageTextIndex, PdfDocumentIndex, normalize_text_glyphs

MatchMode = Literal["exact", "fuzzy"]
MatchKind = Literal["exact", "contains", "normalized", "fuzzy"]


@dataclass(frozen=True)
class NormalizedRect:
    """Page-relative highlight rectangle in [0.0, 1.0] top-left coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class MatchOccurrence:
    """A single occurrence of a matched company name on a specific PDF page."""

    occurrence_id: int
    page_num: int
    matched_text: str
    snippet: str
    match_kind: MatchKind
    score: float
    rects: tuple[NormalizedRect, ...]
    pct_rects: tuple[NormalizedRect, ...] = ()
    pct_text: str = ""


@dataclass(frozen=True)
class MatchedCompanyResult:
    """Aggregated match results for one queried company name."""

    query: str
    total_occurrences: int
    pages: tuple[int, ...]
    occurrences: tuple[MatchOccurrence, ...]
    best_score: float
    primary_match_kind: MatchKind


@dataclass(frozen=True)
class ScanResult:
    """Complete scan output across all queried company names."""

    matched: tuple[MatchedCompanyResult, ...]
    unmatched: tuple[str, ...]
    total_queries: int
    total_occurrences: int
    mode: MatchMode
    fuzzy_threshold: float


@dataclass(frozen=True)
class _PunctNormPage:
    norm_text: str
    norm_to_canon: tuple[int, ...]
    tokens: tuple[tuple[str, int, int], ...]
    compact_text: str
    compact_to_canon: tuple[int, ...]


def _build_punct_norm_page(page: PageTextIndex) -> _PunctNormPage:
    norm_chars: list[str] = []
    norm_to_canon: list[int] = []
    tokens: list[tuple[str, int, int]] = []
    compact_chars: list[str] = []
    compact_to_canon: list[int] = []

    text = page.canonical_text
    tok_start: int | None = None
    tok_chars: list[str] = []

    for idx, ch in enumerate(text):
        if ch.isalnum():
            lower_ch = ch.lower()
            norm_chars.append(lower_ch)
            norm_to_canon.append(idx)
            compact_chars.append(lower_ch)
            compact_to_canon.append(idx)
            if tok_start is None:
                tok_start = idx
            tok_chars.append(lower_ch)
        else:
            if tok_start is not None:
                tokens.append(("".join(tok_chars), tok_start, idx))
                tok_start = None
                tok_chars = []
            if norm_chars and norm_chars[-1] != " ":
                norm_chars.append(" ")
                norm_to_canon.append(idx)

    if tok_start is not None:
        tokens.append(("".join(tok_chars), tok_start, len(text)))

    if norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        norm_to_canon.pop()

    return _PunctNormPage(
        norm_text="".join(norm_chars),
        norm_to_canon=tuple(norm_to_canon),
        tokens=tuple(tokens),
        compact_text="".join(compact_chars),
        compact_to_canon=tuple(compact_to_canon),
    )


def _normalize_punct_query(query: str) -> str:
    buf: list[str] = []
    for ch in query:
        if ch.isalnum():
            buf.append(ch.lower())
        elif buf and buf[-1] != " ":
            buf.append(" ")
    return "".join(buf).strip()


def _merge_span_rects(page: PageTextIndex, start: int, end: int) -> tuple[NormalizedRect, ...]:
    """Build line-level normalized highlight rectangles covering canonical_text[start:end]."""
    raw_line_boxes: list[tuple[tuple[int, int] | None, list[float]]] = []
    for idx in range(max(0, start), min(len(page.canonical_text), end)):
        bbox = page.char_bboxes[idx]
        line_id = page.char_line_ids[idx]
        if bbox is None:
            continue
        if raw_line_boxes and raw_line_boxes[-1][0] == line_id:
            prev = raw_line_boxes[-1][1]
            prev[0] = min(prev[0], bbox[0])
            prev[1] = min(prev[1], bbox[1])
            prev[2] = max(prev[2], bbox[2])
            prev[3] = max(prev[3], bbox[3])
        else:
            raw_line_boxes.append((line_id, [bbox[0], bbox[1], bbox[2], bbox[3]]))

    if not raw_line_boxes:
        return ()

    # Merge adjacent spans sitting on the same visual horizontal line
    merged: list[list[float]] = [raw_line_boxes[0][1]]
    for _, box in raw_line_boxes[1:]:
        prev = merged[-1]
        same_y = abs(box[1] - prev[1]) <= 2.5 and abs(box[3] - prev[3]) <= 2.5
        horizontally_adjacent = -2.0 <= (box[0] - prev[2]) <= 20.0
        if same_y and horizontally_adjacent:
            prev[0] = min(prev[0], box[0])
            prev[1] = min(prev[1], box[1])
            prev[2] = max(prev[2], box[2])
            prev[3] = max(prev[3], box[3])
        else:
            merged.append(box)

    pad_x = 1.5
    pad_y = 1.0
    norm_rects: list[NormalizedRect] = []
    for rx0, ry0, rx1, ry1 in merged:
        nx0 = max(0.0, min(1.0, (rx0 - pad_x - page.rect_x0) / page.width))
        ny0 = max(0.0, min(1.0, (ry0 - pad_y - page.rect_y0) / page.height))
        nx1 = max(0.0, min(1.0, (rx1 + pad_x - page.rect_x0) / page.width))
        ny1 = max(0.0, min(1.0, (ry1 + pad_y - page.rect_y0) / page.height))
        if nx1 > nx0 and ny1 > ny0:
            norm_rects.append(NormalizedRect(x0=nx0, y0=ny0, x1=nx1, y1=ny1))
    return tuple(norm_rects)


def _extract_snippet(text: str, start: int, end: int, radius: int = 38) -> str:
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    prefix = "..." if left > 0 else ""
    suffix = "..." if right < len(text) else ""
    raw = " ".join(text[left:right].split())
    return f"{prefix}{raw}{suffix}"


def _build_exact_pattern(query: str) -> re.Pattern[str] | None:
    cleaned = " ".join(query.split())
    if not cleaned:
        return None
    parts = cleaned.split(" ")
    body = r"\s+".join(re.escape(part) for part in parts)
    return re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE)


def _overlaps(span: tuple[int, int], existing: list[tuple[int, int]]) -> bool:
    s0, e0 = span
    return any(s0 < e1 and s1 < e0 for s1, e1 in existing)


def _enclosing_alnum_token(text: str, cs: int, ce: int) -> str:
    left = cs
    while left > 0 and text[left - 1].isalnum():
        left -= 1
    right = ce
    n = len(text)
    while right < n and text[right].isalnum():
        right += 1
    return text[left:right]


def _match_page_exact(
    page: PageTextIndex,
    pattern: re.Pattern[str],
    norm_page: _PunctNormPage | None = None,
    compact_query: str = "",
) -> list[tuple[int, int, MatchKind, float]]:
    hits: list[tuple[int, int, MatchKind, float]] = []
    accepted_spans: list[tuple[int, int]] = []
    for match in pattern.finditer(page.canonical_text):
        s, e = match.start(), match.end()
        accepted_spans.append((s, e))
        hits.append((s, e, "exact", 100.0))

    # On RapidOCR pages where adjacent uppercase words are often glued without spaces
    # (e.g. "BANDHANBUSINESSCYCLEFUND"), match within glued OCR tokens safely.
    if (
        page.extraction_source == "ocr"
        and page.ocr_backend == "rapidocr"
        and norm_page is not None
        and len(compact_query) >= 3
        and norm_page.compact_text
    ):
        q_len = len(compact_query)
        for m in re.finditer(re.escape(compact_query), norm_page.compact_text):
            cs = norm_page.compact_to_canon[m.start()]
            ce = norm_page.compact_to_canon[m.end() - 1] + 1
            if _overlaps((cs, ce), accepted_spans):
                continue
            left_ok = cs == 0 or not page.canonical_text[cs - 1].isalnum()
            right_ok = ce >= len(page.canonical_text) or not page.canonical_text[ce].isalnum()
            if left_ok and right_ok:
                accepted_spans.append((cs, ce))
                hits.append((cs, ce, "exact", 100.0))
                continue

            enc = _enclosing_alnum_token(page.canonical_text, cs, ce)
            is_glued_ocr_token = len(enc) >= q_len + 3
            if not is_glued_ocr_token:
                continue

            if q_len >= 5:
                allow = True
            elif q_len == 4:
                allow = left_ok or right_ok or enc.isupper()
            else:
                allow = (left_ok or right_ok) and enc.isupper() and len(enc) >= 10

            if allow:
                accepted_spans.append((cs, ce))
                hits.append((cs, ce, "exact", 100.0))

    hits.sort(key=lambda item: item[0])
    return hits


def _match_page_fuzzy(
    page: PageTextIndex,
    norm_page: _PunctNormPage,
    exact_pattern: re.Pattern[str],
    norm_query: str,
    fuzzy_threshold: float,
) -> list[tuple[int, int, MatchKind, float]]:
    accepted_spans: list[tuple[int, int]] = []
    results: list[tuple[int, int, MatchKind, float]] = []

    # 1. Exact whole-word hits first
    for s, e, kind, score in _match_page_exact(page, exact_pattern):
        accepted_spans.append((s, e))
        results.append((s, e, kind, score))

    if not norm_query or not norm_page.norm_text:
        return results

    compact_alnum_len = len(norm_query.replace(" ", ""))

    # 2. Punctuation-normalized / substring contains hits
    if compact_alnum_len >= 4:
        contains_re = re.compile(re.escape(norm_query))
    else:
        # Avoid false substring matches inside longer words for short 1-3 char names (e.g., "UTI" in "solutions")
        contains_re = re.compile(rf"(?<!\w){re.escape(norm_query)}(?!\w)")

    for m in contains_re.finditer(norm_page.norm_text):
        ns, ne = m.start(), m.end()
        if ne <= ns:
            continue
        cs = norm_page.norm_to_canon[ns]
        ce = norm_page.norm_to_canon[ne - 1] + 1
        if _overlaps((cs, ce), accepted_spans):
            continue
        accepted_spans.append((cs, ce))
        kind: MatchKind = "normalized" if " " in norm_query or len(norm_query) == (ce - cs) else "contains"
        results.append((cs, ce, kind, 98.0))

    # 2b. Compact alphanumeric match (handles space splits like "EDEL WEISS" vs "EDELWEISS" or RapidOCR)
    compact_query = norm_query.replace(" ", "")
    min_compact_len = 5 if page.extraction_source == "ocr" else 8
    if len(compact_query) >= min_compact_len and norm_page.compact_text:
        for m in re.finditer(re.escape(compact_query), norm_page.compact_text):
            cs = norm_page.compact_to_canon[m.start()]
            ce = norm_page.compact_to_canon[m.end() - 1] + 1
            if _overlaps((cs, ce), accepted_spans):
                continue
            accepted_spans.append((cs, ce))
            results.append((cs, ce, "normalized", 96.0))

    # 3. Token-window fuzzy similarity for spelling/punctuation variations
    if compact_alnum_len >= 4 and norm_page.tokens:
        q_tokens = norm_query.split()
        n_q = len(q_tokens)
        min_w = max(1, n_q - (2 if n_q >= 4 else 1))
        max_w = n_q + 2
        n_page_tokens = len(norm_page.tokens)
        max_len_slack = (1.0 - fuzzy_threshold / 100.0) * 1.35 + 0.08

        candidates: list[tuple[float, int, int, int]] = []
        for i in range(n_page_tokens):
            max_end = min(n_page_tokens, i + max_w)
            for j in range(i + min_w, max_end + 1):
                cs = norm_page.tokens[i][1]
                ce = norm_page.tokens[j - 1][2]
                if _overlaps((cs, ce), accepted_spans):
                    continue
                window_str = " ".join(norm_page.tokens[k][0] for k in range(i, j))
                max_len = max(len(norm_query), len(window_str), 1)
                if abs(len(norm_query) - len(window_str)) / max_len > max_len_slack:
                    continue
                score = float(fuzz.ratio(norm_query, window_str))
                if score >= fuzzy_threshold:
                    candidates.append((score, -(ce - cs), cs, ce))

        # 3b. Sub-token fuzzy match inside long spaceless OCR tokens (e.g. "bandham..." vs "bandhan")
        if page.extraction_source == "ocr" and page.ocr_backend == "rapidocr" and len(compact_query) >= 5:
            q_len = len(compact_query)
            for tok_text, tok_cs, tok_ce in norm_page.tokens:
                if len(tok_text) < q_len + 4 or _overlaps((tok_cs, tok_ce), accepted_spans):
                    continue
                al = fuzz.partial_ratio_alignment(compact_query, tok_text, score_cutoff=fuzzy_threshold)
                if al is None:
                    continue
                sub_start = al.dest_start
                sub_end = min(len(tok_text), max(al.dest_end, sub_start + q_len))
                sub_str = tok_text[sub_start:sub_end]
                full_score = float(fuzz.ratio(compact_query, sub_str))
                if full_score >= fuzzy_threshold:
                    cs = tok_cs + sub_start
                    ce = min(tok_ce, tok_cs + sub_end)
                    if not _overlaps((cs, ce), accepted_spans):
                        candidates.append((full_score, -(ce - cs), cs, ce))

        candidates.sort(reverse=True)
        for score, _, cs, ce in candidates:
            if _overlaps((cs, ce), accepted_spans):
                continue
            accepted_spans.append((cs, ce))
            results.append((cs, ce, "fuzzy", round(score, 1)))

    results.sort(key=lambda item: item[0])
    return results


def match_companies(
    doc_index: PdfDocumentIndex,
    queries: list[str],
    mode: MatchMode = "exact",
    fuzzy_threshold: float = 85.0,
) -> ScanResult:
    """Search for all company names across the indexed PDF pages."""
    need_norm_pages = mode == "fuzzy" or any(
        p.extraction_source == "ocr" and p.ocr_backend == "rapidocr" for p in doc_index.pages
    )
    norm_pages = (
        [_build_punct_norm_page(p) for p in doc_index.pages]
        if need_norm_pages
        else []
    )

    matched_results: list[MatchedCompanyResult] = []
    unmatched: list[str] = []
    total_occurrences = 0

    for raw_query in queries:
        query = " ".join(normalize_text_glyphs(raw_query).split())
        if not query:
            continue
        exact_pattern = _build_exact_pattern(query)
        if exact_pattern is None:
            continue

        norm_query = _normalize_punct_query(query) if need_norm_pages else ""
        compact_query = norm_query.replace(" ", "")
        occurrences: list[MatchOccurrence] = []
        occ_counter = 0

        for page_idx, page in enumerate(doc_index.pages):
            norm_p = norm_pages[page_idx] if norm_pages else None
            if mode == "exact":
                raw_hits = _match_page_exact(
                    page,
                    exact_pattern,
                    norm_page=norm_p,
                    compact_query=compact_query,
                )
            else:
                assert norm_p is not None
                raw_hits = _match_page_fuzzy(
                    page=page,
                    norm_page=norm_p,
                    exact_pattern=exact_pattern,
                    norm_query=norm_query,
                    fuzzy_threshold=fuzzy_threshold,
                )

            for cs, ce, kind, score in raw_hits:
                rects = _merge_span_rects(page, cs, ce)
                if not rects:
                    continue
                matched_text = " ".join(page.canonical_text[cs:ce].split())
                snippet = _extract_snippet(page.canonical_text, cs, ce)
                occurrences.append(
                    MatchOccurrence(
                        occurrence_id=occ_counter,
                        page_num=page.page_num,
                        matched_text=matched_text,
                        snippet=snippet,
                        match_kind=kind,
                        score=score,
                        rects=rects,
                    )
                )
                occ_counter += 1

        if occurrences:
            # Sort occurrences top-to-bottom within each page
            occurrences.sort(
                key=lambda o: (
                    o.page_num,
                    o.rects[0].y0 if o.rects else 0.0,
                    o.rects[0].x0 if o.rects else 0.0,
                )
            )
            reindexed = tuple(
                MatchOccurrence(
                    occurrence_id=i,
                    page_num=occ.page_num,
                    matched_text=occ.matched_text,
                    snippet=occ.snippet,
                    match_kind=occ.match_kind,
                    score=occ.score,
                    rects=occ.rects,
                )
                for i, occ in enumerate(occurrences)
            )
            unique_pages = tuple(sorted({occ.page_num for occ in reindexed}))
            best_score = max(occ.score for occ in reindexed)
            # Prefer exact > normalized > contains > fuzzy for summary label
            kind_priority = {"exact": 0, "normalized": 1, "contains": 2, "fuzzy": 3}
            primary_kind = min(
                (occ.match_kind for occ in reindexed),
                key=lambda k: kind_priority[k],
            )
            matched_results.append(
                MatchedCompanyResult(
                    query=query,
                    total_occurrences=len(reindexed),
                    pages=unique_pages,
                    occurrences=reindexed,
                    best_score=best_score,
                    primary_match_kind=primary_kind,
                )
            )
            total_occurrences += len(reindexed)
        else:
            unmatched.append(query)

    return ScanResult(
        matched=tuple(matched_results),
        unmatched=tuple(unmatched),
        total_queries=len(matched_results) + len(unmatched),
        total_occurrences=total_occurrences,
        mode=mode,
        fuzzy_threshold=fuzzy_threshold,
    )


def _rect_overlap_area(a: NormalizedRect, b: NormalizedRect) -> float:
    x_ov = min(a.x1, b.x1) - max(a.x0, b.x0)
    if x_ov <= 0.0:
        return 0.0
    y_ov = min(a.y1, b.y1) - max(a.y0, b.y0)
    if y_ov <= 0.0:
        return 0.0
    return x_ov * y_ov


def attach_table_pct_highlights(
    scan_result: ScanResult,
    table_rows: list | tuple,
) -> ScanResult:
    """Attach the row's allocation-% highlight box and percentage text to matched company occurrences."""
    if not table_rows or not scan_result.matched:
        return scan_result

    rows_by_page: dict[int, list] = {}
    for row in table_rows:
        if getattr(row, "pct_rects", ()) and getattr(row, "rects", ()):
            rows_by_page.setdefault(row.page_num, []).append(row)

    if not rows_by_page:
        return scan_result

    updated_companies: list[MatchedCompanyResult] = []
    for comp in scan_result.matched:
        updated_occs: list[MatchOccurrence] = []
        for occ in comp.occurrences:
            candidates = rows_by_page.get(occ.page_num, [])
            best_row = None
            best_area = 0.0
            for row in candidates:
                area = sum(
                    _rect_overlap_area(r_occ, r_row)
                    for r_occ in occ.rects
                    for r_row in row.rects
                )
                if area > best_area:
                    best_area = area
                    best_row = row

            if best_row is not None:
                updated_occs.append(
                    MatchOccurrence(
                        occurrence_id=occ.occurrence_id,
                        page_num=occ.page_num,
                        matched_text=occ.matched_text,
                        snippet=occ.snippet,
                        match_kind=occ.match_kind,
                        score=occ.score,
                        rects=occ.rects,
                        pct_rects=best_row.pct_rects,
                        pct_text=best_row.pct_text,
                    )
                )
            else:
                updated_occs.append(occ)

        updated_companies.append(
            MatchedCompanyResult(
                query=comp.query,
                total_occurrences=comp.total_occurrences,
                pages=comp.pages,
                occurrences=tuple(updated_occs),
                best_score=comp.best_score,
                primary_match_kind=comp.primary_match_kind,
            )
        )

    return ScanResult(
        matched=tuple(updated_companies),
        unmatched=scan_result.unmatched,
        total_queries=scan_result.total_queries,
        total_occurrences=scan_result.total_occurrences,
        mode=scan_result.mode,
        fuzzy_threshold=scan_result.fuzzy_threshold,
    )
