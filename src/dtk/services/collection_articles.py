"""Extract and store original text for articles found by collection subscriptions."""

from __future__ import annotations

import json
from typing import Any, TypedDict

from sqlalchemy import func, literal, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from dtk.db.models import ArchivedContent
from dtk.models import Content
from dtk.platforms.douyin.parser import article_info
from dtk.services import archive


class Article(TypedDict):
    article_id: str
    title: str
    markdown: str


def full_article(content: Content) -> Article | None:
    info = article_info(content.raw)
    if info is None or info.get("has_more") is not False:
        return None
    source = info.get("article_content")
    if not isinstance(source, str):
        return None
    try:
        body = json.loads(source)
    except ValueError:
        return None
    markdown = body.get("markdown") if isinstance(body, dict) else None
    if not isinstance(markdown, str) or not markdown.strip():
        return None
    title = info.get("article_title")
    return {
        "article_id": info["article_id"],
        "title": title if isinstance(title, str) and title.strip() else content.title,
        "markdown": markdown,
    }


async def save(session: AsyncSession, content: Content, article: Article) -> None:
    await archive.record(session, (content,))
    document = literal({archive.COLLECTION_ARTICLE_KEY: article}, type_=JSONB)
    await session.execute(
        update(ArchivedContent)
        .where(
            ArchivedContent.platform == content.platform,
            ArchivedContent.content_id == content.content_id,
        )
        .values(raw=func.coalesce(ArchivedContent.raw, literal({}, type_=JSONB)).op("||")(document))
    )


def saved(row: ArchivedContent) -> dict[str, Any] | None:
    stored = (row.raw or {}).get(archive.COLLECTION_ARTICLE_KEY)
    if not isinstance(stored, dict) or not stored.get("markdown"):
        return None
    return {
        "content_id": row.content_id,
        "author": row.author_nickname,
        "url": row.web_url,
        **stored,
    }
