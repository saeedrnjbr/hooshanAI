import io
import zipfile

import pytest

from app.chunking.code_parser import (
    accepted_path, load_single_file, parse_code_files, unpack_repo_zip,
    clone_repository,
)
from app.errors import ServiceError


def archive(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        for path, body in entries.items():
            z.writestr(path, body)
    return stream.getvalue()


def test_python_ast_structure_and_source_lines():
    doc = parse_code_files({'src/service.py': (
        'import os\nclass Service:\n    def run(self):\n'
        '        return os.getenv("A")\n')}, title='code')
    assert [s['symbol'] for s in doc.code_symbols] == ['Service', 'Service.run']
    assert any(d['target'] == 'os' for d in doc.code_dependencies)
    assert any(d['target'] == 'os.getenv' for d in doc.code_dependencies)
    assert all('code:src/service.py:' in b.source_ref for b in doc.blocks)
    assert 'src/service.py' in doc.code_files[0]['path']
    assert sum(len(b.text) > 0 for b in doc.blocks) >= 2


def test_zip_excludes_secrets_and_node_modules():
    data = archive({
        'project/src/main.py': 'def a():\n  return 1\n',
        'project/.env': 'SECRET=abc',
        'project/node_modules/pkg/index.js': 'nothing',
        'project/src/id_rsa': 'private key',
        'project/README.md': '# Demo',
    })
    result = unpack_repo_zip(data)
    assert set(result) == {'src/main.py', 'README.md'}


def test_zip_rejects_traversal():
    data = archive({'root/../secret.py': 'x=1', 'root/valid.py': 'y=2'})
    result = unpack_repo_zip(data)
    assert result == {'valid.py': 'y=2'}


def test_reject_binary_and_unknown():
    with pytest.raises(ServiceError):
        load_single_file(b'\x00abc', 'main.py')
    assert not accepted_path('src/.env')
    assert not accepted_path('../main.py')
    assert not accepted_path('node_modules/a.js')
    assert not accepted_path('src/keys.pem')


def test_non_python_has_location_even_without_tree_sitter():
    doc = parse_code_files({'src/users.ts': 'export function getUser() { return 1; }'}, title='TS')
    assert doc.code_files[0]['language'] == 'typescript'
    assert doc.blocks[0].attributes['start_line'] == 1


def test_git_requires_https():
    with pytest.raises(ServiceError):
        clone_repository('file:///etc/passwd')
    with pytest.raises(ServiceError):
        clone_repository('https://user:password@example.com/repo.git')


def test_git_clone_uses_only_subprocess_argv_and_ignores_secrets(monkeypatch, tmp_path):
    import subprocess
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if 'clone' in cmd:
            root = __import__('pathlib').Path(cmd[-1])
            (root / 'src').mkdir(parents=True)
            (root / 'src' / 'main.py').write_text('def main(): pass')
            (root / '.env').write_text('TOKEN=not-indexed')
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, 'run', fake_run)
    result = clone_repository('https://github.com/example/repository.git', ref='main')
    assert list(result) == ['src/main.py']
    assert len(calls) == 2
    assert all(isinstance(cmd, list) and 'shell' not in kwargs
               for cmd, kwargs in calls)
    assert calls[0][1]['env']['GIT_TERMINAL_PROMPT'] == '0'


def test_git_rejects_flag_injection_ref():
    with pytest.raises(ServiceError):
        clone_repository('https://github.com/example/repo.git', ref='--upload-pack=evil')


def test_unparsed_source_uses_line_bounded_blocks():
    body = ''.join(f'const value{i} = {i};\n' for i in range(200))
    doc = parse_code_files({'app.ts': body}, title='app')
    assert len(doc.blocks) >= 5
    assert doc.blocks[0].attributes['start_line'] == 1
    assert doc.blocks[-1].attributes['end_line'] == 200
