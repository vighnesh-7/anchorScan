"""PDF URL downloading, local persistence, and PDF document validation."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Callable, Optional, Union
from urllib.parse import unquote, urlparse

import fitz
import requests

from src.exceptions import (
    EncryptedPdfError,
    InvalidPdfError,
    InvalidUrlError,
    PdfDownloadError,
)

DEFAULT_DOWNLOAD_DIR = Path("./downloaded_pdfs")
MAX_PDF_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB safety cap
REQUEST_TIMEOUT = (10, 30)  # (connect, read) seconds
_CHUNK_SIZE = 65536
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def validate_pdf_url(url: str) -> str:
    """Validate that a user-supplied URL is a well-formed HTTP/HTTPS URL."""
    cleaned = url.strip()
    if not cleaned:
        raise InvalidUrlError("Please enter a PDF URL.")
    if any(ch.isspace() for ch in cleaned):
        raise InvalidUrlError("The URL contains whitespace; please check and try again.")

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        raise InvalidUrlError("URL must start with http:// or https://.")
    if not parsed.netloc or (
        "." not in parsed.netloc and not parsed.netloc.lower().startswith("localhost")
    ):
        raise InvalidUrlError("Please enter a valid public PDF URL with a valid domain name.")
    return cleaned


def _extract_filename_from_cd(content_disposition: Optional[str]) -> Optional[str]:
    if not content_disposition:
        return None
    utf8_match = re.search(r"filename\*\s*=\s*UTF-8''([^;\r\n]+)", content_disposition, re.IGNORECASE)
    if utf8_match:
        return unquote(utf8_match.group(1).strip().strip('"'))
    plain_match = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\r\n]+)', content_disposition, re.IGNORECASE)
    if plain_match:
        raw_name = plain_match.group(1) or plain_match.group(2)
        return raw_name.strip().strip('"')
    return None


def build_safe_pdf_filename(url: str, content_disposition: Optional[str] = None) -> str:
    """Generate a collision-resistant, filesystem-safe .pdf filename inside the download directory."""
    cd_name = _extract_filename_from_cd(content_disposition)
    raw_name = cd_name or Path(unquote(urlparse(url).path)).name or "document.pdf"
    sanitized = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).lstrip(".")
    if not sanitized:
        sanitized = "document"
    stem = sanitized[:-4] if sanitized.lower().endswith(".pdf") else sanitized
    stem = stem[:80].rstrip("._-") or "document"
    url_digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
    return f"{stem}_{url_digest}.pdf"


def validate_pdf_magic_bytes(prefix: bytes, content_type: Optional[str] = None) -> None:
    """Verify the payload begins with a PDF header signature."""
    if b"%PDF-" not in prefix[:1024]:
        type_info = f" (received Content-Type: {content_type})" if content_type else ""
        raise PdfDownloadError(
            f"The URL did not return a valid PDF document{type_info}. "
            "Ensure the link points directly to a public .pdf file."
        )


def download_pdf_from_url(
    url: str,
    download_dir: Path = DEFAULT_DOWNLOAD_DIR,
    progress_callback: Optional[Callable[[int, Optional[int]], None]] = None,
    session: Optional[requests.Session] = None,
) -> Path:
    """Download a remote PDF to a local directory and validate its PDF header."""
    validated_url = validate_pdf_url(url)
    download_dir.mkdir(parents=True, exist_ok=True)

    http = session or requests.Session()
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
    }

    part_path: Optional[Path] = None
    try:
        with http.get(validated_url, stream=True, timeout=REQUEST_TIMEOUT, headers=headers, allow_redirects=True) as resp:
            try:
                resp.raise_for_status()
            except requests.HTTPError as exc:
                raise PdfDownloadError(
                    f"Failed to download PDF (HTTP {resp.status_code} {resp.reason})."
                ) from exc

            content_length_raw = resp.headers.get("Content-Length")
            total_bytes: Optional[int] = None
            if content_length_raw and content_length_raw.isdigit():
                total_bytes = int(content_length_raw)
                if total_bytes > MAX_PDF_SIZE_BYTES:
                    raise PdfDownloadError(
                        f"Remote PDF exceeds maximum supported size ({MAX_PDF_SIZE_BYTES // (1024 * 1024)} MB)."
                    )

            filename = build_safe_pdf_filename(validated_url, resp.headers.get("Content-Disposition"))
            final_path = download_dir / filename
            part_path = download_dir / f".{filename}.part"

            downloaded = 0
            header_checked = False
            first_bytes = bytearray()

            with open(part_path, "wb") as out_file:
                for chunk in resp.iter_content(chunk_size=_CHUNK_SIZE):
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > MAX_PDF_SIZE_BYTES:
                        raise PdfDownloadError(
                            f"Remote PDF exceeds maximum supported size ({MAX_PDF_SIZE_BYTES // (1024 * 1024)} MB)."
                        )
                    if not header_checked:
                        first_bytes.extend(chunk)
                        if len(first_bytes) >= 1024:
                            validate_pdf_magic_bytes(bytes(first_bytes), resp.headers.get("Content-Type"))
                            header_checked = True
                    out_file.write(chunk)
                    if progress_callback:
                        progress_callback(downloaded, total_bytes)

            if downloaded == 0:
                raise PdfDownloadError("Downloaded file is empty (0 bytes).")
            if not header_checked:
                validate_pdf_magic_bytes(bytes(first_bytes), resp.headers.get("Content-Type"))

            part_path.replace(final_path)
            part_path = None
            return final_path

    except (InvalidUrlError, PdfDownloadError):
        raise
    except requests.Timeout as exc:
        raise PdfDownloadError("Timed out while downloading the PDF. Please check the URL and try again.") from exc
    except requests.exceptions.SSLError as exc:
        raise PdfDownloadError(f"SSL verification failed while connecting to the PDF host: {exc}") from exc
    except requests.RequestException as exc:
        raise PdfDownloadError(f"Network error while downloading PDF: {exc}") from exc
    finally:
        if part_path is not None and part_path.exists():
            part_path.unlink(missing_ok=True)


def open_pdf_document(source: Union[Path, bytes]) -> fitz.Document:
    """Open and validate a local PDF path or raw bytes with PyMuPDF (no OCR)."""
    if isinstance(source, bytes):
        if not source:
            raise InvalidPdfError("Uploaded PDF file is empty.")
        if b"%PDF-" not in source[:1024]:
            raise InvalidPdfError("Uploaded file does not appear to be a valid PDF.")
        open_kwargs = {"stream": source, "filetype": "pdf"}
    else:
        if not source.exists() or source.stat().st_size == 0:
            raise InvalidPdfError("PDF file is missing or empty.")
        with open(source, "rb") as f:
            head = f.read(1024)
        if b"%PDF-" not in head:
            raise InvalidPdfError("File does not appear to be a valid PDF.")
        open_kwargs = {"filename": str(source)}

    try:
        doc = fitz.open(**open_kwargs)
    except Exception as exc:
        raise InvalidPdfError(f"Could not open PDF (corrupted or unsupported format): {exc}") from exc

    if doc.needs_pass:
        # Some PDFs carry an empty user password with restrictions only; try empty auth before failing.
        if not doc.authenticate(""):
            doc.close()
            raise EncryptedPdfError(
                "This PDF is encrypted and password-protected. Please provide an unlocked PDF."
            )

    if doc.page_count <= 0:
        doc.close()
        raise InvalidPdfError("This PDF contains zero pages.")

    return doc
