from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ToolUsageEvent(Base):
    __tablename__ = "tool_usage_events"
    __table_args__ = (
        CheckConstraint("tool = 'qr-generator'", name="tool"),
        CheckConstraint(
            "action IN ('opened','generated','download_clicked','failed')", name="action"
        ),
        CheckConstraint(
            "qr_type IN ('url','text','wifi','contact','email','phone','sms','whatsapp')",
            name="qr_type",
        ),
        CheckConstraint("download_format IN ('png','svg')", name="download_format"),
        CheckConstraint(
            "error_code IN ('invalid_input','capacity_exceeded','generation_failed','download_failed','logo_invalid')",
            name="error_code",
        ),
        CheckConstraint("error_correction IN ('L','M','Q','H')", name="error_correction"),
        CheckConstraint("size BETWEEN 128 AND 4096", name="size"),
        CheckConstraint("margin BETWEEN 4 AND 16", name="margin"),
        CheckConstraint("duration_ms BETWEEN 0 AND 3600000", name="duration"),
        Index("ix_tool_usage_events_tool_created", "tool", "created_at"),
        Index("ix_tool_usage_events_type_created", "qr_type", "created_at"),
    )
    event_id: Mapped[UUID] = mapped_column(unique=True)
    session_id: Mapped[UUID] = mapped_column(index=True)
    operation_id: Mapped[UUID | None] = mapped_column(index=True)
    tool: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(30))
    qr_type: Mapped[str | None] = mapped_column(String(20))
    download_format: Mapped[str | None] = mapped_column(String(10))
    error_code: Mapped[str | None] = mapped_column(String(30))
    foreground: Mapped[str | None] = mapped_column(String(7))
    background: Mapped[str | None] = mapped_column(String(7))
    size: Mapped[int | None] = mapped_column(Integer)
    error_correction: Mapped[str | None] = mapped_column(String(1))
    margin: Mapped[int | None] = mapped_column(Integer)
    has_logo: Mapped[bool | None] = mapped_column(Boolean)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
