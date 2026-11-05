from datetime import UTC, datetime
from types import SimpleNamespace as NS

from app.services.structured_data import article_graph, image_url


def article(**changes):
    values = dict(
        id="article-1",
        slug="example",
        status="published",
        title="A guide",
        published_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 2, tzinfo=UTC),
        meta_description=None,
        excerpt=None,
        featured_image=None,
        primary_keywords=[],
        secondary_keywords=[],
        categories=[],
        author=NS(id="author-1", name="Writer"),
    )
    return NS(**(values | changes))


def test_graph_updates_and_identity():
    saved = article()
    first = article_graph(saved)
    assert first == article_graph(saved)
    nodes = first["@graph"]
    assert len({n["@id"] for n in nodes}) == len(nodes)
    posting = next(n for n in nodes if n["@type"] == "BlogPosting")
    assert posting["author"] != posting["publisher"]
    assert "description" not in posting and "image" not in posting
    assert posting["dateModified"] == saved.updated_at.isoformat()
    updated = article_graph(article(slug="new-slug", title="New title"))
    new = next(n for n in updated["@graph"] if n["@type"] == "BlogPosting")
    assert new["@id"] == posting["@id"]
    assert new["url"] == "https://askandexplore.com/articles/new-slug"
    assert new["headline"] == "New title"


def test_publication_and_breadcrumbs():
    for status in ["draft", "scheduled", "archived"]:
        assert article_graph(article(status=status)) is None
    assert article_graph(article(published_at=None)) is None
    graph = article_graph(article(categories=[NS(is_active=True, name="Tech", slug="tech")]))[
        "@graph"
    ]
    crumbs = next(n for n in graph if n["@type"] == "BreadcrumbList")["itemListElement"]
    assert [c["position"] for c in crumbs] == [1, 2, 3, 4]
    assert [c["item"] for c in crumbs] == [
        "https://askandexplore.com/",
        "https://askandexplore.com/articles",
        "https://askandexplore.com/category/tech",
        "https://askandexplore.com/articles/example",
    ]
    team = article_graph(article(author=NS(id="team", name="Ask & Explore Editorial Team")))[
        "@graph"
    ]
    assert any(
        n["@type"] == "Organization"
        and n["name"] == "Ask & Explore Editorial Team"
        and "url" not in n
        for n in team
    )


def test_images_and_real_description():
    assert image_url("/photo.jpg") == "https://askandexplore.com/photo.jpg"
    for bad in [
        "http://example.com/a.jpg",
        "https://127.0.0.1/a.jpg",
        "javascript:alert(1)",
        "//evil.test/a.jpg",
        "https://localhost/a.jpg",
    ]:
        assert image_url(bad) is None
    nodes = article_graph(
        article(meta_description="Real description", featured_image="/photo.jpg")
    )["@graph"]
    posting = next(n for n in nodes if n["@type"] == "BlogPosting")
    assert posting["description"] == "Real description"
    assert posting["image"] == "https://askandexplore.com/photo.jpg"
