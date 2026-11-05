from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.models import Article
from app.repositories.queries import article_query
from app.schemas.common import PublicArticleFilters
from app.schemas.content import ArticleCreate, ArticleUpdate
from app.services import articles


def create_payload():
    return dict(
        title="Laptop repair",
        content_html="<p>Repair guide.</p>",
        article_type_id=uuid4(),
        author_id=uuid4(),
    )


def test_keywords_are_optional_and_trimmed():
    data = ArticleCreate(**create_payload())
    assert data.primary_keywords == data.secondary_keywords == []
    data = ArticleCreate(
        **create_payload(),
        primary_keywords=[" laptop repair "],
        secondary_keywords=[" repair guide ", "spare parts"],
    )
    assert data.primary_keywords == ["laptop repair"]
    assert data.secondary_keywords == ["repair guide", "spare parts"]
    assert ArticleUpdate().model_dump(exclude_unset=True) == {}
    assert ArticleUpdate(primary_keywords=[]).model_dump(exclude_unset=True) == {
        "primary_keywords": []
    }


@pytest.mark.parametrize("field", ["primary_keywords", "secondary_keywords"])
@pytest.mark.parametrize("value", [None, "keyword", [" "], ["x" * 301], ["x"] * 101, [123]])
def test_invalid_keywords_are_rejected(field, value):
    for schema, payload in [(ArticleCreate, create_payload()), (ArticleUpdate, {})]:
        with pytest.raises(ValidationError):
            schema(**payload, **{field: value})


def test_lists_load_keywords_without_deferred_database_reads():
    sql = str(
        article_query(PublicArticleFilters(), public=True).compile(dialect=postgresql.dialect())
    )
    assert "articles.primary_keywords" in sql.split("FROM")[0]
    assert "articles.secondary_keywords" in sql.split("FROM")[0]


async def test_services_save_preserve_and_clear_keywords(monkeypatch):
    session = AsyncMock()
    session.add = Mock()
    actor = SimpleNamespace(id=uuid4(), role="admin", is_active=True)
    for name in ("advisory_lock", "apply_relationships", "reconcile_media"):
        monkeypatch.setattr(articles, name, AsyncMock())
    monkeypatch.setattr(articles, "clean_content", AsyncMock(return_value="<p>Guide</p>"))

    async def saved_article(*args, **kwargs):
        return next(
            call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], Article)
        )

    monkeypatch.setattr(articles, "get_article", saved_article)
    row = await articles.create_article(
        session,
        actor,
        ArticleCreate(
            **create_payload(), primary_keywords=["repair"], secondary_keywords=["parts"]
        ),
        "127.0.0.1",
    )
    row.id = uuid4()
    assert row.primary_keywords == ["repair"]
    assert row.secondary_keywords == ["parts"]
    revalidator = SimpleNamespace(notify=AsyncMock())
    await articles.update_article(
        session,
        actor,
        row.id,
        ArticleUpdate(primary_keywords=["laptop repair"]),
        "127.0.0.1",
        revalidator,
    )
    assert row.primary_keywords == ["laptop repair"]
    assert row.secondary_keywords == ["parts"]
    await articles.update_article(
        session,
        actor,
        row.id,
        ArticleUpdate(primary_keywords=[], secondary_keywords=[]),
        "127.0.0.1",
        revalidator,
    )
    assert row.primary_keywords == row.secondary_keywords == []


@pytest.mark.integration
async def test_keywords_persist_in_create_update_and_public_reads(db_client, accounts):
    payload = create_payload()
    payload.update(article_type_id=accounts["type_id"], author_id=accounts["author_id"])
    payload.update(primary_keywords=["repair"], secondary_keywords=["spare parts"])
    response = await db_client.post(
        "/api/v1/articles", headers=accounts["editor"]["headers"], json=payload
    )
    assert response.status_code == 201, response.text
    article = response.json()["data"]
    assert article["primary_keywords"] == ["repair"]
    assert article["secondary_keywords"] == ["spare parts"]
    identity = article["id"]
    response = await db_client.patch(
        f"/api/v1/articles/{identity}",
        headers=accounts["editor"]["headers"],
        json={"primary_keywords": ["laptop repair"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["secondary_keywords"] == ["spare parts"]
    response = await db_client.post(
        f"/api/v1/articles/{identity}/publish", headers=accounts["editor"]["headers"]
    )
    assert response.status_code == 200, response.text
    for path in [f"/api/v1/articles/{article['slug']}", "/api/v1/articles"]:
        response = await db_client.get(path)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        row = data[0] if isinstance(data, list) else data
        assert row["primary_keywords"] == ["laptop repair"]
        assert row["secondary_keywords"] == ["spare parts"]
    response = await db_client.patch(
        f"/api/v1/articles/{identity}",
        headers=accounts["editor"]["headers"],
        json={"primary_keywords": [], "secondary_keywords": []},
    )
    assert response.status_code == 200, response.text
    response = await db_client.get(
        f"/api/v1/admin/articles/{identity}", headers=accounts["editor"]["headers"]
    )
    assert response.json()["data"]["primary_keywords"] == []
    assert response.json()["data"]["secondary_keywords"] == []
