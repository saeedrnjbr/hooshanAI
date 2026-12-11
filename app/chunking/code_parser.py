"""Repository-aware source parser: Python AST, optional Tree-sitter, safe fallback.

Source references are path:line ranges. Inputs are untrusted bytes and never executed.
"""
from __future__ import annotations

import ast
import fnmatch
import io
import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from app.chunking.types import Block, ParsedDocument
from app.errors import ServiceError

LANGUAGES = {
    '.py': 'python', '.ts': 'typescript', '.tsx': 'tsx', '.js': 'javascript',
    '.jsx': 'javascript', '.go': 'go', '.java': 'java', '.cs': 'c_sharp',
    '.rs': 'rust', '.sql': 'sql', '.md': 'markdown', '.json': 'json',
    '.yaml': 'yaml', '.yml': 'yaml', '.toml': 'toml',
}
IGNORE_DIRS = {'.git', '.venv', 'venv', 'node_modules', 'dist', 'build',
               '__pycache__', '.next', 'coverage', 'target', '.idea', '.tox', 'vendor'}
IGNORE_NAMES = {'.env', '.env.local', '.env.production', '.npmrc', '.pypirc',
                'id_rsa', 'id_ed25519', 'credentials.json', 'secrets.json',
                'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'uv.lock',
                'poetry.lock', 'Cargo.lock'}
SECRET_PATTERNS = ('*.pem', '*.key', '*.p12', '*.pfx', '*.sqlite', '*.db',
                   '*.min.js', '*.map', '*.log', '*.pyc', '*secret*', '*credential*')
MAX_SOURCE_BYTES = 400_000
MAX_REPO_FILES = 2000
MAX_REPO_BYTES = 30_000_000


def accepted_path(name: str) -> bool:
    if not name or len(name) > 240 or '\\' in name or '\x00' in name or name.startswith('/'):
        return False
    parts = PurePosixPath(name).parts
    if any(part in ('', '.', '..') for part in parts):
        return False
    if any(part.startswith('.') and part not in ('.github',) for part in parts):
        return False
    if any(part in IGNORE_DIRS for part in parts):
        return False
    base = parts[-1]
    if base in IGNORE_NAMES or any(fnmatch.fnmatch(base.lower(), p) for p in SECRET_PATTERNS):
        return False
    return PurePosixPath(name).suffix.lower() in LANGUAGES or base in {'Dockerfile', 'Makefile'}


def _decode(data: bytes) -> str | None:
    if len(data) > MAX_SOURCE_BYTES or b'\x00' in data:
        return None
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return None


def unpack_repo_zip(data: bytes, max_entries: int = 10000) -> dict[str, str]:
    """Ignore symlinks, traversal and special members; cap extracted text and count."""
    results: dict[str, str] = {}
    total = 0
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > max_entries:
                raise ServiceError('repository_too_large', 'ZIP exceeds entry limit.', 413)
            prefixes = {i.filename.split('/')[0] for i in entries if '/' in i.filename}
            strip_root = next(iter(prefixes)) if len(prefixes) == 1 and not any('/' not in i.filename.strip('/') for i in entries if not i.is_dir()) else None
            for entry in entries:
                if entry.is_dir():
                    continue
                mode = (entry.external_attr >> 16) & 0o170000
                if mode not in (0, 0o100000):
                    continue
                name = entry.filename
                if strip_root and name.startswith(strip_root + '/'):
                    name = name[len(strip_root) + 1:]
                if not accepted_path(name):
                    continue
                if entry.file_size > MAX_SOURCE_BYTES:
                    continue
                total += entry.file_size
                if total > MAX_REPO_BYTES or len(results) >= MAX_REPO_FILES:
                    raise ServiceError('repository_too_large', 'Repository exceeds source limits.', 413)
                content = _decode(archive.read(entry))
                if content is not None:
                    results[name] = content
    except BadZipFile as exc:
        raise ServiceError('invalid_repository', 'Invalid repository ZIP archive.') from exc
    return results


def load_single_file(data: bytes, name: str) -> dict[str, str]:
    name = name.replace('\\', '/')
    if not accepted_path(name) or '/' in name and '..' in name.split('/'):
        raise ServiceError('unsupported_source', 'Unsupported or private source file type.')
    content = _decode(data)
    if content is None:
        raise ServiceError('invalid_source', 'Source file must be UTF-8 and within source size limit.')
    return {name: content}


def clone_repository(url: str, *, ref: str | None = None, timeout: int = 120) -> dict[str, str]:
    """Git HTTPS only, no shell, no credentials or recursive submodules."""
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ServiceError('invalid_git_url', 'Git repositories require an HTTPS URL without credentials.')
    if ref is not None and (ref.startswith('-') or '..' in ref or not re.fullmatch(r'[a-zA-Z0-9_./-]{1,128}', ref)):
        raise ServiceError('invalid_git_ref', 'Invalid Git ref.')
    import os
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': '/usr/bin/false',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
           'GIT_LFS_SKIP_SMUDGE': '1'}
    with tempfile.TemporaryDirectory(prefix='riton-code-') as directory:
        target = Path(directory) / 'repo'
        cmd = ['git', '-c', 'protocol.file.allow=never', '-c', 'protocol.ext.allow=never',
               'clone', '--depth', '1', '--single-branch', '--no-tags', '--no-checkout']
        if ref:
            cmd.extend(['--branch', ref])
        cmd.extend([url, str(target)])
        try:
            subprocess.run(cmd, env=env, check=True, timeout=timeout,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            subprocess.run(['git', '-C', str(target), '-c', 'protocol.file.allow=never',
                            'checkout', '--force', 'HEAD', '--', '.'], env=env,
                           check=True, timeout=timeout, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
            raise ServiceError('git_clone_failed', 'Failed to fetch the Git repository.', 502) from exc
        result: dict[str, str] = {}
        total = 0
        for file in target.rglob('*'):
            if file.is_symlink() or not file.is_file():
                continue
            rel = file.relative_to(target).as_posix()
            if not accepted_path(rel) or file.stat().st_size > MAX_SOURCE_BYTES:
                continue
            total += file.stat().st_size
            if total > MAX_REPO_BYTES or len(result) >= MAX_REPO_FILES:
                raise ServiceError('repository_too_large', 'Git source exceeds limits.', 413)
            content = _decode(file.read_bytes())
            if content is not None:
                result[rel] = content
        return result


def _python_symbols(source: str) -> tuple[list[dict], list[dict]]:
    symbols: list[dict] = []
    deps: list[dict] = []
    try:
        root = ast.parse(source)
    except (SyntaxError, RecursionError, ValueError):
        return symbols, deps

    def walk(node: ast.AST, prefix: str = '', depth: int = 0):
        if depth > 300:
            return
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                kind = 'class' if isinstance(child, ast.ClassDef) else ('method' if prefix else 'function')
                symbols.append({'symbol': name, 'kind': kind, 'start_line': child.lineno,
                                'end_line': child.end_lineno or child.lineno})
                walk(child, name + '.', depth + 1)
            elif isinstance(child, ast.Import):
                for alias in child.names:
                    deps.append({'source_symbol': prefix.rstrip('.') or None, 'kind': 'import',
                                 'target': alias.name, 'line': child.lineno})
            elif isinstance(child, ast.ImportFrom):
                deps.append({'source_symbol': prefix.rstrip('.') or None, 'kind': 'import',
                             'target': '.' * child.level + (child.module or ''), 'line': child.lineno})
            elif isinstance(child, ast.Call):
                name = ast.unparse(child.func)
                deps.append({'source_symbol': prefix.rstrip('.') or None, 'kind': 'call',
                             'target': name[:255], 'line': child.lineno})
                walk(child, prefix, depth + 1)
            else:
                walk(child, prefix, depth + 1)
    walk(root)
    return symbols, deps


def _tree_sitter_symbols(source: str, language: str) -> tuple[list[dict], list[dict]] | None:
    try:
        from tree_sitter_language_pack import get_parser
        parser = get_parser(language)
        tree = parser.parse(source.encode('utf-8'))
    except (ImportError, KeyError, LookupError, RuntimeError, TypeError, ValueError, AttributeError):
        return None
    definitions = {'function_declaration': 'function', 'function_definition': 'function',
                   'method_definition': 'method', 'method_declaration': 'method',
                   'class_declaration': 'class', 'class_definition': 'class',
                   'interface_declaration': 'interface', 'type_alias_declaration': 'type',
                   'struct_item': 'struct', 'function_item': 'function'}
    results: list[dict] = []
    deps: list[dict] = []
    raw = source.encode('utf-8')
    def visit(node, prefix: str = '', depth: int = 0):
        if depth > 300:
            return
        kind = definitions.get(node.type)
        if kind:
            name_node = node.child_by_field_name('name')
            name = raw[name_node.start_byte:name_node.end_byte].decode('utf-8', 'replace') if name_node else None
            if name:
                qualified = prefix + name
                results.append({'symbol': qualified, 'kind': kind,
                                'start_line': node.start_point.row + 1,
                                'end_line': node.end_point.row + 1})
                prefix = qualified + '.'
        if node.type == 'call_expression':
            callee = node.child_by_field_name('function')
            if callee is not None:
                target = raw[callee.start_byte:callee.end_byte].decode('utf-8', 'replace')
                # Do not store arbitrary or large expressions as resolvable symbols.
                if re.fullmatch(r'[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*){0,5}', target):
                    deps.append({'source_symbol': prefix.rstrip('.') or None,
                                 'kind': 'call', 'target': target,
                                 'line': node.start_point.row + 1})
        if node.type in ('import_statement', 'import_declaration'):
            statement = raw[node.start_byte:node.end_byte].decode('utf-8', 'replace')[:500]
            deps.append({'source_symbol': prefix.rstrip('.') or None,
                         'kind': 'import', 'target': statement, 'line': node.start_point.row + 1})
        for child in node.named_children:
            visit(child, prefix, depth + 1)
    visit(tree.root_node)
    return results, deps


def parse_code_files(files: dict[str, str], *, title: str) -> ParsedDocument:
    blocks: list[Block] = []
    sections: dict[tuple[str, str], int] = {}
    code_files: list[dict] = []
    code_symbols: list[dict] = []
    code_deps: list[dict] = []
    warnings: list[str] = []
    for path, source in sorted(files.items()):
        lang = LANGUAGES.get(PurePosixPath(path).suffix.lower(), 'text')
        if lang == 'python':
            symbols, deps = _python_symbols(source)
        else:
            parsed = _tree_sitter_symbols(source, lang)
            if parsed is None:
                symbols, deps = [], []
                if lang not in ('markdown', 'json', 'yaml', 'toml', 'text'):
                    warnings.append(f'Tree-sitter unavailable for {lang}; indexed as complete source lines: {path}')
            else:
                symbols, deps = parsed
        lines = source.splitlines(keepends=True)
        code_files.append({'path': path, 'language': lang, 'line_count': len(lines),
                           'content': source})
        for symbol in symbols:
            code_symbols.append({'path': path, 'language': lang, **symbol})
        for dep in deps:
            code_deps.append({'path': path, **dep})
        # Disjoint intervals avoid duplicate indexing from nested classes/functions.
        # Every line is represented, including module-level declarations and comments.
        starts = {1, len(lines) + 1}
        for item in symbols:
            starts.add(item['start_line'])
            starts.add(min(len(lines) + 1, item['end_line'] + 1))
        cutpoints = sorted(x for x in starts if 1 <= x <= len(lines) + 1)
        for boundary_start, stop in zip(cutpoints, cutpoints[1:]):
            # Keep code snippets line-aligned even when a parser is missing.
            for start in range(boundary_start, stop, 45):
                finish = min(start + 45, stop)
                part = ''.join(lines[start - 1:finish - 1]).strip('\n')
                if not part.strip():
                    continue
                candidates = [item for item in symbols
                              if item['start_line'] <= start <= item['end_line']]
                symbol_name = min(
                    candidates, key=lambda item: item['end_line'] - item['start_line']
                )['symbol'] if candidates else 'module'
                section_key = (path, symbol_name)
                section_id = sections.setdefault(section_key, len(sections) + 1)
                blocks.append(Block(
                    index=len(blocks), kind='text', section_id=section_id,
                    section_path=(path, symbol_name),
                    source_ref=f'code:{path}:{start}-{finish - 1}',
                    text=f'File: {path}\nLines: {start}-{finish - 1}\nLanguage: {lang}\n{part}',
                    attributes={'file_path': path, 'language': lang,
                                'start_line': start, 'end_line': finish - 1,
                                'symbol': symbol_name},
                ))
    if not blocks:
        raise ServiceError('empty_repository', 'Repository has no indexable source text.')
    parsed = ParsedDocument(title=title, blocks=blocks, warnings=warnings)
    parsed.code_files = code_files
    parsed.code_symbols = code_symbols
    parsed.code_dependencies = code_deps
    return parsed
