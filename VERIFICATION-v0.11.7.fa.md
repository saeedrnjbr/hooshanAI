# Verification — Riton v0.11.7

- Renamed external ORM column `document_versions.sha256` to `document_versions.storage_path` (TEXT).
- Updated source URL resolution, document parser titles, semantic search and hybrid code search.
- Replaced startup and migration preflight source-column checks; **no source table DDL added**.
- Kept `document_chunking_state.source_sha256` unchanged: it is a real downloaded-content digest.
- New regression tests verify correct source column, download path and rejection of traversal.
- Source files passed `python -m compileall -q app alembic tests`.
- Unit tests reported by build output; no real PostgreSQL / Runflare integration test was run.
- Required manual source schema rename (if still old): `ALTER TABLE public.document_versions RENAME COLUMN sha256 TO storage_path;` by owning application DBA.
