"""Coverage and token-budget invariants, including adversarial Word content."""

from collections import defaultdict

import pytest

from app.chunking.engine import chunk_document
from app.chunking.tokenizer import get_tokenizer
from app.chunking.types import Block, ChunkOptions, ParsedDocument
from app.errors import ServiceError


class CharacterCounter:
    """Useful for tiny deterministic budgets; integration tests use tiktoken."""

    identity = "test:unicode-characters"

    def count(self, text: str) -> int:
        return len(text)


def block(text: str, index: int = 0, section_id: int = 1, **kwargs) -> Block:
    return Block(
        index=index,
        kind=kwargs.pop("kind", "text"),
        section_id=section_id,
        section_path=kwargs.pop("section_path", ("قوانین",)),
        source_ref=f"/body/{index}",
        text=text,
        **kwargs,
    )


def run(blocks, *, counter=None, title="سند", key="test", **options):
    return chunk_document(
        ParsedDocument(title=title, blocks=blocks),
        document_key=key,
        options=ChunkOptions(**options),
        tokenizer=counter or CharacterCounter(),
    )


def assert_text_coverage(bundle, blocks):
    """Verify every original character appears in a matching provenance slice."""
    source = {item.index: item for item in blocks}
    coverage = {item.index: [False] * len(item.text) for item in blocks}
    parents = {item.id: item for item in bundle.parents}
    for child in bundle.children:
        parent = parents[child.parent_id]
        assert (
            child.content
            == parent.content[
                child.metadata["parent_char_start"] : child.metadata["parent_char_end"]
            ]
        )
        assert child.metadata["parent_char_end"] > child.metadata["new_content_start"]
        for span in child.source_spans:
            original = source[span["block_index"]].text
            assert (
                child.content[span["content_start"] : span["content_end"]]
                == original[span["char_start"] : span["char_end"]]
            )
            for position in range(span["char_start"], span["char_end"]):
                coverage[span["block_index"]][position] = True
    assert all(all(positions) for positions in coverage.values())


def test_text_coverage_unicode_and_overlap():
    text = "سلام 👨‍👩‍👧‍👦؛ مي‌توانيم كاری انجام دهیم؟ بله. " * 30 + "پایان"
    blocks = [block(text), block("دومین پاراگراف. " * 20 + "تمام", index=1)]
    bundle = run(blocks, child_tokens=128, parent_tokens=500, overlap_tokens=20)
    assert_text_coverage(bundle, blocks)
    for child in bundle.children:
        assert child.token_count <= 128
        assert "\ufffd" not in child.content
        assert child.content.strip()
        assert child.metadata["overlap_tokens"] <= 20
    assert all(parent.token_count <= 500 for parent in bundle.parents)
    assert any("مي‌توانيم" in child.content for child in bundle.children)
    assert any("می‌توانیم" in child.embedding_text for child in bundle.children)


def test_no_cross_section_even_when_headings_identical():
    blocks = [block("اول.", section_id=1), block("دوم.", index=2, section_id=2)]
    bundle = run(blocks)
    assert len(bundle.parents) == 2
    assert [parent.metadata["section_id"] for parent in bundle.parents] == [1, 2]
    assert all(child.metadata["overlap_tokens"] == 0 for child in bundle.children)


def test_huge_unbroken_unicode_word_no_source_loss():
    blocks = [block("𐍈" * 1400)]
    bundle = run(blocks, child_tokens=96, parent_tokens=300, overlap_tokens=0)
    assert_text_coverage(bundle, blocks)
    assert "".join(parent.content for parent in bundle.parents) == blocks[0].text


def test_extreme_headings_only_context_truncated():
    text = "متن واقعی نباید حذف شود. " * 20
    blocks = [block(text, section_path=("بخش بلند " * 200, "عنوان آخر " * 100))]
    bundle = run(blocks, title="عنوان طولانی " * 200, child_tokens=128, parent_tokens=400)
    assert all(parent.metadata["context_truncated"] for parent in bundle.parents)
    assert all(child.token_count <= 128 for child in bundle.children)
    assert bundle.parents[0].section_path == list(blocks[0].section_path)
    assert bundle.parents[0].metadata["document_title"] == "عنوان طولانی " * 200
    assert_text_coverage(bundle, blocks)


def test_table_headers_repeat_and_first_unmarked_row_not_lost():
    rows = (("نوع", "مدت"),) + tuple((f"مرخصی {i}", str(i)) for i in range(20))
    table = block("", kind="table", table_rows=rows, header_rows=1)
    bundle = run([table], child_tokens=150, parent_tokens=500, overlap_tokens=20)
    assert len(bundle.children) > 1
    for child in bundle.children:
        assert "| نوع | مدت |" in child.content
        assert child.metadata["overlap_tokens"] == 0
        assert child.token_count <= 150
        assert child.content in next(p.content for p in bundle.parents if p.id == child.parent_id)
    coverage = []
    for child in bundle.children:
        for span in child.source_spans:
            if span["role"] == "data":
                coverage.extend(range(span["row_start"], span["row_end"]))
    assert coverage == list(range(1, len(rows)))

    unmarked = block("", kind="table", table_rows=(("FIRST_DATA", "1"), ("NEXT", "2")))
    output = run([unmarked], child_tokens=200, parent_tokens=500)
    assert "FIRST_DATA" in output.children[0].content
    assert "Column 1" in output.children[0].content
    assert output.children[0].metadata["synthetic_headers"] is True


def test_giant_cells_and_headers_are_preserved_with_coordinates():
    rows = (("عنوان بسیار بلند " * 60, "عدد"), ("متن‌فارسی👩🏽‍💻" * 100, "10"))
    table = block("", kind="table", table_rows=rows, header_rows=1)
    bundle = run([table], child_tokens=128, parent_tokens=400, overlap_tokens=30)
    cell_fragments = defaultdict(list)
    for child in bundle.children:
        assert child.token_count <= 128
        assert child.metadata["table_mode"] == "cells"
        assert child.metadata["overlap_tokens"] == 0
        for span in child.source_spans:
            cell_fragments[(span["row_start"], span["column_index"])].append(
                (span["char_start"], child.content[span["value_start"] : span["value_end"]])
            )
    for row_index, row in enumerate(rows):
        for column_index, original in enumerate(row):
            actual = "".join(
                value for _, value in sorted(cell_fragments[(row_index, column_index)])
            )
            assert actual == original
    for parent in bundle.parents:
        for span in parent.source_spans:
            original = rows[span["row_start"]][span["column_index"]]
            assert (
                parent.content[span["value_start"] : span["value_end"]]
                == original[span["char_start"] : span["char_end"]]
            )
    assert any("cell-wise" in warning for warning in bundle.warnings)


def test_stable_ids_and_hashes_change_when_namespace_changes():
    blocks = [block("اولین متن تست. " * 30)]
    first = run(blocks)
    second = run(blocks)
    third = run(blocks, key="another-generation")
    assert [c.id for c in first.children] == [c.id for c in second.children]
    assert first.children[0].id != third.children[0].id
    assert first.children[0].content_hash == third.children[0].content_hash


def test_limit_and_empty_fail_without_partial_results():
    with pytest.raises(ServiceError) as error:
        run([block("x" * 5000)], child_tokens=100, parent_tokens=300, max_chunks=3)
    assert error.value.code == "too_many_chunks"
    with pytest.raises(ServiceError) as error:
        run([])
    assert error.value.code == "empty_document"


def test_normalization_can_be_disabled():
    result = run([block("عربي كتاب فارسی")], normalize_persian=False)
    assert result.children[0].content in result.children[0].embedding_text


def test_real_persian_tiktoken_budget_includes_context():
    counter = get_tokenizer()
    text = "این یک متن فارسی با نیم‌فاصله است؛ پاسخ دقیق چیست؟ شمارهٔ ۱۲۳. " * 100
    blocks = [block(text)]
    bundle = run(blocks, counter=counter, child_tokens=128, parent_tokens=500, overlap_tokens=15)
    assert_text_coverage(bundle, blocks)
    for child in bundle.children:
        assert child.token_count == counter.count(child.embedding_text)
        assert child.token_count <= 128
        assert child.metadata["overlap_tokens"] <= 15
    assert all(parent.token_count <= 500 for parent in bundle.parents)


def test_tokenizer_treats_document_special_token_strings_as_text():
    counter = get_tokenizer()
    assert counter.count("<|endoftext|>") > 1


def test_unknown_tokenizer_backend():
    with pytest.raises(ServiceError) as error:
        get_tokenizer(backend="unknown")
    assert error.value.code == "unsupported_tokenizer"


def test_long_paragraph_does_not_retokenize_full_remaining_tail():
    class ObservedCounter(CharacterCounter):
        def __init__(self):
            self.large_calls = 0

        def count(self, text: str) -> int:
            if len(text) > 2048:
                self.large_calls += 1
            return len(text)

    counter = ObservedCounter()
    source = "ژ" * 20000
    output = run(
        [block(source)],
        counter=counter,
        child_tokens=128,
        parent_tokens=512,
        overlap_tokens=0,
    )
    assert "".join(parent.content for parent in output.parents) == source
    # The initial paragraph-fit checks may inspect the entire paragraph.
    # Subsequent chunk searches must inspect only bounded prefixes.
    assert counter.large_calls <= 2
