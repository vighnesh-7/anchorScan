"""Parsing, section-heading filtering, and deduplication helpers for company name inputs."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from striprtf.striprtf import rtf_to_text

from src.exceptions import InputParseError
from src.pdf_indexer import normalize_text_glyphs

_LIKELY_HEADER_KEYWORDS = (
    "company",
    "company_name",
    "company name",
    "name",
    "entity",
    "investor",
    "anchor investor",
    "fund",
    "firm",
    "organization",
    "organisation",
    "issuer",
    "client",
)

_SERIAL_HEADER_KEYWORDS = ("sr", "sr.", "sr no", "sr. no.", "s.no", "s. no.", "id", "index", "#")

_SECTION_HEADING_SET = frozenset(
    {
        "anchor investor",
        "anchor investors",
        "anchor investor portion",
        "name of anchor investor",
        "name of the anchor investor",
        "mutual fund",
        "mutual funds",
        "mutual fund scheme",
        "mutual fund schemes",
        "domestic mutual fund",
        "domestic mutual funds",
        "domestic mutual fund scheme",
        "domestic mutual fund schemes",
        "name of mutual fund scheme",
        "name of the mutual fund scheme",
        "life insurance company",
        "life insurance companies",
        "name of life insurance company",
        "name of the life insurance company",
        "pension fund",
        "pension funds",
        "life insurance company/pension fund",
        "life insurance company/pension funds",
        "life insurance companies/pension fund",
        "life insurance companies/pension funds",
        "life insurance/pension fund",
        "life insurance/pension funds",
        "life insurance company & pension fund",
        "life insurance companies & pension funds",
        "life insurance company and pension fund",
        "life insurance companies and pension funds",
        "foreign portfolio investor",
        "foreign portfolio investors",
        "alternative investment fund",
        "alternative investment funds",
        "sovereign wealth fund",
        "sovereign wealth funds",
        "company name",
        "company names",
        "sr no",
        "sr. no",
        "s no",
        "s. no",
        "total",
        "sub total",
        "subtotal",
        "grand total",
    }
)

_SECTION_HEADING_RE = re.compile(
    r"^(?:table\s*\d+\s*[:.-]?\s*)?"
    r"(?:name of (?:the )?)?"
    r"(?:anchor investors?|mutual fund schemes?|domestic mutual funds?|"
    r"life insurance compan(?:y|ies)(?:\s*[/&]\s*pension funds?)?|pension funds?)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CsvInspection:
    """Metadata and parsed rows from a CSV company list upload."""

    columns: list[str]
    rows: list[list[str]]
    suggested_col_idx: int
    has_likely_header: bool


def decode_text_bytes(raw_bytes: bytes) -> str:
    """Decode uploaded text bytes using common encodings, stripping UTF BOM if present."""
    if not raw_bytes:
        return ""
    for encoding in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _strip_outer_quotes(text: str) -> str:
    stripped = text.strip()
    while len(stripped) >= 2 and (
        (stripped[0] == '"' and stripped[-1] == '"')
        or (stripped[0] == "'" and stripped[-1] == "'")
        or (stripped[0] == "“" and stripped[-1] == "”")
        or (stripped[0] == "‘" and stripped[-1] == "’")
    ):
        stripped = stripped[1:-1].strip()
    return stripped


def is_section_heading(raw_line: str) -> bool:
    """Return True if a line is a category/table heading (e.g. 'Anchor Investor', 'Mutual Fund Scheme')."""
    if not raw_line:
        return False
    norm = normalize_text_glyphs(raw_line)
    norm = " ".join(norm.split()).strip()
    if not norm:
        return False
    norm = _strip_outer_quotes(norm)
    norm = norm.lstrip("•-*–—> ").rstrip(":.-* ").strip()
    norm = re.sub(r"\s*/\s*", "/", norm)
    norm = " ".join(norm.split()).lower()
    if not norm:
        return False
    if norm in _SECTION_HEADING_SET:
        return True
    return bool(_SECTION_HEADING_RE.match(norm))


def clean_company_name(raw_line: str) -> str:
    """Normalize glyphs, strip outer quotes and trailing footnote asterisks from a company line."""
    text = normalize_text_glyphs(raw_line)
    text = " ".join(text.split())
    if not text:
        return ""
    text = _strip_outer_quotes(text)
    # Strip trailing footnote markers like "COMPANY LIMITED *"
    text = re.sub(r"(?<=[A-Za-z0-9.)])\s*\*+$", "", text)
    return " ".join(text.split())


def split_companies_and_headings(raw_lines: Iterable[str]) -> tuple[list[str], list[str]]:
    """Separate valid deduplicated company names from skipped section headings."""
    companies: list[str] = []
    skipped_headings: list[str] = []
    seen_companies: set[str] = set()
    seen_headings: set[str] = set()

    for raw in raw_lines:
        raw_clean = " ".join(normalize_text_glyphs(raw).split())
        if not raw_clean:
            continue
        if is_section_heading(raw_clean):
            key = raw_clean.casefold()
            if key not in seen_headings:
                seen_headings.add(key)
                skipped_headings.append(raw_clean)
            continue
        cleaned = clean_company_name(raw_clean)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen_companies:
            seen_companies.add(key)
            companies.append(cleaned)

    return companies, skipped_headings


def parse_multiline_text(text: str) -> list[str]:
    """Extract cleaned non-empty company lines from raw multiline text (excluding section headings)."""
    if not text:
        return []
    companies, _ = split_companies_and_headings(text.splitlines())
    return companies


def parse_txt(raw_bytes: bytes) -> list[str]:
    """Parse company names (one per line) from a .txt payload."""
    return parse_multiline_text(decode_text_bytes(raw_bytes))


def _sniff_csv_dialect(sample: str) -> type[csv.Dialect]:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        return csv.excel


def _looks_like_header_cell(cell: str) -> bool:
    norm = " ".join(cell.lower().replace("_", " ").split()).strip(":")
    return norm in _LIKELY_HEADER_KEYWORDS or norm in _SERIAL_HEADER_KEYWORDS


def _score_company_column(header: str, values: list[str]) -> int:
    score = 0
    header_norm = " ".join(header.lower().replace("_", " ").split())
    for idx, kw in enumerate(("company", "investor", "fund", "entity", "firm", "name")):
        if kw in header_norm:
            score += 50 - idx * 5
            break
    if header_norm in _SERIAL_HEADER_KEYWORDS:
        score -= 40

    non_empty = [v.strip() for v in values if v.strip()]
    if non_empty:
        numeric_count = sum(1 for v in non_empty if re.fullmatch(r"[\d,.\s%]+", v))
        text_ratio = 1.0 - (numeric_count / len(non_empty))
        score += int(text_ratio * 20)
        avg_len = sum(len(v) for v in non_empty) / len(non_empty)
        if avg_len >= 6:
            score += 10
    return score


def inspect_csv(raw_bytes: bytes) -> CsvInspection:
    """Inspect CSV columns, detect likely headers, and suggest the company column."""
    text = decode_text_bytes(raw_bytes)
    if not text.strip():
        return CsvInspection(columns=[], rows=[], suggested_col_idx=0, has_likely_header=False)

    dialect = _sniff_csv_dialect(text[:4096])
    reader = csv.reader(io.StringIO(text), dialect=dialect)
    raw_rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not raw_rows:
        return CsvInspection(columns=[], rows=[], suggested_col_idx=0, has_likely_header=False)

    max_cols = max(len(row) for row in raw_rows)
    padded_rows = [row + [""] * (max_cols - len(row)) for row in raw_rows]
    first_row = [cell.strip() for cell in padded_rows[0]]

    if max_cols == 1:
        has_likely_header = len(padded_rows) > 1 and _looks_like_header_cell(first_row[0])
    else:
        header_hits = sum(1 for cell in first_row if _looks_like_header_cell(cell))
        has_likely_header = header_hits > 0

    if has_likely_header:
        columns = [cell if cell else f"Column {i + 1}" for i, cell in enumerate(first_row)]
        data_rows = padded_rows[1:]
    else:
        columns = [f"Column {i + 1}" for i in range(max_cols)]
        data_rows = padded_rows

    if max_cols == 1:
        suggested_col_idx = 0
    else:
        col_scores = []
        sample_rows = data_rows[:50] if data_rows else padded_rows[:50]
        for col_idx, col_name in enumerate(columns):
            col_vals = [r[col_idx] for r in sample_rows]
            col_scores.append((_score_company_column(col_name, col_vals), -col_idx, col_idx))
        suggested_col_idx = max(col_scores)[2]

    return CsvInspection(
        columns=columns,
        rows=padded_rows,
        suggested_col_idx=suggested_col_idx,
        has_likely_header=has_likely_header,
    )


def parse_csv(
    raw_bytes: bytes,
    column_index: Optional[int] = None,
    skip_header: Optional[bool] = None,
) -> list[str]:
    """Extract company names from a CSV payload."""
    inspection = inspect_csv(raw_bytes)
    if not inspection.rows:
        return []

    target_col = inspection.suggested_col_idx if column_index is None else column_index
    if target_col < 0 or target_col >= len(inspection.columns):
        raise InputParseError(
            f"CSV column index {target_col} is out of range (found {len(inspection.columns)} column(s))."
        )

    should_skip_header = inspection.has_likely_header if skip_header is None else skip_header
    rows_to_read = inspection.rows[1:] if should_skip_header and len(inspection.rows) > 1 else inspection.rows

    raw_items = [row[target_col] for row in rows_to_read if target_col < len(row)]
    companies, _ = split_companies_and_headings(raw_items)
    return companies


def parse_rtf(raw_bytes: bytes) -> list[str]:
    """Parse company names (one per line) from an RTF payload, excluding section headings."""
    text = decode_text_bytes(raw_bytes)
    if not text.strip():
        return []
    if not text.lstrip().startswith("{\\rtf"):
        raise InputParseError("Uploaded .rtf file does not start with a valid RTF header ({\\rtf).")

    # macOS TextEdit and some RTF writers emit a trailing backslash + newline for paragraph breaks.
    normalized_rtf = re.sub(r"(?<!\\)((?:\\\\)*)\\(\r?\n)", r"\1\\par\2", text)
    try:
        plain_text = rtf_to_text(normalized_rtf, errors="ignore")
    except Exception as exc:
        raise InputParseError(f"Failed to parse RTF content: {exc}") from exc

    return parse_multiline_text(plain_text)


def extract_raw_lines_from_file(
    filename: str,
    raw_bytes: bytes,
    csv_column_index: Optional[int] = None,
    csv_skip_header: Optional[bool] = None,
) -> list[str]:
    """Extract raw un-filtered lines/cells from an uploaded .txt, .csv, or .rtf file."""
    ext = Path(filename).suffix.lower()
    if ext == ".txt":
        return decode_text_bytes(raw_bytes).splitlines()
    if ext == ".csv":
        inspection = inspect_csv(raw_bytes)
        if not inspection.rows:
            return []
        target_col = inspection.suggested_col_idx if csv_column_index is None else csv_column_index
        if target_col < 0 or target_col >= len(inspection.columns):
            raise InputParseError(
                f"CSV column index {target_col} is out of range (found {len(inspection.columns)} column(s))."
            )
        should_skip = inspection.has_likely_header if csv_skip_header is None else csv_skip_header
        rows_to_read = inspection.rows[1:] if should_skip and len(inspection.rows) > 1 else inspection.rows
        return [row[target_col] for row in rows_to_read if target_col < len(row)]
    if ext == ".rtf":
        text = decode_text_bytes(raw_bytes)
        if not text.strip():
            return []
        if not text.lstrip().startswith("{\\rtf"):
            raise InputParseError("Uploaded .rtf file does not start with a valid RTF header ({\\rtf).")
        normalized_rtf = re.sub(r"(?<!\\)((?:\\\\)*)\\(\r?\n)", r"\1\\par\2", text)
        try:
            plain_text = rtf_to_text(normalized_rtf, errors="ignore")
        except Exception as exc:
            raise InputParseError(f"Failed to parse RTF content: {exc}") from exc
        return plain_text.splitlines()
    raise InputParseError(f"Unsupported company list file format '{ext}'. Please upload .txt, .csv, or .rtf.")


def parse_company_file(
    filename: str,
    raw_bytes: bytes,
    csv_column_index: Optional[int] = None,
    csv_skip_header: Optional[bool] = None,
) -> list[str]:
    """Parse company names from an uploaded .txt, .csv, or .rtf file (excluding section headings)."""
    raw_lines = extract_raw_lines_from_file(
        filename,
        raw_bytes,
        csv_column_index=csv_column_index,
        csv_skip_header=csv_skip_header,
    )
    companies, _ = split_companies_and_headings(raw_lines)
    return companies


def merge_and_deduplicate(sources: Iterable[Iterable[str]]) -> list[str]:
    """Merge company name iterables, preserving order, excluding headings, and deduplicating case-insensitively."""
    all_raw = (item for source in sources for item in source)
    companies, _ = split_companies_and_headings(all_raw)
    return companies
