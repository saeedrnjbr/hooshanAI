from io import BytesIO

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.chunking.parser import parse_docx
from app.errors import ServiceError


def to_bytes(document):
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_body_order_headings_title_lists_and_explicit_headers():
    document = Document()
    document.add_heading("آیین‌نامه", 0)
    document.add_heading("مرخصی", 1)
    document.add_paragraph("متن فارسی با نیم‌فاصله.")
    document.add_paragraph("مدارک لازم", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "نوع"
    table.cell(0, 1).text = "تعداد"
    table.cell(1, 0).text = "استحقاقی"
    table.cell(1, 1).text = "۳۰"
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    document.add_paragraph("تبصره بعد از جدول")
    result = parse_docx(to_bytes(document), filename="rules.docx")
    assert result.title == "آیین‌نامه"
    assert [block.kind for block in result.blocks] == ["text", "list", "table", "text"]
    assert all(block.section_path == ("مرخصی",) for block in result.blocks)
    assert result.blocks[0].text == "متن فارسی با نیم‌فاصله."
    assert result.blocks[1].attributes["number_format"] == "bullet"
    assert result.blocks[2].header_rows == 1
    assert result.blocks[2].table_rows == (("نوع", "تعداد"), ("استحقاقی", "۳۰"))
    assert "w:tbl[1]" in result.blocks[2].source_ref
    assert [block.index for block in result.blocks] == sorted(
        block.index for block in result.blocks
    )


def test_repeated_heading_titles_remain_different_sections_and_inherit_style():
    document = Document()
    custom = document.styles.add_style("Custom section", WD_STYLE_TYPE.PARAGRAPH)
    custom.base_style = document.styles["Heading 2"]
    document.add_heading("قوانین", 1)
    document.add_paragraph("شرایط", style=custom)
    document.add_paragraph("الف")
    document.add_paragraph("شرایط", style=custom)
    document.add_paragraph("ب")
    result = parse_docx(to_bytes(document), filename="rules.docx")
    assert result.blocks[0].section_path == ("قوانین", "شرایط")
    assert result.blocks[1].section_path == result.blocks[0].section_path
    assert result.blocks[0].section_id != result.blocks[1].section_id


def test_visible_title_overrides_stale_core_metadata_and_other_titles_remain_text():
    document = Document()
    document.core_properties.title = "Old template title"
    document.add_heading("عنوان واقعی سند", 0)
    document.add_paragraph("متن سند")
    document.add_heading("عنوان دوم", 0)
    result = parse_docx(to_bytes(document), filename="fallback.docx")
    assert result.title == "عنوان واقعی سند"
    assert [block.text for block in result.blocks] == ["متن سند", "عنوان دوم"]


def test_direct_outline_body_overrides_heading_style():
    document = Document()
    paragraph = document.add_heading("Body text", 1)
    level = OxmlElement("w:outlineLvl")
    level.set(qn("w:val"), "9")
    paragraph._p.get_or_add_pPr().append(level)
    result = parse_docx(to_bytes(document), filename="example.docx")
    assert len(result.blocks) == 1
    assert result.blocks[0].section_path == ()


def test_hyperlink_visible_text_is_preserved_in_order():
    document = Document()
    paragraph = document.add_paragraph("قبل ")
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(
        qn("r:id"), paragraph.part.relate_to("https://example.com", RT.HYPERLINK, is_external=True)
    )
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "پیوند"
    run.append(text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)
    paragraph.add_run(" بعد")
    result = parse_docx(to_bytes(document), filename="link.docx")
    assert result.blocks[0].text == "قبل پیوند بعد"


def test_unmarked_first_table_row_is_data_not_assumed_header():
    document = Document()
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "First record"
    table.cell(1, 0).text = "Second record"
    result = parse_docx(to_bytes(document), filename="example.docx")
    assert result.blocks[0].header_rows == 0
    assert result.blocks[0].table_rows[0][0] == "First record"


def test_table_grid_before_and_merged_cells_preserve_column_positions():
    document = Document()
    table = document.add_table(rows=3, cols=3)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Merged"
    table.cell(0, 2).text = "Third"
    table.cell(1, 1).text = "Middle"
    table.cell(1, 2).text = "End"
    # An omitted leading grid cell is structurally distinct from an empty cell.
    row = table.rows[1]
    row._tr.remove(row._tr.tc_lst[0])
    before = OxmlElement("w:gridBefore")
    before.set(qn("w:val"), "1")
    row._tr.get_or_add_trPr().append(before)
    result = parse_docx(to_bytes(document), filename="example.docx")
    block = result.blocks[0]
    assert block.table_rows[0] == ("Merged", "Merged", "Third")
    assert block.table_rows[1] == ("", "Middle", "End")
    assert block.attributes["expanded_merged_cells"] is True
    assert block.attributes["omitted_grid_cells_padded"] is True


def test_nested_tables_preserve_cell_content_order_and_report_flattening():
    document = Document()
    table = document.add_table(rows=1, cols=1)
    cell = table.cell(0, 0)
    cell.paragraphs[0].text = "Before"
    nested = cell.add_table(rows=1, cols=2)
    nested.cell(0, 0).text = "Left"
    nested.cell(0, 1).text = "Right"
    cell.add_paragraph("After")
    result = parse_docx(to_bytes(document), filename="nested.docx")
    assert result.blocks[0].table_rows == (("Before\nLeft\tRight\nAfter",),)
    assert any(warning.startswith("nested_tables:") for warning in result.warnings)


def test_unsupported_features_warn_and_do_not_create_false_page_numbers():
    document = Document()
    document.add_paragraph("Body")
    paragraph = document.add_paragraph()
    paragraph._p.append(OxmlElement("w:footnoteReference"))
    paragraph._p.append(OxmlElement("w:ins"))
    document.sections[0].header.paragraphs[0].text = "Header"
    result = parse_docx(to_bytes(document), filename="example.docx")
    assert any(warning.startswith("footnotes_omitted:") for warning in result.warnings)
    assert any(warning.startswith("tracked_changes:") for warning in result.warnings)
    assert any(warning.startswith("headers_footers_omitted:") for warning in result.warnings)
    assert all("page" not in block.attributes for block in result.blocks)


def test_invalid_file_has_actionable_error():
    with pytest.raises(ServiceError) as error:
        parse_docx(b"not a docx", filename="example.docx")
    assert error.value.code == "invalid_docx"


def test_oversized_grid_span_rejected_before_cell_expansion():
    document = Document()
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Content"
    table.cell(0, 0)._tc.get_or_add_tcPr().get_or_add_gridSpan().val = 1_000_000
    with pytest.raises(ServiceError) as error:
        parse_docx(to_bytes(document), filename="example.docx")
    assert error.value.code == "table_too_complex"
