from typing import Any

from sqlalchemy import String, cast, func, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ToolUsageEvent
from app.schemas.tool_analytics import (
    ToolAnalyticsFilters,
    ToolAnalyticsReport,
    ToolAnalyticsRow,
    ToolEventCreate,
)
from app.services.common import transaction


async def record_tool_event(session: AsyncSession, data: ToolEventCreate) -> None:
    values = data.model_dump(exclude={"settings"})
    if data.settings is not None:
        values.update(data.settings.model_dump())
    async with transaction(session):
        # The unique constraint also deduplicates concurrent retries atomically.
        await session.execute(
            insert(ToolUsageEvent)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[ToolUsageEvent.event_id])
        )


async def tool_report(session: AsyncSession, params: ToolAnalyticsFilters) -> ToolAnalyticsReport:
    event = ToolUsageEvent
    conditions = [event.created_at >= params.start, event.created_at < params.end]
    for field in ("tool", "action", "qr_type", "download_format", "error_code", "has_logo"):
        value = getattr(params, field)
        if value is not None:
            conditions.append(getattr(event, field) == value)
    base = select(event).where(*conditions).cte("filtered_tool_events")
    key = {
        "tool": base.c.tool,
        "action": base.c.action,
        "qr_type": func.coalesce(base.c.qr_type, "(none)"),
        "day": func.to_char(func.timezone("UTC", base.c.created_at), "YYYY-MM-DD"),
        "download_format": func.coalesce(base.c.download_format, "(none)"),
        "error_code": func.coalesce(base.c.error_code, "(none)"),
        "has_logo": func.coalesce(cast(base.c.has_logo, String), "(none)"),
        "error_correction": func.coalesce(base.c.error_correction, "(none)"),
        "size": func.coalesce(cast(base.c.size, String), "(none)"),
    }[params.group_by]

    def metrics() -> list[Any]:
        return [
            func.count().label("events"),
            func.count(func.distinct(base.c.session_id)).label("sessions"),
            func.count().filter(base.c.action == "opened").label("opens"),
            func.count().filter(base.c.action == "generated").label("generations"),
            func.count().filter(base.c.action == "download_clicked").label("download_clicks"),
            func.count().filter(base.c.action == "failed").label("failures"),
        ]

    grouped = select(key.label("key"), *metrics()).group_by(key).cte("groups")
    totals = select(*metrics()).select_from(base).cte("totals")
    page = (
        select(grouped)
        .order_by(grouped.c.events.desc(), grouped.c.key)
        .offset((params.page - 1) * params.page_size)
        .limit(params.page_size)
        .cte("page")
    )
    names = ("events", "sessions", "opens", "generations", "download_clicks", "failures")
    # A single statement keeps totals and groups on the same database snapshot,
    # and preserves totals when the requested page is empty.
    rows = (
        (
            await session.execute(
                select(
                    *(totals.c[name] for name in names),
                    select(func.count())
                    .select_from(grouped)
                    .scalar_subquery()
                    .label("total_groups"),
                    page.c.key,
                    *(page.c[name].label("group_" + name) for name in names),
                ).select_from(totals.outerjoin(page, true()))
            )
        )
        .mappings()
        .all()
    )
    first = rows[0]
    return ToolAnalyticsReport(
        **{name: first[name] for name in names},
        groups=[
            ToolAnalyticsRow(key=row["key"], **{name: row["group_" + name] for name in names})
            for row in rows
            if row["key"] is not None
        ],
        total_groups=first["total_groups"],
        page=params.page,
        page_size=params.page_size,
    )
