from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ChunkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: bool = False
    child_tokens: int | None = Field(default=None, ge=128, le=4096)
    parent_tokens: int | None = Field(default=None, ge=128, le=16384)
    overlap_tokens: int | None = Field(default=None, ge=0, le=1024)


class ChunkingResponse(BaseModel):
    status: Literal["completed", "unchanged"]
    document_id: UUID
    generation: UUID
    source_sha256: str
    pipeline_fingerprint: str
    document_title: str
    tokenizer: str
    options: dict[str, Any]
    parent_count: int
    child_count: int
    warnings: list[str]
    updated_at: datetime


class ChunkResponse(BaseModel):
    id: UUID
    document_id: UUID
    generation: UUID
    parent_id: UUID | None
    level: Literal["parent", "child"]
    ordinal: int
    kind: str
    content: str
    embedding_text: str
    token_count: int
    content_hash: str
    section_path: list[str]
    source_spans: list[dict[str, Any]]
    metadata: dict[str, Any]


class ChunkPage(BaseModel):
    document_id: UUID
    generation: UUID
    total: int
    limit: int
    offset: int
    items: list[ChunkResponse]
