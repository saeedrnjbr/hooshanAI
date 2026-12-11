"""Optional Docling PDF layout parser, normalized to Riton's shared Block model.

Docling is intentionally imported lazily. Enable it with
PDF_PARSER_BACKEND=docling and install the project's ``docling`` extra.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from app.chunking.types import Block, ParsedDocument
from app.config import Settings
from app.errors import ServiceError


def _provenance(item: Any) -> dict[str, Any]:
    prov = list(getattr(item, "prov", None) or [])
    if not prov:
        return {}
    first = prov[0]
    result: dict[str, Any] = {"page": first.page_no}
    bbox = getattr(first, "bbox", None)
    if bbox is not None:
        result["bbox"] = [round(float(getattr(bbox, side)), 2) for side in ("l", "t", "r", "b")]
        result["bbox_origin"] = str(getattr(bbox, "coord_origin", ""))
    all_pages = sorted({int(p.page_no) for p in prov})
    if len(all_pages) > 1:
        result["pages"] = all_pages
    return result


def parse_pdf_docling(data: bytes, *, filename: str, settings: Settings) -> ParsedDocument:
    try:
        from docling.datamodel.base_models import DocumentStream, InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:
        raise ServiceError(
            "docling_not_installed",
            "Install the Docling extra with `uv sync --extra docling` to use PDF_PARSER_BACKEND=docling.",
        ) from exc

    try:
        options = PdfPipelineOptions()
        options.do_ocr = settings.pdf_ocr_enabled
        options.do_table_structure = True
        converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
        )
        result = converter.convert(
            DocumentStream(name="document.pdf", stream=BytesIO(data)),
            max_num_pages=settings.pdf_max_pages,
            max_file_size=settings.max_file_bytes,
        )
        doc = result.document
    except Exception as exc:
        raise ServiceError("pdf_conversion_failed", "Docling could not convert the PDF.") from exc

    title = str(getattr(doc, "name", "") or Path(filename).stem or "Untitled PDF")
    section_path: list[tuple[int, str]] = []
    section_id = 0
    blocks: list[Block] = []
    warnings: list[str] = []
    for item, hierarchy_level in doc.iterate_items():
        label = str(getattr(item, "label", "")).lower().split(".")[-1]
        source_ref = str(getattr(item, "self_ref", f"#/item/{len(blocks)}"))
        attributes = {**_provenance(item), "docling_label": label, "docling_ref": source_ref}
        text = str(getattr(item, "text", "") or "").strip()
        if label in {"section_header", "title"} and text:
            level = max(1, int(getattr(item, "level", None) or hierarchy_level or 1))
            if label == "title":
                title = text
                level = 1
            while section_path and section_path[-1][0] >= level:
                section_path.pop()
            section_path.append((level, text))
            section_id += 1
            continue
        if label == "table":
            try:
                table_frame = item.export_to_dataframe(doc=doc)
                # Export as a rectangular text grid, preserving column names.
                rows = (tuple(str(value) for value in table_frame.columns),) + tuple(
                    tuple("" if value is None else str(value) for value in row)
                    for row in table_frame.itertuples(index=False, name=None)
                )
                if any(value.strip() for row in rows for value in row):
                    blocks.append(Block(
                        index=len(blocks), kind="table", section_id=section_id,
                        section_path=tuple(value for _, value in section_path),
                        source_ref=source_ref, table_rows=rows, header_rows=1,
                        attributes=attributes,
                    ))
            except Exception:
                warnings.append(f"docling_table_export_failed: Could not export {source_ref}.")
            continue
        if not text:
            continue
        if label not in {"text", "paragraph", "list_item", "caption", "footnote", "formula", "code", "subtitle", "page_header", "page_footer"}:
            # Prefer meaningful readable text over dropping unusual text items.
            attributes["unrecognized_label"] = label
        blocks.append(Block(
            index=len(blocks), kind="list" if label == "list_item" else "text",
            section_id=section_id,
            section_path=tuple(value for _, value in section_path),
            source_ref=source_ref, text=text, attributes=attributes,
        ))
    if not blocks:
        warnings.append("pdf_no_extractable_content: Docling did not extract usable text or tables.")
    return ParsedDocument(title=title, blocks=blocks, warnings=warnings)
