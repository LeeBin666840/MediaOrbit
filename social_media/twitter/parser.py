"""Normalize X GraphQL response trees into project records."""

from __future__ import annotations

from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Iterator


def _int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _unwrap_tweet(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    # VisibilityResults and TweetTombstone wrappers differ between endpoints.
    nested = result.get("tweet")
    if isinstance(nested, dict):
        return nested
    return result


def extract_tweets(payload: dict[str, Any]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for node in _walk(payload):
        holder = node.get("tweet_results")
        if not isinstance(holder, dict):
            continue
        result = _unwrap_tweet(holder.get("result"))
        tweet_id = str(result.get("rest_id") or (result.get("legacy") or {}).get("id_str") or "")
        if tweet_id:
            found.setdefault(tweet_id, result)
    return list(found.values())


def extract_users(payload: dict[str, Any]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for node in _walk(payload):
        holder = node.get("user_results")
        if not isinstance(holder, dict):
            continue
        result = holder.get("result")
        if not isinstance(result, dict):
            continue
        user_id = str(result.get("rest_id") or (result.get("legacy") or {}).get("id_str") or "")
        if user_id:
            found.setdefault(user_id, result)
    # UserByScreenName returns the result immediately below data.user.result.
    direct = (((payload.get("data") or {}).get("user") or {}).get("result") or {})
    if isinstance(direct, dict):
        user_id = str(direct.get("rest_id") or (direct.get("legacy") or {}).get("id_str") or "")
        if user_id:
            found.setdefault(user_id, direct)
    return list(found.values())


def extract_cursor(payload: dict[str, Any], direction: str = "Bottom") -> str:
    for node in _walk(payload):
        if node.get("cursorType") == direction and node.get("value"):
            return str(node["value"])
    return ""


def _timestamp(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    try:
        parsed = parsedate_to_datetime(str(value or ""))
        return int(parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        return 0


def _user_from_tweet(tweet: dict[str, Any]) -> dict[str, Any]:
    core = tweet.get("core") or {}
    holder = core.get("user_results") or {}
    result = holder.get("result") or {}
    return result if isinstance(result, dict) else {}


def normalize_user(user: dict[str, Any]) -> dict[str, Any]:
    legacy = user.get("legacy") or {}
    user_id = str(user.get("rest_id") or legacy.get("id_str") or "")
    screen_name = str(legacy.get("screen_name") or "")
    return {
        "user_id": user_id,
        "nickname": str(legacy.get("name") or screen_name),
        "profile_url": f"https://x.com/{screen_name}" if screen_name else "",
        "avatar": str(legacy.get("profile_image_url_https") or "").replace("_normal.", "."),
        "desc": str(legacy.get("description") or ""),
        "follower_count": _int(legacy.get("followers_count")),
        "following_count": _int(legacy.get("friends_count")),
        "videos_count": _int(legacy.get("statuses_count")),
        "screen_name": screen_name,
        "verified": bool(user.get("is_blue_verified") or legacy.get("verified")),
        "raw": user,
    }


def extract_media(tweet: dict[str, Any]) -> list[dict[str, Any]]:
    legacy = tweet.get("legacy") or {}
    media_items = (
        (legacy.get("extended_entities") or {}).get("media")
        or (legacy.get("entities") or {}).get("media")
        or []
    )
    results: list[dict[str, Any]] = []
    for index, media in enumerate(media_items):
        if not isinstance(media, dict):
            continue
        media_id = str(media.get("id_str") or f"{tweet.get('rest_id')}-{index}")
        media_type = str(media.get("type") or "image")
        url = str(media.get("media_url_https") or media.get("media_url") or "")
        cover_url = url
        video_info = media.get("video_info") or {}
        variants = [
            variant for variant in video_info.get("variants") or []
            if isinstance(variant, dict) and str(variant.get("content_type")) == "video/mp4"
            and isinstance(variant.get("url"), str) and variant["url"].startswith(("https://", "http://"))
        ]
        if variants:
            best = max(variants, key=lambda variant: _int(variant.get("bitrate")))
            url = str(best.get("url") or url)
            media_type = "video" if media_type != "animated_gif" else "gif"
        original = media.get("original_info") or {}
        results.append({
            "id": media_id,
            "type": media_type,
            "url": url,
            "video_url": url if variants else "",
            "cover_url": cover_url,
            "width": _int(original.get("width") or (media.get("sizes") or {}).get("large", {}).get("w")),
            "height": _int(original.get("height") or (media.get("sizes") or {}).get("large", {}).get("h")),
            "duration": _int(video_info.get("duration_millis")) / 1000,
            "raw": media,
        })
    return results


def normalize_tweet(tweet: dict[str, Any]) -> dict[str, Any]:
    legacy = tweet.get("legacy") or {}
    tweet_id = str(tweet.get("rest_id") or legacy.get("id_str") or "")
    user = _user_from_tweet(tweet)
    user_legacy = user.get("legacy") or {}
    screen_name = str(user_legacy.get("screen_name") or "")
    note = (((tweet.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {})
    text = str(note.get("text") or legacy.get("full_text") or "")
    views = tweet.get("views") or {}
    media = extract_media(tweet)
    return {
        "id": tweet_id,
        "type": "video" if any(item["type"] in {"video", "gif"} for item in media) else "post",
        "url": f"https://x.com/{screen_name}/status/{tweet_id}" if screen_name else f"https://x.com/i/status/{tweet_id}",
        "content": text,
        "user_id": str(user.get("rest_id") or legacy.get("user_id_str") or ""),
        "nickname": str(user_legacy.get("name") or screen_name),
        "screen_name": screen_name,
        "user_avatar": str(user_legacy.get("profile_image_url_https") or ""),
        "create_time": _timestamp(legacy.get("created_at")),
        "liked_count": _int(legacy.get("favorite_count")),
        "comment_count": _int(legacy.get("reply_count")),
        "shared_count": _int(legacy.get("retweet_count")),
        "viewd_count": _int(views.get("count")),
        "bookmark_count": _int(legacy.get("bookmark_count")),
        "conversation_id": str(legacy.get("conversation_id_str") or ""),
        "reply_to_id": str(legacy.get("in_reply_to_status_id_str") or ""),
        "media": media,
        "raw": tweet,
    }


def normalize_comment(tweet: dict[str, Any], content_id: str) -> dict[str, Any]:
    item = normalize_tweet(tweet)
    return {
        "comment_id": item["id"],
        "content_id": str(content_id),
        "parent_comment_id": item["reply_to_id"] if item["reply_to_id"] != str(content_id) else "",
        "user_id": item["user_id"],
        "nickname": item["nickname"],
        "content": item["content"],
        "like_count": item["liked_count"],
        "sub_comment_count": item["comment_count"],
        "create_time": item["create_time"],
        "raw": tweet,
    }

