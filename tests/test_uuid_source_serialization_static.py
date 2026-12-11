"""Regression test: source UUIDs must be JSON serializable for /ask and SSE."""
import ast
import json
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def test_source_evidence_serializes_uuid_to_string():
    source = (ROOT / 'app/services/retrieval.py').read_text()
    tree = ast.parse(source)
    fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_serialized_sources')
    doc_id_values = [
        value
        for node in ast.walk(fn)
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values)
        if isinstance(key, ast.Constant) and key.value == 'document_id'
    ]
    assert len(doc_id_values) == 1
    expression = doc_id_values[0]
    assert isinstance(expression, ast.Call) and isinstance(expression.func, ast.Name)
    assert expression.func.id == 'str'

    # Exercise the same scalar conversion expected by JSON, without requiring a DB.
    uid = uuid4()
    assert json.loads(json.dumps({'document_id': str(uid)}))['document_id'] == str(uid)


def test_regular_and_streaming_ask_share_source_serializer():
    source = (ROOT / 'app/services/retrieval.py').read_text()
    assert 'sources, warnings = _answer_sources(' in source
    assert '_serialized_sources(sources)' in source
    streaming = (ROOT / 'app/services/streaming.py').read_text()
    assert 'prepare_answer' in streaming
