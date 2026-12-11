from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID


@dataclass(frozen=True)
class Block:
    index: int
    kind: Literal["text", "list", "table"]
    section_id: int
    section_path: tuple[str, ...]
    source_ref: str
    text: str = ""
    table_rows: tuple[tuple[str, ...], ...] = ()
    header_rows: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    title: str
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)
    structured_tables: list[dict[str, Any]] = field(default_factory=list)
    code_files: list[dict[str, Any]] = field(default_factory=list)
    code_symbols: list[dict[str, Any]] = field(default_factory=list)
    code_dependencies: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ChunkOptions:
    child_tokens: int = 400
    parent_tokens: int = 1600
    overlap_tokens: int = 40
    max_chunks: int = 10000
    normalize_persian: bool = True


class TokenCounter(Protocol):
    @property
    def identity(self) -> str: ...

    def count(self, text: str) -> int: ...


@dataclass
class ChunkDraft:
    id: UUID
    level: Literal["parent", "child"]
    parent_id: UUID | None
    index: int
    kind: Literal["text", "list", "table", "mixed"]
    content: str
    embedding_text: str
    token_count: int
    content_hash: str
    section_path: list[str]
    source_spans: list[dict[str, Any]]
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChunkBundle:
    parents: list[ChunkDraft]
    children: list[ChunkDraft]
    warnings: list[str] = field(default_factory=list)
