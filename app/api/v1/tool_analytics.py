import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from app.api.dependencies import Reviewer, Session, public_api_access
from app.core.errors import APIError
from app.core.limits import Limit
from app.schemas.common import Data
from app.schemas.tool_analytics import ToolAnalyticsFilters, ToolAnalyticsReport, ToolEventCreate
from app.services.tool_analytics import record_tool_event, tool_report

router = APIRouter(tags=["Tool analytics"])


@router.post(
    "/analytics/tool-events",
    dependencies=[Depends(public_api_access)],
    status_code=204,
    description="Server-to-server usage metadata only. Never send QR contents or files. Reuse event_id when retrying.",
)
async def ingest(
    data: ToolEventCreate,
    request: Request,
    session: Session,
    x_analytics_key: Annotated[str | None, Header()] = None,
) -> Response:
    expected = request.app.state.settings.analytics_ingest_secret
    if expected is None:
        raise APIError(503, "analytics_unconfigured", "Analytics is not configured")
    if x_analytics_key is None or not secrets.compare_digest(
        x_analytics_key.encode(), expected.get_secret_value().encode()
    ):
        raise APIError(401, "unauthorized", "Authentication required")
    await request.app.state.limiter.check(
        Limit("tool-analytics-ingest", 6000, 60),
        Limit(f"tool-analytics-session:{data.session_id}", 120, 60),
    )
    await record_tool_event(session, data)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/admin/analytics/tools", response_model=Data[ToolAnalyticsReport])
async def report(
    session: Session,
    actor: Reviewer,
    response: Response,
    params: Annotated[ToolAnalyticsFilters, Query()],
) -> Data[ToolAnalyticsReport]:
    response.headers["Cache-Control"] = "no-store"
    return Data(data=await tool_report(session, params))
