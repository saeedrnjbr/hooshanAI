"""Regression coverage for bounded, conservative hybrid code selection."""
from uuid import uuid4
from types import SimpleNamespace

from app.services.hybrid_code_retrieval import (
    Node, choose_seeds, expand_nodes, merge_hits, query_terms, resolve_target,
)


def node(name, path='src/auth.py', document_id=1, start=1):
    return Node(document_id, 'generation-1', path, name, start, start + 8)


def dep(source, target, path='src/auth.py', document_id=1):
    return SimpleNamespace(document_id=document_id, generation='generation-1',
                           path=path, source_symbol=source, kind='call', target=target)


def test_identifier_matching_with_semantic_fallback():
    nodes = [node('AuthService.login'), node('TokenService.generate', 'src/token.py'),
             node('Other', 'src/other.py')]
    seeds = choose_seeds(nodes, 'تابع AuthService.login چیست؟', [], 10)
    assert seeds == [nodes[0]]
    assert 'authservice.login' in query_terms('AuthService.login')


def test_cycle_and_bounded_hops():
    a, b, c = node('A'), node('B'), node('C')
    edges = [dep('A', 'B'), dep('B', 'C'), dep('C', 'A')]
    assert expand_nodes([a], [a, b, c], edges, 1, 10) == [a, b, c]
    assert expand_nodes([a], [a, b, c], edges, 5, 2) == [a, b]


def test_ambiguous_bare_name_does_not_resolve():
    source = node('Caller.execute')
    one = node('A.run', 'a.py')
    two = node('B.run', 'b.py')
    assert resolve_target(source, 'run', [source, one, two]) is None
    assert resolve_target(source, 'A.run', [source, one, two]) == one
    assert resolve_target(source, 'run', [source, one]) == one


def test_never_cross_documents_or_generations():
    a = node('A')
    b = node('B', document_id=2)
    c = Node(1, 'other-generation', 'x.py', 'C', 1, 3)
    assert resolve_target(a, 'B', [a, b]) is None
    assert resolve_target(a, 'C', [a, c]) is None


def test_reciprocal_ranks_and_deduplication():
    a = SimpleNamespace(chunk_id=uuid4())
    b = SimpleNamespace(chunk_id=uuid4())
    c = SimpleNamespace(chunk_id=uuid4())
    merged = merge_hits([a, b], [b, c], 3)
    assert [x.chunk_id for x in merged] == [b.chunk_id, a.chunk_id, c.chunk_id]
