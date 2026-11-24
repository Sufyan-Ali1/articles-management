from collections.abc import AsyncIterator

import anyio
from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.core.observability import instrument
from app.db.connection import connection_options


def create_database(settings: Settings) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    url, tls_arguments = connection_options(settings.database_url)
    pooled = settings.db_transaction_pooler
    if pooled is None:
        pooled = "-pooler" in (url.host or "")
    # PgBouncer rejects unsupported startup GUCs. In transaction-pooler mode
    # apply limits with SET LOCAL on each transaction instead.
    server_settings = (
        {}
        if pooled
        else {
            "statement_timeout": str(settings.db_statement_timeout_ms),
            "lock_timeout": str(settings.db_lock_timeout_ms),
            "idle_in_transaction_session_timeout": "30000",
        }
    )
    engine = create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_pre_ping=True,
        pool_recycle=1800,
        hide_parameters=True,
        connect_args={
            **tls_arguments,
            "timeout": 5,
            "command_timeout": 15,
            "server_settings": server_settings,
        },
    )
    instrument(engine)
    if pooled:
        from sqlalchemy import event
        from sqlalchemy.engine import Connection

        @event.listens_for(engine.sync_engine, "begin")
        def transaction_limits(connection: Connection) -> None:
            connection.exec_driver_sql(
                f"SET LOCAL statement_timeout = {settings.db_statement_timeout_ms}"
            )
            connection.exec_driver_sql(f"SET LOCAL lock_timeout = {settings.db_lock_timeout_ms}")
            connection.exec_driver_sql("SET LOCAL idle_in_transaction_session_timeout = 30000")

    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        try:
            yield session
        finally:
            if session.in_transaction():
                with anyio.CancelScope(shield=True):
                    await session.rollback()
