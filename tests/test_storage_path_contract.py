"""Regression: the external source filename is storage_path, not a SHA digest."""
import ast
from pathlib import Path

import pytest

from app.config import Settings
from app.errors import ServiceError
from app.services.source import resolve_version_url

ROOT = Path(__file__).resolve().parents[1]


def test_storage_path_is_external_model_column():
    source = (ROOT / 'app/models.py').read_text()
    tree = ast.parse(source)
    doc = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Document')
    attributes = {node.target.id for node in doc.body if isinstance(node, ast.AnnAssign)}
    assert 'storage_path' in attributes
    assert 'sha256' not in attributes


def test_startup_and_migration_require_storage_path_not_sha256():
    for p in (ROOT / 'app/bootstrap.py', ROOT / 'alembic/versions/0001_rag_only.py'):
        source = p.read_text()
        assert '"storage_path"' in source
        assert '"sha256"' not in source
        assert 'CREATE TABLE document_versions' not in source
        assert 'ALTER TABLE document_versions' not in source


def test_active_pipeline_uses_storage_path():
    for name in ('app/services/chunk_documents.py', 'app/services/retrieval.py', 'app/services/hybrid_code_retrieval.py'):
        source = (ROOT / name).read_text()
        assert 'Document.sha256' not in source
        assert 'document.sha256' not in source
        assert 'storage_path' in source


def test_storage_path_with_folder_and_extension():
    settings = Settings(_env_file=None, file_base_url='https://files.example.org/uploads/')
    assert resolve_version_url('projects/code.zip', settings) == 'https://files.example.org/uploads/projects/code.zip'


@pytest.mark.parametrize('value', ['../secret', '/absolute', 'https://outside.example/file', 'folder//oops', 'file.zip?x=1'])
def test_storage_path_rejects_unsafe_values(value):
    settings = Settings(_env_file=None, file_base_url='https://files.example.org/uploads/')
    with pytest.raises(ServiceError):
        resolve_version_url(value, settings)
