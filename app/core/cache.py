"""Bounded, process-local DTO cache. Authentication always happens outside this cache."""

import asyncio
import time
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass
class Entry:
    payload: bytes
    expires: float


class PublicCache:
    def __init__(self, *, enabled: bool, max_entries: int, max_bytes: int, max_flights: int):
        self.enabled = enabled
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.max_flights = max_flights
        self.entries: OrderedDict[str, Entry] = OrderedDict()
        self.flights: dict[tuple[int, str], asyncio.Future[bytes | None]] = {}
        self.bytes = 0
        self.generation = 0
        self.metrics: Counter[str] = Counter()

    def invalidate(self) -> None:
        # Separate generations also prevent a post-commit reader joining an old flight.
        self.generation += 1
        self.entries.clear()
        self.bytes = 0
        self.metrics["invalidations"] += 1

    async def get(
        self, key: str, model: type[T], ttl: float, load: Callable[[], Awaitable[T]]
    ) -> T:
        if not self.enabled or ttl <= 0:
            return await load()
        now = time.monotonic()
        entry = self.entries.get(key)
        if entry is not None:
            if entry.expires > now:
                self.entries.move_to_end(key)
                self.metrics["hits"] += 1
                return model.model_validate_json(entry.payload)
            self.bytes -= len(self.entries.pop(key).payload)
        generation = self.generation
        flight_key = (generation, key)
        future = self.flights.get(flight_key)
        if future is not None:
            self.metrics["coalesced"] += 1
            payload = await asyncio.shield(future)
            if payload is not None and generation == self.generation:
                return model.model_validate_json(payload)
            return await self.get(key, model, ttl, load)
        if len(self.flights) >= self.max_flights:
            self.metrics["bypass"] += 1
            return await load()
        self.metrics["misses"] += 1
        future = asyncio.get_running_loop().create_future()
        self.flights[flight_key] = future
        payload = None
        try:
            result = await load()
            payload = result.model_dump_json(by_alias=True).encode()
            if generation == self.generation and len(payload) <= self.max_bytes:
                # Drop expired entries as well as LRU entries; all memory is bounded.
                for old_key, old in list(self.entries.items()):
                    if old.expires <= now:
                        self.bytes -= len(self.entries.pop(old_key).payload)
                while self.entries and (
                    len(self.entries) >= self.max_entries
                    or self.bytes + len(payload) > self.max_bytes
                ):
                    _, old = self.entries.popitem(last=False)
                    self.bytes -= len(old.payload)
                    self.metrics["evictions"] += 1
                self.entries[key] = Entry(payload, time.monotonic() + ttl)
                self.bytes += len(payload)
            return result
        finally:
            # Failures and cancelled owners release waiters without caching errors.
            self.flights.pop(flight_key, None)
            if not future.done():
                future.set_result(payload)
