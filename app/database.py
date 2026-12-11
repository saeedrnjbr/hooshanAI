from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy.engine import Engine
from sqlmodel import Session, create_engine

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=15,
        connect_args={"connect_timeout": 5, "application_name": "riton-docx-chunker"},
    )


def get_session() -> Iterator[Session]:
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session


def get_read_session() -> Iterator[Session]:
    # A list response's state, count and rows must come from the same generation.
    with Session(
        get_engine().execution_options(isolation_level="REPEATABLE READ"),
        expire_on_commit=False,
    ) as session:
        yield session
