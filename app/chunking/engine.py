"""Deterministic, structure-aware parent/child chunking.

The hard limit is measured on the entire embedding_text, including context and
special tokens when the selected tokenizer adds them. Source text is never cut
by decoding arbitrary token slices: all splits use Python Unicode boundaries.
"""

import hashlib
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from app.chunking.types import (
    Block,
    ChunkBundle,
    ChunkDraft,
    ChunkOptions,
    ParsedDocument,
    TokenCounter,
)
from app.errors import ServiceError

_PERSIAN_MAP = str.maketrans({"ي": "ی", "ك": "ک"})
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")
_SENTENCE_BREAK = re.compile(r"[.!?؟。！？؛][\s]+")
_WORD_BREAK = re.compile(r"\s+")


@dataclass
class _Piece:
    text: str
    block: Block
    start: int
    end: int


@dataclass
class _TablePart:
    text: str
    spans: list[dict[str, Any]]
    mode: str


def _max_prefix(text: str, fits: Callable[[str], bool], *, start: int = 0) -> int:
    """Find a safe prefix; BPE counts need not be strictly monotone.

    Every accepted low value is actually measured, so non-monotonic token
    counts can make packing conservative but can never violate the limit.
    """
    # Probe geometrically from the current source offset. Testing the whole
    # remaining paragraph for every chunk would repeatedly tokenize its tail
    # and become quadratic. Nor do we copy text[start:] on every iteration.
    remaining = len(text) - start
    if remaining <= 0:
        return 0
    low, high = 0, min(32, remaining)
    while fits(text[start : start + high]):
        low = high
        if high == remaining:
            return high
        high = min(high * 2, remaining)
    while low + 1 < high:
        mid = (low + high) // 2
        if fits(text[start : start + mid]):
            low = mid
        else:
            high = mid
    if low == 0 and fits(text[start : start + 1]):
        return 1
    return low


def _choose_end(
    text: str,
    start: int,
    fits: Callable[[str], bool],
    *,
    after: int | None = None,
) -> int:
    minimum = start if after is None else after
    end = start + _max_prefix(text, fits, start=start)
    if end == len(text):
        return end
    # Natural boundaries are preferred in order of document structure. Ignore
    # boundaries wholly inside the overlap, to guarantee new source coverage.
    available = text[start:end]
    for boundary in (_PARAGRAPH_BREAK, _SENTENCE_BREAK, _WORD_BREAK):
        candidates = [
            start + match.end()
            for match in boundary.finditer(available)
            if start + match.end() > minimum and text[minimum : start + match.end()].strip()
        ]
        for candidate in reversed(candidates):
            if fits(text[start:candidate]):
                return candidate
    return end


def _split_exact(text: str, fits: Callable[[str], bool]) -> Iterator[tuple[int, int]]:
    start = 0
    while start < len(text):
        end = _choose_end(text, start, fits)
        if end <= start:
            raise ServiceError(
                "token_budget_too_small",
                "The token budget cannot fit the context and one source character.",
            )
        yield start, end
        start = end


def _compact(text: str, fits: Callable[[str], bool]) -> str:
    if fits(text):
        return text
    end = _max_prefix(text, lambda value: fits(value + "…"))
    return text[:end] + "…" if fits(text[:end] + "…") else ""


def _compact_tail(text: str, fits: Callable[[str], bool]) -> str:
    if fits(text):
        return text
    length = _max_prefix(text[::-1], lambda value: fits("…" + value[::-1]))
    result = "…" + (text[-length:] if length else "")
    return result if fits(result) else ""


def _render_pieces(pieces: list[_Piece]) -> tuple[str, list[dict[str, Any]]]:
    parts: list[str] = []
    spans: list[dict[str, Any]] = []
    cursor = 0
    for i, piece in enumerate(pieces):
        if i:
            previous = pieces[i - 1]
            separator = "" if previous.block is piece.block else "\n\n"
            parts.append(separator)
            cursor += len(separator)
        parts.append(piece.text)
        spans.append(
            {
                "source_ref": piece.block.source_ref,
                "block_index": piece.block.index,
                "kind": piece.block.kind,
                "char_start": piece.start,
                "char_end": piece.end,
                "content_start": cursor,
                "content_end": cursor + len(piece.text),
                "attributes": piece.block.attributes,
            }
        )
        cursor += len(piece.text)
    return "".join(parts), spans


def _slice_spans(spans: list[dict[str, Any]], start: int, end: int) -> list[dict[str, Any]]:
    result = []
    for span in spans:
        overlap_start = max(start, span["content_start"])
        overlap_end = min(end, span["content_end"])
        if overlap_start >= overlap_end:
            continue
        result.append(
            {
                **span,
                "char_start": span["char_start"] + overlap_start - span["content_start"],
                "char_end": span["char_start"] + overlap_end - span["content_start"],
                "content_start": overlap_start - start,
                "content_end": overlap_end - start,
            }
        )
    return result


def _kind(spans: list[dict[str, Any]]) -> str:
    kinds = {span["kind"] for span in spans}
    return next(iter(kinds)) if len(kinds) == 1 else "mixed"


def _markdown_cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


def _markdown_row(row: tuple[str, ...] | list[str]) -> str:
    return "| " + " | ".join(_markdown_cell(value) for value in row) + " |"


class _Builder:
    def __init__(
        self,
        parsed: ParsedDocument,
        document_key: str,
        options: ChunkOptions,
        tokenizer: TokenCounter,
    ):
        self.parsed = parsed
        self.document_key = document_key
        self.options = options
        self.tokenizer = tokenizer
        self.parents: list[ChunkDraft] = []
        self.children: list[ChunkDraft] = []
        self.warnings = list(parsed.warnings)

    def normalize(self, text: str) -> str:
        return text.translate(_PERSIAN_MAP) if self.options.normalize_persian else text

    def count(self, text: str) -> int:
        return self.tokenizer.count(self.normalize(text))

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def prefix(self, section: tuple[str, ...], caption: str = "") -> tuple[str, bool]:
        suffix = f"\nCaption: {caption}" if caption else ""
        full = (
            f"Document: {self.parsed.title}\nSection: {' > '.join(section) or '(body)'}{suffix}\n\n"
        )
        budget = min(128, max(16, self.options.child_tokens // 4))
        if self.count(full) <= budget:
            return full, False
        # Keep some title and the deepest heading. Full titles and paths remain
        # in metadata; only the repeated embedding context can be shortened.
        title = _compact(self.parsed.title, lambda value: self.count(value) <= max(2, budget // 4))
        heading = " > ".join(section) or "(body)"
        base = f"Document: {title}\nSection: "
        if caption:
            caption = _compact(caption, lambda value: self.count(value) <= max(2, budget // 4))
        suffix = f"\nCaption: {caption}" if caption else ""
        heading = _compact_tail(
            heading, lambda value: self.count(base + value + suffix + "\n\n") <= budget
        )
        prefix = base + heading + suffix + "\n\n"
        if self.count(prefix) > budget:
            prefix = _compact(full, lambda value: self.count(value + "\n\n") <= budget) + "\n\n"
        self.warn(
            "Long document/section labels were shortened only in embedding context; full labels remain in metadata."
        )
        return prefix, True

    def fits(self, prefix: str, limit: int) -> Callable[[str], bool]:
        return lambda text: self.count(prefix + text) <= limit

    def create(
        self,
        level: str,
        content: str,
        prefix: str,
        section: tuple[str, ...],
        spans: list[dict[str, Any]],
        metadata: dict[str, Any],
        parent_id: UUID | None = None,
    ) -> ChunkDraft:
        if len(self.parents) + len(self.children) >= self.options.max_chunks:
            raise ServiceError(
                "too_many_chunks", "The document exceeds the configured total chunk limit.", 413
            )
        collection = self.parents if level == "parent" else self.children
        embedding_text = self.normalize(prefix + content)
        token_count = self.tokenizer.count(embedding_text)
        limit = self.options.parent_tokens if level == "parent" else self.options.child_tokens
        if token_count > limit:
            raise ServiceError("chunk_limit_violation", "A chunk exceeds its token budget.", 500)
        index = len(collection)
        chunk = ChunkDraft(
            id=uuid5(NAMESPACE_URL, f"riton:{self.document_key}:{level}:{index}"),
            level=level,
            parent_id=parent_id,
            index=index,
            kind=_kind(spans),
            content=content,
            embedding_text=embedding_text,
            token_count=token_count,
            content_hash=hashlib.sha256(embedding_text.encode("utf-8")).hexdigest(),
            section_path=list(section),
            source_spans=spans,
            metadata={
                "document_title": self.parsed.title,
                "tokenizer": self.tokenizer.identity,
                **metadata,
            },
        )
        collection.append(chunk)
        return chunk

    def overlap_start(self, text: str, start: int, end: int) -> int:
        budget = self.options.overlap_tokens
        if budget == 0:
            return end
        # Count on source character suffixes, never by decoding token slices.
        reverse = text[start:end][::-1]
        length = _max_prefix(reverse, lambda value: self.count(value[::-1]) <= budget)
        candidate = end - length
        suffix = text[candidate:end]
        # A whole final sentence is preferable when it fits the overlap budget.
        boundaries = [candidate + match.end() for match in _SENTENCE_BREAK.finditer(suffix)]
        for boundary in boundaries:
            if boundary < end and text[boundary:end].strip():
                return boundary
        words = [candidate + match.end() for match in _WORD_BREAK.finditer(suffix)]
        for boundary in words:
            if boundary < end and text[boundary:end].strip():
                return boundary
        return candidate

    def text_parent(self, pieces: list[_Piece], prefix: str, truncated: bool) -> None:
        content, spans = _render_pieces(pieces)
        if not content.strip():
            return
        block = pieces[0].block
        common = {"section_id": block.section_id, "context_truncated": truncated}
        parent = self.create("parent", content, prefix, block.section_path, spans, common)
        fits = self.fits(prefix, self.options.child_tokens)
        core_start = 0
        overlap_start = 0
        while core_start < len(content):
            end = _choose_end(content, overlap_start, fits, after=core_start)
            if end <= core_start:
                overlap_start = core_start
                end = _choose_end(content, core_start, fits)
            if end <= core_start:
                raise ServiceError(
                    "token_budget_too_small", "No room for source text in a child chunk."
                )
            self.create(
                "child",
                content[overlap_start:end],
                prefix,
                block.section_path,
                _slice_spans(spans, overlap_start, end),
                {
                    **common,
                    "parent_char_start": overlap_start,
                    "parent_char_end": end,
                    "new_content_start": core_start,
                    "overlap_characters": core_start - overlap_start,
                    "overlap_tokens": self.count(content[overlap_start:core_start])
                    if core_start > overlap_start
                    else 0,
                },
                parent.id,
            )
            next_overlap = self.overlap_start(content, overlap_start, end)
            core_start = end
            overlap_start = next_overlap

    def text_run(self, blocks: list[Block]) -> None:
        prefix, truncated = self.prefix(blocks[0].section_path)
        fits = self.fits(prefix, self.options.parent_tokens)
        pending: list[_Piece] = []
        for block in blocks:
            if not block.text:
                continue
            piece = _Piece(block.text, block, 0, len(block.text))
            candidate, _ = _render_pieces([*pending, piece])
            if fits(candidate):
                pending.append(piece)
                continue
            if pending:
                self.text_parent(pending, prefix, truncated)
                pending = []
            if fits(block.text):
                pending = [piece]
                continue
            for start, end in _split_exact(block.text, fits):
                # Large paragraphs are split at sentence/word boundaries before
                # falling back to Unicode characters. No source characters drop.
                self.text_parent(
                    [_Piece(block.text[start:end], block, start, end)], prefix, truncated
                )
        if pending:
            self.text_parent(pending, prefix, truncated)

    def table_span(self, block: Block, **coordinates: Any) -> dict[str, Any]:
        # XLSX matrix indexes are relative to the extracted table; include
        # absolute spreadsheet row numbers for auditable source citations.
        extras: dict[str, Any] = {}
        if block.source_ref.startswith("xlsx:"):
            data_rows = block.attributes.get("data_row_numbers", [])
            lo = coordinates.get("row_start", 0)
            hi = coordinates.get("row_end", 0)
            excel_rows = ([block.attributes["header_row"]] if lo == 0 and hi > 0 else [])
            excel_rows.extend(data_rows[max(0, lo - 1):max(0, hi - 1)])
            extras = {
                "sheet": block.attributes.get("sheet"),
                "range_ref": block.attributes.get("range"),
                "excel_rows": excel_rows,
            }
        return {
            "source_ref": block.source_ref,
            "block_index": block.index,
            "kind": "table",
            "attributes": (
                {key: value for key, value in block.attributes.items()
                 if key not in ("data_row_numbers", "columns")}
                if block.source_ref.startswith("xlsx:") else block.attributes
            ),
            **coordinates,
            **extras,
        }

    def table_parts(self, block: Block, prefix: str) -> list[_TablePart]:
        rows = block.table_rows
        if not rows:
            return []
        width = max(len(row) for row in rows)
        rows = tuple(tuple(row) + ("",) * (width - len(row)) for row in rows)
        header_count = min(max(block.header_rows, 0), len(rows))
        if not header_count:
            self.warn(
                f"Table {block.source_ref} has no explicit header rows; synthetic column labels are used and its first row is kept as data."
            )
        labels = [
            " / ".join(rows[row][column] for row in range(header_count))
            if header_count
            else f"Column {column + 1}"
            for column in range(width)
        ]
        header = _markdown_row(labels) + "\n" + _markdown_row(["---"] * width)
        fits = self.fits(prefix, self.options.child_tokens)
        data_rows = list(enumerate(rows[header_count:], start=header_count))
        if fits(header) and all(fits(header + "\n" + _markdown_row(row)) for _, row in data_rows):
            result: list[_TablePart] = []
            pending: list[tuple[int, tuple[str, ...]]] = []

            def flush() -> None:
                if not pending and data_rows:
                    return
                text = header + "".join("\n" + _markdown_row(row) for _, row in pending)
                refs = []
                if header_count:
                    refs.append(
                        self.table_span(block, row_start=0, row_end=header_count, role="header")
                    )
                if pending:
                    refs.append(
                        self.table_span(
                            block, row_start=pending[0][0], row_end=pending[-1][0] + 1, role="data"
                        )
                    )
                result.append(_TablePart(text, refs, "markdown"))
                if len(result) > self.options.max_chunks:
                    raise ServiceError("too_many_chunks", "The table exceeds the chunk limit.", 413)

            for row in data_rows:
                candidate = header + "".join(
                    "\n" + _markdown_row(value) for _, value in [*pending, row]
                )
                if pending and not fits(candidate):
                    flush()
                    pending = []
                pending.append(row)
            flush()
            return result

        self.warn(
            f"Table {block.source_ref} uses cell-wise serialization because a header or row exceeds the child token budget; row/column coordinates preserve the relationships."
        )
        result = []
        for row_index, row in enumerate(rows):
            role = "header" if row_index < header_count else "data"
            for column, value in enumerate(row):
                label = _compact(
                    labels[column],
                    lambda text: self.count(text) <= max(8, self.options.child_tokens // 12),
                )
                context = f"Table {block.index}; row {row_index + 1}; column {column + 1}; {role}\nColumn heading: {label}\nValue:\n"
                # If labels/coordinates alone consume too much, use only stable
                # coordinates. Original headers are emitted as cells as well.
                if self.count(prefix + context) > self.options.child_tokens // 2:
                    context = (
                        f"Table {block.index}, row {row_index + 1}, column {column + 1} ({role}):\n"
                    )
                cell_fits = self.fits(prefix + context, self.options.child_tokens)
                fragments = _split_exact(value, cell_fits) if value else iter([(0, 0)])
                for start, end in fragments:
                    text = context + value[start:end]
                    if not fits(text):
                        raise ServiceError(
                            "token_budget_too_small",
                            "The token budget cannot fit table coordinates.",
                        )
                    span = self.table_span(
                        block,
                        row_start=row_index,
                        row_end=row_index + 1,
                        column_index=column,
                        char_start=start,
                        char_end=end,
                        role=role,
                        value_start=len(context),
                        value_end=len(text),
                        empty_cell=not value,
                    )
                    result.append(_TablePart(text, [span], "cells"))
                    if len(result) > self.options.max_chunks:
                        raise ServiceError(
                            "too_many_chunks", "The table exceeds the chunk limit.", 413
                        )
        return result

    def table(self, block: Block) -> None:
        caption = block.attributes.get("caption", "")
        prefix, truncated = self.prefix(
            block.section_path, caption if isinstance(caption, str) else ""
        )
        parts = self.table_parts(block, prefix)
        pending: list[_TablePart] = []
        fits = self.fits(prefix, self.options.parent_tokens)

        def flush() -> None:
            if not pending:
                return
            common = {
                "section_id": block.section_id,
                "context_truncated": truncated,
                "table_mode": pending[0].mode,
                "header_rows": block.header_rows,
                "synthetic_headers": block.header_rows == 0,
                "table_index": block.index,
                "table_caption": caption,
                "overlap_tokens": 0,
            }
            parent_spans = []
            cursor = 0
            for part in pending:
                for span in part.spans:
                    parent_span = dict(span)
                    if "value_start" in span:
                        parent_span["value_start"] += cursor
                        parent_span["value_end"] += cursor
                    parent_spans.append(parent_span)
                cursor += len(part.text) + 2
            parent = self.create(
                "parent",
                "\n\n".join(part.text for part in pending),
                prefix,
                block.section_path,
                parent_spans,
                common,
            )
            for part in pending:
                self.create(
                    "child", part.text, prefix, block.section_path, part.spans, common, parent.id
                )

        for part in parts:
            candidate = "\n\n".join(value.text for value in [*pending, part])
            if pending and not fits(candidate):
                flush()
                pending = []
            pending.append(part)
        flush()

    def build(self) -> ChunkBundle:
        pending: list[Block] = []
        for block in self.parsed.blocks:
            if pending and (block.kind == "table" or block.section_id != pending[0].section_id):
                self.text_run(pending)
                pending = []
            if block.kind == "table":
                self.table(block)
            else:
                pending.append(block)
        if pending:
            self.text_run(pending)
        if not self.children:
            raise ServiceError(
                "empty_document", "No supported non-empty document content was found."
            )
        return ChunkBundle(self.parents, self.children, list(dict.fromkeys(self.warnings)))


def chunk_document(
    parsed: ParsedDocument,
    *,
    document_key: str,
    options: ChunkOptions,
    tokenizer: TokenCounter,
) -> ChunkBundle:
    if not 64 <= options.child_tokens <= options.parent_tokens:
        raise ServiceError("invalid_chunk_options", "Require 64 <= child_tokens <= parent_tokens.")
    if not 0 <= options.overlap_tokens <= options.child_tokens // 2:
        raise ServiceError(
            "invalid_chunk_options",
            "overlap_tokens must be between zero and half the child budget.",
        )
    if options.max_chunks < 2:
        raise ServiceError(
            "invalid_chunk_options", "max_chunks must allow at least one parent and child."
        )
    return _Builder(parsed, document_key, options, tokenizer).build()
