"""Deterministic public JSON-LD; never persists data or changes timestamps."""

import html
import json
import re
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from app.models import Article

CONFIG = json.loads((Path(__file__).parents[1] / "publication.json").read_text())
ORIGIN = CONFIG["origin"]


def image_url(value: str | None) -> str | None:
    if not value:
        return None
    candidate = (
        urljoin(ORIGIN, value) if value.startswith("/") and not value.startswith("//") else value
    )
    try:
        url = urlsplit(candidate)
        host = url.hostname or ""
        if (
            url.scheme != "https"
            or not host
            or url.username
            or url.password
            or url.port
            or host == "localhost"
            or host.endswith((".local", ".localhost"))
            or url.path.lower().endswith(".svg")
        ):
            return None
        try:
            ip_address(host)
            return None
        except ValueError:
            pass
        return candidate
    except ValueError:
        return None


def plain(value: str | None) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", value or "")).split())


def article_graph(article: Article) -> dict[str, Any] | None:
    if article.status != "published" or not article.published_at:
        return None
    url = f"{ORIGIN}/articles/{article.slug}"
    publisher_id = f"{ORIGIN}/#organization"
    website_id = f"{ORIGIN}/#website"
    page_id = f"{url}#webpage"
    graph: list[dict[str, Any]] = [
        {
            "@type": "Organization",
            "@id": publisher_id,
            "name": CONFIG["name"],
            "url": ORIGIN + "/",
            "logo": CONFIG["logo"],
            "description": CONFIG["description"],
        },
        {
            "@type": "WebSite",
            "@id": website_id,
            "name": CONFIG["name"],
            "url": ORIGIN + "/",
            "description": CONFIG["description"],
            "publisher": {"@id": publisher_id},
        },
        {
            "@type": "WebPage",
            "@id": page_id,
            "url": url,
            "name": article.title,
            "isPartOf": {"@id": website_id},
            "breadcrumb": {"@id": url + "#breadcrumbs"},
        },
    ]
    node: dict[str, Any] = {
        "@type": "BlogPosting",
        "@id": f"{ORIGIN}/#article-{article.id}",
        "url": url,
        "headline": article.title,
        "mainEntityOfPage": {"@id": page_id},
        "publisher": {"@id": publisher_id},
        "inLanguage": "en",
        "datePublished": article.published_at.isoformat(),
        "dateModified": article.updated_at.isoformat(),
    }
    description = plain(article.meta_description) or plain(article.excerpt)
    if description:
        node["description"] = description
    image = image_url(article.featured_image)
    if image:
        node["image"] = image
    keywords = list(
        dict.fromkeys(
            k.strip() for k in [*article.primary_keywords, *article.secondary_keywords] if k.strip()
        )
    )
    if keywords:
        node["keywords"] = keywords
    if article.author:
        team = article.author.name.strip() == CONFIG["editorialName"]
        author_id = (
            ORIGIN + CONFIG["editorialPath"] + "#organization"
            if team
            else f"{ORIGIN}/#author-{article.author.id}"
        )
        author = {
            "@type": "Organization" if team else "Person",
            "@id": author_id,
            "name": article.author.name,
        }
        if team and CONFIG["profileEnabled"]:
            author["url"] = ORIGIN + CONFIG["editorialPath"]
        graph.append(author)
        node["author"] = {"@id": author_id}
    crumbs = [("Home", ORIGIN + "/"), ("Articles", ORIGIN + "/articles")]
    category = next((c for c in article.categories if c.is_active), None)
    if category:
        crumbs.append((category.name, f"{ORIGIN}/category/{category.slug}"))
        node["articleSection"] = category.name
    crumbs.append((article.title, url))
    graph.extend(
        [
            node,
            {
                "@type": "BreadcrumbList",
                "@id": url + "#breadcrumbs",
                "itemListElement": [
                    {"@type": "ListItem", "position": i, "name": name, "item": item}
                    for i, (name, item) in enumerate(crumbs, 1)
                ],
            },
        ]
    )
    return {"@context": "https://schema.org", "@graph": graph}
