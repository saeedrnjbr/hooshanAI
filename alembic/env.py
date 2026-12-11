from logging.config import fileConfig

from sqlalchemy import pool
from sqlmodel import SQLModel, create_engine

from alembic import context
from app import models  # noqa: F401 -- register SQLModel table metadata before migrations
from app.config import get_settings

config = context.config
supplied_connection = config.attributes.get("connection")
if config.config_file_name is not None and supplied_connection is None:
    # CLI commands configure their own logging. Embedded startup migrations
    # must keep the application's Uvicorn/logging configuration intact.
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def include_object(obj, name, type_, reflected, compare_to):
    # External application tables are never considered for migration DDL.
    if name in {"documents", "document_versions"}:
        return False
    table = getattr(obj, "table", None)
    if table is not None and table.name in {"documents", "document_versions"}:
        return False
    return True


def run_online_migrations(connection):
    version_schema = connection.get_execution_options().get("schema_translate_map", {}).get(None)
    context.configure(
        connection=connection,
        target_metadata=SQLModel.metadata,
        include_object=include_object,
        version_table_schema=version_schema,
        version_table="riton_rag_alembic_version",
    )
    # Alembic joins an already-active external transaction when a caller
    # supplied the connection; it does not commit that transaction itself.
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(
        url=get_settings().database_url.get_secret_value(),
        target_metadata=SQLModel.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        version_table="riton_rag_alembic_version",
    )
    with context.begin_transaction():
        context.run_migrations()
elif supplied_connection is not None:
    run_online_migrations(supplied_connection)
else:
    engine = create_engine(get_settings().database_url.get_secret_value(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            run_online_migrations(connection)
    finally:
        engine.dispose()
