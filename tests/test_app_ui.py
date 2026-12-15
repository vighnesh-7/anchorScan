"""End-to-end Streamlit UI tests using AppTest."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import fitz
from streamlit.testing.v1 import AppTest


def _create_test_pdf(dest: Path) -> Path:
    doc = fitz.open()
    p1 = doc.new_page(width=612, height=792)
    p1.insert_text((72, 100), "Atomberg Technologies Limited", fontsize=11)
    p1.insert_text((72, 125), "Name of the Anchor Investor", fontsize=9)
    p1.insert_text((300, 125), "No. of Equity Shares", fontsize=9)
    p1.insert_text((385, 125), "% of Portion", fontsize=9)
    p1.insert_text((50, 145), "1.", fontsize=9)
    p1.insert_text((72, 145), "ICICI Securities Limited", fontsize=9)
    p1.insert_text((310, 145), "10,00,000", fontsize=9)
    p1.insert_text((390, 145), "8.50%", fontsize=9)

    p2 = doc.new_page(width=612, height=792)
    p2.insert_text((50, 120), "2.", fontsize=9)
    p2.insert_text((72, 120), "KOTAK MAHINDRA LIFE INSURANCE", fontsize=9)
    p2.insert_text((72, 134), "COMPANY LTD.", fontsize=9)
    p2.insert_text((310, 120), "5,00,000", fontsize=9)
    p2.insert_text((390, 120), "4.25%", fontsize=9)
    doc.save(dest)
    doc.close()
    return dest


def test_app_end_to_end_scan_select_and_clear(tmp_path: Path):
    local_pdf = _create_test_pdf(tmp_path / "sample_anchor.pdf")
    companies_input = "\n".join(
        [
            "“Anchor Investor”",
            "Atomberg Technologies Limited",
            "ICICI Securities Limited",
            "“Life Insurance Company/Pension Fund”",
            "KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD.",
            "Nonexistent Benchmark Ventures Ltd",
        ]
    )

    with patch("src.pdf_loader.download_pdf_from_url", return_value=local_pdf):
        at = AppTest.from_file("app.py", default_timeout=20)
        at.run()
        assert not at.exception
        assert not any("Load Sample" in b.label for b in at.button)

        # Enter company list (including section headings) and PDF URL directly
        at.text_area[0].set_value(companies_input).run()
        assert not at.exception
        assert any("Filtered out" in c.value for c in at.caption)

        at.text_input[0].set_value("https://example.com/anchor.pdf").run()
        assert not at.exception

        # Run Scan & Match PDF
        next(b for b in at.button if b.label == "Scan & Match PDF").click().run()
        assert not at.exception

        # Verify summary metrics and matched side panel items (and no matched-list export controls)
        assert len(at.metric) == 4
        assert at.metric[0].value == "3 / 4"
        assert at.metric[1].value == "3"
        assert not any("Export Matched" in md.value for md in at.markdown)

        kotak_btn = next(
            b for b in at.button if "KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD." in b.label
        )
        kotak_btn.click().run()
        assert not at.exception

        # Switch to Top 5 by Allocation % view and trigger Highlight All Top 5
        side_radio = next(r for r in at.radio if r.key == "side_panel_mode")
        side_radio.set_value("Top 5 by Allocation %").run()
        assert not at.exception
        top5_all_btn = next(b for b in at.button if "Highlight All Top 5" in b.label)
        top5_all_btn.click().run()
        assert not at.exception

        # Clear results & return to input screen
        next(b for b in at.button if b.label == "New Search / Clear").click().run()
        assert not at.exception
        assert any(b.label == "Scan & Match PDF" for b in at.button)


def test_app_displays_error_on_invalid_url_without_crashing():
    at = AppTest.from_file("app.py", default_timeout=20)
    at.run()
    assert not at.exception

    at.text_area[0].set_value("Atomberg Technologies Limited").run()
    at.text_input[0].set_value("not-a-valid-url").run()
    next(b for b in at.button if b.label == "Scan & Match PDF").click().run()

    assert not at.exception
    assert len(at.error) == 1
    assert "http://" in at.error[0].value or "https://" in at.error[0].value
