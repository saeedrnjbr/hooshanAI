"""Bounded code-aware retrieval. Only catalogued, current-generation evidence is used.

Calls are static hints, not a complete runtime call graph. Ambiguous names are not
resolved into edges. All added evidence is backed by existing child chunks.
"""
from __future__ import annotations

from uuid import UUID

import re
from collections import defaultdict, deque
from dataclasses import dataclass

from sqlmodel import Session, select

from app.config import Settings
from app.models import ChunkingState, CodeDependency, CodeFile, CodeSymbol, Document, DocumentChunk
from app.schemas_ai import SearchHit

_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")
_STOP = {"the", "from", "this", "that", "with", "what", "where", "which", "does", "function", "class", "method", "service", "import", "code", "file", "return", "async", "await", "def", "const", "let", "var"}


@dataclass(frozen=True)
class Node:
    document_id: UUID
    generation: object
    path: str
    name: str
    start_line: int
    end_line: int


def query_terms(question: str) -> set[str]:
    return {s.casefold() for s in _IDENTIFIER.findall(question)
            if len(s) >= 3 and s.casefold() not in _STOP}


def _matched(name: str, terms: set[str]) -> bool:
    lower = name.casefold()
    return lower in terms or any(lower.endswith('.' + term) or term.endswith('.' + lower) for term in terms)


def choose_seeds(symbols: list[Node], question: str, hits: list[SearchHit], limit: int) -> list[Node]:
    terms = query_terms(question)
    ranked = []
    paths = {(h.document_id, str(h.generation), h.section_path[0])
             for h in hits if h.section_path}
    for s in symbols:
        direct = _matched(s.name, terms)
        matched_path = (s.document_id, str(s.generation), s.path) in paths
        if direct or matched_path:
            ranked.append((0 if direct else 1, s.end_line - s.start_line, s.path, s.name, s))
    ranked.sort(key=lambda x: x[:-1])
    return [row[-1] for row in ranked[:limit]]


def resolve_target(source: Node, target: str, nodes: list[Node]) -> Node | None:
    """Resolve only unambiguous static targets in the SAME document/generation.

    Qualified calls first prefer their exact symbol; bare names are accepted only
    when uniquely defined. Never turn a guessed suffix into a certain dependency.
    """
    target = target.strip()
    if not target or target.startswith('<'):
        return None
    options = [n for n in nodes if n.document_id == source.document_id and n.generation == source.generation]
    exact = [n for n in options if n.name == target]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    short = target.split('.')[-1]
    suffix = [n for n in options if n.name.split('.')[-1] == short]
    return suffix[0] if len(suffix) == 1 else None


def expand_nodes(seeds: list[Node], nodes: list[Node], deps: list[CodeDependency],
                 depth: int, max_nodes: int) -> list[Node]:
    by_source: dict[tuple, list[CodeDependency]] = defaultdict(list)
    for d in deps:
        if d.kind == 'call' and d.source_symbol:
            by_source[(d.document_id, d.generation, d.path, d.source_symbol)].append(d)
    # Reverse adjacency resolved conservatively, to support impact questions.
    adjacent: dict[Node, set[Node]] = defaultdict(set)
    by_name = {(n.document_id, n.generation, n.path, n.name): n for n in nodes}
    for key, edges in by_source.items():
        src = by_name.get(key)
        if src is None:
            continue
        for edge in edges:
            dest = resolve_target(src, edge.target, nodes)
            if dest is not None and dest != src:
                adjacent[src].add(dest)
                adjacent[dest].add(src)
    queue = deque((node, 0) for node in seeds)
    result: list[Node] = []
    seen: set[Node] = set()
    while queue and len(result) < max_nodes:
        current, distance = queue.popleft()
        if current in seen:
            continue
        seen.add(current)
        result.append(current)
        if distance < depth:
            for item in sorted(adjacent[current], key=lambda n: (n.path, n.name)):
                if item not in seen:
                    queue.append((item, distance + 1))
    return result


def _chunk_lines(chunk: DocumentChunk) -> tuple[int, int] | None:
    metadata = chunk.attributes or {}
    if isinstance(metadata.get('start_line'), int) and isinstance(metadata.get('end_line'), int):
        return metadata['start_line'], metadata['end_line']
    for span in chunk.source_spans or []:
        match = re.search(r'code:.+:(\d+)-(\d+)', str(span.get('source_ref', '')))
        if match:
            return int(match.group(1)), int(match.group(2))
    return None


def _overlaps(chunk: DocumentChunk, node: Node) -> bool:
    location = _chunk_lines(chunk)
    return location is None or location[0] <= node.end_line and node.start_line <= location[1]


def hybrid_code_hits(session: Session, question: str, semantic_hits: list[SearchHit],
                     settings: Settings, document_ids: list[UUID] | None = None) -> list[SearchHit]:
    """Return bounded symbol/graph evidence, preserving current generation and scope.

    This is deliberately a supplement to semantic search; it never calls the AI
    provider a second time and does not make speculative dependency claims.
    """
    if not settings.code_hybrid_search_enabled:
        return []
    scope = select(CodeSymbol, ChunkingState.generation).join(
        ChunkingState, ChunkingState.document_id == CodeSymbol.document_id
    ).where(CodeSymbol.generation == ChunkingState.generation)
    if document_ids is not None:
        scope = scope.where(CodeSymbol.document_id.in_(document_ids))
    # Protect against loading a whole large repository into memory; process
    # recent/current records in a stable order and report truncation upstream.
    symbols = [Node(s.document_id, s.generation, s.path, s.name, s.start_line, s.end_line)
               for s, _ in session.exec(scope.order_by(CodeSymbol.document_id, CodeSymbol.id)
                                        .limit(settings.code_catalog_scan_limit)).all()]
    if not symbols:
        return []
    seeds = choose_seeds(symbols, question, semantic_hits, settings.code_symbol_top_k)
    if not seeds:
        return []
    docs = sorted({n.document_id for n in seeds})
    deps = session.exec(select(CodeDependency).join(
        ChunkingState, ChunkingState.document_id == CodeDependency.document_id
    ).where(CodeDependency.generation == ChunkingState.generation,
            CodeDependency.document_id.in_(docs)).limit(settings.code_catalog_scan_limit * 2)).all()
    reached = expand_nodes(seeds, symbols, deps, settings.code_graph_max_depth,
                           settings.code_graph_max_nodes)
    paths = {(n.document_id, n.generation, n.path) for n in reached}
    result: list[SearchHit] = []
    seen = {h.chunk_id for h in semantic_hits}
    doc_names = dict(session.exec(select(Document.id, Document.storage_path)
                                  .where(Document.id.in_(docs))).all())
    for document_id, generation, path in sorted(paths, key=lambda x: (x[0], x[2])):
        matching = [n for n in reached if (n.document_id, n.generation, n.path) ==
                    (document_id, generation, path)]
        # Use indexed document+generation and JSONB path containment. Results
        # are still filtered against symbol line ranges in Python.
        statement = select(DocumentChunk).where(
            DocumentChunk.document_id == document_id,
            DocumentChunk.generation == generation,
            DocumentChunk.level == 'child',
            DocumentChunk.section_path.contains([path]),
        ).order_by(DocumentChunk.ordinal).limit(settings.code_chunks_per_file_scan)
        selected = 0
        for chunk in session.exec(statement).all():
            if chunk.id in seen or not any(_overlaps(chunk, n) for n in matching):
                continue
            seen.add(chunk.id)
            result.append(SearchHit(chunk_id=chunk.id, document_id=document_id,
                                    generation=generation, parent_id=chunk.parent_id,
                                    file_name=doc_names.get(document_id, ''), score=0.7,
                                    content=chunk.content, section_path=chunk.section_path,
                                    source_spans=chunk.source_spans))
            selected += 1
            if selected >= settings.code_chunks_per_symbol:
                break
        if len(result) >= settings.code_rerank_top_k:
            break
    return result[:settings.code_rerank_top_k]


def merge_hits(semantic_hits: list[SearchHit], code_hits: list[SearchHit], limit: int) -> list[SearchHit]:
    """RRF merges rank signals without treating cosine and symbol scores alike."""
    ranking: dict[object, float] = defaultdict(float)
    items: dict[object, SearchHit] = {}
    for sequence, weight in ((semantic_hits, 1.0), (code_hits, 1.0)):
        for index, hit in enumerate(sequence):
            items.setdefault(hit.chunk_id, hit)
            ranking[hit.chunk_id] += weight / (60 + index + 1)
    ordered = sorted(items, key=lambda cid: (-ranking[cid], str(cid)))
    return [items[cid] for cid in ordered[:limit]]
