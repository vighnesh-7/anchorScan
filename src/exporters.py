"""Export matched company results to CSV, TXT, and valid RTF formats."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Optional

from src.matcher import MatchedCompanyResult


def export_csv(results: tuple[MatchedCompanyResult, ...] | list[MatchedCompanyResult]) -> bytes:
    """Export matched companies and metadata as UTF-8 BOM CSV bytes."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "Company Name",
            "Occurrences",
            "Pages",
            "Match Type",
            "Max Score (%)",
            "Sample Matched Text",
        ]
    )
    for item in results:
        pages_str = ", ".join(str(p) for p in item.pages)
        sample_text = item.occurrences[0].matched_text if item.occurrences else item.query
        writer.writerow(
            [
                item.query,
                item.total_occurrences,
                pages_str,
                item.primary_match_kind,
                f"{item.best_score:.1f}",
                sample_text,
            ]
        )
    return buf.getvalue().encode("utf-8-sig")


def export_txt(
    results: tuple[MatchedCompanyResult, ...] | list[MatchedCompanyResult],
    source_name: Optional[str] = None,
    match_mode: Optional[str] = None,
) -> bytes:
    """Export matched companies as a formatted plain-text report."""
    lines: list[str] = [
        "AnchorScan — Matched Companies Report",
        "=" * 42,
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    if source_name:
        lines.append(f"PDF Source: {source_name}")
    if match_mode:
        lines.append(f"Match Mode: {match_mode}")
    lines.append(f"Total Unique Matched Companies: {len(results)}")
    lines.append(f"Total Occurrences: {sum(r.total_occurrences for r in results)}")
    lines.append("")

    for idx, item in enumerate(results, start=1):
        pages_str = ", ".join(str(p) for p in item.pages)
        occ_word = "occurrence" if item.total_occurrences == 1 else "occurrences"
        lines.append(
            f"{idx}. {item.query} ({item.total_occurrences} {occ_word} | Pages: {pages_str})"
        )

    return ("\n".join(lines) + "\n").encode("utf-8")


def _escape_rtf(text: str) -> str:
    """Escape special RTF control characters and encode non-ASCII codepoints as \\uN?."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == "{":
            out.append("\\{")
        elif ch == "}":
            out.append("\\}")
        elif ch == "\n":
            out.append("\\line ")
        elif ch == "\r":
            continue
        elif 32 <= code <= 126:
            out.append(ch)
        else:
            # RTF \u expects a signed 16-bit integer followed by fallback char '?'
            signed = code if code < 32768 else code - 65536
            out.append(f"\\u{signed}?")
    return "".join(out)


def export_rtf(
    results: tuple[MatchedCompanyResult, ...] | list[MatchedCompanyResult],
    source_name: Optional[str] = None,
    match_mode: Optional[str] = None,
) -> bytes:
    """Export matched companies as a valid, styled Rich Text Format (.rtf) document."""
    total_occ = sum(r.total_occurrences for r in results)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    parts: list[str] = [
        r"{\rtf1\ansi\ansicpg1252\deff0",
        r"{\fonttbl{\f0\fswiss\fcharset0 Helvetica;}}",
        r"\viewkind4\uc1\pard\f0\fs28\b ",
        _escape_rtf("AnchorScan - Matched Companies Report"),
        r"\b0\fs20\par ",
        _escape_rtf(f"Generated: {generated_at}"),
        r"\par ",
    ]
    if source_name:
        parts.extend([_escape_rtf(f"PDF Source: {source_name}"), r"\par "])
    if match_mode:
        parts.extend([_escape_rtf(f"Match Mode: {match_mode}"), r"\par "])
    parts.extend(
        [
            _escape_rtf(f"Total Unique Matched Companies: {len(results)} | Total Occurrences: {total_occ}"),
            r"\par\par ",
        ]
    )

    for idx, item in enumerate(results, start=1):
        pages_str = ", ".join(str(p) for p in item.pages)
        occ_word = "occurrence" if item.total_occurrences == 1 else "occurrences"
        parts.extend(
            [
                r"\b ",
                _escape_rtf(f"{idx}. {item.query}"),
                r"\b0  ",
                _escape_rtf(f"({item.total_occurrences} {occ_word} | Pages: {pages_str})"),
                r"\par ",
            ]
        )

    parts.append("}")
    return "".join(parts).encode("ascii")
