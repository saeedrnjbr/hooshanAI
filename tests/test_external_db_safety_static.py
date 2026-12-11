"""Safety regression checks that do not require database drivers."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_source_table_ddl_in_active_migrations():
    sources = [ROOT / 'app/bootstrap.py', *sorted((ROOT / 'alembic/versions').glob('*.py'))]
    for source in sources:
        tree = ast.parse(source.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in ('create_table', 'drop_table', 'add_column', 'drop_column', 'alter_column'):
                if node.args and isinstance(node.args[0], ast.Constant):
                    assert node.args[0].value not in {'documents', 'document_versions'}, (source, node.lineno)


def test_migrations_have_own_ledger_and_cannot_auto_downgrade():
    env = (ROOT / 'alembic/env.py').read_text()
    assert env.count('version_table="riton_rag_alembic_version"') == 2
    assert 'def downgrade():' in (ROOT / 'alembic/versions/0001_rag_only.py').read_text()
    assert 'raise RuntimeError("Riton migrations do not automatically drop tables or data")' in (ROOT / 'alembic/versions/0001_rag_only.py').read_text()


def test_bootstrap_has_no_external_create_all():
    src = (ROOT / 'app/bootstrap.py').read_text()
    assert 'CREATE TABLE IF NOT EXISTS documents' not in src
    assert 'metadata.create_all' not in src
    assert 'REQUIRED_VERSION_COLUMNS' in src


def test_document_versions_is_the_only_required_external_source():
    bootstrap = (ROOT / 'app/bootstrap.py').read_text()
    migration = (ROOT / 'alembic/versions/0001_rag_only.py').read_text()
    assert 'has_table("document_versions")' in bootstrap
    assert 'has_table("document_versions")' in migration
    assert 'has_table("documents")' not in bootstrap
    assert 'has_table("documents")' not in migration
    assert 'for table in ("documents", "document_versions")' not in bootstrap
    assert 'for external in ("documents", "document_versions")' not in migration


def test_pgvector_extension_enabled_idempotently_without_touching_source_table():
    source = (ROOT / "alembic/versions/0001_rag_only.py").read_text()
    assert 'CREATE EXTENSION IF NOT EXISTS vector' in source
    assert 'pgvector extension must already be enabled' not in source
    assert source.index('has_table("document_versions")') < source.index('CREATE EXTENSION IF NOT EXISTS vector')
    assert source.index('CREATE EXTENSION IF NOT EXISTS vector') < source.index('metadata.create_all')
