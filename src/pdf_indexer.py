"""PyMuPDF-based text layer indexing and page rendering (no OCR)."""

from __future__ import annotations

import base64
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

import fitz

from src.exceptions import NoTextLayerError
from src.pdf_loader import open_pdf_document


@dataclass(frozen=True)
class PageTextIndex:
    """Canonical searchable text stream and character-level PDF bounding boxes for one page."""

    page_num: int  # 1-indexed
    rect_x0: float
    rect_y0: float
    width: float
    height: float
    canonical_text: str
    char_bboxes: tuple[Optional[tuple[float, float, float, float]], ...]
    char_line_ids: tuple[Optional[tuple[int, int]], ...]
    non_whitespace_count: int


@dataclass(frozen=True)
class PdfDocumentIndex:
    """Extracted text layer index across all pages of a PDF."""

    total_pages: int
    total_non_whitespace_chars: int
    pages: tuple[PageTextIndex, ...]


@dataclass(frozen=True)
class RenderedPage:
    """Rendered raster image of a single PDF page for the interactive preview."""

    page_num: int
    width_px: int
    height_px: int
    png_base64: str


def _normalize_glyph(raw_char: str) -> str:
    """Normalize ligatures/NBSP/dash variants while keeping standard characters intact."""
    if not raw_char:
        return ""
    norm = unicodedata.normalize("NFKC", raw_char)
    # Normalize Unicode hyphen / non-breaking hyphen / minus to ASCII '-'
    return (
        norm.replace("\u2010", "-")
        .replace("\u2011", "-")
        .replace("\u2212", "-")
    )


def _extract_page_index(page: fitz.Page, page_num: int) -> PageTextIndex:
    rawdict = page.get_text("rawdict", flags=0)
    page_rect = page.rect

    chars: list[str] = []
    bboxes: list[Optional[tuple[float, float, float, float]]] = []
    line_ids: list[Optional[tuple[int, int]]] = []
    non_ws_count = 0

    for b_idx, block in enumerate(rawdict.get("blocks", [])):
        if block.get("type") != 0:
            continue

        block_lines = block.get("lines", [])
        if not block_lines:
            continue

        block_started = False
        for l_idx, line in enumerate(block_lines):
            # Collect normalized glyphs for this visual line
            raw_glyphs: list[tuple[str, tuple[float, float, float, float], float]] = []
            for span in line.get("spans", []):
                span_size = float(span.get("size") or 10.0)
                for ch_info in span.get("chars", []):
                    raw_c = ch_info.get("c", "")
                    bbox = ch_info.get("bbox")
                    if not raw_c or bbox is None:
                        continue
                    norm_c = _normalize_glyph(raw_c)
                    for sub_c in norm_c:
                        raw_glyphs.append((sub_c, tuple(float(v) for v in bbox), span_size))

            # Trim leading/trailing whitespace on the line
            start_i = 0
            end_i = len(raw_glyphs)
            while start_i < end_i and raw_glyphs[start_i][0].isspace():
                start_i += 1
            while end_i > start_i and raw_glyphs[end_i - 1][0].isspace():
                end_i -= 1
            if start_i >= end_i:
                continue

            trimmed = raw_glyphs[start_i:end_i]

            # Decide separator between previous line/block and this line
            if chars:
                if len(chars) >= 2 and chars[-1] == "-" and chars[-2].isalnum():
                    # Rejoin intra-word line-wrap hyphenation (e.g., SMALL- + CAP -> SMALL-CAP)
                    pass
                else:
                    sep = " " if block_started else "\n"
                    chars.append(sep)
                    bboxes.append(None)
                    line_ids.append(None)

            block_started = True
            line_dir = line.get("dir", (1.0, 0.0))
            is_ltr_horizontal = line_dir[0] > 0.5 and abs(line_dir[1]) < 0.5

            prev_x1: Optional[float] = None
            last_was_space = False

            for ch, bbox, span_size in trimmed:
                if ch.isspace():
                    if chars and not last_was_space:
                        chars.append(" ")
                        bboxes.append(None)
                        line_ids.append(None)
                        last_was_space = True
                    continue

                if (
                    is_ltr_horizontal
                    and prev_x1 is not None
                    and not last_was_space
                    and (bbox[0] - prev_x1) > max(1.5, span_size * 0.25)
                ):
                    chars.append(" ")
                    bboxes.append(None)
                    line_ids.append(None)

                chars.append(ch)
                bboxes.append(bbox)
                line_ids.append((b_idx, l_idx))
                non_ws_count += 1
                last_was_space = False
                if is_ltr_horizontal:
                    prev_x1 = bbox[2]

    return PageTextIndex(
        page_num=page_num,
        rect_x0=float(page_rect.x0),
        rect_y0=float(page_rect.y0),
        width=float(page_rect.width) if page_rect.width > 0 else 1.0,
        height=float(page_rect.height) if page_rect.height > 0 else 1.0,
        canonical_text="".join(chars),
        char_bboxes=tuple(bboxes),
        char_line_ids=tuple(line_ids),
        non_whitespace_count=non_ws_count,
    )


def extract_pdf_index(source: Union[Path, bytes]) -> PdfDocumentIndex:
    """Extract searchable text and character coordinates from all pages of a PDF (no OCR)."""
    doc = open_pdf_document(source)
    try:
        page_indices: list[PageTextIndex] = []
        total_non_ws = 0
        for idx in range(doc.page_count):
            page = doc[idx]
            p_index = _extract_page_index(page, page_num=idx + 1)
            page_indices.append(p_index)
            total_non_ws += p_index.non_whitespace_count

        if total_non_ws == 0:
            raise NoTextLayerError(
                "No searchable text layer was found in this PDF. "
                "The document appears to be image-only/scanned, and OCR is disabled."
            )

        return PdfDocumentIndex(
            total_pages=doc.page_count,
            total_non_whitespace_chars=total_non_ws,
            pages=tuple(page_indices),
        )
    finally:
        doc.close()


def render_pages_to_base64(
    source: Union[Path, bytes],
    page_numbers: list[int],
    dpi: int = 144,
) -> list[RenderedPage]:
    """Render selected 1-indexed PDF pages to crisp base64-encoded PNGs."""
    doc = open_pdf_document(source)
    try:
        rendered: list[RenderedPage] = []
        for page_num in page_numbers:
            if page_num < 1 or page_num > doc.page_count:
                continue
            page = doc[page_num - 1]
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            png_bytes = pix.tobytes("png")
            b64 = base64.b64encode(png_bytes).decode("ascii")
            rendered.append(
                RenderedPage(
                    page_num=page_num,
                    width_px=int(pix.width),
                    height_px=int(pix.height),
                    png_base64=b64,
                )
            )
        return rendered
    finally:
        doc.close()
