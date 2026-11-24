"""Additive public projections; existing response contracts remain unchanged."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from app.api.dependencies import Session, public_api_access, public_cache
from app.models import Article, Category
from app.models.entities import article_categories
from app.schemas.common import Data, Page, Pagination
from app.schemas.public import (
    CategorySummary,
    SitemapArticle,
    SitemapBatch,
    SitemapFilters,
    SummaryFilters,
)
from app.utils.pagination import page_response

router = APIRouter(
    prefix="/public", dependencies=[Depends(public_api_access)], tags=["Public projections"]
)


@router.get("/category-summaries", response_model=Page[CategorySummary])
async def category_summaries(
    request: Request, session: Session, params: Annotated[SummaryFilters, Query()]
) -> Page[CategorySummary]:
    async def load() -> Page[CategorySummary]:
        # Bound the category set before grouping article memberships.
        categories = (
            select(Category.id, Category.slug, Category.name)
            .where(Category.is_active.is_(True))
            .order_by(Category.name, Category.id)
            .offset((params.page - 1) * params.page_size)
            .limit(params.page_size)
            .cte("selected_categories")
        )
        previews = (
            select(
                article_categories.c.category_id,
                Article.featured_image,
                Article.featured_image_alt,
                func.count()
                .over(partition_by=article_categories.c.category_id)
                .label("article_count"),
                func.row_number()
                .over(
                    partition_by=article_categories.c.category_id,
                    order_by=(Article.published_at.desc().nulls_last(), Article.id),
                )
                .label("position"),
            )
            .join(Article, Article.id == article_categories.c.article_id)
            .join(categories, categories.c.id == article_categories.c.category_id)
            .where(Article.status == "published")
            .cte("category_previews")
        )
        rows = (
            (
                await session.execute(
                    select(
                        categories.c.id,
                        categories.c.slug,
                        func.coalesce(previews.c.article_count, 0).label("article_count"),
                        previews.c.featured_image,
                        previews.c.featured_image_alt,
                    )
                    .outerjoin(
                        previews,
                        (previews.c.category_id == categories.c.id) & (previews.c.position == 1),
                    )
                    .order_by(categories.c.name, categories.c.id)
                )
            )
            .mappings()
            .all()
        )
        total = (
            await session.scalar(
                select(func.count()).select_from(Category).where(Category.is_active.is_(True))
            )
            or 0
        )
        return page_response(
            [CategorySummary.model_validate(row) for row in rows],
            total,
            Pagination(page=params.page, page_size=params.page_size),
        )

    return await public_cache(request).get(
        "category-summaries:" + params.model_dump_json(),
        Page[CategorySummary],
        request.app.state.settings.public_cache_listing_ttl,
        load,
    )


@router.get("/sitemap", response_model=Data[SitemapBatch])
async def sitemap(
    request: Request, session: Session, params: Annotated[SitemapFilters, Query()]
) -> Data[SitemapBatch]:
    async def load() -> Data[SitemapBatch]:
        statement = select(
            Article.id, Article.slug, Article.published_at, Article.updated_at
        ).where(Article.status == "published")
        if params.after is not None:
            statement = statement.where(Article.id > params.after)
        rows = (
            (await session.execute(statement.order_by(Article.id).limit(params.page_size + 1)))
            .mappings()
            .all()
        )
        items = [SitemapArticle.model_validate(row) for row in rows[: params.page_size]]
        return Data(
            data=SitemapBatch(
                items=items,
                next_cursor=items[-1].id if len(rows) > params.page_size else None,
            )
        )

    return await public_cache(request).get(
        "sitemap:" + params.model_dump_json(),
        Data[SitemapBatch],
        request.app.state.settings.public_cache_listing_ttl,
        load,
    )
