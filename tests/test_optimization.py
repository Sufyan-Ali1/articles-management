import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import BaseModel, SecretStr
from sqlalchemy import event, func, select, update

from app.core.cache import PublicCache
from app.integrations.nextjs import Revalidator
from app.models import AdminLog, Article
from app.services import media, scheduling
from app.services.analytics import record_view


class DTO(BaseModel):
    value: str


def cache(**kwargs):
    return PublicCache(enabled=True, max_entries=2, max_bytes=1024, max_flights=2, **kwargs)


async def test_cache_coalesces_and_returns_independent_validated_dtos():
    store = cache()
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return DTO(value="original")

    first = asyncio.create_task(store.get("one", DTO, 60, load))
    await entered.wait()
    second = asyncio.create_task(store.get("one", DTO, 60, load))
    await asyncio.sleep(0)
    release.set()
    a, b = await asyncio.gather(first, second)
    a.value = "modified"
    assert b.value == "original"
    assert (await store.get("one", DTO, 60, load)).value == "original"
    assert calls == 1
    assert store.metrics["coalesced"] == 1


async def test_invalidation_separates_inflight_generations():
    store = cache()
    entered, release = asyncio.Event(), asyncio.Event()

    async def old():
        entered.set()
        await release.wait()
        return DTO(value="old")

    old_request = asyncio.create_task(store.get("one", DTO, 60, old))
    await entered.wait()
    store.invalidate()
    current = AsyncMock(return_value=DTO(value="current"))
    assert (await store.get("one", DTO, 60, current)).value == "current"
    release.set()
    await old_request
    assert (await store.get("one", DTO, 60, current)).value == "current"
    current.assert_awaited_once()


async def test_cache_bounds_ttl_errors_and_owner_cancellation():
    store = cache()
    for key in ("a", "b", "c"):
        await store.get(key, DTO, 60, AsyncMock(return_value=DTO(value=key)))
    assert len(store.entries) == 2 and "a" not in store.entries
    await store.get("large", DTO, 60, AsyncMock(return_value=DTO(value="x" * 2048)))
    assert "large" not in store.entries and store.bytes <= 1024
    await store.get("uncached", DTO, 0, AsyncMock(return_value=DTO(value="zero")))
    assert "uncached" not in store.entries
    with pytest.raises(ValueError):
        await store.get("error", DTO, 60, AsyncMock(side_effect=ValueError()))
    assert "error" not in store.entries and not store.flights
    entered = asyncio.Event()

    async def hang():
        entered.set()
        await asyncio.Event().wait()

    owner = asyncio.create_task(store.get("cancel", DTO, 60, hang))
    await entered.wait()
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    assert not store.flights


async def test_idle_scheduler_queries_once_and_wakes_on_commit_signal(settings):
    session = AsyncMock()
    queried = asyncio.Event()

    async def next_due(statement):
        queried.set()
        return None

    session.scalar.side_effect = next_due
    manager = MagicMock()
    manager.__aenter__ = AsyncMock(return_value=session)
    manager.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=manager)
    wake = asyncio.Event()
    worker = asyncio.create_task(
        scheduling.article_scheduler_worker(factory, settings, AsyncMock(), wake)
    )
    try:
        await asyncio.wait_for(queried.wait(), 1)
        for _ in range(10):
            await asyncio.sleep(0)
        assert session.scalar.await_count == 1
        queried.clear()
        wake.set()
        await asyncio.wait_for(queried.wait(), 1)
        assert session.scalar.await_count == 2
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


async def test_overdue_wait_returns_immediately():
    await asyncio.wait_for(
        scheduling.wait_for_schedule_change(
            asyncio.Event(), datetime.now(UTC) - timedelta(hours=1)
        ),
        0.1,
    )


async def test_revalidation_bounded_retries_without_database(settings):
    settings.nextjs_revalidation_enabled = True
    settings.nextjs_revalidation_url = "https://next.example/revalidate"
    settings.nextjs_revalidation_secret = SecretStr("test-only-secret" * 3)
    settings.nextjs_retry_base_seconds = 0.01
    attempts = 0

    def respond(request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        revalidator = Revalidator(settings, client)
        worker = asyncio.create_task(revalidator.retry_worker())
        try:
            await revalidator.notify("article.publish", uuid4(), ["example"])
            await asyncio.wait_for(revalidator.retries.join(), 1)
            assert attempts == settings.nextjs_retry_attempts
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker


async def test_additions_and_unchanged_media_do_not_scan_html():
    asset = SimpleNamespace(
        secure_url="https://example.com/image",
        deleted=False,
        deletion_pending=False,
        unused_since=None,
    )
    session = AsyncMock()
    session.scalars.return_value = [asset]
    await media.reconcile_media(session, {asset.secure_url}, known_used={asset.secure_url})
    session.stream.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_committed_analytics_duplicate_avoids_article_lock():
    session = AsyncMock()
    session.scalar.return_value = uuid4()
    from app.schemas.analytics import ArticleViewCreate

    await record_view(
        session, ArticleViewCreate(event_id=uuid4(), session_id=uuid4(), article_slug="example")
    )
    assert session.scalar.await_count == 1
    session.get.assert_not_awaited()
    session.execute.assert_not_awaited()


@pytest.mark.integration
async def test_public_cache_zero_queries_commit_invalidation_and_security(
    db_client, db_app, accounts, draft
):
    editor = accounts["editor"]["headers"]
    url = f"/api/v1/articles/{draft['slug']}"
    assert (
        await db_client.post(f"/api/v1/articles/{draft['id']}/publish", headers=editor)
    ).status_code == 200
    statements = []

    def observe(*args):
        statements.append(args[2])

    event.listen(db_app.state.engine.sync_engine, "before_cursor_execute", observe)
    try:
        assert (await db_client.get(url)).status_code == 200
        statements.clear()
        warm = await db_client.get(url)
        assert warm.status_code == 200 and not statements
        assert warm.headers["cache-control"] == "no-store"
        denied = await db_client.get(url, headers={"X-API-Key": "wrong"})
        assert denied.status_code == 401 and not statements
        for path in (
            "/api/v1/articles",
            "/api/v1/categories",
            "/api/v1/tags",
            "/api/v1/article-types",
            "/api/v1/public/category-summaries",
            "/api/v1/public/sitemap",
        ):
            assert (await db_client.get(path)).status_code == 200
            statements.clear()
            assert (await db_client.get(path)).status_code == 200
            assert not statements, path
        # Eviction must precede the HTTP notification, not just happen eventually.
        original = db_app.state.revalidator.notify

        async def check_notification(*args):
            assert not db_app.state.public_cache.entries
            await original(*args)

        db_app.state.revalidator.notify = check_notification
        assert (
            await db_client.patch(
                f"/api/v1/articles/{draft['id']}", headers=editor, json={"title": "Edited title"}
            )
        ).status_code == 200
        assert (await db_client.get(url)).json()["data"]["title"] == "Edited title"
        assert (
            await db_client.post(f"/api/v1/articles/{draft['id']}/unpublish", headers=editor)
        ).status_code == 200
        assert (await db_client.get(url)).status_code == 404
    finally:
        event.remove(db_app.state.engine.sync_engine, "before_cursor_execute", observe)


@pytest.mark.integration
async def test_cache_rollback_keeps_valid_entries(db_app, db_session, accounts, draft):
    store = db_app.state.public_cache
    await store.get("sentinel", DTO, 60, AsyncMock(return_value=DTO(value="valid")))
    row = await db_session.get(Article, UUID(draft["id"]))
    row.title = "rolled back"
    await db_session.flush()
    await db_session.rollback()
    assert "sentinel" in store.entries


@pytest.mark.integration
async def test_restart_overdue_and_concurrent_publication(
    db_client, db_app, db_session, accounts, draft
):
    when = datetime.now(UTC) + timedelta(days=1)
    response = await db_client.post(
        f"/api/v1/articles/{draft['id']}/schedule",
        headers=accounts["editor"]["headers"],
        json={"scheduled_publish_at": when.isoformat()},
    )
    assert response.status_code == 200
    # Simulate durable work whose deadline passed while the server was asleep.
    await db_session.execute(
        update(Article)
        .where(Article.id == UUID(draft["id"]))
        .values(scheduled_publish_at=datetime.now(UTC) - timedelta(minutes=2))
    )
    await db_session.commit()
    results = await asyncio.gather(
        *[
            scheduling.publish_due_articles(db_app.state.session_factory, db_app.state.revalidator)
            for _ in range(3)
        ]
    )
    assert sum(results) == 1
    assert (
        await db_session.scalar(
            select(func.count()).select_from(AdminLog).where(AdminLog.action == "article.publish")
        )
        == 1
    )
    assert (await db_client.get(f"/api/v1/articles/{draft['slug']}")).status_code == 200
    # A restarted timer must reconcile immediately instead of waiting for an API mutation.
    second = await db_client.post(
        "/api/v1/articles",
        headers=accounts["editor"]["headers"],
        json={
            "title": "Restart",
            "content_html": "<p>Restart content</p>",
            "author_id": accounts["author_id"],
            "article_type_id": accounts["type_id"],
        },
    )
    identity = second.json()["data"]["id"]
    await db_session.execute(
        update(Article)
        .where(Article.id == UUID(identity))
        .values(status="scheduled", scheduled_publish_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    await db_session.commit()
    published = asyncio.Event()
    original = db_app.state.revalidator.notify

    async def notified(*args):
        await original(*args)
        published.set()

    worker = asyncio.create_task(
        scheduling.article_scheduler_worker(
            db_app.state.session_factory,
            db_app.state.settings,
            SimpleNamespace(notify=notified),
            asyncio.Event(),
        )
    )
    try:
        await asyncio.wait_for(published.wait(), 3)
        row = await db_session.scalar(select(Article.status).where(Article.id == UUID(identity)))
        assert row == "published"
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


@pytest.mark.integration
async def test_new_projections_counts_pagination_and_withdrawal(db_client, accounts, draft):
    editor = accounts["editor"]["headers"]
    category = (
        await db_client.post(
            "/api/v1/categories", headers=accounts["admin"]["headers"], json={"name": "Hardware"}
        )
    ).json()["data"]
    await db_client.patch(
        f"/api/v1/articles/{draft['id']}", headers=editor, json={"category_ids": [category["id"]]}
    )
    await db_client.post(f"/api/v1/articles/{draft['id']}/publish", headers=editor)
    summary = await db_client.get("/api/v1/public/category-summaries")
    assert summary.status_code == 200, summary.text
    assert summary.json()["data"][0]["article_count"] == 1
    sitemap = (await db_client.get("/api/v1/public/sitemap?page_size=1")).json()["data"]
    assert sitemap["items"][0]["slug"] == draft["slug"]
    assert set(sitemap["items"][0]) == {"id", "slug", "published_at", "updated_at"}
    assert sitemap["next_cursor"] is None
    await db_client.delete(f"/api/v1/articles/{draft['id']}", headers=accounts["admin"]["headers"])
    assert (await db_client.get("/api/v1/public/category-summaries")).json()["data"][0][
        "article_count"
    ] == 0
    assert (await db_client.get("/api/v1/public/sitemap")).json()["data"]["items"] == []


@pytest.mark.integration
async def test_transaction_pooler_timeouts_are_local(db_settings):
    from sqlalchemy import text

    from app.db.session import create_database

    db_settings.db_transaction_pooler = True
    db_settings.db_statement_timeout_ms = 1200
    db_settings.db_lock_timeout_ms = 700
    engine, factory = create_database(db_settings)
    try:
        for _ in range(2):
            async with factory() as session:
                row = (
                    await session.execute(
                        text(
                            "SELECT current_setting('statement_timeout'), current_setting('lock_timeout'), current_setting('idle_in_transaction_session_timeout')"
                        )
                    )
                ).one()
                assert row == ("1200ms", "700ms", "30s")
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_schedule_signal_is_after_commit_not_flush_or_rollback(db_session, draft):
    wake = asyncio.Event()
    db_session.info["scheduler_wake"] = wake
    row = await db_session.get(Article, UUID(draft["id"]))
    row.status = "scheduled"
    row.scheduled_publish_at = datetime.now(UTC) + timedelta(days=1)
    await db_session.flush()
    assert not wake.is_set()
    await db_session.rollback()
    assert not wake.is_set()
    row = await db_session.get(Article, UUID(draft["id"]))
    row.status = "scheduled"
    row.scheduled_publish_at = datetime.now(UTC) + timedelta(days=1)
    await db_session.commit()
    assert wake.is_set()


@pytest.mark.integration
async def test_media_shared_reference_removal_and_expired_save(
    db_client, db_session, accounts, draft
):
    from app.models import MediaAsset

    editor = accounts["editor"]["headers"]
    url = "https://example.com/shared.webp?a=1&b=2"
    asset = MediaAsset(
        public_id="shared-regression",
        secure_url=url,
        unused_since=None,
        deleted=False,
        deletion_pending=False,
    )
    db_session.add(asset)
    await db_session.commit()
    assert (
        await db_client.patch(
            f"/api/v1/articles/{draft['id']}", headers=editor, json={"featured_image": url}
        )
    ).status_code == 200
    other = await db_client.post(
        "/api/v1/articles",
        headers=editor,
        json={
            "title": "Shared image",
            "content_html": '<p>Content</p><img src="https://example.com/shared.webp?a=1&amp;b=2">',
            "author_id": accounts["author_id"],
            "article_type_id": accounts["type_id"],
        },
    )
    assert other.status_code == 201
    assert (
        await db_client.patch(
            f"/api/v1/articles/{draft['id']}", headers=editor, json={"featured_image": None}
        )
    ).status_code == 200
    await db_session.refresh(asset)
    assert asset.unused_since is None
    assert (
        await db_client.delete(
            f"/api/v1/articles/{other.json()['data']['id']}", headers=accounts["admin"]["headers"]
        )
    ).status_code == 204
    await db_session.refresh(asset)
    assert asset.unused_since is not None
    asset.deletion_pending = True
    await db_session.commit()
    refused = await db_client.patch(
        f"/api/v1/articles/{draft['id']}", headers=editor, json={"featured_image": url}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "image_deleted"
