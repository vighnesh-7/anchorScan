# AnchorScan — PDF Company Name Matcher

AnchorScan is a Streamlit application that searches both text-layer and pictured/scanned PDFs (via automatic per-page OCR detection) for a list of company names, highlights the Top-5 holders across the 3 IPO anchor allocation tables (including ties), and provides an interactive two-column results view with click-to-highlight and smooth auto-scrolling inside the PDF preview.

## Features

- **Flexible Company Inputs & Automatic Heading Filtering:**
  - Multi-line text input (one company name per line)
  - File upload supporting `.txt`, `.csv` (with automatic column & header detection), and `.rtf`
  - Automatically skips section headings (e.g., `“Anchor Investor”`, `“Mutual Fund Scheme”`, `“Life Insurance Company/Pension Fund”`) and normalizes trailing footnote `*` markers and Unicode homoglyphs
  - Case-insensitive deduplication when combining text input and uploaded files
- **Local or Remote PDF Sources:**
  - Upload a local `.pdf` file
  - Enter a public PDF URL — downloads and saves locally under `./downloaded_pdfs/` with header validation and size/timeout protection
- **Hybrid Text-Layer + Automatic OCR Engine:**
  - Uses PyMuPDF (`fitz`) `rawdict` character-level extraction when a searchable text layer is present
  - Automatically triggers OCR (`RapidOCR` ONNX engine with column-aware XY-Cut layout sorting) on pictured/scanned pages or image-dominated pages with sparse watermark text
  - Explicitly detects and reports encrypted/password-protected, invalid, or blank PDFs
- **Exact & Fuzzy/Contains Matching:**
  - **Exact (Whole-Word):** Case-insensitive, boundary-aware (`(?<!\w)...(?!\w)`), whitespace-normalized across line wraps
  - **Fuzzy / Contains Toggle:** Adds punctuation-normalized substring matching and configurable token-window fuzzy matching (`rapidfuzz`)
- **Top 5 by Allocation % Across 3 Tables (Tie-Aware):**
  - Automatically extracts Table 1 (*Anchor Investors*), Table 2 (*Mutual Fund Schemes*), and Table 3 (*Life Insurance Companies / Pension Funds*) across single or multi-page tables
  - Identifies Top 5 companies by `"No of Equity Shares allocated as a % of Anchor Investor Portion"` per table, automatically including all tied entries at the 5th-highest percentage (e.g., all 7 companies if 7 share the top/cutoff percentage)
  - One-click **Highlight All Top 5** across all 3 tables, per-table Top-5 highlighting, or individual row click-to-jump
- **Interactive Two-Column Results & Exports:**
  - **Side Panel:** Switch between **Matched List** and **Top 5 by Allocation %**, filter/sort matches, click to highlight & scroll, and jump directly to specific pages
  - **Interactive PDF Preview:** High-DPI rendered pages with overlay highlight rectangles, active/inactive match coloring, `Prev / Next` occurrence stepper, page jumper, and zoom controls (`60%–180%`)
  - **Export Options:** Download matched results as `.csv`, `.txt`, or `.rtf`, and export the Top-5 table summary as `.csv`

## Project Structure

```text
anchorScan/
├── app.py                  # Streamlit UI and workflow orchestration
├── requirements.txt        # Python dependencies
├── README.md               # Setup and usage instructions
├── src/
│   ├── exceptions.py       # Domain exception types
│   ├── input_parser.py     # Multiline, .txt, .csv, .rtf parsing, heading filter & deduplication
│   ├── pdf_loader.py       # URL validation, streaming download to ./downloaded_pdfs/, PDF validation
│   ├── ocr_engine.py       # Automatic OCR trigger detection, RapidOCR/Vision & XY-Cut layout sort
│   ├── pdf_indexer.py      # Unified native + OCR text indexing & PNG page rendering
│   ├── matcher.py          # Exact whole-word & fuzzy/contains matching with normalized rects
│   ├── table_analyzer.py   # 3-table extractor & tie-aware Top-5 allocation % analyzer
│   ├── exporters.py        # CSV, TXT, and RTF report generators
│   └── viewer.py           # Interactive HTML/CSS/JS PDF viewer component
└── tests/
    ├── test_app_ui.py
    ├── test_exporters.py
    ├── test_input_parser.py
    ├── test_matcher.py
    ├── test_ocr_and_tables.py
    └── test_pdf_loader.py
```

## Quick Start

1. **Create and activate a virtual environment (Python 3.9+):**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install dependencies:**

   ```bash
   pip install -r requirements.txt
   ```

3. **Run the Streamlit app:**

   ```bash
   streamlit run app.py
   ```

## Running Tests

```bash
pytest -v
```
