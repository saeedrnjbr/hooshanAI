from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: SecretStr = SecretStr("postgresql+psycopg://riton:riton@localhost:5432/riton")
    auto_init_db: bool = True
    file_base_url: str = ""
    rag_poll_interval_seconds: float = Field(default=10, ge=1, le=3600)
    rag_worker_lease_seconds: int = Field(default=3600, ge=60, le=86400)
    quiz_worker_lease_seconds: int = Field(default=1800, ge=60, le=86400)
    rag_max_attempts: int = Field(default=5, ge=1, le=100)
    rag_retry_base_seconds: int = Field(default=30, ge=1, le=86400)
    api_key: SecretStr = SecretStr("")
    ai_api_key: SecretStr = SecretStr("")
    ai_base_url: str = "https://api.arvancloudai.ir/v1"
    ai_embedding_model: str = Field(default="Embedding-3-Large", min_length=1, max_length=255)
    ai_chat_model: str = Field(
        default="Gemini-3.1-Flash-Lite-Preview", min_length=1, max_length=255
    )
    ai_timeout_seconds: float = Field(default=60, gt=0, le=600)
    ai_embedding_batch_size: int = Field(default=32, ge=1, le=128)
    ai_chat_max_tokens: int = Field(default=1500, ge=64, le=16384)
    ai_max_context_tokens: int = Field(default=6000, ge=128, le=32768)
    code_hybrid_search_enabled: bool = True
    code_graph_max_depth: int = Field(default=2, ge=0, le=5)
    code_graph_max_nodes: int = Field(default=40, ge=1, le=200)
    code_vector_top_k: int = Field(default=15, ge=1, le=30)
    code_symbol_top_k: int = Field(default=10, ge=1, le=50)
    code_rerank_top_k: int = Field(default=12, ge=1, le=30)
    code_catalog_scan_limit: int = Field(default=5000, ge=100, le=50000)
    code_chunks_per_file_scan: int = Field(default=150, ge=5, le=1000)
    code_chunks_per_symbol: int = Field(default=3, ge=1, le=10)
    chat_history_max_turns: int = Field(default=6, ge=1, le=30)
    chat_history_max_chars: int = Field(default=12000, ge=500, le=100000)
    ai_max_context_chars: int = Field(default=24000, ge=1000, le=200000)
    download_connect_timeout: float = Field(default=5, gt=0, le=300)
    download_read_timeout: float = Field(default=15, gt=0, le=300)
    download_total_timeout: float = Field(default=60, gt=0, le=600)
    download_max_redirects: int = Field(default=3, ge=0, le=10)
    tokenizer_backend: Literal["tiktoken", "huggingface"] = "tiktoken"
    tokenizer_name: str = "cl100k_base"
    tokenizer_revision: str | None = None
    tokenizer_local_files_only: bool = False
    child_tokens: int = Field(default=400, ge=128, le=4096)
    parent_tokens: int = Field(default=1600, ge=128, le=16384)
    overlap_tokens: int = Field(default=40, ge=0, le=1024)
    normalize_persian: bool = True
    max_chunks: int = Field(default=10000, ge=2, le=100000)
    max_file_bytes: int = Field(default=25 * 1024 * 1024, ge=1024)
    max_uncompressed_bytes: int = Field(default=128 * 1024 * 1024, ge=1024)
    max_zip_entries: int = Field(default=10000, ge=10)
    pdf_parser_backend: Literal["pymupdf", "docling"] = "pymupdf"
    pdf_ocr_enabled: bool = False
    pdf_ocr_language: str = Field(default="fas+eng", min_length=1, max_length=80)
    pdf_ocr_dpi: int = Field(default=200, ge=100, le=300)
    pdf_max_pages: int = Field(default=500, ge=1, le=10000)
    database_pool_size: int = Field(default=5, ge=1, le=100)
    database_max_overflow: int = Field(default=5, ge=0, le=100)

    @model_validator(mode="after")
    def validate_options(self):
        if self.parent_tokens < self.child_tokens:
            raise ValueError("PARENT_TOKENS must be at least CHILD_TOKENS")
        if self.overlap_tokens * 2 >= self.child_tokens:
            raise ValueError("OVERLAP_TOKENS must be less than half of CHILD_TOKENS")
        if not self.database_url.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("DATABASE_URL must use postgresql+psycopg://")
        if self.tokenizer_revision == "":
            self.tokenizer_revision = None
        self.ai_base_url = self.ai_base_url.strip().rstrip("/")
        try:
            parsed = urlsplit(self.ai_base_url)
            valid_port = parsed.port is None or 0 < parsed.port <= 65535
        except ValueError as exc:
            raise ValueError("AI_BASE_URL must be a valid HTTP(S) base URL.") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or not valid_port
        ):
            raise ValueError(
                "AI_BASE_URL must be an HTTP(S) base URL without credentials or query."
            )
        self.file_base_url = self.file_base_url.strip()
        if self.file_base_url:
            base = urlsplit(self.file_base_url)
            if (base.scheme not in {"http", "https"} or not base.hostname
                or base.username is not None or base.password is not None
                or base.query or base.fragment):
                raise ValueError("FILE_BASE_URL must be an HTTP(S) URL without query/fragment/credentials")
            self.file_base_url = self.file_base_url.rstrip("/") + "/"
        self.ai_embedding_model = self.ai_embedding_model.strip()
        self.ai_chat_model = self.ai_chat_model.strip()
        if not self.ai_embedding_model or not self.ai_chat_model:
            raise ValueError("AI model names must not be empty.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
