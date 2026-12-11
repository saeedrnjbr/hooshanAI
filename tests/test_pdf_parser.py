from io import BytesIO

import pymupdf
import pytest
from PIL import Image, ImageDraw

from app.chunking.pdf_parser import parse_pdf
from app.config import Settings
from app.errors import ServiceError
from app.services.source import identify_document


def settings(**overrides):
    return Settings(_env_file=None, pdf_ocr_enabled=False, **overrides)


def make_pdf():
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Policy of paid leave", fontsize=20)
    page.insert_text((72, 110), "Employees receive 30 days paid leave.", fontsize=12)
    page = document.new_page()
    page.insert_text((72, 90), "Medical leave requires a certificate.", fontsize=12)
    return document.tobytes()


def test_pdf_type_detected_independently_from_filename():
    data = make_pdf()
    assert identify_document(data, settings()) == "pdf"
    result = parse_pdf(data, filename="download.wordx", settings=settings())
    assert len(result.blocks) == 2
    assert result.blocks[0].section_path == ("Policy of paid leave",)
    assert [item.attributes["page"] for item in result.blocks] == [1, 2]
    assert result.blocks[0].source_ref.startswith("pdf:page=1:")
    assert result.blocks[1].section_id == result.blocks[0].section_id


def test_pdf_invalid_and_encrypted():
    with pytest.raises(ServiceError) as err:
        parse_pdf(b"%PDF- damaged", filename="bad.pdf", settings=settings())
    assert err.value.code == "invalid_pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((30, 50), "Secret")
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="admin", user_pw="pwd")
    with pytest.raises(ServiceError) as err:
        parse_pdf(data, filename="secure.pdf", settings=settings())
    assert err.value.code == "encrypted_document"


def test_pdf_max_pages():
    with pytest.raises(ServiceError) as err:
        parse_pdf(make_pdf(), filename="pages.pdf", settings=settings(pdf_max_pages=1))
    assert err.value.code == "pdf_too_large"


def test_scanned_page_without_ocr_warns():
    doc = pymupdf.open()
    doc.new_page()
    result = parse_pdf(doc.tobytes(), filename="empty.pdf", settings=settings())
    assert result.blocks == []
    assert any("pdf_no_text_page_1" in warning for warning in result.warnings)


def test_scanned_page_ocr_english():
    image = Image.new("RGB", (820, 160), "white")
    ImageDraw.Draw(image).text((30, 75), "Vacation request must be approved by a manager.", fill="black")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    document = pymupdf.open()
    page = document.new_page(width=820, height=160)
    page.insert_image(page.rect, stream=buffer.getvalue())
    result = parse_pdf(
        document.tobytes(), filename="scan.pdf",
        settings=Settings(_env_file=None, pdf_ocr_enabled=True, pdf_ocr_language="eng"),
    )
    assert any("Vacation" in block.text for block in result.blocks)
    assert any("pdf_ocr_page_1" in warning for warning in result.warnings)
    assert result.blocks[0].attributes["page"] == 1


def test_pdf_table_rows_are_preserved_with_page_reference():
    document = pymupdf.open()
    page = document.new_page()
    shape = page.new_shape()
    for y in (80, 110, 140, 170):
        shape.draw_line((50, y), (350, y))
    for x in (50, 200, 350):
        shape.draw_line((x, 80), (x, 170))
    shape.finish(color=(0, 0, 0))
    shape.commit()
    for y, left, right in ((100, "Type", "Days"), (130, "Paid", "30"), (160, "Sick", "15")):
        page.insert_text((60, y), left)
        page.insert_text((210, y), right)
    parsed = parse_pdf(document.tobytes(), filename="tables.pdf", settings=settings())
    assert len(parsed.blocks) == 1
    block = parsed.blocks[0]
    assert block.kind == "table"
    assert block.table_rows == (("Type", "Days"), ("Paid", "30"), ("Sick", "15"))
    assert block.source_ref == "pdf:page=1:table=1"
    assert block.attributes["page"] == 1



def test_chunking_preserves_pdf_page_provenance():
    from app.chunking.engine import chunk_document
    from app.chunking.types import ChunkOptions

    class Counter:
        identity = "test-space-counter"

        def count(self, text: str) -> int:
            return len(text.split())

    parsed = parse_pdf(make_pdf(), filename="policy.pdf", settings=settings())
    bundle = chunk_document(
        parsed, document_key="pdf:smoke", tokenizer=Counter(),
        options=ChunkOptions(child_tokens=200, parent_tokens=400, overlap_tokens=10),
    )
    pages = [
        span["attributes"]["page"]
        for child in bundle.children for span in child.source_spans
    ]
    assert pages == [1, 2]
    assert all(child.parent_id is not None for child in bundle.children)
