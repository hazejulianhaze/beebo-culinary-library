"""Safe EPUB/PDF conversion and visual-ink pixel verification (`Check Zero-B`).

Works fail-soft when `pymupdf` is not installed (allowing the library server,
search, reader, and Markdown/text ingestion to run on pure Python stdlib).
"""
from __future__ import annotations

import json
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .guardrails import clean_ocr_text

try:
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
except ImportError:
    pymupdf = None


SAFE_OVERRIDE_CSS = """
html, body { background-color: #ffffff !important; color: #141414 !important; opacity: 1 !important; visibility: visible !important; }
p, div, span, li, td, th, h1, h2, h3, h4, h5, h6 { opacity: 1 !important; visibility: visible !important; }
"""


def has_pymupdf() -> bool:
    return pymupdf is not None


def render_pdf_page_png(pdf_path: Path, page_num: int, dpi: int = 150) -> tuple[bytes, int] | None:
    """Render 1-indexed `page_num` from `pdf_path` as PNG bytes, returning `(png_bytes, total_pages)`."""
    if pymupdf is None or not pdf_path.is_file():
        return None
    doc = pymupdf.open(str(pdf_path))
    try:
        total = len(doc)
        if total == 0:
            return None
        idx = max(0, min(total - 1, int(page_num) - 1))
        pix = doc[idx].get_pixmap(dpi=max(72, min(240, int(dpi))), alpha=False)
        return pix.tobytes("png"), total
    finally:
        doc.close()


def pdf_page_count(pdf_path: Path) -> int:
    if pymupdf is None or not pdf_path.is_file():
        return 0
    doc = pymupdf.open(str(pdf_path))
    try:
        return len(doc)
    finally:
        doc.close()


def extract_two_column_pdf_page(pdf_path: Path, page_num: int) -> tuple[str, str] | None:
    """Extract `(left_column_text, right_column_text)` from a two-column PDF page
    using geometric PyMuPDF clip rectangles (`0..0.52*W` and `0.48*W..W`)."""
    if pymupdf is None or not pdf_path.is_file():
        return None
    doc = pymupdf.open(str(pdf_path))
    try:
        if page_num < 1 or page_num > len(doc):
            return None
        page = doc[page_num - 1]
        r = page.rect
        left_txt = clean_ocr_text(page.get_text("text", clip=pymupdf.Rect(0, 0, r.width * 0.52, r.height)) or "")
        right_txt = clean_ocr_text(page.get_text("text", clip=pymupdf.Rect(r.width * 0.48, 0, r.width, r.height)) or "")
        return left_txt, right_txt
    finally:
        doc.close()


def page_ink_ratio(page: Any, dpi: int = 42, body_only: bool = True) -> float:
    """Return fraction of dark (<242) pixels in rendered page body (7% top/bottom trimmed)."""
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    samples = pix.samples
    if not samples or pix.height < 8 or pix.width < 8:
        return 0.0
    band = int(pix.height * 0.07) if body_only and pix.height >= 20 else 0
    w, stride = pix.width, pix.stride
    dark = total = 0
    for r in range(band, pix.height - band):
        row = samples[r * stride : r * stride + w]
        total += len(row)
        dark += sum(1 for b in row if b < 242)
    return (dark / total) if total else 0.0


def get_visually_blank_pages_cached(
    pdf_path: Path,
    candidate_pages: list[int] | None = None,
    work_dir: Path | None = None,
) -> set[int]:
    """Return 1-indexed pages in `pdf_path` whose body renders blank (`ink < 0.0015`),
    memoized in `<work_dir>/visual_ink_cache.json` keyed by `(size, mtime_ns)`."""
    if pymupdf is None or not pdf_path.is_file():
        return set()
    st = pdf_path.stat()
    cache_file = (work_dir / "visual_ink_cache.json") if work_dir and work_dir.is_dir() else None
    tested: set[int] = set()
    blanks: set[int] = set()

    if cache_file and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("size") == st.st_size and cached.get("mtime_ns") == st.st_mtime_ns:
                tested = {int(x) for x in (cached.get("tested") or [])}
                blanks = {int(x) for x in (cached.get("blank") or [])}
        except Exception:
            pass

    doc = pymupdf.open(str(pdf_path))
    try:
        total = len(doc)
        wanted = [p for p in (candidate_pages or list(range(1, total + 1))) if 1 <= int(p) <= total]
        missing = [int(p) for p in wanted if int(p) not in tested]
        if missing:
            for p in missing:
                ink = page_ink_ratio(doc[p - 1], dpi=42, body_only=True)
                tested.add(p)
                if ink < 0.0015:
                    blanks.add(p)
            if cache_file:
                try:
                    cache_file.write_text(
                        json.dumps({
                            "size": st.st_size,
                            "mtime_ns": st.st_mtime_ns,
                            "tested": sorted(tested),
                            "blank": sorted(blanks),
                        }),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
        return {int(p) for p in wanted if int(p) in blanks}
    finally:
        doc.close()


def convert_epub_to_safe_pdf(epub_path: Path, out_pdf: Path) -> Path:
    """Convert an EPUB to a clean PDF, stripping font-obfuscation locks and white-on-white CSS."""
    if pymupdf is None:
        raise RuntimeError("PyMuPDF (`pip install pymupdf`) is required for EPUB/PDF ingestion.")
    with tempfile.TemporaryDirectory(prefix="beebo_epub_") as tmp:
        tmp_dir = Path(tmp)
        clean_epub = tmp_dir / "sanitized.epub"
        with zipfile.ZipFile(epub_path, "r") as zin, zipfile.ZipFile(clean_epub, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "META-INF/encryption.xml":
                    continue
                data = zin.read(item.filename)
                if item.filename.lower().endswith(".css"):
                    css_txt = data.decode("utf-8", errors="replace") + "\n" + SAFE_OVERRIDE_CSS
                    data = css_txt.encode("utf-8")
                zout.writestr(item, data)
        doc = pymupdf.open(str(clean_epub))
        pdf_bytes = doc.convert_to_pdf()
        doc.close()
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(pdf_bytes)
    return out_pdf


def extract_pdf_pages_and_audit_ink(pdf_path: Path, work_dir: Path | None = None) -> dict[str, Any]:
    """Extract cleaned per-page text and run Check Zero-B visual-ink verification."""
    if pymupdf is None:
        raise RuntimeError("PyMuPDF (`pip install pymupdf`) is required for PDF extraction.")
    doc = pymupdf.open(str(pdf_path))
    pages: list[dict[str, Any]] = []
    blank_text_pages: list[int] = []
    visually_blank_pages: list[int] = []
    try:
        for i in range(len(doc)):
            page = doc[i]
            pg_num = i + 1
            txt = clean_ocr_text(page.get_text("text") or "")
            ink = page_ink_ratio(page, dpi=42, body_only=True)
            if ink < 0.0015:
                visually_blank_pages.append(pg_num)
                if len(txt) >= 25:
                    blank_text_pages.append(pg_num)
            pages.append({
                "page": pg_num,
                "text": txt,
                "ink_ratio": round(ink, 5),
                "needs_vision_ocr": len(re.sub(r"\s+", "", txt)) < 20 and ink >= 0.004,
            })
        if work_dir and work_dir.is_dir():
            st = pdf_path.stat()
            try:
                (work_dir / "visual_ink_cache.json").write_text(
                    json.dumps({
                        "size": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "tested": list(range(1, len(pages) + 1)),
                        "blank": visually_blank_pages,
                    }),
                    encoding="utf-8",
                )
            except Exception:
                pass
    finally:
        doc.close()
    return {
        "page_count": len(pages),
        "blank_text_pages": blank_text_pages,
        "visually_blank_pages": visually_blank_pages,
        "pages": pages,
    }
