"""Render model citation markers as grounded file and section names.

The original S-number is retained in AnswerSource metadata for provenance.
"""
import re
from pathlib import PurePosixPath
from collections.abc import Iterator, Mapping, Sequence

_CITATION = re.compile(r"\[S([0-9]+)\]")
_TRAILING_MARKER = re.compile(r"\[S[0-9]*$")


def _field(source, name: str, default=None):
    return source.get(name, default) if isinstance(source, Mapping) else getattr(source, name, default)


def source_label(source) -> str:
    # file_name may currently contain the storage path. Only expose its basename.
    original = str(_field(source, "file_name", "") or "").replace("\\", "/")
    file_name = PurePosixPath(original).name if original else ""
    document_id = str(_field(source, "document_id", "") or "")
    title = str(_field(source, "document_title", "") or "").strip()
    label = title or file_name or (f"سند {document_id}" if document_id else "سند نامشخص")
    sections = _field(source, "section_path", []) or []
    section = next((str(s).strip() for s in reversed(sections) if str(s).strip()), "")
    if section and section != label:
        label += " — " + section
    return label


def citation_labels(sources: Sequence) -> dict[str, str]:
    labels = {}
    for source in sources:
        cid = str(_field(source, "citation_id", "") or "")
        if re.fullmatch(r"S[0-9]+", cid):
            labels[cid] = "(منبع: " + source_label(source) + ")"
    return labels


def render_citations(answer: str, sources: Sequence) -> str:
    labels = citation_labels(sources)
    return _CITATION.sub(lambda match: labels.get("S" + match.group(1), match.group(0)), answer)


class StreamingCitationRenderer:
    """Convert citations spanning any number of model delta boundaries.

    Only a trailing possible citation prefix is buffered; other text is
    forwarded promptly. Rendering is equivalent to render_citations("".join(deltas)).
    """

    def __init__(self, sources: Sequence):
        self.labels = citation_labels(sources)
        self.pending = ""

    def feed(self, text: str) -> str:
        self.pending += text
        output = []
        while self.pending:
            match = _CITATION.search(self.pending)
            if match:
                output.append(self.pending[:match.start()])
                output.append(self.labels.get("S" + match.group(1), match.group(0)))
                self.pending = self.pending[match.end():]
                continue
            # Leave any unfinished marker for the next delta. A bare opening
            # bracket is also a valid prefix of a future citation.
            prefix = _TRAILING_MARKER.search(self.pending)
            keep_at = prefix.start() if prefix else (len(self.pending) - 1 if self.pending.endswith("[") else len(self.pending))
            output.append(self.pending[:keep_at])
            self.pending = self.pending[keep_at:]
            break
        return "".join(output)

    def finish(self) -> str:
        tail = self.pending
        self.pending = ""
        return tail
