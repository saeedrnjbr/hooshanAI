"""Request and response contracts for indexing, semantic retrieval and RAG."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas import ChunkingResponse, ChunkRequest

QueryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
PositiveDocumentId = UUID
DocumentIds = Annotated[list[PositiveDocumentId], Field(min_length=1, max_length=100)]


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: bool = False


class EmbeddingResponse(BaseModel):
    status: Literal["completed", "unchanged"]
    document_id: UUID
    generation: UUID
    embedding_model: str
    namespace: str
    dimensions: int
    embedded_count: int
    reused_count: int
    total_count: int


class IndexRequest(ChunkRequest):
    force_embeddings: bool = False


class IndexResponse(BaseModel):
    chunking: ChunkingResponse
    embeddings: EmbeddingResponse


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: QueryText
    top_k: int = Field(default=5, ge=1, le=30)
    document_ids: DocumentIds | None = None
    min_score: float | None = Field(default=None, ge=-1, le=1, allow_inf_nan=False)
    include_parent: bool = True


class SearchHit(BaseModel):
    chunk_id: UUID
    document_id: UUID
    generation: UUID
    parent_id: UUID | None
    file_name: str
    score: float
    content: str
    section_path: list[str]
    source_spans: list[dict]
    parent_content: str | None = None


class SearchResponse(BaseModel):
    query: str
    embedding_model: str
    namespace: str
    total: int
    items: list[SearchHit]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: QueryText
    top_k: int = Field(default=5, ge=1, le=30)
    document_ids: DocumentIds | None = None
    min_score: float | None = Field(default=None, ge=-1, le=1, allow_inf_nan=False)


class AnswerSource(BaseModel):
    citation_id: str
    document_id: UUID
    chunk_id: UUID
    parent_id: UUID | None
    file_name: str
    document_title: str | None = None
    score: float
    section_path: list[str]
    source_spans: list[dict]
    content: str


class AskResponse(BaseModel):
    status: Literal["answered", "no_context"]
    answer: str
    embedding_model: str
    chat_model: str
    sources: list[AnswerSource]
    warnings: list[str] = Field(default_factory=list)
