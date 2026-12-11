"""Dependency-free fail-closed checks for the external UUID document contract."""
from pathlib import Path
import ast
import re

ROOT = Path(__file__).resolve().parents[1]


def _src(path: str) -> str:
    return (ROOT / path).read_text()


def test_external_uuid_pk_and_empty_string_status():
    tree = ast.parse(_src('app/models.py'))
    doc = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Document')
    annotations = {n.target.id: ast.unparse(n.annotation) for n in doc.body if isinstance(n, ast.AnnAssign)}
    assert annotations['id'] == 'UUID'
    assert annotations['rag_status'] == 'str'
    assert "default=''" in ast.unparse(next(n.value for n in doc.body if isinstance(n, ast.AnnAssign) and n.target.id == 'rag_status'))


def test_every_rag_document_fk_is_uuid():
    tree = ast.parse(_src('app/models.py'))
    for obj in tree.body:
        if isinstance(obj, ast.ClassDef):
            for node in obj.body:
                if isinstance(node, ast.AnnAssign) and getattr(node.target, 'id', None) == 'document_id':
                    assert ast.unparse(node.annotation) == 'UUID', f'{obj.name}.document_id'
                    assert 'BigInteger' not in ast.unparse(node.value)


def test_bootstrap_refuses_numeric_external_id():
    text = _src('app/bootstrap.py')
    assert 'isinstance(columns["id"]["type"], PG_UUID)' in text
    assert 'CREATE TABLE document_versions' not in text
    assert 'document_versions.id must be UUID' in text


def test_existing_rag_bigint_fks_not_migrated_implicitly():
    text = _src('alembic/versions/0001_rag_only.py')
    assert 'not isinstance(actual_id_type, PG_UUID)' in text
    assert 'Refusing an automatic or destructive migration' in text
    assert 'SQLModel.metadata.create_all' in text
    assert re.search(r'CREATE EXTENSION IF NOT EXISTS vector', text)


def test_api_and_conversation_use_uuid():
    assert 'DocumentId = UUID' in _src('app/main.py')
    assert 'PositiveDocumentId = UUID' in _src('app/schemas_ai.py')
    assert 'document_ids=_version_ids(session, payload.document_ids)' in _src('app/services/chat_history.py')


def test_startup_checks_preexisting_rag_tables_even_when_alembic_is_head():
    source = _src('app/bootstrap.py')
    assert 'def _validate_rag_uuid_links' in source
    assert '_validate_rag_uuid_links(connection)' in source
