"""Table extraction and Top-5 allocation-% analysis across the 3 IPO anchor allocation tables."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from src.matcher import MatchOccurrence, MatchedCompanyResult, NormalizedRect
from src.pdf_indexer import PageTextIndex, PageWord, PdfDocumentIndex

_TABLE_TITLES: dict[int, str] = {
    1: "Table 1: Anchor Investors",
    2: "Table 2: Mutual Fund Schemes",
    3: "Table 3: Life Insurance Companies / Pension Funds",
}

_PCT_RE = re.compile(r"^(\d{1,3}(?:[.,]\d{1,2})?)\s*%$")
_SR_RE = re.compile(r"^\d{1,3}[A-Za-z]?\.?$")
_SHARES_RE = re.compile(r"^[\d,.]+$")
_TOTAL_RE = re.compile(r"^total\.?$", re.IGNORECASE)


@dataclass(frozen=True)
class _CellFragment:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    words: tuple[PageWord, ...]

    @property
    def y_center(self) -> float:
        return (self.y0 + self.y1) * 0.5

    @property
    def x_center(self) -> float:
        return (self.x0 + self.x1) * 0.5


@dataclass(frozen=True)
class TableRowEntry:
    """Single parsed row from one of the 3 anchor allocation tables."""

    table_index: int
    table_title: str
    page_num: int
    serial_no: str
    company_name: str
    shares_text: str
    pct_value: float
    pct_text: str
    rects: tuple[NormalizedRect, ...]
    pct_rects: tuple[NormalizedRect, ...] = ()


@dataclass(frozen=True)
class RankedTableEntry:
    """A top-ranked company row inside a table (preserving competition rank on ties)."""

    rank: int
    entry: TableRowEntry


@dataclass(frozen=True)
class TableTopResult:
    """Top-5 (including all ties at rank 5) results for one detected table."""

    table_index: int
    table_title: str
    total_rows: int
    cutoff_pct: float
    top_entries: tuple[RankedTableEntry, ...]


@dataclass(frozen=True)
class TopAllocationAnalysis:
    """Top-5 allocation analysis across all detected tables in the document."""

    tables: tuple[TableTopResult, ...]
    all_rows: tuple[TableRowEntry, ...] = ()


@dataclass
class _ActiveTableState:
    table_index: int
    name_x0: float
    name_x1: float
    pct_x0: float
    pct_x1: float
    closed: bool = False


def _build_cell_fragments(words: tuple[PageWord, ...]) -> list[_CellFragment]:
    """Group horizontally close, vertically aligned words into cell-level fragments."""
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: (round(w.y0, 3), w.x0))
    # First form vertical line clusters; never merge words that overlap horizontally (stacked lines).
    row_clusters: list[list[PageWord]] = []
    for w in sorted_words:
        wy_c = (w.y0 + w.y1) * 0.5
        wh = max(w.y1 - w.y0, 0.002)
        placed = False
        for cluster in reversed(row_clusters[-8:]):
            cy_c = sum((cw.y0 + cw.y1) * 0.5 for cw in cluster) / len(cluster)
            ch = sum(max(cw.y1 - cw.y0, 0.002) for cw in cluster) / len(cluster)
            # Check vertical alignment using strict center distance or >=45% vertical overlap
            v_overlap = min(w.y1, max(cw.y1 for cw in cluster)) - max(w.y0, min(cw.y0 for cw in cluster))
            vert_aligned = abs(wy_c - cy_c) <= 0.006 or v_overlap >= 0.45 * min(wh, ch)
            if not vert_aligned:
                continue
            # Two words on the same horizontal line should not overlap in X
            x_overlaps = any(
                (min(w.x1, cw.x1) - max(w.x0, cw.x0)) > 0.005
                for cw in cluster
            )
            if not x_overlaps:
                cluster.append(w)
                placed = True
                break
        if not placed:
            row_clusters.append([w])

    fragments: list[_CellFragment] = []
    for cluster in row_clusters:
        cluster.sort(key=lambda w: w.x0)
        cur_grp: list[PageWord] = [cluster[0]]
        for w in cluster[1:]:
            prev = cur_grp[-1]
            gap = w.x0 - prev.x1
            # Keep words in the same cell together; split across table column gutters or numeric/% boundaries
            is_pct_split = _parse_pct_value(w.text) is not None and _is_shares_token(prev.text)
            if gap > 0.011 or is_pct_split:
                fragments.append(_merge_words_to_fragment(cur_grp))
                cur_grp = [w]
            else:
                cur_grp.append(w)
        fragments.append(_merge_words_to_fragment(cur_grp))

    fragments.sort(key=lambda f: (f.y0, f.x0))
    return fragments


def _merge_words_to_fragment(words: list[PageWord]) -> _CellFragment:
    return _CellFragment(
        x0=min(w.x0 for w in words),
        y0=min(w.y0 for w in words),
        x1=max(w.x1 for w in words),
        y1=max(w.y1 for w in words),
        text=" ".join(w.text for w in words),
        words=tuple(words),
    )


def _group_fragments_into_bands(
    fragments: list[_CellFragment], y_tol: float = 0.010
) -> list[list[_CellFragment]]:
    bands: list[list[_CellFragment]] = []
    for frag in sorted(fragments, key=lambda f: (f.y_center, f.x0)):
        if bands:
            band_y = sum(f.y_center for f in bands[-1]) / len(bands[-1])
            if abs(frag.y_center - band_y) <= y_tol:
                bands[-1].append(frag)
                continue
        bands.append([frag])
    for band in bands:
        band.sort(key=lambda f: f.x0)
    return bands


def _parse_pct_value(text: str) -> Optional[float]:
    cleaned = text.strip().replace(",", ".")
    m = _PCT_RE.match(cleaned)
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    if 0.0 <= val <= 100.0:
        return round(val, 4)
    return None


def _is_shares_token(text: str) -> bool:
    t = text.strip()
    if not _SHARES_RE.match(t):
        return False
    digits = sum(1 for c in t if c.isdigit())
    return digits >= 3 and ("." in t or "," in t or digits >= 4)


def _classify_header_text(header_text: str, pending_hint: Optional[int]) -> Optional[int]:
    low = header_text.lower()
    compact = low.replace(" ", "")
    if "mutual" in compact or "scheme" in compact:
        return 2
    if "lifeinsurance" in compact or "pension" in compact:
        return 3
    if "anchorinvestor" in compact:
        return 1
    if pending_hint is not None:
        return pending_hint
    return None


def _detect_narrative_hint(band_text: str) -> Optional[int]:
    compact = band_text.lower().replace(" ", "")
    if "lifeinsurance" in compact and ("allocated" in compact or "details" in compact or "pension" in compact):
        return 3
    if "pensionfund" in compact and ("allocated" in compact or "details" in compact):
        return 3
    if ("mutualfund" in compact or "scheme-wise" in compact or "schemewise" in compact) and (
        "allocated" in compact or "detail" in compact or "appliedthrough" in compact
    ):
        return 2
    if "anchorinvestor" in compact and "followingmanner" in compact:
        return 1
    return None


def _find_table_headers_and_totals(
    fragments: list[_CellFragment],
) -> tuple[list[tuple[float, float, Optional[int], Optional[tuple[float, float]]]], list[float], Optional[int]]:
    """Locate header y-spans (y0, y1, table_idx, name_col_x) and Total row y0s on a page."""
    bands = _group_fragments_into_bands(fragments, y_tol=0.011)
    headers: list[tuple[float, float, Optional[int], Optional[tuple[float, float]]]] = []
    totals: list[float] = []
    pending_hint: Optional[int] = None
    last_hint: Optional[int] = None

    i = 0
    while i < len(bands):
        band = bands[i]
        band_text = " ".join(f.text for f in band)
        low_band = band_text.lower()
        compact_band = low_band.replace(" ", "")

        hint = _detect_narrative_hint(band_text)
        if hint is not None:
            pending_hint = hint
            last_hint = hint

        # Check for table header start ("S. No." / "Sr." / "Name of ..." + equity/shares/price)
        # Must run BEFORE Total detection because column headers often include "Total amount ...".
        is_hdr_start = (
            "name of" in low_band
            or "nameof" in compact_band
            or (
                ("sr." in compact_band or "s.no" in compact_band or "sno" in compact_band)
                and any(k in compact_band for k in ("name", "equity", "shares", "bid", "amount"))
            )
        )
        if is_hdr_start:
            # Consume multi-line wrapped header block until first data row or max vertical span
            hdr_y0 = min(f.y0 for f in band)
            hdr_y1 = max(f.y1 for f in band)
            hdr_frags = list(band)
            name_frag = next(
                (f for f in band if "name of" in f.text.lower() or "nameof" in f.text.lower().replace(" ", "")),
                None,
            )
            j = i + 1
            while j < len(bands):
                nxt = bands[j]
                nxt_y0 = min(f.y0 for f in nxt)
                if (nxt_y0 - hdr_y1) > 0.025 or (nxt_y0 - hdr_y0) > 0.22:
                    break
                # Stop if next band looks like a data row (starts with serial or contains %)
                nxt_has_pct = any(_parse_pct_value(f.text) is not None for f in nxt)
                nxt_has_sr = any(_SR_RE.match(f.text.strip()) for f in nxt if f.x0 < 0.18)
                if nxt_has_pct or nxt_has_sr:
                    break
                hdr_frags.extend(nxt)
                hdr_y1 = max(hdr_y1, max(f.y1 for f in nxt))
                j += 1

            combined_hdr = " ".join(f.text for f in hdr_frags)
            combined_compact = combined_hdr.lower().replace(" ", "")
            if any(k in combined_compact for k in ("equity", "shares", "allocation", "portion", "bid")):
                t_idx = _classify_header_text(combined_hdr, pending_hint)
                name_x = (name_frag.x0, name_frag.x1) if name_frag else None
                headers.append((hdr_y0, hdr_y1, t_idx, name_x))
                pending_hint = None
                i = j
                continue

        # Check for Total row (only standalone summary row with numeric/% values, never a header)
        has_total_word = any(_TOTAL_RE.match(f.text.strip()) for f in band)
        has_pct = any(_parse_pct_value(f.text) is not None for f in band)
        has_shares = any(_is_shares_token(f.text) for f in band)
        looks_like_hdr_text = any(
            k in compact_band for k in ("amount", "equity", "shares", "bidprice", "nameof")
        )
        if has_total_word and not looks_like_hdr_text and (has_pct or has_shares):
            totals.append(min(f.y0 for f in band))
            i += 1
            continue

        i += 1

    return headers, totals, last_hint


def _join_name_fragments(frags: list[_CellFragment]) -> str:
    ordered = sorted(frags, key=lambda f: (round(f.y0, 3), f.x0))
    parts: list[str] = []
    for frag in ordered:
        t = " ".join(frag.text.split())
        if not t:
            continue
        if parts and parts[-1].endswith("-") and len(parts[-1]) >= 2 and parts[-1][-2].isalnum():
            parts[-1] = parts[-1] + t
        else:
            parts.append(t)
    return " ".join(parts)


def _extract_rows_from_region(
    fragments: list[_CellFragment],
    page_num: int,
    table_state: _ActiveTableState,
    region_y0: float,
    region_y1: float,
    header_name_x: Optional[tuple[float, float]],
) -> list[TableRowEntry]:
    region_frags = [
        f
        for f in fragments
        if f.y_center >= region_y0 and f.y_center <= region_y1
    ]
    if not region_frags:
        return []

    # 1. Locate % cells inside the middle-right allocation % column
    pct_candidates = [
        f
        for f in region_frags
        if _parse_pct_value(f.text) is not None and 0.45 <= f.x_center <= 0.85
    ]
    if not pct_candidates:
        return []

    # Determine dominant pct column x-band to exclude stray percentages elsewhere
    xs_sorted = sorted(f.x_center for f in pct_candidates)
    med_pct_x = xs_sorted[len(xs_sorted) // 2]
    pct_frags = sorted(
        [f for f in pct_candidates if abs(f.x_center - med_pct_x) <= 0.06],
        key=lambda f: f.y_center,
    )
    if not pct_frags:
        return []

    pct_x0 = min(f.x0 for f in pct_frags)
    pct_x1 = max(f.x1 for f in pct_frags)
    table_state.pct_x0 = pct_x0
    table_state.pct_x1 = pct_x1

    # 2. Locate shares column (just left of pct_col) and serial column (far left)
    shares_frags = [
        f
        for f in region_frags
        if _is_shares_token(f.text) and (pct_x0 - 0.16) <= f.x0 <= (pct_x0 + 0.01)
    ]
    sr_frags = [
        f
        for f in region_frags
        if _SR_RE.match(f.text.strip()) and f.x0 < 0.19
    ]

    if shares_frags:
        shares_x0 = sorted(f.x0 for f in shares_frags)[max(0, len(shares_frags) // 10)]
    else:
        shares_x0 = max(0.45, pct_x0 - 0.10)

    if sr_frags:
        sr_x1 = sorted(f.x1 for f in sr_frags)[len(sr_frags) - 1]
    elif header_name_x is not None:
        sr_x1 = max(0.11, header_name_x[0] - 0.015)
    else:
        sr_x1 = table_state.name_x0

    name_x0 = max(sr_x1 + 0.004, table_state.name_x0 if not sr_frags else sr_x1 + 0.004)
    if header_name_x is not None:
        name_x0 = min(name_x0, header_name_x[0] - 0.01)
    name_x1 = shares_x0 - 0.005
    if name_x1 <= name_x0 + 0.08:
        name_x0 = table_state.name_x0
        name_x1 = max(name_x0 + 0.25, table_state.name_x1)
    else:
        table_state.name_x0 = name_x0
        table_state.name_x1 = name_x1

    # 3. Pair each pct_frag with its serial number and shares token
    used_sr: set[int] = set()
    paired_sr: list[Optional[_CellFragment]] = []
    for idx_p, pf in enumerate(pct_frags):
        next_y = pct_frags[idx_p + 1].y0 if idx_p + 1 < len(pct_frags) else region_y1
        best_sr_idx: Optional[int] = None
        best_dist = 1e9
        for idx_s, sf in enumerate(sr_frags):
            if idx_s in used_sr:
                continue
            if sf.y_center >= next_y - 0.003:
                continue
            dist = abs(sf.y_center - pf.y_center)
            if dist <= 0.038 and dist < best_dist:
                best_dist = dist
                best_sr_idx = idx_s
        if best_sr_idx is not None:
            used_sr.add(best_sr_idx)
            paired_sr.append(sr_frags[best_sr_idx])
        else:
            paired_sr.append(None)

    # 4. Compute vertical row boundaries [row_top[k], row_bot[k]]
    n_rows = len(pct_frags)
    row_tops: list[float] = []
    for k in range(n_rows):
        if k == 0:
            row_tops.append(region_y0)
        else:
            sf = paired_sr[k]
            pf = pct_frags[k]
            prev_pf = pct_frags[k - 1]
            if sf is not None and sf.y0 <= pf.y0 + 0.005:
                row_tops.append(sf.y0 - 0.004)
            else:
                row_tops.append((prev_pf.y1 + pf.y0) * 0.5)

    row_bots: list[float] = []
    for k in range(n_rows):
        if k < n_rows - 1:
            row_bots.append(row_tops[k + 1])
        else:
            last_anchor = max(
                pct_frags[-1].y1,
                paired_sr[-1].y1 if paired_sr[-1] is not None else 0.0,
            )
            row_bots.append(min(region_y1, last_anchor + 0.045))

    # 5. Collect name fragments in the name column and map them into rows
    name_frags = [
        f
        for f in region_frags
        if f.x0 >= (name_x0 - 0.025)
        and f.x1 <= (name_x1 + 0.025)
        and f.x_center < shares_x0
        and not _SR_RE.match(f.text.strip())
        and not _TOTAL_RE.match(f.text.strip())
    ]

    entries: list[TableRowEntry] = []
    for k in range(n_rows):
        r_top = row_tops[k]
        r_bot = row_bots[k]
        row_name_frags = [
            f for f in name_frags if r_top <= f.y_center < r_bot
        ]
        company_name = _join_name_fragments(row_name_frags)
        if not company_name:
            continue

        pf = pct_frags[k]
        pct_val = _parse_pct_value(pf.text)
        if pct_val is None:
            continue

        # Find matching shares token on this row
        row_shares = [
            sf
            for sf in shares_frags
            if r_top <= sf.y_center < r_bot and abs(sf.y_center - pf.y_center) <= 0.028
        ]
        if not row_shares and shares_frags:
            nearest_sh = min(shares_frags, key=lambda sf: abs(sf.y_center - pf.y_center))
            if abs(nearest_sh.y_center - pf.y_center) <= 0.022:
                row_shares = [nearest_sh]
        shares_text = row_shares[0].text.strip() if row_shares else ""

        serial_no = paired_sr[k].text.strip().rstrip(".") if paired_sr[k] is not None else ""
        rects = tuple(
            NormalizedRect(
                x0=max(0.0, f.x0 - 0.002),
                y0=max(0.0, f.y0 - 0.0015),
                x1=min(1.0, f.x1 + 0.002),
                y1=min(1.0, f.y1 + 0.0015),
            )
            for f in sorted(row_name_frags, key=lambda fr: (fr.y0, fr.x0))
        )
        pct_rects = (
            NormalizedRect(
                x0=max(0.0, pf.x0 - 0.0025),
                y0=max(0.0, pf.y0 - 0.0015),
                x1=min(1.0, pf.x1 + 0.0025),
                y1=min(1.0, pf.y1 + 0.0015),
            ),
        )

        entries.append(
            TableRowEntry(
                table_index=table_state.table_index,
                table_title=_TABLE_TITLES.get(
                    table_state.table_index, f"Table {table_state.table_index}"
                ),
                page_num=page_num,
                serial_no=serial_no,
                company_name=company_name,
                shares_text=shares_text,
                pct_value=pct_val,
                pct_text=f"{pct_val:.2f}%",
                rects=rects,
                pct_rects=pct_rects,
            )
        )

    return entries


def _reconcile_table_percentages(rows: list[TableRowEntry]) -> list[TableRowEntry]:
    """Cross-check OCR percentages against shares-per-percent median to fix decimal-dot OCR errors."""
    parsed_shares: list[Optional[int]] = []
    ratios: list[float] = []
    for row in rows:
        digits_only = re.sub(r"[^\d]", "", row.shares_text)
        if digits_only:
            sh_int = int(digits_only)
            parsed_shares.append(sh_int)
            if sh_int > 0 and row.pct_value > 0:
                ratios.append(sh_int / row.pct_value)
        else:
            parsed_shares.append(None)

    if len(ratios) < 3:
        return rows

    med_ratio = sorted(ratios)[len(ratios) // 2]
    if med_ratio <= 0:
        return rows

    fixed: list[TableRowEntry] = []
    for row, sh_int in zip(rows, parsed_shares):
        if sh_int is not None and sh_int > 0:
            expected_pct = round(sh_int / med_ratio, 2)
            if abs(row.pct_value - expected_pct) > max(0.35, 0.25 * expected_pct):
                fixed.append(
                    TableRowEntry(
                        table_index=row.table_index,
                        table_title=row.table_title,
                        page_num=row.page_num,
                        serial_no=row.serial_no,
                        company_name=row.company_name,
                        shares_text=row.shares_text,
                        pct_value=expected_pct,
                        pct_text=f"{expected_pct:.2f}%",
                        rects=row.rects,
                        pct_rects=row.pct_rects,
                    )
                )
                continue
        fixed.append(row)
    return fixed


def extract_top_allocations(doc_index: PdfDocumentIndex) -> TopAllocationAnalysis:
    """Extract the 3 IPO anchor allocation tables and compute Top-5 (with ties) per table."""
    rows_by_table: dict[int, list[TableRowEntry]] = {}
    active_state: Optional[_ActiveTableState] = None
    next_expected_table = 1
    pending_table_hint: Optional[int] = None

    for page in doc_index.pages:
        fragments = _build_cell_fragments(page.words)
        if not fragments:
            continue

        headers, totals, last_hint = _find_table_headers_and_totals(fragments)

        # Build sequential vertical segments on this page separated by headers & totals
        events: list[tuple[float, str, object]] = []
        for h_y0, h_y1, t_idx, name_x in headers:
            events.append((h_y0, "header", (h_y1, t_idx, name_x)))
        for tot_y0 in totals:
            events.append((tot_y0, "total", None))
        events.sort(key=lambda ev: ev[0])

        cursor_y = 0.0
        for ev_y0, ev_kind, ev_payload in events:
            if ev_kind == "total":
                if active_state is not None and not active_state.closed:
                    region_rows = _extract_rows_from_region(
                        fragments=fragments,
                        page_num=page.page_num,
                        table_state=active_state,
                        region_y0=cursor_y,
                        region_y1=ev_y0 - 0.002,
                        header_name_x=None,
                    )
                    rows_by_table.setdefault(active_state.table_index, []).extend(region_rows)
                    active_state.closed = True
                    next_expected_table = max(next_expected_table, active_state.table_index + 1)
                active_state = None
                cursor_y = ev_y0 + 0.005
            elif ev_kind == "header":
                h_y1, detected_idx, name_x = ev_payload  # type: ignore[misc]
                # Extract any rows above this header if continuing from previous page
                if active_state is not None and not active_state.closed and ev_y0 > cursor_y + 0.02:
                    pre_rows = _extract_rows_from_region(
                        fragments=fragments,
                        page_num=page.page_num,
                        table_state=active_state,
                        region_y0=cursor_y,
                        region_y1=ev_y0 - 0.002,
                        header_name_x=None,
                    )
                    rows_by_table.setdefault(active_state.table_index, []).extend(pre_rows)

                resolved_idx = detected_idx
                if resolved_idx is None:
                    if active_state is not None and not active_state.closed:
                        resolved_idx = active_state.table_index
                    elif pending_table_hint is not None:
                        resolved_idx = pending_table_hint
                    else:
                        resolved_idx = min(next_expected_table, 3)

                if active_state is not None and not active_state.closed and active_state.table_index == resolved_idx:
                    # Continuation header of the same table (e.g., Page 2 / Page 3 repeated header)
                    pass
                else:
                    default_x0 = name_x[0] - 0.01 if name_x else 0.14
                    default_x1 = max(default_x0 + 0.25, 0.49)
                    active_state = _ActiveTableState(
                        table_index=resolved_idx,
                        name_x0=default_x0,
                        name_x1=default_x1,
                        pct_x0=0.56,
                        pct_x1=0.66,
                    )
                    next_expected_table = max(next_expected_table, resolved_idx + 1)

                pending_table_hint = None
                cursor_y = h_y1 + 0.002

        # Remainder of page after last event
        if active_state is not None and not active_state.closed:
            rem_rows = _extract_rows_from_region(
                fragments=fragments,
                page_num=page.page_num,
                table_state=active_state,
                region_y0=cursor_y,
                region_y1=0.96,
                header_name_x=None,
            )
            rows_by_table.setdefault(active_state.table_index, []).extend(rem_rows)

        if last_hint is not None:
            pending_table_hint = last_hint

    # Compute Top-5 (including all ties at rank 5) for each table
    table_results: list[TableTopResult] = []
    all_rows_out: list[TableRowEntry] = []
    for t_idx in sorted(rows_by_table.keys()):
        raw_rows = _reconcile_table_percentages(rows_by_table[t_idx])
        if not raw_rows:
            continue
        all_rows_out.extend(raw_rows)
        sorted_rows = sorted(raw_rows, key=lambda r: -r.pct_value)
        cutoff_pct = sorted_rows[min(4, len(sorted_rows) - 1)].pct_value
        qualifying = [r for r in sorted_rows if r.pct_value >= (cutoff_pct - 1e-6)]

        ranked: list[RankedTableEntry] = []
        current_rank = 1
        prev_pct: Optional[float] = None
        for idx_q, row in enumerate(qualifying):
            if prev_pct is not None and abs(row.pct_value - prev_pct) > 1e-6:
                current_rank = idx_q + 1
            ranked.append(RankedTableEntry(rank=current_rank, entry=row))
            prev_pct = row.pct_value

        table_results.append(
            TableTopResult(
                table_index=t_idx,
                table_title=_TABLE_TITLES.get(t_idx, f"Table {t_idx}"),
                total_rows=len(raw_rows),
                cutoff_pct=cutoff_pct,
                top_entries=tuple(ranked),
            )
        )

    return TopAllocationAnalysis(tables=tuple(table_results), all_rows=tuple(all_rows_out))


def top_entries_to_highlight_target(
    label: str,
    entries: list[RankedTableEntry] | tuple[RankedTableEntry, ...],
) -> Optional[MatchedCompanyResult]:
    """Convert one or more Top-5 table entries into a MatchedCompanyResult for PDF highlighting."""
    valid = [item for item in entries if item.entry.rects]
    if not valid:
        return None

    sorted_items = sorted(
        valid,
        key=lambda item: (
            item.entry.page_num,
            item.entry.rects[0].y0,
            item.entry.rects[0].x0,
        ),
    )
    occurrences = tuple(
        MatchOccurrence(
            occurrence_id=i,
            page_num=item.entry.page_num,
            matched_text=item.entry.company_name,
            snippet=f"{item.entry.table_title} | Rank #{item.rank} | {item.entry.pct_text}",
            match_kind="exact",
            score=100.0,
            rects=item.entry.rects,
            pct_rects=item.entry.pct_rects,
            pct_text=item.entry.pct_text,
        )
        for i, item in enumerate(sorted_items)
    )
    pages = tuple(sorted({occ.page_num for occ in occurrences}))
    return MatchedCompanyResult(
        query=label,
        total_occurrences=len(occurrences),
        pages=pages,
        occurrences=occurrences,
        best_score=100.0,
        primary_match_kind="exact",
    )
