"""PDF text, layout and table extraction into the shared structure-aware chunk format.

Page numbers in source spans are 1-based. OCR uses local Tesseract only on
pages with no meaningful native text, and is opt-in/configurable via Settings.
"""

from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any

import pymupdf

from app.chunking.types import Block, ParsedDocument
from app.config import Settings
from app.errors import ServiceError

MAX_PDF_BLOCKS = 100_000
MAX_TABLE_CELLS = 100_000


def _rectangle(value: Any) -> tuple[float, float, float, float]:
    return tuple(round(float(v), 2) for v in value)  # type: ignore[return-value]


def _overlaps_table(bbox: Any, tables: list[Any]) -> bool:
    a = pymupdf.Rect(bbox)
    if not a.get_area():
        return False
    for table in tables:
        intersection = a & pymupdf.Rect(table.bbox)
        if intersection.get_area() / a.get_area() > 0.45:
            return True
    return False


def parse_pdf(data: bytes, *, filename: str, settings: Settings) -> ParsedDocument:
    if not data.startswith(b"%PDF-"):
        raise ServiceError("invalid_pdf", "The downloaded file is not a PDF document.")
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ServiceError("invalid_pdf", "The downloaded PDF could not be opened.") from exc

    with document:
        if document.needs_pass:
            raise ServiceError("encrypted_document", "Password-protected PDFs are unsupported.")
        if document.page_count > settings.pdf_max_pages:
            raise ServiceError("pdf_too_large", "The PDF exceeds PDF_MAX_PAGES.", 413)
        if not document.page_count:
            raise ServiceError("empty_document", "The PDF has no pages.")
        raw_pages: list[list[tuple[float, float, str, dict[str, Any]]]] = []
        warnings: list[str] = []
        sizes: list[float] = []
        for page_index in range(document.page_count):
            page = document.load_page(page_index)
            page_number = page_index + 1
            text_page = page.get_textpage()
            native = page.get_text("text", textpage=text_page)
            using_ocr = False
            if len(native.strip()) < 12:
                if settings.pdf_ocr_enabled:
                    try:
                        text_page = page.get_textpage_ocr(
                            language=settings.pdf_ocr_language,
                            dpi=settings.pdf_ocr_dpi,
                            full=True,
                        )
                        using_ocr = True
                        warnings.append(f"pdf_ocr_page_{page_number}: OCR used on PDF page {page_number}.")
                    except Exception as exc:
                        raise ServiceError(
                            "pdf_ocr_unavailable",
                            "PDF OCR failed: install Tesseract and language data, or disable PDF_OCR_ENABLED.",
                            422,
                        ) from exc
                else:
                    warnings.append(f"pdf_no_text_page_{page_number}: PDF page has no extractable text and OCR is disabled.")
            page_items: list[tuple[float, float, str, dict[str, Any]]] = []
            tables: list[Any] = []
            if not using_ocr:
                try:
                    tables = list(page.find_tables().tables)
                except Exception:
                    warnings.append(f"pdf_table_detection_page_{page_number}: Table detection failed; extracted text is still included.")
            for table_index, table in enumerate(tables, 1):
                try:
                    matrix = table.extract()
                    cells = sum(len(row) for row in matrix)
                    if cells > MAX_TABLE_CELLS:
                        raise ServiceError("table_too_complex", "PDF table has too many cells.", 413)
                    rows = tuple(tuple(str(cell or "").strip() for cell in row) for row in matrix)
                    if rows and any(cell for row in rows for cell in row):
                        page_items.append((float(table.bbox[1]), float(table.bbox[0]), "table", {
                            "rows": rows, "page": page_number, "bbox": _rectangle(table.bbox),
                            "reference": f"pdf:page={page_number}:table={table_index}",
                        }))
                except ServiceError:
                    raise
                except Exception:
                    warnings.append(f"pdf_table_extract_page_{page_number}: One detected table could not be extracted.")
            page_dict = page.get_text("dict", textpage=text_page)
            for block_index, region in enumerate(page_dict.get("blocks", []), 1):
                if region.get("type") != 0 or _overlaps_table(region.get("bbox", (0, 0, 0, 0)), tables):
                    continue
                lines = []
                for line in region.get("lines", []):
                    spans = [span for span in line.get("spans", []) if span.get("text", "").strip()]
                    if not spans:
                        continue
                    text = "".join(span.get("text", "") for span in line.get("spans", [])).strip()
                    if text:
                        lines.append(text)
                        if not using_ocr:
                            sizes.extend(float(span.get("size", 0)) for span in spans if span.get("size", 0) > 0)
                if not lines:
                    continue
                span_lines = [span for line in region.get("lines", []) for span in line.get("spans", []) if span.get("text", "").strip()]
                font_size = max((float(span.get("size", 0)) for span in span_lines), default=0)
                is_bold = any("bold" in str(span.get("font", "")).lower() for span in span_lines)
                page_items.append((float(region["bbox"][1]), float(region["bbox"][0]), "text", {
                    "text": "\n".join(lines), "page": page_number,
                    "bbox": _rectangle(region["bbox"]), "font_size": font_size,
                    "bold": is_bold, "ocr": using_ocr,
                    "reference": f"pdf:page={page_number}:block={block_index}",
                }))
            raw_pages.append(sorted(page_items, key=lambda item: (round(item[0] / 5), item[1], item[0])))

        typical_size = statistics.median(sizes) if sizes else 0
        title = str(document.metadata.get("title") or "").strip() or Path(filename).stem or "Untitled PDF"
        path: list[tuple[int, str]] = []
        section_id = 0
        blocks: list[Block] = []
        for page in raw_pages:
            for _, _, kind, attributes in page:
                if len(blocks) >= MAX_PDF_BLOCKS:
                    raise ServiceError("document_too_complex", "The PDF contains too many blocks.", 413)
                if kind == "table":
                    blocks.append(Block(
                        index=len(blocks), kind="table", section_id=section_id,
                        section_path=tuple(value for _, value in path),
                        source_ref=attributes["reference"], table_rows=attributes["rows"],
                        header_rows=0,
                        attributes={k: v for k, v in attributes.items() if k != "rows"},
                    ))
                    continue
                text = attributes["text"].strip()
                # Conservative heuristic: a short, larger/bold line can be a heading.
                # OCR text lacks reliable sizes; do not invent headings there.
                heading = (
                    not attributes["ocr"] and typical_size > 0
                    and len(text) <= 120 and len(text.splitlines()) <= 2
                    and (attributes["font_size"] >= typical_size * 1.28
                         or (attributes["bold"] and attributes["font_size"] >= typical_size * 1.09))
                    and not re.search(r"[.!?؟؛]\s*$", text)
                )
                if heading:
                    level = 1 if attributes["font_size"] >= typical_size * 1.65 else 2
                    while path and path[-1][0] >= level:
                        path.pop()
                    path.append((level, text.replace("\n", " ")))
                    section_id += 1
                    continue
                blocks.append(Block(
                    index=len(blocks), kind="text", section_id=section_id,
                    section_path=tuple(value for _, value in path),
                    source_ref=attributes["reference"], text=text,
                    attributes={k: v for k, v in attributes.items() if k != "text"},
                ))
        if not blocks:
            warnings.append("pdf_no_extractable_content: No usable text or tables were found.")
        if typical_size == 0:
            warnings.append("pdf_no_font_structure: Headings could not be inferred from font sizes.")
        return ParsedDocument(title=title, blocks=blocks, warnings=warnings)
