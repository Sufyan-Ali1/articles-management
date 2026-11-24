import asyncio
import hashlib
import logging
import random
from typing import Any
from uuid import UUID

import anyio
import httpx

from app.core.config import Settings


class Revalidator:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings, self.client = settings, client
        self.retries: asyncio.Queue[tuple[dict[str, Any], int]] = asyncio.Queue(
            maxsize=settings.nextjs_retry_queue_size
        )

    async def notify(self, event: str, entity_id: UUID, slugs: list[str] | None = None) -> None:
        if not self.settings.nextjs_revalidation_enabled:
            return
        assert self.settings.nextjs_revalidation_url and self.settings.nextjs_revalidation_secret
        tags = ["articles", "categories", "tags", "article-types"]
        if event.startswith("article."):
            tags.append(f"article:{entity_id}")
        tags.extend(
            f"article:{slug}"
            if len(slug) <= 248
            else f"article-slug-sha256:{hashlib.sha256(slug.encode()).hexdigest()}"
            for slug in sorted(set(slugs or []))
        )
        payload: dict[str, Any] = {
            "event": event,
            "entity_id": str(entity_id),
            "article_id": str(entity_id) if event.startswith("article.") else None,
            "slugs": sorted(set(slugs or [])),
            "tags": tags,
        }
        if not await self.deliver(payload):
            try:
                self.retries.put_nowait((payload, 1))
            except asyncio.QueueFull:
                logging.getLogger(__name__).error(
                    "nextjs.revalidation_retry_overflow event=%s entity_id=%s", event, entity_id
                )

    async def deliver(self, payload: dict[str, Any]) -> bool:
        assert self.settings.nextjs_revalidation_url and self.settings.nextjs_revalidation_secret
        try:
            with anyio.fail_after(5):
                async with self.client.stream(
                    "POST",
                    self.settings.nextjs_revalidation_url,
                    json=payload,
                    headers={
                        "Authorization": "Bearer "
                        + self.settings.nextjs_revalidation_secret.get_secret_value()
                    },
                    timeout=httpx.Timeout(5, connect=2),
                    follow_redirects=False,
                ) as response:
                    response.raise_for_status()
            return True
        except (httpx.HTTPError, TimeoutError):
            logging.getLogger(__name__).warning(
                "nextjs.revalidation_failed event=%s entity_id=%s",
                payload["event"],
                payload["entity_id"],
            )
            return False

    async def retry_worker(self) -> None:
        """Only wakes for failed HTTP deliveries. No database access or idle polling.

        The queue is bounded and volatile; exhausted/shutdown deliveries are logged.
        Finite frontend TTLs remain the recovery bound across process loss.
        """
        while True:
            payload, attempt = await self.retries.get()
            try:
                while attempt < self.settings.nextjs_retry_attempts:
                    await asyncio.sleep(
                        self.settings.nextjs_retry_base_seconds
                        * 2 ** (attempt - 1)
                        * random.uniform(0.8, 1.2)
                    )
                    if await self.deliver(payload):
                        break
                    attempt += 1
                else:
                    logging.getLogger(__name__).error(
                        "nextjs.revalidation_exhausted event=%s entity_id=%s",
                        payload["event"],
                        payload["entity_id"],
                    )
            except asyncio.CancelledError:
                logging.getLogger(__name__).error(
                    "nextjs.revalidation_interrupted event=%s entity_id=%s pending=%s",
                    payload["event"],
                    payload["entity_id"],
                    self.retries.qsize(),
                )
                raise
            finally:
                self.retries.task_done()
