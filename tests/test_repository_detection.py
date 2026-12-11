"""Regression: ZIP is not DOCX, and documents.file_name is only a display label."""
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest

from app.chunking.code_parser import parse_code_files, unpack_repo_zip
from app.config import Settings
from app.errors import ServiceError
from app.services import source
from app.services.source import identify_document, read_document


def repo_zip() -> bytes:
    out = BytesIO()
    with ZipFile(out, 'w') as archive:
        archive.writestr('hoozhan-main/src/main.py', 'def hello():\n    return "ok"\n')
        archive.writestr('hoozhan-main/README.md', '# Sample project')
        archive.writestr('hoozhan-main/.env', 'SECRET=never-index-this')
    return out.getvalue()


def test_zip_content_overrides_display_title():
    data = repo_zip()
    settings = Settings(_env_file=None)
    assert identify_document(data, settings, filename='sodoor') == 'repo_zip'
    parsed = parse_code_files(unpack_repo_zip(data), title='sodoor')
    assert 'src/main.py' in {item['path'] for item in parsed.code_files}
    assert any(item['symbol'] == 'hello' for item in parsed.code_symbols)
    assert all('.env' != item['path'] for item in parsed.code_files)


def test_remote_zip_download_not_rejected_as_docx(monkeypatch):
    data = repo_zip()
    monkeypatch.setattr(source, '_pinned_url', lambda url, deadline: url)
    monkeypatch.setattr(source, '_new_http_client', lambda: httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=httpx.ByteStream(data))),
        trust_env=False,
    ))
    settings = Settings(_env_file=None)
    assert read_document('https://files.example.test/hoozhan.zip', settings) == data
    assert identify_document(data, settings, filename='sodoor') == 'repo_zip'


def test_office_docx_is_not_repository_even_with_zip_suffix():
    from docx import Document
    doc = Document()
    doc.add_paragraph('Hello')
    out = BytesIO()
    doc.save(out)
    assert identify_document(out.getvalue(), Settings(_env_file=None), filename='foo.zip') == 'docx'


def test_plain_zip_is_repository_candidate_not_invalid_docx():
    out = BytesIO()
    with ZipFile(out, 'w') as z:
        z.writestr('file.txt', 'hello')
    assert identify_document(out.getvalue(), Settings(_env_file=None), filename='sodoor') == 'repo_zip'
    assert unpack_repo_zip(out.getvalue()) == {}


def test_non_office_zip_with_unusual_extension_is_repository():
    out = BytesIO()
    with ZipFile(out, 'w') as z:
        z.writestr('archive-root/assets/image.png', b'\x89PNG')
        z.writestr('archive-root/src/module.unknown', 'not indexed')
    for name in ('sodoor', 'download', 'archive.bin'):
        assert identify_document(out.getvalue(), Settings(_env_file=None), filename=name) == 'repo_zip'


def test_zip_office_xlsx_is_not_repository():
    from openpyxl import Workbook
    out = BytesIO()
    workbook = Workbook()
    workbook.active['A1'] = 'ok'
    workbook.save(out)
    assert identify_document(out.getvalue(), Settings(_env_file=None), filename='sodoor') == 'xlsx'
