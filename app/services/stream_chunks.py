"""Aggregate microscopic provider deltas into readable, still incremental SSE chunks."""
from collections.abc import Iterable, Iterator


def readable_chunks(deltas: Iterable[str], *, max_chars: int = 64) -> Iterator[str]:
    """Flush at whitespace/punctuation when possible, bounded by max_chars.

    Preserve the original text byte-for-byte (including whitespace): consumers
    can concatenate emitted chunks to reconstruct exactly the provider output.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    pending = ""
    boundaries = "\n\r\t .,،؛;:!?؟"
    for delta in deltas:
        if not delta:
            continue
        pending += delta
        while pending:
            limit = min(len(pending), max_chars)
            pos = max((index for index, char in enumerate(pending[:limit]) if char in boundaries), default=-1)
            if pos >= 0:
                end = pos + 1
            elif len(pending) >= max_chars:
                end = max_chars
            else:
                break
            yield pending[:end]
            pending = pending[end:]
    if pending:
        yield pending
