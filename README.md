# AnchorScan — PDF Company Name Matcher

AnchorScan is a Streamlit application that searches searchable PDFs (no OCR) for a list of company names, reports exact occurrence counts and page numbers, and provides an interactive two-column results view with click-to-highlight and smooth auto-scrolling inside the PDF preview.

## Features

- **Flexible Company Inputs:**
  - Multi-line text input (one company name per line)
  - File upload supporting `.txt`, `.csv` (with automatic column & header detection), and `.rtf`
  - Case-insensitive deduplication when combining text input and uploaded files
- **Local or Remote PDF Sources:**
  - Upload a local `.pdf` file
  - Enter a public PDF URL — downloads and saves locally under `./downloaded_pdfs/` with header validation and size/timeout protection
- **Accurate Text-Layer Extraction (No OCR):**
  - Powered by PyMuPDF (`fitz`) `rawdict` character-level extraction
  - Reconstructs intra-word line-wrap hyphens (e.g. `SMALL-\nCAP` → `SMALL-CAP`) and multi-line table cell wraps
  - Explicitly detects and reports encrypted/password-protected PDFs, invalid PDFs, and scanned image-only PDFs with no searchable text layer
- **Exact & Fuzzy/Contains Matching:**
  - **Exact (Whole-Word):** Case-insensitive, boundary-aware (`(?<!\w)...(?!\w)`), whitespace-normalized across line wraps
  - **Fuzzy / Contains Toggle:** Adds punctuation-normalized substring matching and configurable token-window fuzzy matching (`rapidfuzz`)
- **Interactive Two-Column Results & Exports:**
  - **Side Panel:** Total matched company count, filter/sort controls, clickable company cards with occurrence counts and page numbers, quick page jump pills, and unmatched list
  - **Interactive PDF Preview:** High-DPI rendered pages with crisp overlay highlight rectangles, active/inactive match coloring, `Prev / Next` occurrence stepper, page jumper, zoom controls (`60%–180%`), and automatic smooth scrolling to matches
  - **Export Options:** Download matched results as `.csv`, `.txt`, or `.rtf`

## Project Structure

```text
anchorScan/
├── app.py                  # Streamlit UI and workflow orchestration
├── requirements.txt        # Python dependencies
├── README.md               # Setup and usage instructions
├── src/
│   ├── exceptions.py       # Domain exception types
│   ├── input_parser.py     # Multiline, .txt, .csv, .rtf parsing & deduplication
│   ├── pdf_loader.py       # URL validation, streaming download to ./downloaded_pdfs/, PDF validation
│   ├── pdf_indexer.py      # PyMuPDF char-level text indexing & PNG page rendering
│   ├── matcher.py          # Exact whole-word & fuzzy/contains matching with normalized rects
│   ├── exporters.py        # CSV, TXT, and RTF report generators
│   └── viewer.py           # Interactive HTML/CSS/JS PDF viewer component
└── tests/
    ├── test_input_parser.py
    ├── test_pdf_loader.py
    ├── test_matcher.py
    └── test_exporters.py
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

4. **Test with the built-in sample:**
   - Click **Load Sample List** under *1. Company Names*
   - Click **Load Sample URL** under *2. PDF Source* (loads `https://assets.ipopremium.in/images/ipo/atomberg_technologies_ltd_mainboard_anchor_1796919261.pdf`)
   - Click **Scan & Match PDF**
   - Click any matched company in the left side panel to highlight all occurrences and jump directly to the match in the PDF preview.

## Running Tests

```bash
pytest -v
```
