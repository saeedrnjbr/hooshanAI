"""XLSX extraction preserving sheet/table/header/row/cell identity.

Each detected tabular region is a Block(kind='table') for the existing
parent/child chunker. Typed rows are separately retained for exact queries.
No cross-sheet relationship is fabricated from similarly named columns.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from io import BytesIO
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter, range_boundaries

from app.chunking.types import Block, ParsedDocument
from app.errors import ServiceError

MAX_XLSX_SHEETS = 100
MAX_XLSX_ROWS = 50000
MAX_XLSX_COLUMNS = 256
MAX_XLSX_CELLS = 250000
_SHEET_REF = re.compile(r"(?:'((?:[^']|'')+)'|([A-Za-z_][\w .-]*))!\$?([A-Z]{1,3})\$?(\d+)")


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _display(value: Any) -> str:
    return "" if value is None else str(value)


def parse_xlsx(data: bytes, *, filename: str) -> ParsedDocument:
    try:
        source = load_workbook(BytesIO(data), read_only=False, data_only=False, keep_links=False)
        cached = load_workbook(BytesIO(data), read_only=False, data_only=True, keep_links=False)
    except Exception as exc:
        raise ServiceError("invalid_xlsx", "The downloaded XLSX cannot be opened.") from exc
    try:
        if len(source.worksheets) > MAX_XLSX_SHEETS:
            raise ServiceError("xlsx_too_large", "Workbook has too many sheets.", 413)
        parsed = ParsedDocument(title=filename, blocks=[])
        tables_data: list[dict[str, Any]] = []
        total_cells = 0
        for sheet_index, ws in enumerate(source.worksheets):
            cached_ws = cached[ws.title]
            # Inspect populated cells, not worksheet dimensions; some exports
            # claim a gigantic used range even when the cells are sparse.
            populated = {
                (r, c): cell for (r, c), cell in ws._cells.items()
                if cell.value is not None
            }
            total_cells += len(populated)
            if total_cells > MAX_XLSX_CELLS:
                raise ServiceError("xlsx_too_large", "Workbook exceeds the cell limit.", 413)
            if not populated:
                continue
            if max(r for r, _ in populated) > MAX_XLSX_ROWS or max(c for _, c in populated) > MAX_XLSX_COLUMNS:
                raise ServiceError("xlsx_too_large", "Worksheet exceeds row/column limits.", 413)

            assigned: set[tuple[int, int]] = set()
            regions: list[tuple[int, int, int, int, str]] = []
            for table_name in ws.tables:
                table = ws.tables[table_name]
                min_col, min_row, max_col, max_row = range_boundaries(table.ref)
                regions.append((min_row, max_row, min_col, max_col, table_name))
                assigned.update((r, c) for r in range(min_row, max_row + 1)
                                for c in range(min_col, max_col + 1) if (r, c) in populated)
            # Fallback: consecutive nonempty rows form a region, with the
            # first nonempty row as the header. Each sheet may have several.
            unassigned_rows = sorted({r for r, c in populated if (r, c) not in assigned})
            groups: list[list[int]] = []
            for r in unassigned_rows:
                if not groups or r > groups[-1][-1] + 1:
                    groups.append([r])
                else:
                    groups[-1].append(r)
            for group in groups:
                rmin, rmax = group[0], group[-1]
                cols = [c for (r, c) in populated if rmin <= r <= rmax and (r, c) not in assigned]
                if cols:
                    regions.append((rmin, rmax, min(cols), max(cols), ""))
            regions.sort()
            merged_ranges = [str(x) for x in ws.merged_cells.ranges]
            for min_row, max_row, min_col, max_col, table_name in regions:
                if max_col - min_col + 1 > MAX_XLSX_COLUMNS:
                    raise ServiceError("xlsx_too_large", "Table exceeds column limit.", 413)
                # Avoid including unrelated explicitly declared table cells
                # in the inferred region.
                is_inferred = not table_name
                coords = [c for c in range(min_col, max_col + 1)]
                header = []
                for c in coords:
                    cell = ws.cell(min_row, c)
                    label = _display(cell.value).strip() if (min_row, c) in populated else ""
                    header.append(label or f"Column {get_column_letter(c)}")
                columns = [
                    {"key": get_column_letter(c), "header": label}
                    for c, label in zip(coords, header)
                ]
                table_rows = [tuple(header)]
                structured_rows: list[dict[str, Any]] = []
                for row_no in range(min_row + 1, max_row + 1):
                    record: dict[str, Any] = {}
                    formulas: dict[str, str] = {}
                    references: list[dict[str, Any]] = []
                    text_row = []
                    for c in coords:
                        letter = get_column_letter(c)
                        cell = ws.cell(row_no, c)
                        value = cell.value
                        if is_inferred and (row_no, c) in assigned:
                            value = None
                        if cell.data_type == "f" and value is not None:
                            formulas[letter] = str(value)
                            cached_value = cached_ws.cell(row_no, c).value
                            if cached_value is None:
                                parsed.warnings.append(
                                    f"xlsx_formula_without_cache:{ws.title}!{letter}{row_no}"
                                )
                            value = cached_value
                            for match in _SHEET_REF.finditer(formulas[letter]):
                                references.append({
                                    "from_cell": f"{letter}{row_no}",
                                    "sheet": (match.group(1) or match.group(2)).replace("''", "'"),
                                    "cell": f"{match.group(3)}{match.group(4)}",
                                    "formula": formulas[letter],
                                })
                        record[letter] = _json_value(value)
                        text_row.append(_display(value) if value is not None else
                                        (f"[formula: {formulas[letter]}; no cached value]" if letter in formulas else ""))
                    # No duplicate blank rows, but preserve partially filled rows.
                    if not any(value is not None and value != "" for value in record.values()) and not formulas:
                        continue
                    table_rows.append(tuple(text_row))
                    structured_rows.append({
                        "row_number": row_no,
                        "values": record,
                        "formulas": formulas,
                        "references": references,
                    })
                if not structured_rows:
                    continue
                ref = f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{max_row}"
                table_id = f"{ws.title}!{ref}"
                tables_data.append({
                    "sheet_name": ws.title, "sheet_index": sheet_index,
                    "table_name": table_name or None, "range_ref": ref,
                    "header_row": min_row, "columns": columns,
                    "merged_ranges": merged_ranges,
                    "rows": structured_rows,
                })
                block_index = len(parsed.blocks)
                parsed.blocks.append(Block(
                    index=block_index, kind="table", section_id=block_index + 1,
                    section_path=(ws.title, table_name or ref),
                    source_ref=f"xlsx:{table_id}",
                    table_rows=tuple(table_rows), header_rows=1,
                    attributes={
                        "sheet": ws.title, "range": ref, "header_row": min_row,
                        "data_row_numbers": [x["row_number"] for x in structured_rows],
                        "columns": columns, "table_name": table_name,
                    },
                ))
        parsed.structured_tables = tables_data
        if not parsed.blocks:
            raise ServiceError("empty_document", "XLSX has no tabular data rows.")
        return parsed
    finally:
        source.close()
        cached.close()
