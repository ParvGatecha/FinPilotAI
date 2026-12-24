"""PyMuPDF PDF text extraction and raster fallback rendering."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pymupdf as fitz

from app.core.exceptions import AppError

MIN_NATIVE_TEXT_CHARS = 35
MAX_PDF_PAGES = 50


@dataclass(frozen=True)
class PDFPageContent:
    """Extracted native text, layout blocks, or raster PNG bytes for one PDF page."""

    page_number: int
    native_text: str
    blocks: list[dict[str, Any]]
    needs_ocr: bool
    rendered_png: bytes | None


def extract_pdf_pages(file_bytes: bytes) -> list[PDFPageContent]:
    """Parse PDF bytes via PyMuPDF, falling back to high-DPI PNG render on scanned pages."""
    if not file_bytes.lstrip().startswith(b"%PDF"):
        raise AppError(
            message="Uploaded file does not have a valid PDF signature.",
            code="INVALID_PDF_FILE",
            status_code=400,
        )

    try:
        doc = fitz.open(stream=file_bytes, filetype="pdf")
    except Exception as exc:
        raise AppError(
            message=f"Unable to open PDF document: {exc}",
            code="CORRUPTED_PDF_FILE",
            status_code=400,
        ) from exc

    try:
        if doc.page_count == 0 or doc.page_count > MAX_PDF_PAGES:
            raise AppError(
                message=f"PDF page count ({doc.page_count}) must be between 1 and {MAX_PDF_PAGES}.",
                code="UNSUPPORTED_PAGE_COUNT",
                status_code=400,
            )

        pages: list[PDFPageContent] = []
        for idx in range(doc.page_count):
            page = doc[idx]
            text = page.get_text("text").strip()
            raw_blocks = page.get_text("blocks")
            blocks: list[dict[str, Any]] = [
                {
                    "bbox": [round(float(coord), 2) for coord in b[:4]],
                    "text": str(b[4]).strip(),
                }
                for b in raw_blocks
                if len(b) >= 5 and str(b[4]).strip()
            ]
            alnum_count = sum(1 for ch in text if ch.isalnum())
            needs_ocr = alnum_count < MIN_NATIVE_TEXT_CHARS
            rendered_png: bytes | None = None
            if needs_ocr:
                pixmap = page.get_pixmap(dpi=220, alpha=False)
                rendered_png = pixmap.tobytes("png")

            pages.append(
                PDFPageContent(
                    page_number=idx + 1,
                    native_text=text,
                    blocks=blocks,
                    needs_ocr=needs_ocr,
                    rendered_png=rendered_png,
                )
            )
        return pages
    finally:
        doc.close()
