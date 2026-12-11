import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, delete, select

from app.chunking.engine import chunk_document
from app.chunking.code_parser import parse_code_files, unpack_repo_zip, load_single_file, clone_repository
from app.chunking.excel_parser import parse_xlsx
from app.chunking.parser import parse_docx
from app.chunking.pdf_parser import parse_pdf
from app.chunking.docling_parser import parse_pdf_docling
from app.chunking.tokenizer import get_tokenizer
from app.chunking.types import ChunkOptions
from app.config import Settings
from app.errors import ServiceError
from app.models import ChunkingState, Document, DocumentChunk, ExcelSheet, ExcelRow, ExcelRelation, CodeFile, CodeSymbol, CodeDependency
from app.schemas import ChunkingResponse, ChunkRequest, ChunkResponse
from app.services.source import identify_document, read_document, resolve_version_url

PIPELINE_VERSION = "riton-structure-parent-child-v6-opaque-filename"


def build_options(request: ChunkRequest, settings: Settings) -> ChunkOptions:
    options = ChunkOptions(
        child_tokens=request.child_tokens
        if request.child_tokens is not None
        else settings.child_tokens,
        parent_tokens=request.parent_tokens
        if request.parent_tokens is not None
        else settings.parent_tokens,
        overlap_tokens=request.overlap_tokens
        if request.overlap_tokens is not None
        else settings.overlap_tokens,
        max_chunks=settings.max_chunks,
        normalize_persian=settings.normalize_persian,
    )
    if options.parent_tokens < options.child_tokens:
        raise ServiceError("invalid_options", "parent_tokens must be at least child_tokens.")
    if options.overlap_tokens * 2 >= options.child_tokens:
        raise ServiceError(
            "invalid_options", "overlap_tokens must be less than half of child_tokens."
        )
    return options


def state_response(state: ChunkingState, *, unchanged: bool = False) -> ChunkingResponse:
    return ChunkingResponse(
        status="unchanged" if unchanged else "completed",
        document_id=state.document_id,
        generation=state.generation,
        source_sha256=state.source_sha256,
        pipeline_fingerprint=state.pipeline_fingerprint,
        document_title=state.document_title,
        tokenizer=state.tokenizer,
        options=state.options,
        parent_count=state.parent_count,
        child_count=state.child_count,
        warnings=state.warnings,
        updated_at=state.updated_at,
    )


def chunk_response(chunk: DocumentChunk) -> ChunkResponse:
    return ChunkResponse(
        id=chunk.id,
        document_id=chunk.document_id,
        generation=chunk.generation,
        parent_id=chunk.parent_id,
        level=chunk.level,
        ordinal=chunk.ordinal,
        kind=chunk.kind,
        content=chunk.content,
        embedding_text=chunk.embedding_text,
        token_count=chunk.token_count,
        content_hash=chunk.content_hash,
        section_path=chunk.section_path,
        source_spans=chunk.source_spans,
        metadata=chunk.attributes,
    )


def process_document(
    session: Session, document_id: UUID, request: ChunkRequest, settings: Settings
) -> ChunkingResponse:
    """One transaction: lock source row, parse, atomically replace all chunks/state.

    No commit until all chunks pass validation. Concurrent callers receive 409;
    PostgreSQL releases this lock automatically on rollback or process failure.
    """
    options = build_options(request, settings)
    # Initialize the tokenizer before holding a row lock (first use may fetch vocabulary).
    tokenizer = get_tokenizer(
        backend=settings.tokenizer_backend,
        name=settings.tokenizer_name,
        revision=settings.tokenizer_revision,
        local_files_only=settings.tokenizer_local_files_only,
    )
    try:
        with session.begin():
            document = session.exec(
                select(Document).where(Document.id == document_id).with_for_update(nowait=True)
            ).one_or_none()
            if document is None:
                raise ServiceError("document_not_found", "The document ID does not exist.", 404)
            source_url = resolve_version_url(document.storage_path, settings)
            data = read_document(source_url, settings)
            # Actual content digest is internal metadata for change detection.
            # document.storage_path is just a remote filename and must not be validated as a digest.
            source_sha = hashlib.sha256(data).hexdigest()
            # Blob URLs usually have no extension; for ZIP/PDF/DOCX/XLSX
            # detection uses file magic and archive members. Plain-text code
            # cannot infer the language unless metadata is available.
            from urllib.parse import urlsplit
            from pathlib import PurePosixPath
            source_filename = PurePosixPath(urlsplit(source_url).path).name
            try:
                file_type = identify_document(data, settings, filename=source_filename)
            except ServiceError as exc:
                if exc.code != "invalid_docx" or not data or b"\x00" in data:
                    raise
                try:
                    data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    raise exc
                # The hash contains no language/extension metadata. Index as
                # plain text instead of incorrectly claiming an AST language.
                source_filename = source_filename + ".md"
                file_type = "code"
            repo_files = None
            parser_package = (
                "python-docx" if file_type == "docx" else "openpyxl" if file_type == "xlsx"
                else "PyMuPDF" if file_type == "pdf" and settings.pdf_parser_backend != "docling"
                else "docling" if file_type == "pdf" else None
            )
            if parser_package is None:
                try:
                    tree_version = version('tree-sitter-language-pack')
                except PackageNotFoundError:
                    tree_version = 'unavailable'
                parser_version = f'stdlib-ast/tree-sitter={tree_version}/v1'
            else:
                try:
                    parser_version = version(parser_package)
                except PackageNotFoundError as exc:
                    raise ServiceError(
                        "parser_dependency_missing",
                        f"The configured document parser dependency {parser_package} is not installed.",
                    ) from exc
            config = {
                "pipeline_version": PIPELINE_VERSION,
                "format": file_type,
                "parser_package": parser_package,
                "parser_version": parser_version,
                "pdf_settings": {
                    "backend": settings.pdf_parser_backend,
                    "ocr_enabled": settings.pdf_ocr_enabled,
                    "ocr_language": settings.pdf_ocr_language,
                    "ocr_dpi": settings.pdf_ocr_dpi,
                    "max_pages": settings.pdf_max_pages,
                } if file_type == "pdf" else None,
                "tokenizer": tokenizer.identity,
                "file_name": document.storage_path,
                "options": asdict(options),
            }
            fingerprint = hashlib.sha256(
                json.dumps(config, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            previous = session.get(ChunkingState, document_id)
            if (
                not request.force
                and previous is not None
                and previous.source_sha256 == source_sha
                and previous.pipeline_fingerprint == fingerprint
            ):
                return state_response(previous, unchanged=True)

            parsed = (
                parse_code_files(repo_files if file_type == 'git' else
                    unpack_repo_zip(data, settings.max_zip_entries) if file_type == 'repo_zip' else
                    load_single_file(data, source_filename), title=document.storage_path)
                    if file_type in ('code', 'repo_zip', 'git') else
                parse_xlsx(data, filename=document.storage_path) if file_type == "xlsx"
                else (parse_pdf_docling if settings.pdf_parser_backend == "docling" else parse_pdf)(
                    data, filename=document.storage_path, settings=settings
                ) if file_type == "pdf"
                else parse_docx(data, filename=document.storage_path)
            )
            if file_type in ("repo_zip", "git") and not parsed.code_files:
                raise ServiceError(
                    "repository_no_supported_files",
                    "The repository contains no supported, readable source files. "
                    "Check archive contents, ignored paths, and source file encodings.",
                )
            key = f"riton:document:{document_id}:{source_sha}:{fingerprint}"
            bundle = chunk_document(parsed, document_key=key, options=options, tokenizer=tokenizer)
            if not bundle.children:
                raise ServiceError(
                    "empty_document",
                    "No supported text or table content was found in the document.",
                )
            if len(bundle.parents) + len(bundle.children) > options.max_chunks:
                raise ServiceError("too_many_chunks", "The document exceeds MAX_CHUNKS.", 413)
            generation = uuid5(NAMESPACE_URL, key)
            parents = {item.id for item in bundle.parents}
            # Validate the final serialized text, never just the raw body budget.
            for item in [*bundle.parents, *bundle.children]:
                limit = options.parent_tokens if item.level == "parent" else options.child_tokens
                if (
                    item.token_count != tokenizer.count(item.embedding_text)
                    or not 0 < item.token_count <= limit
                ):
                    raise ServiceError(
                        "invalid_chunk", "An output chunk violates its token budget.", 500
                    )
                if item.level == "child" and item.parent_id not in parents:
                    raise ServiceError("invalid_chunk", "An output chunk has no valid parent.", 500)

            # Replace structured Excel data in the SAME transaction as chunks.
            # Deleting sheets cascades rows on PostgreSQL; unchanged documents
            # return before this point and retain existing structured records.
            session.exec(delete(ExcelRelation).where(ExcelRelation.document_id == document_id))
            session.exec(delete(ExcelSheet).where(ExcelSheet.document_id == document_id))
            session.flush()
            for table in parsed.structured_tables:
                region_id = uuid5(NAMESPACE_URL, f"riton:excel:{document_id}:{table['sheet_name']}:{table['range_ref']}")
                session.add(ExcelSheet(
                    id=region_id, document_id=document_id, generation=generation,
                    sheet_name=table["sheet_name"], sheet_index=table["sheet_index"],
                    table_name=table["table_name"], range_ref=table["range_ref"],
                    header_row=table["header_row"], columns=table["columns"],
                    merged_ranges=table["merged_ranges"],
                ))
                session.flush()
                session.add_all([
                    ExcelRow(sheet_id=region_id, row_number=row["row_number"],
                             document_id=document_id, generation=generation,
                             values=row["values"], formulas=row["formulas"],
                             references=row["references"])
                    for row in table["rows"]
                ])
                for row in table["rows"]:
                    for pos, ref in enumerate(row["references"]):
                        relation_id = uuid5(NAMESPACE_URL,
                            f"riton:relation:{document_id}:{table['sheet_name']}:{ref['from_cell']}:{pos}:{ref['sheet']}:{ref['cell']}")
                        session.add(ExcelRelation(
                            id=relation_id, document_id=document_id, generation=generation,
                            source_sheet=table["sheet_name"], source_cell=ref["from_cell"],
                            target_sheet=ref["sheet"], target_cell=ref["cell"],
                            formula=ref["formula"],
                        ))
                session.flush()
            # Replace code catalog atomically together with the document generation.
            session.exec(delete(CodeDependency).where(CodeDependency.document_id == document_id))
            session.exec(delete(CodeSymbol).where(CodeSymbol.document_id == document_id))
            session.exec(delete(CodeFile).where(CodeFile.document_id == document_id))
            session.flush()
            for source in parsed.code_files:
                session.add(CodeFile(document_id=document_id, generation=generation,
                                     path=source['path'], language=source['language'],
                                     line_count=source['line_count'], content=source['content']))
            for symbol in parsed.code_symbols:
                session.add(CodeSymbol(document_id=document_id, generation=generation,
                                       path=symbol['path'], language=symbol['language'],
                                       name=symbol['symbol'], kind=symbol['kind'],
                                       start_line=symbol['start_line'], end_line=symbol['end_line']))
            for dep in parsed.code_dependencies:
                session.add(CodeDependency(document_id=document_id, generation=generation,
                                           path=dep['path'], source_symbol=dep['source_symbol'],
                                           kind=dep['kind'], target=dep['target'], line=dep['line']))
            session.flush()
            session.exec(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            session.flush()
            # Separate flushes enforce self-referencing parent FK without relying on UUID sort order.
            for group in (bundle.parents, bundle.children):
                session.add_all(
                    [
                        DocumentChunk(
                            id=item.id,
                            document_id=document_id,
                            generation=generation,
                            parent_id=item.parent_id,
                            level=item.level,
                            ordinal=item.index,
                            kind=item.kind,
                            content=item.content,
                            embedding_text=item.embedding_text,
                            token_count=item.token_count,
                            content_hash=item.content_hash,
                            section_path=item.section_path,
                            source_spans=item.source_spans,
                            attributes=item.metadata,
                        )
                        for item in group
                    ]
                )
                session.flush()
            state_values = {
                "generation": generation,
                "source_sha256": source_sha,
                "pipeline_fingerprint": fingerprint,
                "document_title": parsed.title,
                "tokenizer": tokenizer.identity,
                "options": {**asdict(options), "pipeline_version": PIPELINE_VERSION},
                "parent_count": len(bundle.parents),
                "child_count": len(bundle.children),
                "warnings": list(dict.fromkeys([*parsed.warnings, *bundle.warnings])),
                "updated_at": datetime.now(UTC),
            }
            if previous is None:
                state = ChunkingState(document_id=document_id, **state_values)
            else:
                state = previous.sqlmodel_update(state_values)
            session.add(state)
            session.flush()
            if document.rag_status != "processing":
                document.rag_status = "pending"
                document.rag_error = None
                document.rag_attempts = 0
                document.rag_next_attempt_at = None
                document.rag_lease_until = None
                document.rag_updated_at = datetime.now(UTC)
                session.add(document)
            response = state_response(state)
        return response
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise ServiceError(
                "document_busy", "This document is being processed or updated; retry later.", 409
            ) from exc
        raise


def get_document_state(session: Session, document_id: UUID) -> ChunkingState:
    state = session.get(ChunkingState, document_id)
    if state is not None:
        return state
    if session.get(Document, document_id) is None:
        raise ServiceError("document_not_found", "The document ID does not exist.", 404)
    raise ServiceError(
        "document_not_processed", "This document has not been chunked successfully yet.", 404
    )


def get_chunk(session: Session, chunk_id: UUID) -> ChunkResponse:
    result = session.get(DocumentChunk, chunk_id)
    if result is None:
        raise ServiceError(
            "chunk_not_found", "The chunk does not exist in the current document generation.", 404
        )
    return chunk_response(result)
