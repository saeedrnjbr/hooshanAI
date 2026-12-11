"""Read DOCX body blocks without flattening document order or section context.

This module deliberately does not render Word. Source anchors refer to XML body
positions, not page numbers. Unsupported Word features are reported in warnings.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

from app.chunking.types import Block, ParsedDocument
from app.errors import ServiceError

MAX_TABLE_GRID_CELLS = 100_000
MAX_TABLE_COLUMNS = 2_000
MAX_NESTED_TABLE_DEPTH = 10
MAX_BODY_BLOCKS = 100_000


def _warn(warnings: list[str], message: str) -> None:
    if message not in warnings:
        warnings.append(message)


def _style_chain(paragraph: Paragraph) -> Iterator[Any]:
    style = paragraph.style
    visited: set[str] = set()
    while style is not None and style.style_id not in visited:
        visited.add(style.style_id)
        yield style
        style = style.base_style


def _property_chain(paragraph: Paragraph) -> Iterator[Any]:
    if paragraph._p.pPr is not None:
        yield paragraph._p.pPr
    for style in _style_chain(paragraph):
        if style.element.pPr is not None:
            yield style.element.pPr


def _heading_level(paragraph: Paragraph) -> int | None:
    # Direct formatting overrides inherited style settings, including outline 9
    # (body text), which must not fall through to a Heading-n style name.
    for properties in _property_chain(paragraph):
        outline = properties.find(qn("w:outlineLvl"))
        if outline is not None:
            try:
                level = int(outline.get(qn("w:val"), "9"))
            except ValueError:
                return None
            return level + 1 if 0 <= level <= 8 else None
    for style in _style_chain(paragraph):
        for value in (style.name or "", style.style_id or ""):
            match = re.fullmatch(r"heading\s*([1-9])", value, re.IGNORECASE)
            if match:
                return int(match.group(1))
    return None


def _has_style(paragraph: Paragraph, name: str) -> bool:
    return any(
        (style.name or "").casefold() == name.casefold()
        or (style.style_id or "").casefold() == name.casefold()
        for style in _style_chain(paragraph)
    )


def _numbering_definitions(document: DocumentObject) -> dict[tuple[int, int], dict[str, Any]]:
    try:
        root = document.part.numbering_part.element
    except (KeyError, AttributeError):
        return {}
    abstracts: dict[int, dict[int, dict[str, Any]]] = {}
    for abstract in root.findall(qn("w:abstractNum")):
        abstract_id = int(abstract.get(qn("w:abstractNumId")))
        levels: dict[int, dict[str, Any]] = {}
        for level in abstract.findall(qn("w:lvl")):
            level_id = int(level.get(qn("w:ilvl"), "0"))
            fmt = level.find(qn("w:numFmt"))
            template = level.find(qn("w:lvlText"))
            levels[level_id] = {
                "number_format": fmt.get(qn("w:val")) if fmt is not None else None,
                "marker_template": template.get(qn("w:val")) if template is not None else None,
            }
        abstracts[abstract_id] = levels
    result: dict[tuple[int, int], dict[str, Any]] = {}
    for number in root.findall(qn("w:num")):
        number_id = int(number.get(qn("w:numId")))
        reference = number.find(qn("w:abstractNumId"))
        if reference is None:
            continue
        for level_id, values in abstracts.get(int(reference.get(qn("w:val"))), {}).items():
            result[number_id, level_id] = values
    return result


def _list_metadata(
    paragraph: Paragraph, definitions: dict[tuple[int, int], dict[str, Any]]
) -> dict[str, Any] | None:
    number_id: int | None = None
    level: int | None = None
    for properties in _property_chain(paragraph):
        numbering = properties.find(qn("w:numPr"))
        if numbering is None:
            continue
        number_node = numbering.find(qn("w:numId"))
        level_node = numbering.find(qn("w:ilvl"))
        if number_id is None and number_node is not None:
            number_id = int(number_node.get(qn("w:val"), "0"))
        if level is None and level_node is not None:
            level = int(level_node.get(qn("w:val"), "0"))
        if number_id == 0:
            return None
    if number_id is not None:
        level = level or 0
        return {
            "numbering_id": number_id,
            "list_level": level,
            **definitions.get((number_id, level), {}),
            "automatic_marker_rendered": False,
        }
    for style in _style_chain(paragraph):
        if re.match(r"^list\s*(bullet|number)", style.name or "", re.IGNORECASE):
            return {"list_level": level or 0, "automatic_marker_rendered": False}
    return None


def _part_feature_warnings(document: DocumentObject, warnings: list[str]) -> None:
    body = document.element.body
    features = (
        (("w:footnoteReference",), "footnotes_omitted: Footnote bodies are not extracted."),
        (("w:endnoteReference",), "endnotes_omitted: Endnote bodies are not extracted."),
        (
            ("w:drawing", "w:pict"),
            "images_omitted: Images, drawings, and charts are not OCR-processed.",
        ),
        (("w:txbxContent",), "textboxes_omitted: Text inside text boxes is not extracted."),
        (
            ("w:ins", "w:del", "w:moveFrom", "w:moveTo"),
            "tracked_changes: Revision-contained content may be omitted; accept or reject tracked changes before indexing.",
        ),
        (("w:sdt",), "content_controls: Content inside Word content controls may be omitted."),
        (
            ("m:oMath", "m:oMathPara"),
            "equations_omitted: Native Word equations are not converted to text.",
        ),
        (
            ("w:altChunk",),
            "embedded_content_omitted: Embedded alternative document content is not extracted.",
        ),
        (
            ("w:fldSimple", "w:instrText"),
            "fields_not_evaluated: Field instructions are not evaluated; cached visible text may be present.",
        ),
    )
    for tags, message in features:
        if any(next(body.iter(qn(tag)), None) is not None for tag in tags):
            _warn(warnings, message)
    for part in document.part.package.parts:
        name = str(part.partname)
        if not (name.startswith("/word/header") or name.startswith("/word/footer")):
            continue
        root = getattr(part, "element", None)
        if root is not None and any(
            element.text or element.tag in {qn("w:drawing"), qn("w:tbl")}
            for element in root.iter()
            if element.tag in {qn("w:t"), qn("w:drawing"), qn("w:tbl")}
        ):
            _warn(
                warnings,
                "headers_footers_omitted: Page headers and footers are not included in body chunks.",
            )
            break


def _cell_text(cell: _Cell, warnings: list[str], cache: dict[Any, str], depth: int) -> str:
    if cell._tc in cache:
        return cache[cell._tc]
    pieces: list[str] = []
    for item in cell.iter_inner_content():
        if isinstance(item, Paragraph):
            if item.text:
                pieces.append(item.text)
        else:
            _warn(
                warnings,
                "nested_tables: Nested tables are represented as tab-separated rows inside their containing cell.",
            )
            rows, _, _ = _table_data(item, warnings, cache, depth + 1)
            pieces.append("\n".join("\t".join(row) for row in rows))
    result = "\n".join(pieces)
    cache[cell._tc] = result
    return result


def _table_data(
    table: Table, warnings: list[str], cache: dict[Any, str], depth: int = 0
) -> tuple[tuple[tuple[str, ...], ...], int, dict[str, Any]]:
    if depth > MAX_NESTED_TABLE_DEPTH:
        raise ServiceError("table_too_complex", "Nested Word tables exceed the supported depth.")
    rows = table.rows
    if len(rows) > MAX_TABLE_GRID_CELLS:
        raise ServiceError("table_too_complex", "The Word table has too many rows.")
    raw: list[tuple[str, ...]] = []
    header_rows = 0
    consecutive_headers = True
    merged = False
    omitted = False
    grid_cells = 0
    for row in rows:
        before, after = row.grid_cols_before, row.grid_cols_after
        # Check spans BEFORE row.cells expands them. An invalid huge gridSpan
        # must not cause unbounded allocation in python-docx.
        spans = [tc.grid_span for tc in row._tr.tc_lst]
        width = before + after + sum(spans)
        if min([before, after, *spans], default=0) < 0 or any(span < 1 for span in spans):
            raise ServiceError("invalid_docx", "The Word table has invalid grid spans.")
        grid_cells += width
        if width > MAX_TABLE_COLUMNS or grid_cells > MAX_TABLE_GRID_CELLS:
            raise ServiceError(
                "table_too_complex", "The Word table exceeds the supported grid size."
            )
        if before or after:
            omitted = True
        if any(span > 1 for span in spans) or any(tc.vMerge is not None for tc in row._tr.tc_lst):
            merged = True
        values = tuple(_cell_text(cell, warnings, cache, depth) for cell in row.cells)
        raw.append(("",) * before + values + ("",) * after)
        properties = row._tr.trPr
        header = properties.find(qn("w:tblHeader")) if properties is not None else None
        is_header = header is not None and header.get(qn("w:val"), "true").casefold() not in {
            "0",
            "false",
            "off",
        }
        if consecutive_headers and is_header:
            header_rows += 1
        else:
            consecutive_headers = False
    width = max((len(row) for row in raw), default=0)
    if width * len(raw) > MAX_TABLE_GRID_CELLS:
        raise ServiceError(
            "table_too_complex", "The normalized Word table exceeds the supported grid size."
        )
    normalized = tuple(row + ("",) * (width - len(row)) for row in raw)
    if merged:
        _warn(
            warnings,
            "merged_table_cells: Merged cells are expanded across their occupied grid positions; original visual spans are not reproduced.",
        )
    return (
        normalized,
        header_rows,
        {
            "table_columns": width,
            "table_rows": len(raw),
            "expanded_merged_cells": merged,
            "omitted_grid_cells_padded": omitted,
            "explicit_header_rows": header_rows,
        },
    )


def parse_docx(data: bytes, *, filename: str) -> ParsedDocument:
    """Extract ordered body blocks, section paths, table grids, and provenance.

    ``source_ref`` is a one-based XPath-like location in ``word/document.xml``.
    ``index`` is a zero-based body-child position and may contain gaps for
    headings and empty paragraphs. ``section_id`` changes at *every* heading,
    including duplicate heading titles.
    """
    try:
        document = Document(BytesIO(data))
        return _parse_document(document, filename=filename)
    except ServiceError:
        raise
    except Exception as exc:
        raise ServiceError(
            "invalid_docx", "The file is not a readable, supported DOCX document."
        ) from exc


def _parse_document(document: DocumentObject, *, filename: str) -> ParsedDocument:
    warnings: list[str] = []
    _part_feature_warnings(document, warnings)
    title = document.core_properties.title.strip()
    title_style_seen = False
    blocks: list[Block] = []
    path: list[tuple[int, str]] = []
    section_id = 0
    heading_count = 0
    numbering = _numbering_definitions(document)
    body_positions = {element: index for index, element in enumerate(document.element.body)}
    sibling_counts: dict[str, int] = {}
    source_refs: dict[Any, str] = {}
    for element in document.element.body:
        name = element.tag.rsplit("}", 1)[-1]
        sibling_counts[name] = sibling_counts.get(name, 0) + 1
        source_refs[element] = (
            f"/word/document.xml/w:document/w:body/w:{name}[{sibling_counts[name]}]"
        )
    cell_cache: dict[Any, str] = {}
    previous_caption: str | None = None
    for item in document.iter_inner_content():
        if len(blocks) >= MAX_BODY_BLOCKS:
            raise ServiceError(
                "document_too_complex", "The Word document has too many body blocks."
            )
        element = item._element
        index = body_positions[element]
        source_ref = source_refs[element]
        if isinstance(item, Paragraph):
            text = item.text
            if not text.strip():
                continue
            if _has_style(item, "Title") and not title_style_seen:
                # Visible title text is the author's document content. Package
                # properties may still contain an old template's title.
                title = text.strip()
                title_style_seen = True
                previous_caption = None
                continue
            heading_level = _heading_level(item)
            if heading_level is not None:
                while path and path[-1][0] >= heading_level:
                    path.pop()
                path.append((heading_level, text.strip()))
                section_id += 1
                heading_count += 1
                previous_caption = None
                continue
            metadata = _list_metadata(item, numbering)
            attributes: dict[str, Any] = {"style_name": item.style.name if item.style else None}
            if metadata is not None:
                attributes.update(metadata)
                _warn(
                    warnings,
                    "automatic_list_markers: List nesting and numbering metadata are retained; Word-generated bullet/number labels are not rendered into source text.",
                )
            is_caption = _has_style(item, "Caption")
            if is_caption:
                attributes["caption"] = True
            blocks.append(
                Block(
                    index=index,
                    kind="list" if metadata is not None else "text",
                    section_id=section_id,
                    section_path=tuple(value for _, value in path),
                    source_ref=source_ref,
                    text=text,
                    attributes=attributes,
                )
            )
            previous_caption = text if is_caption else None
        else:
            rows, headers, attributes = _table_data(item, warnings, cell_cache)
            if not any(value.strip() for row in rows for value in row):
                continue
            if previous_caption is not None:
                attributes["caption"] = previous_caption
            blocks.append(
                Block(
                    index=index,
                    kind="table",
                    section_id=section_id,
                    section_path=tuple(value for _, value in path),
                    source_ref=source_ref,
                    table_rows=rows,
                    header_rows=headers,
                    attributes=attributes,
                )
            )
            previous_caption = None
    if heading_count == 0:
        _warn(
            warnings,
            "no_headings: No Word heading styles or outline levels were found; chunking falls back to paragraph and sentence boundaries.",
        )
    populated_sections = {block.section_id for block in blocks}
    if any(section not in populated_sections for section in range(1, section_id + 1)):
        _warn(
            warnings,
            "heading_only_sections: Headings without body content are retained in descendant paths when applicable, but do not produce standalone chunks.",
        )
    if not title:
        title = Path(filename).stem or filename or "Untitled document"
    return ParsedDocument(title=title, blocks=blocks, warnings=warnings)
