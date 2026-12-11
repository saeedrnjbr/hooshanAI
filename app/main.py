import logging
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, FastAPI, Header, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import APIKeyHeader
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, func, select
from starlette.concurrency import run_in_threadpool

from app.bootstrap import initialize_database
from app.config import Settings, get_settings
from app.database import get_engine, get_read_session, get_session
from app.errors import ServiceError
from app.models import Document, DocumentChunk, ExcelSheet, ExcelRelation, CodeFile, CodeSymbol, CodeDependency
from app.schemas import ChunkingResponse, ChunkPage, ChunkRequest, ChunkResponse
from app.schemas_ai import (
    AskRequest,
    AskResponse,
    EmbeddingRequest,
    EmbeddingResponse,
    IndexRequest,
    IndexResponse,
    SearchRequest,
    SearchResponse,
)
from app.services.learning_quiz import QuizCreate, QuizSubmit, create_quiz, owned_quiz, public_quiz, submit_quiz, quiz_result
from app.services.chunk_documents import (
    chunk_response,
    get_chunk,
    get_document_state,
    process_document,
    state_response,
)
from app.services.embeddings import embed_document
from app.services.excel_query import ExcelQueryRequest, query_excel
from app.services.retrieval import ask_question, semantic_search
from app.services.streaming import answer_stream, conversation_stream
from app.services.chat_history import create_conversation, get_conversation, list_conversations, list_messages, send_message, delete_conversation, update_conversation_documents
from app.schemas_chat import ConversationCreate, ConversationDocumentsUpdate, ConversationDetail, ConversationList, MessageCreate, ChatTurn, MessagePage

logger = logging.getLogger("riton")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        settings = get_settings()
        if settings.auto_init_db:
            logger.info("Initializing database tables and migrations.")
            await run_in_threadpool(initialize_database)
            logger.info("Database initialization completed.")
        if not settings.api_key.get_secret_value():
            logger.warning("API_KEY is empty: document endpoints are not authenticated.")
        yield
    finally:
        if get_engine.cache_info().currsize:
            get_engine().dispose()


app = FastAPI(
    title="Riton Document RAG",
    version="0.11.17",
    description="Index documents and code repositories, embed with Arvan, and use persistent conversational RAG.",
    lifespan=lifespan,
)


@app.exception_handler(ServiceError)
async def handle_service_error(request: Request, exc: ServiceError):
    headers = {"Retry-After": "5"} if exc.code in {"document_busy", "conversation_busy"} else None
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message}},
        headers=headers,
    )


@app.exception_handler(SQLAlchemyError)
async def handle_database_error(request: Request, exc: SQLAlchemyError):
    # No paths, credentials, SQL bind values or document text in public errors/logs.
    logger.error("Database operation failed: %s", type(exc).__name__)
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "database_unavailable",
                "message": "The database operation failed. Check connectivity and migrations.",
            }
        },
    )


def require_api_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_api_key: Annotated[str | None, Depends(api_key_header)] = None,
) -> None:
    expected = settings.api_key.get_secret_value()
    if expected and (
        not x_api_key or not secrets.compare_digest(x_api_key.encode(), expected.encode())
    ):
        raise ServiceError("unauthorized", "A valid X-API-Key header is required.", 401)


router = APIRouter(dependencies=[Depends(require_api_key)])
DocumentId = UUID


@router.get("/documents/{document_id}/rag-status", tags=["AI"])
def document_rag_status(
    document_id: DocumentId,
    session: Annotated[Session, Depends(get_session)],
):
    row = session.get(Document, document_id)
    if row is None:
        raise ServiceError("document_not_found", "The document ID does not exist.", 404)
    return {
        "document_id": row.id,
        "rag_status": row.rag_status,
        "attempts": row.rag_attempts,
        "error": row.rag_error,
        "updated_at": row.rag_updated_at,
        "next_attempt_at": row.rag_next_attempt_at,
    }


@router.post("/documents/{document_id}/rag-retry", tags=["AI"])
def retry_document_rag(
    document_id: DocumentId,
    session: Annotated[Session, Depends(get_session)],
):
    with session.begin():
        row = session.exec(
            select(Document).where(Document.id == document_id).with_for_update(nowait=True)
        ).one_or_none()
        if row is None:
            raise ServiceError("document_not_found", "The document ID does not exist.", 404)
        if row.rag_status == "processing":
            raise ServiceError("document_busy", "This document is currently processing.", 409)
        row.rag_status = "pending"
        row.rag_attempts = 0
        row.rag_error = None
        row.rag_next_attempt_at = None
        row.rag_lease_until = None
        row.rag_updated_at = datetime.now(UTC)
        session.add(row)
    return {"document_id": document_id, "rag_status": "pending"}


@router.post("/documents/{document_id}/chunk", response_model=ChunkingResponse)
def create_document_chunks(
    document_id: DocumentId,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    payload: Annotated[ChunkRequest | None, Body()] = None,
):
    # sync def intentionally runs blocking parsing and DB calls in FastAPI's worker pool.
    return process_document(session, document_id, payload or ChunkRequest(), settings)


@router.post("/documents/{document_id}/embed", response_model=EmbeddingResponse, tags=["AI"])
def create_document_embeddings(
    document_id: DocumentId,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    payload: Annotated[EmbeddingRequest | None, Body()] = None,
):
    return embed_document(session, document_id, payload or EmbeddingRequest(), settings)


@router.post("/documents/{document_id}/index", response_model=IndexResponse, tags=["AI"])
def index_document(
    document_id: DocumentId,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    payload: Annotated[IndexRequest | None, Body()] = None,
):
    if not settings.ai_api_key.get_secret_value().strip():
        raise ServiceError("ai_not_configured", "Set AI_API_KEY to index documents.", 503)
    request = payload or IndexRequest()
    chunking = process_document(session, document_id, request, settings)
    embeddings = embed_document(
        session,
        document_id,
        EmbeddingRequest(force=request.force_embeddings),
        settings,
        expected_generation=chunking.generation,
    )
    return IndexResponse(chunking=chunking, embeddings=embeddings)


@router.post("/search", response_model=SearchResponse, tags=["AI"])
def search_documents(
    payload: SearchRequest,
    session: Annotated[Session, Depends(get_read_session)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    return semantic_search(session, payload, settings)


@router.post("/ask", response_model=AskResponse, tags=["AI"])
def answer_document_question(
    payload: AskRequest,
    session: Annotated[Session, Depends(get_read_session)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    return ask_question(session, payload, settings)


@router.post("/ask/stream", tags=["AI"], response_class=StreamingResponse)
def stream_document_question(
    payload: AskRequest,
    settings: Annotated[Settings, Depends(get_settings)],
):
    """SSE events: sources, token, done, error. Completion is confirmed by done."""
    return StreamingResponse(
        answer_stream(payload, settings), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


# X-User-ID MUST be supplied by a trusted authenticated gateway; it is not
# itself authentication. Do not expose these routes directly with a shared API key.
def trusted_owner(x_user_id: Annotated[str, Header(alias="X-User-ID", min_length=1, max_length=128)]) -> str:
    owner = x_user_id.strip()
    if not owner or any(char.isspace() for char in owner):
        raise ServiceError("invalid_user_id", "X-User-ID must be a nonblank opaque identifier.", 422)
    return owner


@router.post("/conversations", response_model=ConversationDetail, tags=["Chat"], status_code=201)
def new_conversation(payload: ConversationCreate, owner: Annotated[str, Depends(trusted_owner)],
                     session: Annotated[Session, Depends(get_session)]):
    return create_conversation(session, owner, payload)


@router.get("/conversations", response_model=ConversationList, tags=["Chat"])
def conversations(owner: Annotated[str, Depends(trusted_owner)],
                  session: Annotated[Session, Depends(get_read_session)],
                  limit: Annotated[int, Query(ge=1, le=100)] = 30):
    return list_conversations(session, owner, limit)


@router.patch("/conversations/{conversation_id}", response_model=ConversationDetail, tags=["Chat"])
def change_conversation_documents(conversation_id: UUID, payload: ConversationDocumentsUpdate,
                                  owner: Annotated[str, Depends(trusted_owner)],
                                  session: Annotated[Session, Depends(get_session)]):
    """Replace linked document_versions.id values without deleting chat history."""
    return update_conversation_documents(session, conversation_id, owner, payload)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail, tags=["Chat"])
def conversation_detail(conversation_id: UUID, owner: Annotated[str, Depends(trusted_owner)],
                        session: Annotated[Session, Depends(get_read_session)]):
    return get_conversation(session, conversation_id, owner)


@router.get("/conversations/{conversation_id}/messages", response_model=MessagePage, tags=["Chat"])
def conversation_messages(conversation_id: UUID, owner: Annotated[str, Depends(trusted_owner)],
                          session: Annotated[Session, Depends(get_read_session)],
                          limit: Annotated[int, Query(ge=1, le=100)] = 50,
                          after_sequence: Annotated[int, Query(ge=0)] = 0):
    return list_messages(session, conversation_id, owner, limit, after_sequence)


@router.post("/conversations/{conversation_id}/messages", response_model=ChatTurn, tags=["Chat"])
def chat_message(conversation_id: UUID, payload: MessageCreate,
                 owner: Annotated[str, Depends(trusted_owner)],
                 session: Annotated[Session, Depends(get_session)],
                 settings: Annotated[Settings, Depends(get_settings)]):
    return send_message(session, conversation_id, owner, payload, settings)


@router.post("/conversations/{conversation_id}/messages/stream", tags=["Chat"], response_class=StreamingResponse)
def stream_chat_message(
    conversation_id: UUID, payload: MessageCreate,
    owner: Annotated[str, Depends(trusted_owner)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    """Persist a conversation turn only if streaming and citation validation succeed."""
    return StreamingResponse(
        conversation_stream(conversation_id, owner, payload, settings),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post("/quizzes", tags=["Quizzes"], status_code=201)
def create_learning_quiz(payload: QuizCreate, owner: Annotated[str, Depends(trusted_owner)],
                         session: Annotated[Session, Depends(get_session)],
                         settings: Annotated[Settings, Depends(get_settings)]):
    return create_quiz(session, owner, payload, settings)


@router.get("/quizzes/{quiz_id}", tags=["Quizzes"])
def get_learning_quiz(quiz_id: UUID, owner: Annotated[str, Depends(trusted_owner)],
                      session: Annotated[Session, Depends(get_read_session)]):
    return public_quiz(owned_quiz(session, quiz_id, owner))


@router.post("/quizzes/{quiz_id}/submit", tags=["Quizzes"])
def submit_learning_quiz(quiz_id: UUID, payload: QuizSubmit,
                         owner: Annotated[str, Depends(trusted_owner)],
                         session: Annotated[Session, Depends(get_session)]):
    return submit_quiz(session, quiz_id, owner, payload)


@router.get("/quizzes/{quiz_id}/result", tags=["Quizzes"])
def learning_quiz_result(quiz_id: UUID, owner: Annotated[str, Depends(trusted_owner)],
                         session: Annotated[Session, Depends(get_read_session)]):
    return quiz_result(session, quiz_id, owner)


@router.delete("/conversations/{conversation_id}", status_code=204, tags=["Chat"])
def remove_conversation(conversation_id: UUID, owner: Annotated[str, Depends(trusted_owner)],
                        session: Annotated[Session, Depends(get_session)]):
    delete_conversation(session, conversation_id, owner)


@router.get("/documents/{document_id}/excel/sheets", tags=["Excel"])
def list_excel_sheets(
    document_id: DocumentId, session: Annotated[Session, Depends(get_read_session)]
):
    state = get_document_state(session, document_id)
    sheets = session.exec(select(ExcelSheet).where(
        ExcelSheet.document_id == document_id,
        ExcelSheet.generation == state.generation,
    ).order_by(ExcelSheet.sheet_index, ExcelSheet.range_ref)).all()
    return {"document_id": document_id, "generation": str(state.generation),
            "sheets": [{"sheet": row.sheet_name, "range_ref": row.range_ref,
                        "header_row": row.header_row, "columns": row.columns,
                        "table_name": row.table_name, "merged_ranges": row.merged_ranges}
                       for row in sheets]}


@router.get("/documents/{document_id}/excel/relations", tags=["Excel"])
def list_excel_relations(
    document_id: DocumentId, session: Annotated[Session, Depends(get_read_session)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    state = get_document_state(session, document_id)
    filters = (ExcelRelation.document_id == document_id,
               ExcelRelation.generation == state.generation)
    total = session.exec(select(func.count()).select_from(ExcelRelation).where(*filters)).one()
    rows = session.exec(select(ExcelRelation).where(*filters)
                        .order_by(ExcelRelation.source_sheet, ExcelRelation.source_cell)
                        .offset(offset).limit(limit)).all()
    return {"document_id": document_id, "total": total,
            "items": [{"source_sheet": row.source_sheet, "source_cell": row.source_cell,
                       "target_sheet": row.target_sheet, "target_cell": row.target_cell,
                       "formula": row.formula} for row in rows]}


@router.post("/documents/{document_id}/excel/query", tags=["Excel"])
def query_excel_document(
    document_id: DocumentId, payload: ExcelQueryRequest,
    session: Annotated[Session, Depends(get_read_session)],
):
    return query_excel(session, document_id, payload)


@router.get("/documents/{document_id}/chunking", response_model=ChunkingResponse)
def document_chunking_status(
    document_id: DocumentId, session: Annotated[Session, Depends(get_read_session)]
):
    return state_response(get_document_state(session, document_id))


@router.get("/documents/{document_id}/chunks", response_model=ChunkPage)
def list_document_chunks(
    document_id: DocumentId,
    session: Annotated[Session, Depends(get_read_session)],
    level: Literal["child", "parent", "all"] = "child",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    state = get_document_state(session, document_id)
    filters = [
        DocumentChunk.document_id == document_id,
        DocumentChunk.generation == state.generation,
    ]
    if level != "all":
        filters.append(DocumentChunk.level == level)
    total = session.exec(select(func.count()).select_from(DocumentChunk).where(*filters)).one()
    rows = session.exec(
        select(DocumentChunk)
        .where(*filters)
        .order_by(DocumentChunk.level, DocumentChunk.ordinal)
        .offset(offset)
        .limit(limit)
    ).all()
    return ChunkPage(
        document_id=document_id,
        generation=state.generation,
        total=total,
        limit=limit,
        offset=offset,
        items=[chunk_response(row) for row in rows],
    )


@router.get("/chunks/{chunk_id}", response_model=ChunkResponse)
def retrieve_chunk(chunk_id: UUID, session: Annotated[Session, Depends(get_read_session)]):
    return get_chunk(session, chunk_id)


@app.get("/health/live", tags=["health"])
def live():
    return {"status": "ok"}


@app.get("/health/ready", tags=["health"])
def ready(session: Annotated[Session, Depends(get_session)]):
    tables = session.exec(
        select(
            func.to_regclass("document_versions"),
            func.to_regclass("document_chunks"),
            func.to_regclass("document_chunking_state"),
            func.to_regclass("document_chunk_embeddings"),
            func.to_regclass("excel_sheets"),
            func.to_regclass("excel_rows"),
            func.to_regclass("excel_relations"),
            func.to_regclass("conversations"),
            func.to_regclass("conversation_messages"),
            func.to_regclass("code_files"),
            func.to_regclass("code_symbols"),
            func.to_regclass("code_dependencies"),
        )
    ).one()
    if any(table is None for table in tables):
        raise ServiceError(
            "schema_not_ready",
            "Enable AUTO_INIT_DB and restart the API, or prepare the schema with Alembic.",
            503,
        )
    return {"status": "ready"}


app.include_router(router)


@app.get('/documents/{document_id}/code/files', dependencies=[Depends(require_api_key)])
def code_files(document_id: UUID, session: Annotated[Session, Depends(get_read_session)], limit: int = Query(default=100, ge=1, le=500)):
    state = get_document_state(session, document_id)
    rows = session.exec(select(CodeFile).where(CodeFile.document_id == document_id, CodeFile.generation == state.generation).order_by(CodeFile.path).limit(limit)).all()
    return {'items': [{'path': row.path, 'language': row.language, 'line_count': row.line_count} for row in rows]}


@app.get('/documents/{document_id}/code/symbols', dependencies=[Depends(require_api_key)])
def code_symbols(document_id: UUID, session: Annotated[Session, Depends(get_read_session)], name: str | None = None, limit: int = Query(default=100, ge=1, le=500)):
    state = get_document_state(session, document_id)
    stmt = select(CodeSymbol).where(CodeSymbol.document_id == document_id, CodeSymbol.generation == state.generation)
    if name:
        stmt = stmt.where(CodeSymbol.name.contains(name, autoescape=True))
    return {'items': [{'path': s.path, 'name': s.name, 'kind': s.kind, 'start_line': s.start_line, 'end_line': s.end_line} for s in session.exec(stmt.order_by(CodeSymbol.path, CodeSymbol.start_line).limit(limit)).all()]}


@app.get('/documents/{document_id}/code/dependencies', dependencies=[Depends(require_api_key)])
def code_dependencies(document_id: UUID, session: Annotated[Session, Depends(get_read_session)], target: str | None = None, limit: int = Query(default=100, ge=1, le=500)):
    state = get_document_state(session, document_id)
    stmt = select(CodeDependency).where(CodeDependency.document_id == document_id, CodeDependency.generation == state.generation)
    if target:
        stmt = stmt.where(CodeDependency.target == target)
    return {'items': [{'path': d.path, 'source_symbol': d.source_symbol, 'kind': d.kind, 'target': d.target, 'line': d.line} for d in session.exec(stmt.order_by(CodeDependency.path, CodeDependency.line).limit(limit)).all()]}


@app.get('/documents/{document_id}/code/context', dependencies=[Depends(require_api_key)])
def code_symbol_context(
    document_id: UUID,
    symbol: str,
    session: Annotated[Session, Depends(get_read_session)],
    path: str | None = None,
):
    """Exact symbol expansion: declaration, code lines and direct extracted dependencies."""
    state = get_document_state(session, document_id)
    stmt = select(CodeSymbol).where(
        CodeSymbol.document_id == document_id,
        CodeSymbol.generation == state.generation,
        CodeSymbol.name == symbol,
    )
    if path:
        stmt = stmt.where(CodeSymbol.path == path)
    symbols = session.exec(stmt.limit(11)).all()
    if len(symbols) > 10:
        raise ServiceError('too_many_symbols', 'Specify path to select a symbol.', 422)
    items = []
    for match in symbols:
        source = session.exec(select(CodeFile).where(
            CodeFile.document_id == document_id,
            CodeFile.generation == state.generation,
            CodeFile.path == match.path,
        )).first()
        if not source:
            continue
        dependencies = session.exec(select(CodeDependency).where(
            CodeDependency.document_id == document_id,
            CodeDependency.generation == state.generation,
            CodeDependency.path == match.path,
            CodeDependency.source_symbol == match.name,
        ).order_by(CodeDependency.line).limit(100)).all()
        start = max(1, match.start_line)
        end = min(match.end_line, start + 399)
        lines = source.content.splitlines()
        items.append({
            'path': match.path, 'symbol': match.name, 'kind': match.kind,
            'start_line': start, 'end_line': end,
            'source': '\n'.join(lines[start - 1:end]),
            'truncated': end < match.end_line,
            'dependencies': [{'kind': d.kind, 'target': d.target, 'line': d.line}
                             for d in dependencies],
        })
    return {'items': items}
