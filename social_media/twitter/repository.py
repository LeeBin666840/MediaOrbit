"""Persist normalized X records to the shared content repository."""

from __future__ import annotations

from common.platform_repository import save_comments, save_content, save_creator, save_remote_media


async def save_tweet(item: dict) -> bool:
    return await save_content("twitter", item)


async def save_user(item: dict) -> bool:
    return await save_creator("twitter", item)


async def save_tweet_comments(items: list[dict]) -> int:
    return await save_comments("twitter", items)


async def save_tweet_media(tweet_id: str, media: list[dict]) -> int:
    saved = 0
    for item in media:
        if not item.get("url"):
            continue
        saved += int(await save_remote_media(
            "twitter", item["id"], content_remote_id=tweet_id,
            media_type=item.get("type", ""), remote_url=item["url"], raw=item,
        ))
    return saved

