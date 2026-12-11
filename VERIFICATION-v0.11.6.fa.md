# Riton v0.11.6 verification

- `document_versions.id` and RAG-owned document foreign keys mapped as UUID.
- `rag_status` mapped to TEXT with Python/server default empty string.
- API IDs use UUID, conversation JSONB stores document UUIDs as strings.
- Worker claims empty status or `pending`; no change to application-owned table DDL.
- Existing RAG tables with BIGINT document_id are rejected (non-destructive).
- Riton's private Alembic version table remains separate.
- Runflare requirements avoid `uvicorn[standard]` and `uvloop`; Python target 3.12.
- `python -m pytest -q tests/test_uuid_contract_static.py`: 6 passed.
- `python -m compileall -q app alembic tests`: passed.
- PostgreSQL migration, Arvan calls, end-to-end and legacy tests not executed here (missing database/dependencies). Old number-based integration fixtures elsewhere may need updating.
