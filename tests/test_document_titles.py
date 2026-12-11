from uuid import UUID
from app.schemas_ai import AnswerSource
from app.services.citations import render_citations, StreamingCitationRenderer
from app.services.retrieval import _attach_document_titles

VERSION = UUID("00106adb-ad9a-490e-a6bc-8649f9475263")

def source():
    return AnswerSource(citation_id="S1", document_id=VERSION,
        chunk_id=UUID("774e3276-7c91-5ae2-8798-ef487dfe7c27"), parent_id=None,
        file_name="storage/abc.docx", score=0.9,
        section_path=["عملیات صدور الحاقیه"], source_spans=[], content="متن")

class FakeRows:
    def mappings(self):
        return [{"version_id": VERSION, "title": "راهنمای صدور بیمه‌نامه شخص ثالث"}]

class FakeSession:
    def execute(self, statement, values):
        sql = str(statement)
        assert "public.document_versions" in sql and "public.documents" in sql
        assert "d.id = dv.document_id" in sql
        assert "dv.id IN" in sql
        assert values["version_ids"] == [VERSION]
        return FakeRows()

def test_title_lookup():
    result = _attach_document_titles(FakeSession(), [source()])
    assert result[0].document_title == "راهنمای صدور بیمه‌نامه شخص ثالث"
    assert result[0].file_name == "storage/abc.docx"
    assert "راهنمای صدور بیمه‌نامه شخص ثالث" in render_citations("متن [S1]", result)
    assert "abc.docx" not in render_citations("متن [S1]", result)

def test_stream_split_marker():
    result = _attach_document_titles(FakeSession(), [source()])
    r = StreamingCitationRenderer(result)
    output = r.feed("متن [") + r.feed("S") + r.feed("1]") + r.finish()
    assert output == render_citations("متن [S1]", result)

def test_legacy_source_uses_basename():
    assert "abc.docx" in render_citations("[S1]", [source()])
