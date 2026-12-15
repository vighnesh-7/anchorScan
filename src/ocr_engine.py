"""Automatic OCR extraction for pictured/scanned PDFs (Apple Vision on macOS + RapidOCR fallback)."""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass
from typing import Optional

import fitz
import numpy as np

from src.exceptions import AnchorScanError

# Minimum non-whitespace native characters below which a page triggers OCR automatically.
_MIN_NATIVE_CHARS_FOR_TEXT_PAGE = 30
# If a page has a large raster image covering >= 45% of its area and sparse text (<150 chars, e.g. watermark), run OCR.
_DOMINANT_IMAGE_AREA_RATIO = 0.45
_SPARSE_TEXT_WITH_IMAGE_THRESHOLD = 150
_FULL_PAGE_SCAN_IMAGE_RATIO = 0.55
_FULL_PAGE_SCAN_TEXT_THRESHOLD = 450

_RAPIDOCR_SINGLETON = None


@dataclass(frozen=True)
class OcrWordBox:
    """Single recognized word (or character sequence) in PDF page point coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    conf: float


@dataclass(frozen=True)
class OcrLine:
    """Recognized text line fragment with word boxes in PDF page point coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    words: tuple[OcrWordBox, ...]
    char_boxes: Optional[tuple[tuple[float, float, float, float], ...]]
    conf: float


def _get_rapidocr():
    global _RAPIDOCR_SINGLETON
    if _RAPIDOCR_SINGLETON is None:
        from rapidocr_onnxruntime import RapidOCR

        _RAPIDOCR_SINGLETON = RapidOCR(use_cls=False, box_thresh=0.35)
    return _RAPIDOCR_SINGLETON


def page_needs_ocr(page: fitz.Page, native_non_ws_chars: int) -> bool:
    """Decide automatically whether a PDF page requires OCR based on native text & image content."""
    if native_non_ws_chars < _MIN_NATIVE_CHARS_FOR_TEXT_PAGE:
        # Truly empty pages (no images and no drawings) shouldn't waste OCR unless they contain images/drawings
        if page.get_images(full=False) or page.get_drawings():
            return True
        return False

    if native_non_ws_chars < _FULL_PAGE_SCAN_TEXT_THRESHOLD:
        page_area = max(float(page.rect.width * page.rect.height), 1.0)
        max_img_ratio = 0.0
        for img_info in page.get_image_info(xrefs=False):
            bbox = img_info.get("bbox")
            if not bbox:
                continue
            ix0 = max(float(page.rect.x0), float(bbox[0]))
            iy0 = max(float(page.rect.y0), float(bbox[1]))
            ix1 = min(float(page.rect.x1), float(bbox[2]))
            iy1 = min(float(page.rect.y1), float(bbox[3]))
            if ix1 > ix0 and iy1 > iy0:
                ratio = ((ix1 - ix0) * (iy1 - iy0)) / page_area
                max_img_ratio = max(max_img_ratio, ratio)
        if max_img_ratio >= _FULL_PAGE_SCAN_IMAGE_RATIO:
            return True
        if (
            max_img_ratio >= _DOMINANT_IMAGE_AREA_RATIO
            and native_non_ws_chars < _SPARSE_TEXT_WITH_IMAGE_THRESHOLD
        ):
            return True

    return False


def _split_vision_observation(
    line_text: str,
    word_boxes: list[OcrWordBox],
    line_height_pts: float,
) -> list[OcrLine]:
    """Split a Vision text line into separate table cells when large horizontal gaps exist."""
    if not word_boxes:
        return []

    gap_threshold = max(7.0, line_height_pts * 0.72)
    groups: list[list[OcrWordBox]] = [[word_boxes[0]]]
    for wb in word_boxes[1:]:
        prev = groups[-1][-1]
        if (wb.x0 - prev.x1) > gap_threshold:
            groups.append([wb])
        else:
            groups[-1].append(wb)

    result: list[OcrLine] = []
    for grp in groups:
        x0 = min(w.x0 for w in grp)
        y0 = min(w.y0 for w in grp)
        x1 = max(w.x1 for w in grp)
        y1 = max(w.y1 for w in grp)
        text = " ".join(w.text for w in grp)
        avg_conf = sum(w.conf for w in grp) / len(grp)
        result.append(
            OcrLine(
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                text=text,
                words=tuple(grp),
                char_boxes=None,
                conf=avg_conf,
            )
        )
    return result


def _run_apple_vision_ocr(
    png_bytes: bytes,
    rect_x0: float,
    rect_y0: float,
    page_w: float,
    page_h: float,
) -> Optional[list[OcrLine]]:
    """Run macOS Apple Vision OCR. Returns None if unavailable or disallowed by environment."""
    if sys.platform != "darwin":
        return None
    try:
        import Vision
        from Foundation import NSData, NSRange
    except ImportError:
        return None

    try:
        ns_data = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(False)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(ns_data, None)
        ok, _err = handler.performRequests_error_([req], None)
        if not ok:
            return None

        observations = req.results() or []
        lines: list[OcrLine] = []
        for obs in observations:
            cands = obs.topCandidates_(1)
            if not cands:
                continue
            cand = cands[0]
            raw_text = unicodedata.normalize("NFKC", str(cand.string())).strip()
            if not raw_text:
                continue
            conf = float(cand.confidence())
            obs_bb = obs.boundingBox()
            line_h_pts = float(obs_bb.size.height) * page_h

            word_boxes: list[OcrWordBox] = []
            for m in re.finditer(r"\S+", raw_text):
                rng = NSRange(m.start(), m.end() - m.start())
                box_obs, _berr = cand.boundingBoxForRange_error_(rng, None)
                bb = box_obs.boundingBox() if box_obs is not None else obs_bb
                wx0 = rect_x0 + float(bb.origin.x) * page_w
                wx1 = rect_x0 + float(bb.origin.x + bb.size.width) * page_w
                wy0 = rect_y0 + (1.0 - float(bb.origin.y + bb.size.height)) * page_h
                wy1 = rect_y0 + (1.0 - float(bb.origin.y)) * page_h
                word_boxes.append(
                    OcrWordBox(
                        x0=wx0,
                        y0=wy0,
                        x1=max(wx0 + 0.5, wx1),
                        y1=max(wy0 + 0.5, wy1),
                        text=m.group(0),
                        conf=conf,
                    )
                )

            if not word_boxes:
                continue
            lines.extend(_split_vision_observation(raw_text, word_boxes, line_h_pts))
        return lines
    except Exception:
        return None


def _quad_to_rect_pts(
    quad: list[list[float]],
    scale_x: float,
    scale_y: float,
    rect_x0: float,
    rect_y0: float,
) -> tuple[float, float, float, float]:
    xs = [pt[0] for pt in quad]
    ys = [pt[1] for pt in quad]
    return (
        rect_x0 + min(xs) * scale_x,
        rect_y0 + min(ys) * scale_y,
        rect_x0 + max(xs) * scale_x,
        rect_y0 + max(ys) * scale_y,
    )


def _run_rapidocr(
    pix: fitz.Pixmap,
    rect_x0: float,
    rect_y0: float,
    page_w: float,
    page_h: float,
) -> list[OcrLine]:
    """Cross-platform RapidOCR fallback returning lines with per-character bounding boxes."""
    ocr = _get_rapidocr()
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        img = img[:, :, :3]
    elif pix.n == 1:
        img = np.repeat(img, 3, axis=2)

    raw_res, _ = ocr(img, return_word_box=True)
    if not raw_res:
        return []

    scale_x = page_w / max(pix.width, 1)
    scale_y = page_h / max(pix.height, 1)

    lines: list[OcrLine] = []
    for item in raw_res:
        box_quad = item[0]
        raw_text = unicodedata.normalize("NFKC", str(item[1]))
        conf = float(item[2])
        raw_word_boxes = item[3] if len(item) > 3 and item[3] else None

        lx0, ly0, lx1, ly1 = _quad_to_rect_pts(box_quad, scale_x, scale_y, rect_x0, rect_y0)
        if not raw_text.strip():
            continue

        char_boxes_list: Optional[list[tuple[float, float, float, float]]] = None
        if raw_word_boxes and len(raw_word_boxes) == len(raw_text):
            char_boxes_list = [
                _quad_to_rect_pts(qb, scale_x, scale_y, rect_x0, rect_y0)
                for qb in raw_word_boxes
            ]

        words: list[OcrWordBox] = []
        for m in re.finditer(r"\S+", raw_text):
            ws, we = m.start(), m.end()
            if char_boxes_list is not None:
                sub = char_boxes_list[ws:we]
                wx0 = min(b[0] for b in sub)
                wy0 = min(b[1] for b in sub)
                wx1 = max(b[2] for b in sub)
                wy1 = max(b[3] for b in sub)
            else:
                frac0 = ws / max(len(raw_text), 1)
                frac1 = we / max(len(raw_text), 1)
                wx0 = lx0 + frac0 * (lx1 - lx0)
                wx1 = lx0 + frac1 * (lx1 - lx0)
                wy0, wy1 = ly0, ly1
            words.append(
                OcrWordBox(
                    x0=wx0,
                    y0=wy0,
                    x1=max(wx0 + 0.5, wx1),
                    y1=max(wy0 + 0.5, wy1),
                    text=m.group(0),
                    conf=conf,
                )
            )

        lines.append(
            OcrLine(
                x0=lx0,
                y0=ly0,
                x1=lx1,
                y1=ly1,
                text=raw_text.strip(),
                words=tuple(words),
                char_boxes=tuple(char_boxes_list) if char_boxes_list is not None else None,
                conf=conf,
            )
        )
    return lines


def _merge_continuation_bands(y_groups: list[list[OcrLine]]) -> list[list[OcrLine]]:
    """Absorb single-column continuation lines (wrapped table cells) into the preceding multi-column row."""
    if len(y_groups) <= 1:
        return y_groups

    def _x_cols(grp: list[OcrLine], gutter: float) -> list[tuple[float, float]]:
        xs = sorted(grp, key=lambda item: item.x0)
        cols: list[list[OcrLine]] = []
        cur_end = -1e9
        for it in xs:
            if not cols or it.x0 > cur_end + gutter:
                cols.append([it])
                cur_end = it.x1
            else:
                cols[-1].append(it)
                cur_end = max(cur_end, it.x1)
        return [(min(i.x0 for i in c), max(i.x1 for i in c)) for c in cols]

    all_heights = [max(it.y1 - it.y0, 2.0) for grp in y_groups for it in grp]
    median_h = sorted(all_heights)[len(all_heights) // 2]
    gutter = max(8.0, median_h * 0.85)
    max_wrap_gap = max(10.0, median_h * 1.15)

    merged: list[list[OcrLine]] = [list(y_groups[0])]
    for nxt in y_groups[1:]:
        prev = merged[-1]
        prev_cols = _x_cols(prev, gutter)
        nxt_cols = _x_cols(nxt, gutter)
        if len(prev_cols) >= 2 and len(nxt_cols) == 1:
            nx0, nx1 = nxt_cols[0]
            nxt_min_y0 = min(it.y0 for it in nxt)
            # Check if nxt starts aligned with column col_idx and stays to the left of the next column
            matched_col = None
            for col_idx, (cx0, cx1) in enumerate(prev_cols):
                next_col_x0 = prev_cols[col_idx + 1][0] if col_idx + 1 < len(prev_cols) else 1e9
                starts_in_col = (cx0 - 16.0) <= nx0 <= max(cx1, cx0 + 24.0)
                fits_before_next_col = nx1 <= (next_col_x0 - 4.0) if col_idx + 1 < len(prev_cols) else nx1 <= (cx1 + 80.0)
                if starts_in_col and fits_before_next_col:
                    matched_col = (col_idx, cx0, cx1)
                    break
            if matched_col is not None:
                col_idx, cx0, cx1 = matched_col
                col_items = [it for it in prev if it.x0 >= cx0 - 16.0 and it.x1 <= cx1 + 24.0]
                col_max_y1 = max(it.y1 for it in col_items) if col_items else max(it.y1 for it in prev)
                nxt_text = " ".join(it.text for it in nxt).strip()
                looks_like_new_row_anchor = bool(
                    re.match(r"^(?:\d{1,3}[A-Za-z]?\.?|total\.?)$", nxt_text, re.IGNORECASE)
                )
                is_narrow_serial_col = col_idx == 0 and len(prev_cols) >= 3 and (cx1 - cx0) <= 32.0
                if (
                    not looks_like_new_row_anchor
                    and not is_narrow_serial_col
                    and (nxt_min_y0 - col_max_y1) <= max_wrap_gap
                ):
                    prev.extend(nxt)
                    continue
        merged.append(list(nxt))
    return merged


def _xy_cut_sort(lines: list[OcrLine], depth: int = 0) -> list[OcrLine]:
    """Order OCR line fragments using recursive XY-Cut so multi-line table cells stay contiguous."""
    if len(lines) <= 1 or depth > 12:
        return sorted(lines, key=lambda item: (round(item.y0 / 4.0), item.x0))

    # 1. Try horizontal cuts (disjoint vertical row bands)
    by_y = sorted(lines, key=lambda item: (item.y0, item.x0))
    y_groups: list[list[OcrLine]] = []
    cur_y_end = -1e9
    for item in by_y:
        h = max(item.y1 - item.y0, 2.0)
        # Shrink interval around vertical glyph core so generous OCR line padding doesn't merge tight rows
        eff_y0 = item.y0 + 0.22 * h
        eff_y1 = item.y1 - 0.22 * h
        if eff_y1 < eff_y0:
            eff_y0, eff_y1 = item.y0, item.y1
        if not y_groups or eff_y0 > cur_y_end:
            y_groups.append([item])
            cur_y_end = eff_y1
        else:
            y_groups[-1].append(item)
            cur_y_end = max(cur_y_end, eff_y1)

    if len(y_groups) > 1:
        y_groups = _merge_continuation_bands(y_groups)

    if len(y_groups) > 1:
        ordered: list[OcrLine] = []
        for grp in y_groups:
            ordered.extend(_xy_cut_sort(grp, depth + 1))
        return ordered

    # 2. Try vertical cuts (disjoint horizontal columns inside a row or 2-col header)
    median_h = sorted((item.y1 - item.y0) for item in lines)[len(lines) // 2]
    gutter = max(8.0, median_h * 0.85)
    by_x = sorted(lines, key=lambda item: (item.x0, item.y0))
    x_groups: list[list[OcrLine]] = []
    cur_x_end = -1e9
    for item in by_x:
        if not x_groups or item.x0 > (cur_x_end + gutter):
            x_groups.append([item])
            cur_x_end = item.x1
        else:
            x_groups[-1].append(item)
            cur_x_end = max(cur_x_end, item.x1)

    if len(x_groups) > 1:
        ordered = []
        for grp in x_groups:
            ordered.extend(_xy_cut_sort(grp, depth + 1))
        return ordered

    return sorted(lines, key=lambda item: (round(item.y0 / 4.0), item.x0))


def run_ocr_on_page(
    page: fitz.Page,
    dpi: int = 220,
) -> tuple[list[OcrLine], str]:
    """Render a PDF page to an image and extract layout-ordered OCR lines."""
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    rect = page.rect
    page_w = float(rect.width) if rect.width > 0 else 1.0
    page_h = float(rect.height) if rect.height > 0 else 1.0

    # Primary: cross-platform RapidOCR (high table-cell recall with exact per-character boxes).
    try:
        rapid_lines = _run_rapidocr(
            pix=pix,
            rect_x0=float(rect.x0),
            rect_y0=float(rect.y0),
            page_w=page_w,
            page_h=page_h,
        )
        return _xy_cut_sort(rapid_lines), "rapidocr"
    except ImportError:
        pass
    except Exception as exc:
        vision_lines = _run_apple_vision_ocr(
            png_bytes=pix.tobytes("png"),
            rect_x0=float(rect.x0),
            rect_y0=float(rect.y0),
            page_w=page_w,
            page_h=page_h,
        )
        if vision_lines is not None:
            return _xy_cut_sort(vision_lines), "apple_vision"
        raise AnchorScanError(f"OCR processing failed on page {page.number + 1}: {exc}") from exc

    vision_lines = _run_apple_vision_ocr(
        png_bytes=pix.tobytes("png"),
        rect_x0=float(rect.x0),
        rect_y0=float(rect.y0),
        page_w=page_w,
        page_h=page_h,
    )
    if vision_lines is not None:
        return _xy_cut_sort(vision_lines), "apple_vision"

    raise AnchorScanError(
        f"No OCR engine is available to process pictured page {page.number + 1}. "
        "Please install rapidocr-onnxruntime."
    )
