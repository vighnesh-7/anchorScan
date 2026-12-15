"""Unit tests for PDF URL downloading, local saving, and PDF error handling."""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest
import requests

from src.exceptions import (
    EncryptedPdfError,
    InvalidPdfError,
    InvalidUrlError,
    NoTextLayerError,
    PdfDownloadError,
)
from src.pdf_indexer import extract_pdf_index
from src.pdf_loader import (
    build_safe_pdf_filename,
    download_pdf_from_url,
    open_pdf_document,
    validate_pdf_url,
)


class _FakeResponse:
    def __init__(
        self,
        chunks: list[bytes],
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        reason: str = "OK",
    ) -> None:
        self._chunks = chunks
        self.status_code = status_code
        self.headers = headers or {}
        self.reason = reason

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} {self.reason}")

    def iter_content(self, chunk_size: int = 65536):
        yield from self._chunks


class _FakeSession:
    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response

    def get(self, *args, **kwargs):
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _make_sample_pdf_bytes(text: str = "Atomberg Technologies Limited") -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), text, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def test_validate_pdf_url_accepts_and_rejects():
    assert validate_pdf_url("https://example.com/a.pdf") == "https://example.com/a.pdf"
    with pytest.raises(InvalidUrlError):
        validate_pdf_url("ftp://example.com/a.pdf")
    with pytest.raises(InvalidUrlError):
        validate_pdf_url("not a url")
    with pytest.raises(InvalidUrlError):
        validate_pdf_url("https://badhost/a.pdf")


def test_build_safe_pdf_filename_sanitizes_and_avoids_collisions():
    f1 = build_safe_pdf_filename("https://example.com/../../etc/passwd")
    f2 = build_safe_pdf_filename("https://other.com/report.pdf?v=2")
    assert f1.endswith(".pdf")
    assert "/" not in f1 and ".." not in f1
    assert f1 != f2


def test_download_pdf_from_url_saves_locally(tmp_path: Path):
    pdf_bytes = _make_sample_pdf_bytes()
    session = _FakeSession(
        _FakeResponse(
            chunks=[pdf_bytes[:200], pdf_bytes[200:]],
            headers={"Content-Type": "application/pdf", "Content-Length": str(len(pdf_bytes))},
        )
    )
    saved = download_pdf_from_url(
        "https://assets.example.com/ipo/test_anchor.pdf",
        download_dir=tmp_path,
        session=session,  # type: ignore[arg-type]
    )
    assert saved.exists()
    assert saved.parent == tmp_path
    assert saved.read_bytes() == pdf_bytes
    assert not list(tmp_path.glob("*.part"))


def test_download_pdf_rejects_html_and_http_errors(tmp_path: Path):
    html_session = _FakeSession(
        _FakeResponse(
            chunks=[b"<html><body>Not a PDF</body></html>"],
            headers={"Content-Type": "text/html"},
        )
    )
    with pytest.raises(PdfDownloadError, match="did not return a valid PDF"):
        download_pdf_from_url("https://example.com/doc.pdf", download_dir=tmp_path, session=html_session)  # type: ignore[arg-type]

    err_session = _FakeSession(_FakeResponse(chunks=[], status_code=404, reason="Not Found"))
    with pytest.raises(PdfDownloadError, match="HTTP 404"):
        download_pdf_from_url("https://example.com/missing.pdf", download_dir=tmp_path, session=err_session)  # type: ignore[arg-type]

    timeout_session = _FakeSession(requests.Timeout("timed out"))
    with pytest.raises(PdfDownloadError, match="Timed out"):
        download_pdf_from_url("https://example.com/slow.pdf", download_dir=tmp_path, session=timeout_session)  # type: ignore[arg-type]


def test_open_pdf_rejects_corrupt_and_encrypted_pdfs():
    with pytest.raises(InvalidPdfError):
        open_pdf_document(b"%PDF-1.4\ncorrupted-garbage")

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Secret Company Ltd")
    encrypted_bytes = doc.tobytes(
        encryption=fitz.PDF_ENCRYPT_AES_256,
        user_pw="secret123",
        owner_pw="owner123",
    )
    doc.close()

    with pytest.raises(EncryptedPdfError):
        open_pdf_document(encrypted_bytes)


def test_extract_pdf_index_detects_missing_text_layer():
    doc = fitz.open()
    page = doc.new_page()
    # Draw vector rectangle only — no text layer
    page.draw_rect(fitz.Rect(50, 50, 200, 120), color=(0, 0, 0), fill=(0.9, 0.9, 0.9))
    no_text_bytes = doc.tobytes()
    doc.close()

    with pytest.raises(NoTextLayerError):
        extract_pdf_index(no_text_bytes)
