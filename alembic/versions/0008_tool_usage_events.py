"""Add privacy-preserving QR tool usage analytics."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0008_tool_usage_events"
down_revision = "0007_article_keywords"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tool_usage_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True)),
        sa.Column("tool", sa.String(40), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("qr_type", sa.String(20)),
        sa.Column("download_format", sa.String(10)),
        sa.Column("error_code", sa.String(30)),
        sa.Column("foreground", sa.String(7)),
        sa.Column("background", sa.String(7)),
        sa.Column("size", sa.Integer()),
        sa.Column("error_correction", sa.String(1)),
        sa.Column("margin", sa.Integer()),
        sa.Column("has_logo", sa.Boolean()),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tool_usage_events"),
        sa.UniqueConstraint("event_id", name="uq_tool_usage_events_event_id"),
        sa.CheckConstraint("tool = 'qr-generator'", name="tool"),
        sa.CheckConstraint(
            "action IN ('opened','generated','download_clicked','failed')", name="action"
        ),
        sa.CheckConstraint(
            "qr_type IN ('url','text','wifi','contact','email','phone','sms','whatsapp')",
            name="qr_type",
        ),
        sa.CheckConstraint("download_format IN ('png','svg')", name="download_format"),
        sa.CheckConstraint(
            "error_code IN ('invalid_input','capacity_exceeded','generation_failed','download_failed','logo_invalid')",
            name="error_code",
        ),
        sa.CheckConstraint("error_correction IN ('L','M','Q','H')", name="error_correction"),
        sa.CheckConstraint("size BETWEEN 128 AND 4096", name="size"),
        sa.CheckConstraint("margin BETWEEN 4 AND 16", name="margin"),
        sa.CheckConstraint("duration_ms BETWEEN 0 AND 3600000", name="duration"),
    )
    for name in ("session_id", "operation_id", "created_at"):
        op.create_index(f"ix_tool_usage_events_{name}", "tool_usage_events", [name])
    op.create_index(
        "ix_tool_usage_events_tool_created", "tool_usage_events", ["tool", "created_at"]
    )
    op.create_index(
        "ix_tool_usage_events_type_created", "tool_usage_events", ["qr_type", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("tool_usage_events")
