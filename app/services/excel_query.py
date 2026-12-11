"""Bounded, parameterized exact lookups and numeric aggregates over XLSX cells.

No LLM-generated SQL. Column references are resolved from persisted workbook
schema, and numeric arithmetic uses Decimal rather than floating-point LLM text.
"""

from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.errors import ServiceError
from app.models import ChunkingState, ExcelRow, ExcelSheet


class ExcelQueryRequest(BaseModel):
    sheet: str = Field(min_length=1, max_length=255)
    range_ref: str | None = None
    column: str | None = Field(default=None, max_length=200)
    equals: str | int | float | bool | None = None
    operation: Literal["rows", "count", "sum", "avg", "min", "max"] = "rows"
    value_column: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=50000)


def _get_sheet(session: Session, document_id: UUID, generation: UUID,
               sheet_name: str, range_ref: str | None) -> ExcelSheet:
    query = select(ExcelSheet).where(
        ExcelSheet.document_id == document_id,
        ExcelSheet.generation == generation,
        ExcelSheet.sheet_name == sheet_name,
    )
    if range_ref:
        query = query.where(ExcelSheet.range_ref == range_ref)
    candidates = session.exec(query).all()
    if not candidates:
        raise ServiceError("sheet_not_found", "Requested Excel sheet/region was not found.", 404)
    if len(candidates) != 1:
        raise ServiceError("ambiguous_excel_region", "Specify range_ref for this sheet.", 422)
    return candidates[0]


def _column_key(sheet: ExcelSheet, identifier: str | None) -> str:
    if not identifier:
        raise ServiceError("column_required", "This query requires a column name/letter.", 422)
    hits = [entry["key"] for entry in sheet.columns
            if entry["key"].casefold() == identifier.casefold()
            or entry["header"].casefold() == identifier.casefold()]
    if len(set(hits)) != 1:
        raise ServiceError("unknown_or_ambiguous_column", "Use an unambiguous header or Excel column letter.", 422)
    return hits[0]


def _number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def query_excel(session: Session, document_id: UUID, request: ExcelQueryRequest) -> dict[str, Any]:
    state = session.get(ChunkingState, document_id)
    if state is None:
        raise ServiceError("not_indexed", "Document has not been chunked.", 404)
    sheet = _get_sheet(session, document_id, state.generation, request.sheet, request.range_ref)
    filter_column = _column_key(sheet, request.column) if request.column else None
    if request.equals is not None and filter_column is None:
        raise ServiceError("column_required", "Provide column when filtering by equals.", 422)
    value_key = _column_key(sheet, request.value_column) if request.operation not in ("rows", "count") else None
    # The parser enforces a maximum of 50k physical rows per sheet.
    candidates = session.exec(select(ExcelRow).where(ExcelRow.sheet_id == sheet.id)
                              .order_by(ExcelRow.row_number)).all()
    if request.equals is None:
        filtered = candidates
    else:
        filtered = [row for row in candidates
                    if row.values.get(filter_column) == request.equals]
    result: dict[str, Any] = {
        "document_id": document_id, "generation": str(state.generation),
        "sheet": sheet.sheet_name, "range_ref": sheet.range_ref,
        "columns": sheet.columns, "total": len(filtered),
    }
    if request.operation == "rows":
        result["items"] = [
            {"row": row.row_number, "values": row.values, "formulas": row.formulas,
             "references": row.references,
             "source_ref": f"xlsx:{sheet.sheet_name}!{row.row_number}"}
            for row in filtered[request.offset:request.offset + request.limit]
        ]
        result["limit"] = request.limit
        result["offset"] = request.offset
    elif request.operation == "count":
        result["value"] = len(filtered)
    else:
        numbers = [_number(row.values.get(value_key)) for row in filtered]
        valid = [item for item in numbers if item is not None]
        result["numeric_count"] = len(valid)
        result["skipped_non_numeric"] = len(numbers) - len(valid)
        result["value_column"] = value_key
        if not valid:
            result["value"] = None
        else:
            value = {"sum": lambda: sum(valid, Decimal(0)),
                     "avg": lambda: sum(valid, Decimal(0)) / len(valid),
                     "min": lambda: min(valid), "max": lambda: max(valid)}[request.operation]()
            result["value"] = str(value)  # Exact decimal representation.
    return result
