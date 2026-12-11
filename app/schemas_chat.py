"""Conversation API contracts; user identity comes from a trusted upstream gateway."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing import Annotated

from app.schemas_ai import AnswerSource, QueryText

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title = "گفتگوی جدید"
    document_ids: list[UUID] = Field(default_factory=list, max_length=100)


class ConversationDocumentsUpdate(BaseModel):
    """Replace document-version IDs for an existing conversation."""
    model_config = ConfigDict(extra="forbid")
    document_ids: list[UUID] = Field(..., max_length=100)


class ConversationDetail(BaseModel):
    id: UUID
    title: str
    document_ids: list[UUID] | None
    created_at: datetime
    updated_at: datetime


class ConversationList(BaseModel):
    items: list[ConversationDetail]


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: QueryText
    top_k: int = Field(default=5, ge=1, le=30)
    min_score: float | None = Field(default=None, ge=-1, le=1, allow_inf_nan=False)


class StoredMessage(BaseModel):
    id: UUID
    sequence: int
    role: Literal["user", "assistant"]
    content: str
    status: str
    sources: list[AnswerSource] = Field(default_factory=list)
    created_at: datetime


class MessagePage(BaseModel):
    conversation_id: UUID
    items: list[StoredMessage]
    next_after_sequence: int | None = None


class ChatTurn(BaseModel):
    conversation_id: UUID
    user_message: StoredMessage
    assistant_message: StoredMessage
    mode: Literal["retrieve", "follow_up", "chat"]
    warnings: list[str] = Field(default_factory=list)
