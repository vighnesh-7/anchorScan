"""End-to-end Streamlit UI tests using AppTest."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import fitz
from streamlit.testing.v1 import AppTest


def _create_test_pdf(dest: Path) -> Path:
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((72, 100), "Atomberg Technologies Limited", fontsize=11)
    p1.insert_text((72, 140), "ICICI Securities Limited", fontsize=11)
    p2 = doc.new_page()
    p2.insert_text((72, 120), "KOTAK MAHINDRA LIFE INSURANCE", fontsize=11)
    p2.insert_text((72, 134), "COMPANY LTD.", fontsize=11)
    doc.save(dest)
    doc.close()
    return dest


def test_app_end_to_end_scan_select_and_clear(tmp_path: Path):
    local_pdf = _create_test_pdf(tmp_path / "sample_anchor.pdf")

    with patch("src.pdf_loader.download_pdf_from_url", return_value=local_pdf):
        at = AppTest.from_file("app.py", default_timeout=20)
        at.run()
        assert not at.exception

        # Load sample company list and sample URL
        next(b for b in at.button if b.label == "Load Sample List").click().run()
        assert not at.exception
        next(b for b in at.button if b.label == "Load Sample URL").click().run()
        assert not at.exception

        # Run Scan & Match PDF
        next(b for b in at.button if b.label == "Scan & Match PDF").click().run()
        assert not at.exception

        # Verify summary metrics and matched side panel items
        assert len(at.metric) == 4
        assert at.metric[0].value == "3 / 16"
        assert at.metric[1].value == "3"

        kotak_btn = next(
            b for b in at.button if "KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD." in b.label
        )
        kotak_btn.click().run()
        assert not at.exception

        # Clear results & return to input screen
        next(b for b in at.button if b.label == "New Search / Clear").click().run()
        assert not at.exception
        assert any(b.label == "Scan & Match PDF" for b in at.button)


def test_app_displays_error_on_invalid_url_without_crashing():
    at = AppTest.from_file("app.py", default_timeout=20)
    at.run()
    assert not at.exception

    next(b for b in at.button if b.label == "Load Sample List").click().run()
    at.text_input[0].set_value("not-a-valid-url").run()
    next(b for b in at.button if b.label == "Scan & Match PDF").click().run()

    assert not at.exception
    assert len(at.error) == 1
    assert "http://" in at.error[0].value or "https://" in at.error[0].value
