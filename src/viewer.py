"""Interactive HTML/CSS/JS PDF viewer component with overlay highlights and smooth auto-scroll."""

from __future__ import annotations

import html
import json
from typing import Optional

import streamlit.components.v1 as components

from src.matcher import MatchedCompanyResult
from src.pdf_indexer import RenderedPage


def build_viewer_html(
    rendered_pages: list[RenderedPage],
    total_pages: int,
    selected_company: Optional[MatchedCompanyResult] = None,
    active_occurrence_idx: int = 0,
    click_nonce: int = 0,
    viewport_height: int = 690,
) -> str:
    """Build self-contained interactive PDF viewer HTML with overlay highlight boxes."""
    highlights_by_page: dict[int, list[dict[str, object]]] = {}
    occurrences_meta: list[dict[str, object]] = []

    if selected_company is not None:
        for occ in selected_company.occurrences:
            occurrences_meta.append(
                {
                    "occ_id": occ.occurrence_id,
                    "page_num": occ.page_num,
                    "kind": occ.match_kind,
                    "score": occ.score,
                }
            )
            highlights_by_page.setdefault(occ.page_num, []).append(
                {
                    "occ_id": occ.occurrence_id,
                    "title": f"{occ.matched_text} ({occ.snippet})" if occ.snippet else occ.matched_text,
                    "pct_title": (
                        f"Shares Allocated %: {occ.pct_text} — {occ.matched_text}"
                        if occ.pct_text
                        else f"Shares Allocated % — {occ.matched_text}"
                    ),
                    "rects": [
                        [round(r.x0, 5), round(r.y0, 5), round(r.x1, 5), round(r.y1, 5)]
                        for r in occ.rects
                    ],
                    "pct_rects": [
                        [round(r.x0, 5), round(r.y0, 5), round(r.x1, 5), round(r.y1, 5)]
                        for r in occ.pct_rects
                    ],
                }
            )

    safe_company_name = html.escape(selected_company.query) if selected_company else ""
    total_occ = len(occurrences_meta)
    clamped_occ_idx = max(0, min(active_occurrence_idx, total_occ - 1)) if total_occ > 0 else 0

    page_cards_html: list[str] = []
    for rpage in rendered_pages:
        page_highlights = highlights_by_page.get(rpage.page_num, [])
        overlay_divs: list[str] = []
        for hl in page_highlights:
            occ_id = int(hl["occ_id"])  # type: ignore[arg-type]
            hl_title = html.escape(str(hl.get("title", "")))
            pct_title = html.escape(str(hl.get("pct_title", "")))
            cls = "hl-box hl-active" if occ_id == clamped_occ_idx else "hl-box"
            for rect in hl["rects"]:  # type: ignore[attr-defined]
                x0, y0, x1, y1 = rect
                left_pct = x0 * 100.0
                top_pct = y0 * 100.0
                width_pct = (x1 - x0) * 100.0
                height_pct = (y1 - y0) * 100.0
                overlay_divs.append(
                    f'<div class="{cls}" data-occ-id="{occ_id}" data-page="{rpage.page_num}" '
                    f'title="{hl_title}" '
                    f'style="left:{left_pct:.4f}%;top:{top_pct:.4f}%;'
                    f'width:{width_pct:.4f}%;height:{height_pct:.4f}%;"></div>'
                )
            pct_cls = "hl-pct-box hl-active" if occ_id == clamped_occ_idx else "hl-pct-box"
            for rect in hl.get("pct_rects", []):  # type: ignore[attr-defined]
                x0, y0, x1, y1 = rect
                left_pct = x0 * 100.0
                top_pct = y0 * 100.0
                width_pct = (x1 - x0) * 100.0
                height_pct = (y1 - y0) * 100.0
                overlay_divs.append(
                    f'<div class="{pct_cls}" data-occ-id="{occ_id}" data-page="{rpage.page_num}" '
                    f'title="{pct_title}" '
                    f'style="left:{left_pct:.4f}%;top:{top_pct:.4f}%;'
                    f'width:{width_pct:.4f}%;height:{height_pct:.4f}%;"></div>'
                )

        overlay_html = "".join(overlay_divs)
        page_cards_html.append(
            f'''
            <div class="page-wrapper" id="pdf-page-{rpage.page_num}" data-page-num="{rpage.page_num}">
              <div class="page-badge">Page {rpage.page_num} of {total_pages}</div>
              <div class="page-canvas" style="aspect-ratio:{rpage.width_px} / {rpage.height_px};">
                <img src="data:image/png;base64,{rpage.png_base64}" alt="PDF Page {rpage.page_num}" draggable="false" />
                <div class="overlay-layer">{overlay_html}</div>
              </div>
            </div>
            '''
        )

    pages_markup = "\n".join(page_cards_html)
    rendered_nums_json = json.dumps([p.page_num for p in rendered_pages])
    occ_meta_json = json.dumps(occurrences_meta)

    if selected_company is not None:
        status_banner = (
            f'<span class="company-pill" title="{safe_company_name}">{safe_company_name}</span>'
            f'<span class="occ-nav">'
            f'  <button type="button" id="btn-prev-occ" class="tb-btn" title="Previous match">&#9664;</button>'
            f'  <span id="occ-counter" class="occ-counter">Match {clamped_occ_idx + 1} / {total_occ}</span>'
            f'  <button type="button" id="btn-next-occ" class="tb-btn" title="Next match">&#9654;</button>'
            f'</span>'
        )
    else:
        status_banner = (
            '<span class="hint-pill">Select a matched company from the side panel to highlight &amp; jump to occurrences</span>'
        )

    page_options = "\n".join(
        f'<option value="{p.page_num}">Page {p.page_num}</option>'
        for p in rendered_pages
    )

    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    height: 100%;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: #1e293b;
    color: #f8fafc;
    overflow: hidden;
  }}
  .viewer-shell {{
    display: flex;
    flex-direction: column;
    height: {viewport_height}px;
    border-radius: 10px;
    overflow: hidden;
    border: 1px solid #334155;
    background: #1e293b;
  }}
  .toolbar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 8px 12px;
    background: #0f172a;
    border-bottom: 1px solid #334155;
    min-height: 46px;
    flex-shrink: 0;
    flex-wrap: wrap;
  }}
  .tb-left, .tb-right {{
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
  }}
  .tb-left {{ flex: 1 1 auto; }}
  .company-pill {{
    display: inline-block;
    max-width: 280px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    background: rgba(245, 158, 11, 0.16);
    color: #fcd34d;
    border: 1px solid rgba(245, 158, 11, 0.45);
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 600;
  }}
  .hint-pill {{
    color: #cbd5e1;
    font-size: 12.5px;
    font-weight: 500;
  }}
  .occ-nav {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    background: #1e293b;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 2px 6px;
  }}
  .occ-counter {{
    font-size: 12px;
    font-weight: 600;
    color: #f8fafc;
    min-width: 72px;
    text-align: center;
  }}
  .tb-btn {{
    background: #1e293b;
    color: #e2e8f0;
    border: 1px solid #475569;
    border-radius: 5px;
    padding: 3px 8px;
    font-size: 12px;
    cursor: pointer;
    line-height: 1.3;
    transition: background 0.12s ease, border-color 0.12s ease;
  }}
  .tb-btn:hover {{
    background: #334155;
    border-color: #64748b;
  }}
  .page-select {{
    background: #1e293b;
    color: #f8fafc;
    border: 1px solid #475569;
    border-radius: 5px;
    padding: 3px 6px;
    font-size: 12px;
    cursor: pointer;
  }}
  .zoom-label {{
    font-size: 12px;
    color: #cbd5e1;
    min-width: 38px;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }}
  .viewport {{
    flex: 1 1 auto;
    overflow-y: auto;
    overflow-x: auto;
    padding: 16px 18px 28px 18px;
    background: #334155;
    scroll-behavior: smooth;
  }}
  .pages-stack {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 18px;
    margin: 0 auto;
    width: var(--zoom-width, 100%);
    max-width: 100%;
    transition: width 0.15s ease;
  }}
  .pages-stack.zoomed-wide {{
    max-width: none;
  }}
  .page-wrapper {{
    width: 100%;
    display: flex;
    flex-direction: column;
    align-items: stretch;
  }}
  .page-badge {{
    align-self: flex-start;
    font-size: 11px;
    font-weight: 600;
    color: #cbd5e1;
    background: rgba(15, 23, 42, 0.72);
    padding: 2px 8px;
    border-radius: 4px 4px 0 0;
    letter-spacing: 0.02em;
  }}
  .page-canvas {{
    position: relative;
    width: 100%;
    background: #ffffff;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.45);
    border-radius: 0 4px 4px 4px;
    overflow: hidden;
  }}
  .page-canvas img {{
    display: block;
    width: 100%;
    height: 100%;
    user-select: none;
  }}
  .overlay-layer {{
    position: absolute;
    inset: 0;
    pointer-events: none;
  }}
  .hl-box {{
    position: absolute;
    background: rgba(250, 204, 21, 0.38);
    border: 1.5px solid rgba(217, 119, 6, 0.88);
    border-radius: 3px;
    pointer-events: auto;
    cursor: pointer;
    transition: background 0.15s ease, box-shadow 0.15s ease;
  }}
  .hl-box.hl-active {{
    background: rgba(249, 115, 22, 0.42);
    border: 2px solid #ea580c;
    box-shadow: 0 0 0 3px rgba(249, 115, 22, 0.32);
    z-index: 2;
    animation: pulseHighlight 1.1s ease-out 1;
  }}
  .hl-pct-box {{
    position: absolute;
    background: rgba(16, 185, 129, 0.28);
    border: 1.5px solid rgba(5, 150, 105, 0.90);
    border-radius: 3px;
    pointer-events: auto;
    cursor: pointer;
    transition: background 0.15s ease, box-shadow 0.15s ease;
  }}
  .hl-pct-box.hl-active {{
    background: rgba(16, 185, 129, 0.42);
    border: 2px solid #047857;
    box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.30);
    z-index: 2;
    animation: pulsePctHighlight 1.1s ease-out 1;
  }}
  @keyframes pulseHighlight {{
    0% {{ box-shadow: 0 0 0 8px rgba(249, 115, 22, 0.45); }}
    100% {{ box-shadow: 0 0 0 3px rgba(249, 115, 22, 0.32); }}
  }}
  @keyframes pulsePctHighlight {{
    0% {{ box-shadow: 0 0 0 8px rgba(16, 185, 129, 0.45); }}
    100% {{ box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.30); }}
  }}
</style>
</head>
<body data-nonce="{click_nonce}">
  <div class="viewer-shell">
    <div class="toolbar">
      <div class="tb-left">
        {status_banner}
      </div>
      <div class="tb-right">
        <select id="page-select" class="page-select" title="Jump to page">
          {page_options}
        </select>
        <span style="font-size:12px;color:#94a3b8;">/ {total_pages}</span>
        <button type="button" id="btn-zoom-out" class="tb-btn" title="Zoom out">&minus;</button>
        <span id="zoom-label" class="zoom-label">100%</span>
        <button type="button" id="btn-zoom-in" class="tb-btn" title="Zoom in">+</button>
        <button type="button" id="btn-zoom-fit" class="tb-btn" title="Fit width">Fit</button>
      </div>
    </div>
    <div class="viewport" id="pdf-viewport">
      <div class="pages-stack" id="pages-stack">
        {pages_markup}
      </div>
    </div>
  </div>

  <script>
  (function() {{
    const occMeta = {occ_meta_json};
    const renderedPages = {rendered_nums_json};
    let activeOccIdx = {clamped_occ_idx};
    let zoomPct = 100;

    const viewport = document.getElementById("pdf-viewport");
    const stack = document.getElementById("pages-stack");
    const zoomLabel = document.getElementById("zoom-label");
    const pageSelect = document.getElementById("page-select");
    const occCounter = document.getElementById("occ-counter");

    function applyZoom(newZoom) {{
      zoomPct = Math.max(60, Math.min(180, newZoom));
      zoomLabel.textContent = zoomPct + "%";
      if (zoomPct > 100) {{
        stack.classList.add("zoomed-wide");
        stack.style.width = zoomPct + "%";
      }} else {{
        stack.classList.remove("zoomed-wide");
        stack.style.width = zoomPct + "%";
      }}
    }}

    function scrollElementCenter(el) {{
      if (!el || !viewport) return;
      const vpRect = viewport.getBoundingClientRect();
      const elRect = el.getBoundingClientRect();
      const targetTop = viewport.scrollTop + (elRect.top - vpRect.top) - (vpRect.height / 2) + (elRect.height / 2);
      viewport.scrollTo({{ top: Math.max(0, targetTop), behavior: "smooth" }});
    }}

    function setActiveOcc(idx, shouldScroll) {{
      if (!occMeta.length) return;
      activeOccIdx = ((idx % occMeta.length) + occMeta.length) % occMeta.length;
      if (occCounter) {{
        occCounter.textContent = "Match " + (activeOccIdx + 1) + " / " + occMeta.length;
      }}
      const boxes = document.querySelectorAll(".hl-box, .hl-pct-box");
      let firstActiveBox = null;
      boxes.forEach((box) => {{
        const oid = parseInt(box.getAttribute("data-occ-id"), 10);
        if (oid === activeOccIdx) {{
          box.classList.add("hl-active");
          if (!firstActiveBox && box.classList.contains("hl-box")) firstActiveBox = box;
        }} else {{
          box.classList.remove("hl-active");
        }}
      }});
      if (!firstActiveBox) {{
        firstActiveBox = document.querySelector(".hl-pct-box.hl-active");
      }}
      const meta = occMeta[activeOccIdx];
      if (meta && pageSelect) {{
        pageSelect.value = String(meta.page_num);
      }}
      if (shouldScroll) {{
        if (firstActiveBox) {{
          scrollElementCenter(firstActiveBox);
        }} else if (meta) {{
          const pgEl = document.getElementById("pdf-page-" + meta.page_num);
          if (pgEl) pgEl.scrollIntoView({{ behavior: "smooth", block: "start" }});
        }}
      }}
    }}

    document.querySelectorAll(".hl-box, .hl-pct-box").forEach((box) => {{
      box.addEventListener("click", () => {{
        const oid = parseInt(box.getAttribute("data-occ-id"), 10);
        setActiveOcc(oid, true);
      }});
    }});

    const prevBtn = document.getElementById("btn-prev-occ");
    const nextBtn = document.getElementById("btn-next-occ");
    if (prevBtn) prevBtn.addEventListener("click", () => setActiveOcc(activeOccIdx - 1, true));
    if (nextBtn) nextBtn.addEventListener("click", () => setActiveOcc(activeOccIdx + 1, true));

    if (pageSelect) {{
      pageSelect.addEventListener("change", () => {{
        const target = document.getElementById("pdf-page-" + pageSelect.value);
        if (target && viewport) {{
          const vpRect = viewport.getBoundingClientRect();
          const tRect = target.getBoundingClientRect();
          const top = viewport.scrollTop + (tRect.top - vpRect.top) - 10;
          viewport.scrollTo({{ top: Math.max(0, top), behavior: "smooth" }});
        }}
      }});
    }}

    document.getElementById("btn-zoom-in").addEventListener("click", () => applyZoom(zoomPct + 20));
    document.getElementById("btn-zoom-out").addEventListener("click", () => applyZoom(zoomPct - 20));
    document.getElementById("btn-zoom-fit").addEventListener("click", () => applyZoom(100));

    // Track current visible page in dropdown while manually scrolling
    const pageEls = document.querySelectorAll(".page-wrapper");
    if ("IntersectionObserver" in window && pageEls.length) {{
      const observer = new IntersectionObserver(
        (entries) => {{
          let best = null;
          entries.forEach((entry) => {{
            if (entry.isIntersecting && (!best || entry.intersectionRatio > best.intersectionRatio)) {{
              best = entry;
            }}
          }});
          if (best && pageSelect) {{
            pageSelect.value = best.target.getAttribute("data-page-num");
          }}
        }},
        {{ root: viewport, threshold: [0.2, 0.5, 0.8] }}
      );
      pageEls.forEach((el) => observer.observe(el));
    }}

    // Initial auto-scroll to active occurrence when a company is clicked
    if (occMeta.length > 0) {{
      requestAnimationFrame(() => {{
        setTimeout(() => setActiveOcc(activeOccIdx, true), 40);
      }});
    }}
  }})();
  </script>
</body>
</html>
'''


def render_pdf_viewer(
    rendered_pages: list[RenderedPage],
    total_pages: int,
    selected_company: Optional[MatchedCompanyResult] = None,
    active_occurrence_idx: int = 0,
    click_nonce: int = 0,
    viewport_height: int = 690,
) -> None:
    """Render the interactive PDF viewer inside Streamlit."""
    viewer_html = build_viewer_html(
        rendered_pages=rendered_pages,
        total_pages=total_pages,
        selected_company=selected_company,
        active_occurrence_idx=active_occurrence_idx,
        click_nonce=click_nonce,
        viewport_height=viewport_height,
    )
    components.html(viewer_html, height=viewport_height + 4, scrolling=False)
