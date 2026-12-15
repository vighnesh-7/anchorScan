"""Custom exceptions for the AnchorScan PDF company matcher application."""

from __future__ import annotations


class AnchorScanError(Exception):
    """Base exception for all AnchorScan domain errors."""


class InputParseError(AnchorScanError):
    """Raised when company input text or an uploaded list file cannot be parsed."""


class InvalidUrlError(AnchorScanError):
    """Raised when a user-supplied PDF URL is malformed or uses an unsupported scheme."""


class PdfDownloadError(AnchorScanError):
    """Raised when downloading a PDF from a URL fails or returns non-PDF content."""


class InvalidPdfError(AnchorScanError):
    """Raised when a PDF file is corrupted, empty, or unreadable."""


class EncryptedPdfError(AnchorScanError):
    """Raised when a PDF is password-protected and cannot be decrypted automatically."""


class NoTextLayerError(AnchorScanError):
    """Raised when a PDF contains no searchable text layer (OCR is intentionally disabled)."""
