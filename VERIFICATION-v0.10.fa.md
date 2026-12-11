# Verification — v0.10.0

- 65 tests passed: AI client and streaming HTTP mock contract (`test_ai.py`, `test_streaming_ai.py`).
- Python bytecode compilation succeeded.
- End-to-end server, real Postgres, real Arvan streaming, disconnect cancellation, and Git/ZIP tests could not be executed in this environment due to missing SQLModel/pgvector dependencies. This version is not production-certified.
- The `invalid_docx` regression fix and test remain unchanged from v0.9.1.
