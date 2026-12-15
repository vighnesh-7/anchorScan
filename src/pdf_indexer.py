"""PyMuPDF text layer extraction with automatic per-page OCR fallback and page rendering."""

from __future__ import annotations

import base64
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Optional, Union

import fitz

from src.exceptions import NoTextLayerError
from src.ocr_engine import OcrLine, page_needs_ocr, run_ocr_on_page
from src.pdf_loader import open_pdf_document

ExtractionSource = Literal["native", "ocr"]

# Common Cyrillic/Greek lookalike characters produced by fonts or OCR on uppercase Latin text
_HOMOGLYPH_MAP = str.maketrans(
    {
        "\u0410": "A",  # Cyrillic А
        "\u0412": "B",  # Cyrillic В
        "\u0415": "E",  # Cyrillic Е
        "\u041a": "K",  # Cyrillic К
        "\u041c": "M",  # Cyrillic М
        "\u041d": "H",  # Cyrillic Н
        "\u041e": "O",  # Cyrillic О
        "\u0420": "P",  # Cyrillic Р
        "\u0421": "C",  # Cyrillic С
        "\u0422": "T",  # Cyrillic Т
        "\u0425": "X",  # Cyrillic Х
        "\u0430": "a",
        "\u0435": "e",
        "\u043e": "o",
        "\u0440": "p",
        "\u0441": "c",
        "\u0445": "x",
        "\u2010": "-",
        "\u2011": "-",
        "\u2212": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)


@dataclass(frozen=True)
class PageWord:
    """Single word token in [0.0, 1.0] page-normalized top-left coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float
    text: str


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
    words: tuple[PageWord, ...] = ()
    extraction_source: ExtractionSource = "native"
    ocr_backend: Optional[str] = None


@dataclass(frozen=True)
class PdfDocumentIndex:
    """Extracted text layer + automatic OCR index across all pages of a PDF."""

    total_pages: int
    total_non_whitespace_chars: int
    pages: tuple[PageTextIndex, ...]
    native_pages_count: int = 0
    ocr_pages_count: int = 0
    ocr_backends: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderedPage:
    """Rendered raster image of a single PDF page for the interactive preview."""

    page_num: int
    width_px: int
    height_px: int
    png_base64: str


def normalize_text_glyphs(text: str) -> str:
    """Normalize Unicode ligatures, NBSP, smart quotes, dashes, and Cyrillic homoglyphs."""
    if not text:
        return ""
    return unicodedata.normalize("NFKC", text).translate(_HOMOGLYPH_MAP)


def _normalize_bbox(
    bbox: tuple[float, float, float, float],
    rect_x0: float,
    rect_y0: float,
    width: float,
    height: float,
) -> tuple[float, float, float, float]:
    return (
        max(0.0, min(1.0, (bbox[0] - rect_x0) / width)),
        max(0.0, min(1.0, (bbox[1] - rect_y0) / height)),
        max(0.0, min(1.0, (bbox[2] - rect_x0) / width)),
        max(0.0, min(1.0, (bbox[3] - rect_y0) / height)),
    )


def _extract_native_page_index(page: fitz.Page, page_num: int) -> PageTextIndex:
    rawdict = page.get_text("rawdict", flags=0)
    page_rect = page.rect
    rect_x0 = float(page_rect.x0)
    rect_y0 = float(page_rect.y0)
    width = float(page_rect.width) if page_rect.width > 0 else 1.0
    height = float(page_rect.height) if page_rect.height > 0 else 1.0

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
            raw_glyphs: list[tuple[str, tuple[float, float, float, float], float]] = []
            for span in line.get("spans", []):
                span_size = float(span.get("size") or 10.0)
                for ch_info in span.get("chars", []):
                    raw_c = ch_info.get("c", "")
                    bbox = ch_info.get("bbox")
                    if not raw_c or bbox is None:
                        continue
                    norm_c = normalize_text_glyphs(raw_c)
                    for sub_c in norm_c:
                        raw_glyphs.append((sub_c, tuple(float(v) for v in bbox), span_size))

            start_i = 0
            end_i = len(raw_glyphs)
            while start_i < end_i and raw_glyphs[start_i][0].isspace():
                start_i += 1
            while end_i > start_i and raw_glyphs[end_i - 1][0].isspace():
                end_i -= 1
            if start_i >= end_i:
                continue

            trimmed = raw_glyphs[start_i:end_i]

            if chars:
                if len(chars) >= 2 and chars[-1] == "-" and chars[-2].isalnum():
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

    native_words = tuple(
        PageWord(
            *_normalize_bbox(
                (float(w[0]), float(w[1]), float(w[2]), float(w[3])),
                rect_x0,
                rect_y0,
                width,
                height,
            ),
            text=normalize_text_glyphs(w[4]),
        )
        for w in page.get_text("words", flags=0)
        if str(w[4]).strip()
    )

    return PageTextIndex(
        page_num=page_num,
        rect_x0=rect_x0,
        rect_y0=rect_y0,
        width=width,
        height=height,
        canonical_text="".join(chars),
        char_bboxes=tuple(bboxes),
        char_line_ids=tuple(line_ids),
        non_whitespace_count=non_ws_count,
        words=native_words,
        extraction_source="native",
        ocr_backend=None,
    )


def _build_ocr_page_index(
    page: fitz.Page,
    page_num: int,
    ocr_lines: list[OcrLine],
    ocr_backend: str,
) -> PageTextIndex:
    page_rect = page.rect
    rect_x0 = float(page_rect.x0)
    rect_y0 = float(page_rect.y0)
    width = float(page_rect.width) if page_rect.width > 0 else 1.0
    height = float(page_rect.height) if page_rect.height > 0 else 1.0

    chars: list[str] = []
    bboxes: list[Optional[tuple[float, float, float, float]]] = []
    line_ids: list[Optional[tuple[int, int]]] = []
    words_out: list[PageWord] = []
    non_ws_count = 0

    prev_line: Optional[OcrLine] = None
    for l_idx, oline in enumerate(ocr_lines):
        if not oline.words:
            continue

        if chars:
            if len(chars) >= 2 and chars[-1] == "-" and chars[-2].isalnum():
                pass
            else:
                same_col = (
                    prev_line is not None
                    and abs(oline.x0 - prev_line.x0) < 28.0
                    and 0.0 <= (oline.y0 - prev_line.y1) <= max(14.0, (prev_line.y1 - prev_line.y0) * 1.4)
                )
                chars.append(" " if same_col else "\n")
                bboxes.append(None)
                line_ids.append(None)

        if oline.char_boxes is not None and len(oline.char_boxes) == len(oline.text):
            last_was_space = False
            for ch_raw, cbox in zip(oline.text, oline.char_boxes):
                ch = normalize_text_glyphs(ch_raw)
                if not ch:
                    continue
                if ch.isspace():
                    if chars and not last_was_space:
                        chars.append(" ")
                        bboxes.append(None)
                        line_ids.append(None)
                        last_was_space = True
                    continue
                for sub_c in ch:
                    chars.append(sub_c)
                    bboxes.append(cbox)
                    line_ids.append((0, l_idx))
                    non_ws_count += 1
                last_was_space = False
        else:
            for w_idx, wb in enumerate(oline.words):
                if w_idx > 0:
                    chars.append(" ")
                    bboxes.append(None)
                    line_ids.append(None)
                w_text = normalize_text_glyphs(wb.text)
                n_ch = max(len(w_text), 1)
                w_span = wb.x1 - wb.x0
                for c_idx, ch in enumerate(w_text):
                    if ch.isspace():
                        continue
                    cx0 = wb.x0 + (c_idx / n_ch) * w_span
                    cx1 = wb.x0 + ((c_idx + 1) / n_ch) * w_span
                    chars.append(ch)
                    bboxes.append((cx0, wb.y0, cx1, wb.y1))
                    line_ids.append((0, l_idx))
                    non_ws_count += 1

        for wb in oline.words:
            clean_w = normalize_text_glyphs(wb.text).strip()
            if clean_w:
                words_out.append(
                    PageWord(
                        *_normalize_bbox(
                            (wb.x0, wb.y0, wb.x1, wb.y1),
                            rect_x0,
                            rect_y0,
                            width,
                            height,
                        ),
                        text=clean_w,
                    )
                )

        prev_line = oline

    return PageTextIndex(
        page_num=page_num,
        rect_x0=rect_x0,
        rect_y0=rect_y0,
        width=width,
        height=height,
        canonical_text="".join(chars),
        char_bboxes=tuple(bboxes),
        char_line_ids=tuple(line_ids),
        non_whitespace_count=non_ws_count,
        words=tuple(words_out),
        extraction_source="ocr",
        ocr_backend=ocr_backend,
    )


def extract_pdf_index(
    source: Union[Path, bytes],
    progress_callback: Optional[Callable[[int, int, bool], None]] = None,
) -> PdfDocumentIndex:
    """Extract text layer from each page and automatically trigger OCR on pictured/scanned pages."""
    doc = open_pdf_document(source)
    try:
        page_indices: list[PageTextIndex] = []
        total_non_ws = 0
        native_count = 0
        ocr_count = 0
        backends_used: list[str] = []

        for idx in range(doc.page_count):
            page = doc[idx]
            page_num = idx + 1
            native_idx = _extract_native_page_index(page, page_num=page_num)

            if page_needs_ocr(page, native_idx.non_whitespace_count):
                if progress_callback:
                    progress_callback(page_num, doc.page_count, True)
                ocr_lines, backend = run_ocr_on_page(page, dpi=200)
                ocr_idx = _build_ocr_page_index(page, page_num=page_num, ocr_lines=ocr_lines, ocr_backend=backend)
                if ocr_idx.non_whitespace_count >= native_idx.non_whitespace_count:
                    chosen = ocr_idx
                    ocr_count += 1
                    if backend not in backends_used:
                        backends_used.append(backend)
                else:
                    chosen = native_idx
                    native_count += 1
            else:
                if progress_callback:
                    progress_callback(page_num, doc.page_count, False)
                chosen = native_idx
                native_count += 1

            page_indices.append(chosen)
            total_non_ws += chosen.non_whitespace_count

        if total_non_ws == 0:
            raise NoTextLayerError(
                "No readable text was found in this PDF even after automatic OCR. "
                "The document pages appear to be blank."
            )

        return PdfDocumentIndex(
            total_pages=doc.page_count,
            total_non_whitespace_chars=total_non_ws,
            pages=tuple(page_indices),
            native_pages_count=native_count,
            ocr_pages_count=ocr_count,
            ocr_backends=tuple(backends_used),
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
