"""Request-local counters; never collect SQL, bind parameters or raw URLs."""

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine


@dataclass
class QueryStats:
    count: int = 0


request_queries: ContextVar[QueryStats | None] = ContextVar("request_queries", default=None)


def instrument(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def query_started(*args: Any) -> None:
        stats = request_queries.get()
        if stats is not None:
            stats.count += 1
