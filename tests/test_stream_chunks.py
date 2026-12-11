"""Display grouping keeps exact provider text and remains incremental."""
import pytest
from app.services.stream_chunks import readable_chunks


def test_persian_single_character_deltas_are_grouped():
    deltas = ["من", "ظ", "ور", " از", " ک", "د", " ی", "ک", " ", "م", "ی", "آ", "ی", "د"]
    chunks = list(readable_chunks(deltas))
    assert "".join(chunks) == "".join(deltas)
    assert len(chunks) < len(deltas)
    assert chunks[0] == "منظور "


def test_bounded_chunks_without_whitespace():
    chunks = list(readable_chunks(["س" for _ in range(155)], max_chars=64))
    assert [len(chunk) for chunk in chunks] == [64, 64, 27]
    assert "".join(chunks) == "س" * 155


def test_preserves_newlines_and_punctuation():
    text = "سلام، دنیا!\n[S1]"
    assert "".join(readable_chunks(text)) == text


def test_rejects_invalid_limit():
    with pytest.raises(ValueError):
        list(readable_chunks(["hello"], max_chars=0))
