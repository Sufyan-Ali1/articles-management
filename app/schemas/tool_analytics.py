"""Allowlisted usage metadata only: never accept QR payloads or uploaded files."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.common import Input, Output

QRType = Literal["url", "text", "wifi", "contact", "email", "phone", "sms", "whatsapp"]
ToolAction = Literal["opened", "generated", "download_clicked", "failed"]
DownloadFormat = Literal["png", "svg"]
ErrorCode = Literal[
    "invalid_input", "capacity_exceeded", "generation_failed", "download_failed", "logo_invalid"
]


class QRSettings(Input):
    foreground: str = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$")
    background: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    size: int = Field(default=1024, strict=True, ge=128, le=4096)
    error_correction: Literal["L", "M", "Q", "H"] = "M"
    margin: int = Field(default=4, strict=True, ge=4, le=16)
    has_logo: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def logo_recovery(self) -> "QRSettings":
        if self.has_logo and self.error_correction != "H":
            raise ValueError("Logo usage requires H error correction")
        self.foreground = self.foreground.lower()
        self.background = self.background.lower()
        return self


class ToolEventCreate(Input):
    event_id: UUID
    session_id: UUID
    tool: Literal["qr-generator"] = "qr-generator"
    action: ToolAction
    operation_id: UUID | None = None
    qr_type: QRType | None = None
    settings: QRSettings | None = None
    download_format: DownloadFormat | None = None
    error_code: ErrorCode | None = None
    duration_ms: int | None = Field(default=None, strict=True, ge=0, le=3_600_000)

    @model_validator(mode="after")
    def action_fields(self) -> "ToolEventCreate":
        if self.action != "opened" and (self.operation_id is None or self.qr_type is None):
            raise ValueError("An operation_id and qr_type are required for this action")
        if self.action == "opened" and any(
            value is not None for value in (self.operation_id, self.settings, self.duration_ms)
        ):
            raise ValueError("Opened events must not include operation settings or duration")
        if self.action in {"generated", "download_clicked"} and self.settings is None:
            raise ValueError("Include the effective settings used to generate this QR")
        if (self.action == "download_clicked") != (self.download_format is not None):
            raise ValueError("download_format is required only for download_clicked")
        if (self.action == "failed") != (self.error_code is not None):
            raise ValueError("error_code is required only for failed")
        if self.duration_ms is not None and self.action not in {"generated", "failed"}:
            raise ValueError("duration_ms is allowed only for generated or failed")
        return self


class ToolAnalyticsFilters(Input):
    start: datetime = Field(default_factory=lambda: datetime.now(UTC) - timedelta(days=30))
    end: datetime = Field(default_factory=lambda: datetime.now(UTC))
    tool: Literal["qr-generator"] | None = None
    action: ToolAction | None = None
    qr_type: QRType | None = None
    download_format: DownloadFormat | None = None
    error_code: ErrorCode | None = None
    has_logo: bool | None = None
    group_by: Literal[
        "tool",
        "action",
        "qr_type",
        "day",
        "download_format",
        "error_code",
        "has_logo",
        "error_correction",
        "size",
    ] = "qr_type"
    page: int = Field(default=1, ge=1, le=100000)
    page_size: int = Field(default=20, ge=1, le=100)

    @model_validator(mode="after")
    def date_range(self) -> "ToolAnalyticsFilters":
        if self.start.tzinfo is None or self.end.tzinfo is None or self.start >= self.end:
            raise ValueError("Use timezone-aware start/end with start before end")
        if self.end - self.start > timedelta(days=366):
            raise ValueError("Maximum report range is 366 days")
        return self


class ToolMetrics(Output):
    events: int
    sessions: int
    opens: int
    generations: int
    download_clicks: int
    failures: int


class ToolAnalyticsRow(ToolMetrics):
    key: str


class ToolAnalyticsReport(ToolMetrics):
    groups: list[ToolAnalyticsRow]
    total_groups: int
    page: int
    page_size: int
