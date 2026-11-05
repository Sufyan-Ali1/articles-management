"""Store primary and secondary article keywords."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0007_article_keywords"
down_revision = "0006_author_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("primary_keywords", "secondary_keywords"):
        op.add_column(
            "articles",
            sa.Column(
                name,
                postgresql.ARRAY(sa.String(300)),
                nullable=False,
                server_default=sa.text("'{}'::varchar[]"),
            ),
        )


def downgrade() -> None:
    op.drop_column("articles", "secondary_keywords")
    op.drop_column("articles", "primary_keywords")
