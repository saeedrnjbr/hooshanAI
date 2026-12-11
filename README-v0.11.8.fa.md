# Riton RAG v0.11.8 - UUID evidence JSON fix

- Fixes `TypeError: Object of type UUID is not JSON serializable` in `/ask`.
- `document_id` in AI evidence JSON is now represented as a string (`str(source.document_id)`).
- Regular `/ask` and `/ask/stream` use the same retrieval evidence serializer.
- No database or migration changes. `document_versions` remains application-owned and untouched.
- Runflare: redeploy the new application version; re-running ingestion or resetting `rag_attempts` is not required for this error.
- Python 3.12 remains the target runtime; the included requirements are unchanged except for package metadata.
