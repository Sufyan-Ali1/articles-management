from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.schemas.common import Input, Output


class SummaryFilters(Input):
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=100, ge=1, le=100)


class CategorySummary(Output):
    id: UUID
    slug: str
    article_count: int
    featured_image: str | None
    featured_image_alt: str | None


class SitemapFilters(Input):
    after: UUID | None = None
    page_size: int = Field(default=500, ge=1, le=1000)


class SitemapArticle(Output):
    id: UUID
    slug: str
    published_at: datetime
    updated_at: datetime


class SitemapBatch(Output):
    items: list[SitemapArticle]
    next_cursor: UUID | None
