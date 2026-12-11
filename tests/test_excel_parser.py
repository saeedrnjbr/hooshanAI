from io import BytesIO
from zipfile import ZipFile

from openpyxl import Workbook
from openpyxl.worksheet.table import Table, TableStyleInfo

from app.chunking.excel_parser import parse_xlsx
from app.chunking.engine import chunk_document
from app.chunking.types import ChunkOptions
from app.config import Settings
from app.services.source import identify_document


class Counter:
    identity = "test-character"
    def count(self, value):
        return max(1, len(value) // 3)


def workbook_bytes():
    wb = Workbook()
    products = wb.active
    products.title = "Products"
    products.append(["product_id", "name", "price"])
    products.append([101, "ASUS", 50000000])
    products.append([102, "Lenovo", 45000000])
    products.add_table(Table(displayName="ProductsTable", ref="A1:C3"))
    orders = wb.create_sheet("Orders")
    orders.append(["order_id", "product_id", "quantity", "linked"])
    orders.append([5001, 102, 3, "=Products!C3"])
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_spreadsheet_detection():
    data = workbook_bytes()
    assert identify_document(data, Settings()) == "xlsx"
    with ZipFile(BytesIO(data)) as archive:
        assert "xl/workbook.xml" in archive.namelist()


def test_schema_values_formula_provenance():
    doc = parse_xlsx(workbook_bytes(), filename="goods.xlsx")
    assert len(doc.structured_tables) == 2
    products, orders = doc.structured_tables
    assert products["columns"] == [
        {"key": "A", "header": "product_id"},
        {"key": "B", "header": "name"},
        {"key": "C", "header": "price"},
    ]
    assert products["rows"][1]["values"] == {"A": 102, "B": "Lenovo", "C": 45000000}
    assert products["rows"][1]["row_number"] == 3
    assert orders["rows"][0]["formulas"]["D"] == "=Products!C3"
    assert orders["rows"][0]["references"][0]["sheet"] == "Products"
    assert orders["rows"][0]["references"][0]["cell"] == "C3"
    assert any("formula_without_cache" in x for x in doc.warnings)
    assert doc.blocks[0].kind == "table"
    assert doc.blocks[0].source_ref == "xlsx:Products!A1:C3"


def test_excel_chunks_preserve_header_in_search_text():
    doc = parse_xlsx(workbook_bytes(), filename="goods.xlsx")
    result = chunk_document(
        doc, document_key="xlsx-test", options=ChunkOptions(child_tokens=350, parent_tokens=800, overlap_tokens=0), tokenizer=Counter()
    )
    assert result.children
    all_text = "\n".join(child.embedding_text for child in result.children)
    assert "product_id" in all_text
    assert "Lenovo" in all_text
    assert "45000000" in all_text
    assert all(child.token_count <= 350 for child in result.children)
    assert any("xlsx:Products" in span["source_ref"] for child in result.children for span in child.source_spans)


def test_zero_rows_not_silently_discarded():
    wb = Workbook()
    ws = wb.active
    ws.append(["a", "b"])
    ws.append([0, 0])
    output = BytesIO()
    wb.save(output)
    doc = parse_xlsx(output.getvalue(), filename="zero.xlsx")
    assert doc.structured_tables[0]["rows"][0]["values"] == {"A": 0, "B": 0}


def test_excel_source_spans_have_absolute_row_addresses():
    doc = parse_xlsx(workbook_bytes(), filename="goods.xlsx")
    result = chunk_document(
        doc, document_key="xlsx-test-rows",
        options=ChunkOptions(child_tokens=350, parent_tokens=800, overlap_tokens=0),
        tokenizer=Counter(),
    )
    spans = [s for child in result.children for s in child.source_spans
             if s["source_ref"].startswith("xlsx:Products")]
    assert spans
    assert any(3 in s.get("excel_rows", []) for s in spans)
