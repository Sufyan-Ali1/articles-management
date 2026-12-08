import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql

from app.api.dependencies import reviewer
from app.models import ToolUsageEvent
from app.schemas.tool_analytics import QRSettings, ToolAnalyticsFilters, ToolEventCreate
from app.services.tool_analytics import record_tool_event

SECRET = "test-only-tool-analytics-secret-over-32-characters"
PATH = "/api/v1/analytics/tool-events"
REPORT = "/api/v1/admin/analytics/tools"


def event(**changes):
    return {
        "event_id": str(uuid4()),
        "session_id": str(uuid4()),
        "operation_id": str(uuid4()),
        "tool": "qr-generator",
        "action": "generated",
        "qr_type": "url",
        "settings": {},
        **changes,
    }


@pytest.mark.parametrize(
    "qr_type", ["url", "text", "wifi", "contact", "email", "phone", "sms", "whatsapp"]
)
def test_all_qr_types(qr_type):
    data = ToolEventCreate(**event(qr_type=qr_type))
    assert data.settings.margin == 4
    assert data.settings.foreground == "#000000"


@pytest.mark.parametrize(
    "changes",
    [
        {"content": "private"},
        {"payload": "private"},
        {"url": "https://private.test"},
        {"password": "secret"},
        {"session_id": "not-a-uuid"},
        {"qr_type": "unknown"},
        {"tool": "other"},
        {"operation_id": None},
        {"qr_type": None},
        {"settings": None},
        {"settings": {"filename": "secret.png"}},
        {"settings": {"size": 4097}},
        {"settings": {"size": True}},
        {"settings": {"margin": 3}},
        {"settings": {"foreground": "red"}},
        {"settings": {"has_logo": True}},
        {"settings": {"has_logo": "false"}},
        {"error_code": "private exception"},
        {"action": "failed"},
        {"action": "failed", "error_code": "arbitrary text"},
        {"action": "download_clicked"},
        {"download_format": "svg"},
        {"duration_ms": -1},
        {"duration_ms": 3600001},
        {"duration_ms": 2.5},
    ],
)
def test_rejects_private_unknown_and_invalid_data(changes):
    with pytest.raises(ValidationError):
        ToolEventCreate(**event(**changes))


def test_event_semantics():
    ToolEventCreate(event_id=uuid4(), session_id=uuid4(), action="opened")
    ToolEventCreate(**event(action="download_clicked", download_format="svg"))
    ToolEventCreate(**event(action="failed", error_code="generation_failed", settings=None))
    settings = QRSettings(has_logo=True, error_correction="H", foreground="#ABCDEF")
    assert settings.foreground == "#abcdef"
    for changes in ({"duration_ms": 2}, {"operation_id": str(uuid4())}, {"settings": {}}):
        with pytest.raises(ValidationError):
            ToolEventCreate(event_id=uuid4(), session_id=uuid4(), action="opened", **changes)
    with pytest.raises(ValidationError):
        ToolEventCreate(**event(action="download_clicked", download_format="png", duration_ms=5))


@pytest.mark.parametrize(
    "filters",
    [
        {"start": datetime.now()},
        {"start": datetime.now(UTC) + timedelta(days=1)},
        {"start": datetime.now(UTC) - timedelta(days=367)},
        {"page_size": 101},
        {"group_by": "payload"},
        {"qr_type": "unknown"},
    ],
)
def test_invalid_report_filters(filters):
    with pytest.raises(ValidationError):
        ToolAnalyticsFilters(**filters)


async def test_storage_is_allowlisted_and_idempotent():
    session = AsyncMock()
    data = ToolEventCreate(**event())
    await record_tool_event(session, data)
    statement = session.execute.call_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    assert "ON CONFLICT (event_id) DO NOTHING" in str(compiled)
    assert compiled.params["foreground"] == "#000000"
    assert "settings" not in compiled.params
    session.commit.assert_awaited_once()


async def test_ingest_security_and_limits(client, application, monkeypatch):
    from app.api.v1 import tool_analytics

    save = AsyncMock()
    monkeypatch.setattr(tool_analytics, "record_tool_event", save)
    data = event()
    assert (await client.post(PATH, json=data)).status_code == 503
    application.state.settings.analytics_ingest_secret = SecretStr(SECRET)
    assert (await client.post(PATH, json=data)).status_code == 401
    assert (
        await client.post(PATH, json=data, headers={"X-Analytics-Key": "wrong"})
    ).status_code == 401
    assert (
        await client.post(
            PATH, json=data, headers={"X-Analytics-Key": SECRET, "X-API-Key": "wrong"}
        )
    ).status_code == 401
    response = await client.post(PATH, json=data, headers={"X-Analytics-Key": SECRET})
    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"
    save.assert_awaited_once()
    assert (
        await client.post(PATH, json=event(password="secret"), headers={"X-Analytics-Key": SECRET})
    ).status_code == 422
    for _ in range(119):
        assert (
            await client.post(PATH, json=data, headers={"X-Analytics-Key": SECRET})
        ).status_code == 204
    response = await client.post(PATH, json=data, headers={"X-Analytics-Key": SECRET})
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) >= 1
    assert save.await_count == 120


async def test_report_authentication_and_contract(client, application, monkeypatch):
    from app.api.v1 import tool_analytics

    assert (await client.get(REPORT)).status_code == 401
    result = {
        "events": 0,
        "sessions": 0,
        "opens": 0,
        "generations": 0,
        "download_clicks": 0,
        "failures": 0,
        "groups": [],
        "total_groups": 0,
        "page": 1,
        "page_size": 20,
    }
    report = AsyncMock(return_value=result)
    monkeypatch.setattr(tool_analytics, "tool_report", report)
    application.dependency_overrides[reviewer] = lambda: SimpleNamespace(role="editor")
    try:
        response = await client.get(REPORT, params={"has_logo": "false", "group_by": "day"})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["data"] == result
        assert report.call_args.args[1].has_logo is False
        assert (await client.get(REPORT, params={"group_by": "content"})).status_code == 422
    finally:
        application.dependency_overrides.clear()
    schema = (await client.get("/openapi.json")).json()
    assert "ToolEventCreate" in schema["components"]["schemas"]
    assert schema["components"]["schemas"]["QRSettings"]["additionalProperties"] is False


@pytest.mark.integration
async def test_real_database_lifecycle(db_client, db_session, db_app, accounts):
    db_app.state.settings.analytics_ingest_secret = SecretStr(SECRET)
    headers = {"X-Analytics-Key": SECRET}
    first = event(duration_ms=10)
    responses = await asyncio.gather(
        *[db_client.post(PATH, json=first, headers=headers) for _ in range(3)]
    )
    assert all(r.status_code == 204 for r in responses)
    assert await db_session.scalar(select(func.count()).select_from(ToolUsageEvent)) == 1
    rows = [
        {"event_id": str(uuid4()), "session_id": first["session_id"], "action": "opened"},
        {
            **first,
            "event_id": str(uuid4()),
            "action": "download_clicked",
            "download_format": "svg",
            "duration_ms": None,
        },
        event(action="failed", error_code="capacity_exceeded", qr_type="wifi", settings=None),
        event(qr_type="contact", settings={"has_logo": True, "error_correction": "H"}),
    ]
    for data in rows:
        response = await db_client.post(PATH, json=data, headers=headers)
        assert response.status_code == 204, response.text
    assert (await db_client.get(REPORT, headers=accounts["author"]["headers"])).status_code == 403
    staff = accounts["editor"]["headers"]
    for group in (
        "tool",
        "action",
        "qr_type",
        "day",
        "download_format",
        "error_code",
        "has_logo",
        "error_correction",
        "size",
    ):
        response = await db_client.get(REPORT, params={"group_by": group}, headers=staff)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["events"] == 5
        assert data["sessions"] == 3
        assert data["generations"] == 2
        assert data["opens"] == data["download_clicks"] == data["failures"] == 1
        assert sum(row["events"] for row in data["groups"]) == 5
    for filters, count in [
        ({"qr_type": "url"}, 2),
        ({"action": "generated"}, 2),
        ({"download_format": "svg"}, 1),
        ({"has_logo": "false"}, 2),
        ({"has_logo": "true"}, 1),
        ({"error_code": "capacity_exceeded"}, 1),
        ({"tool": "qr-generator"}, 5),
        ({"qr_type": "sms"}, 0),
    ]:
        response = await db_client.get(REPORT, params=filters, headers=staff)
        assert response.json()["data"]["events"] == count
    response = await db_client.get(REPORT, params={"page": 100}, headers=staff)
    assert response.json()["data"]["events"] == 5
    assert response.json()["data"]["groups"] == []
    response = await db_client.get(
        REPORT, params={"end": (datetime.now(UTC) - timedelta(hours=1)).isoformat()}, headers=staff
    )
    assert response.json()["data"]["events"] == 0
