from uuid import uuid4

from app.services.citations import StreamingCitationRenderer, render_citations, source_label


def source(cid='S1', filename='organizations/1/docs/sodoor sales.UM.V5.7.docx', section=None):
    return {'citation_id': cid, 'document_id': str(uuid4()), 'file_name': filename,
            'section_path': section if section is not None else ['عملیات صدور', 'الحاقیه']}


def test_render_uses_filename_and_section_without_inventing_metadata():
    sources = [source(), source('S2', 'other/manual.pdf', ['بخش دوم'])]
    answer = render_citations('بله [S1] همچنین [S2] مجدد [S1]', sources)
    assert 'sodoor sales.UM.V5.7.docx — الحاقیه' in answer
    assert 'manual.pdf — بخش دوم' in answer
    assert '[S1]' not in answer and '[S2]' not in answer
    assert sources[0]['citation_id'] == 'S1'


def test_stream_replaces_arbitrarily_split_citations():
    originals = ['پاسخ [', 'S', '1', '] و [S', '2]', ' پایان [', 'S1', ']']
    sources = [source(), source('S2', 'another.docx')]
    renderer = StreamingCitationRenderer(sources)
    rendered = ''.join(renderer.feed(item) for item in originals) + renderer.finish()
    assert rendered == render_citations(''.join(originals), sources)


def test_unknown_citation_remains_visible_for_upstream_validation():
    sources = [source()]
    renderer = StreamingCitationRenderer(sources)
    rendered = renderer.feed('خطا [S9]') + renderer.finish()
    assert '[S9]' in rendered


def test_incomplete_marker_not_dropped():
    renderer = StreamingCitationRenderer([source()])
    assert renderer.feed('توضیح [S1') == 'توضیح '
    assert renderer.finish() == '[S1'


def test_section_and_filename_fallbacks():
    assert source_label(source(filename='file.docx', section=[])) == 'file.docx'
    assert source_label(source(filename='', section=['بخش'])) .startswith('سند ')
