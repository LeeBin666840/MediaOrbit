"""Normalize integrated crawler records into the project's content repository."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from common.crawler_context import current_runtime, source_keyword_var, to_dict


SENSITIVE_KEYS = {
    "cookie", "cookies", "authorization", "token", "access_token", "refresh_token",
    "sessionid", "csrf_token", "csrftoken", "xsec_token", "password", "secret",
}


def _first(row: dict, *keys: str, default: Any = "") -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return default


def _int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _timestamp(value: Any) -> int:
    num = _int(value)
    if num:
        return num // 1000 if num > 10_000_000_000 else num
    text = str(value or "").strip()
    if not text:
        return 0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(text, fmt).timestamp())
        except ValueError:
            continue
    return 0


def normalize_public_url(value: Any, platform: str = "") -> str:
    """Normalize media URLs that will later be rendered by the local web console."""
    url = str(value or "").strip()
    if url.startswith("//"):
        return f"https:{url}"
    # Bilibili APIs still return HTTP CDN links. HTTPS avoids mixed-content
    # blocking when the console is served behind a secure reverse proxy.
    if platform == "bilibili" and url.startswith("http://"):
        return f"https://{url[7:]}"
    return url


def _safe(row: dict) -> dict:
    cleaned = {}
    for key, value in row.items():
        normalized = str(key).lower().replace("-", "_")
        if normalized in SENSITIVE_KEYS:
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, dict):
            cleaned[key] = _safe(value)
        elif isinstance(value, list):
            cleaned[key] = [_safe(item) if isinstance(item, dict) else item for item in value]
        else:
            cleaned[key] = value
    return cleaned


def _record(dataset: str, platform: str, value: Any) -> dict:
    row = to_dict(value)
    runtime = current_runtime()
    base = {"platform": platform, "task_id": runtime.ctx.task_id, "raw": _safe(row)}
    if dataset == "content":
        remote_id = _first(row, "note_id", "video_id", "aweme_id", "content_id", "dynamic_id", "id", "aid", "bvid", "photo_id", "mid")
        return {
            **base, "remote_id": str(remote_id),
            "content_type": str(_first(row, "type", "video_type", "content_type")),
            "source_url": str(_first(row, "note_url", "video_url", "aweme_url", "content_url", "url")),
            "title": str(_first(row, "title")),
            "description": str(_first(row, "desc", "content", "content_text", "text")),
            "creator_remote_id": str(_first(row, "user_id", "sec_uid", "mid", "uid")),
            "creator_name": str(_first(row, "nickname", "user_nickname", "user_name", "name")),
            "cover_url": normalize_public_url(
                _first(row, "cover_url", "video_cover_url", "user_avatar", "pic"), platform
            ),
            "published_ts": _timestamp(_first(row, "create_time", "time", "created_time", "publish_time", "pub_ts")),
            "keyword": str(_first(row, "source_keyword", default=source_keyword_var.get() or runtime.ctx.keyword)),
            "metrics": {key: _int(row[key]) for key in (
                "liked_count", "comment_count", "comments_count", "shared_count", "share_count",
                "collected_count", "video_play_count", "viewd_count", "voteup_count",
                "video_favorite_count", "video_share_count", "video_coin_count", "video_danmaku",
                "total_replay_num", "play_count", "like_count",
            ) if row.get(key) not in (None, "")},
        }
    if dataset == "creator":
        remote_id = _first(row, "user_id", "sec_uid", "user_url_token", "url_token", "user_link", "mid", "uid")
        return {
            **base, "remote_id": str(remote_id),
            "name": str(_first(row, "nickname", "user_nickname", "user_name", "name")),
            "profile_url": str(_first(row, "profile_url", "user_link")),
            "avatar_url": normalize_public_url(_first(row, "avatar", "user_avatar", "face"), platform),
            "bio": str(_first(row, "desc", "sign", "user_signature")),
            "metrics": {key: _int(row[key]) for key in (
                "follows", "fans", "interaction", "videos_count", "total_fans", "total_liked",
                "anwser_count", "video_count", "question_count", "article_count", "column_count",
                "get_voteup_count", "follower_count", "following_count",
            ) if row.get(key) not in (None, "")},
        }
    remote_id = _first(row, "comment_id", "id", "rpid")
    return {
        **base, "remote_id": str(remote_id),
        "content_remote_id": str(_first(row, "note_id", "video_id", "aweme_id", "content_id", "oid")),
        "parent_remote_id": str(_first(row, "parent_comment_id", "root_comment_id", "root")),
        "creator_remote_id": str(_first(row, "user_id", "sec_uid", "user_link", "mid", "uid")),
        "creator_name": str(_first(row, "nickname", "user_nickname", "member_name")),
        "text": str(_first(row, "content", "text", "message")),
        "like_count": _int(_first(row, "like_count", "comment_like_count", "like")),
        "sub_comment_count": _int(_first(row, "sub_comment_count", "rcount")),
        "published_ts": _timestamp(_first(row, "create_time", "publish_time", "ctime")),
        "ip_location": str(_first(row, "ip_location")),
    }


def _save(dataset: str, platform: str, value: Any) -> bool:
    runtime = current_runtime()
    if dataset == "content" and runtime.counts.get(dataset, 0) >= runtime.ctx.max_items:
        return False
    record = _record(dataset, platform, value)
    if not record.get("remote_id"):
        return False
    method = getattr(runtime.repository, f"upsert_{dataset}")
    saved = method(record)
    if saved:
        runtime.saved += 1
        runtime.counts[dataset] = runtime.counts.get(dataset, 0) + 1
    return saved


async def save_content(platform: str, value: Any) -> bool:
    return _save("content", platform, value)


async def save_creator(platform: str, value: Any) -> bool:
    return _save("creator", platform, value)


async def save_comments(platform: str, values: Iterable[Any]) -> int:
    return sum(1 for value in values if _save("comment", platform, value))


def _media_saved(saved: bool) -> bool:
    if saved:
        runtime = current_runtime()
        runtime.saved += 1
        runtime.counts["media"] = runtime.counts.get("media", 0) + 1
    return saved


async def save_remote_media(
    platform: str,
    remote_id: str,
    *,
    content_remote_id: str,
    media_type: str,
    remote_url: str,
    raw: dict | None = None,
) -> bool:
    """Register a remote media asset even when the user did not request a download."""
    runtime = current_runtime()
    saved = runtime.repository.upsert_media({
        "platform": platform,
        "remote_id": str(remote_id),
        "task_id": runtime.ctx.task_id,
        "content_remote_id": str(content_remote_id),
        "media_type": media_type,
        "remote_url": normalize_public_url(remote_url, platform),
        "raw": raw or {},
    })
    return _media_saved(saved)


async def save_media(
    platform: str,
    remote_id: str,
    content: bytes,
    extension: str,
    *,
    content_remote_id: str = "",
    remote_url: str = "",
    media_type: str = "",
    raw: dict | None = None,
) -> bool:
    runtime = current_runtime()
    media_dir = Path(runtime.ctx.output_dir) / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r'[^0-9A-Za-z._-]+', "_", str(remote_id)).strip("._") or "media"
    suffix = extension.lstrip(".").lower() or "bin"
    path = media_dir / f"{safe_id}.{suffix}"
    from common.media_file import save_chunks
    save_chunks(path, (content,))
    saved = runtime.repository.upsert_media({
        "platform": platform, "remote_id": str(remote_id), "task_id": runtime.ctx.task_id,
        "content_remote_id": str(content_remote_id or remote_id),
        "media_type": media_type or suffix,
        "remote_url": normalize_public_url(remote_url, platform),
        "local_path": str(path), "raw": raw or {},
    })
    return _media_saved(saved)
