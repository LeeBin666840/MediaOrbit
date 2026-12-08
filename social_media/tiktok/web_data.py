"""TikTok public web data captured through the project's logged-in browser.

The implementation deliberately reuses requests made by TikTok's own page. It
does not bundle third-party reverse-engineered signers, hard-coded account IDs,
or execute text extracted from HTML.
"""
from __future__ import annotations

import html
import json
import os
import re
import time
from typing import Any, Callable

from common.env import load_project_env
from core.content_repository import ContentRepository


load_project_env()


TIKTOK_ORIGIN = "https://www.tiktok.com"
VIDEO_ID_RE = re.compile(r"(?:/video/|(?:item_id|itemId)=)(\d{10,30})(?:\D|$)")


def _integer(value: Any) -> int:
    try:
        return max(0, int(float(value or 0)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _first_url(value: Any) -> str:
    if isinstance(value, str):
        return value if value.startswith(("https://", "http://", "//")) else ""
    if not isinstance(value, dict):
        return ""
    for key in ("urlList", "url_list", "UrlList"):
        urls = value.get(key)
        if isinstance(urls, list):
            for url in urls:
                if isinstance(url, str) and url.startswith(("https://", "http://", "//")):
                    return url
    url = value.get("url")
    return url if isinstance(url, str) else ""


def extract_video_id(value: str) -> str:
    raw = str(value or "").strip()
    if re.fullmatch(r"\d{10,30}", raw):
        return raw
    match = VIDEO_ID_RE.search(raw)
    if not match:
        raise ValueError("未能解析 TikTok 视频 ID；请填写 /video/<ID> 链接或纯视频 ID")
    return match.group(1)


def normalize_post(item: dict[str, Any], *, task_id: str, keyword: str) -> tuple[dict, dict]:
    video_id = str(item.get("id") or (item.get("video") or {}).get("id") or "")
    if not video_id:
        raise ValueError("TikTok 视频数据缺少 ID")
    author = item.get("author") or {}
    stats = item.get("stats") or item.get("statistics") or {}
    video = item.get("video") or {}
    username = str(author.get("uniqueId") or author.get("unique_id") or "")
    creator_id = str(author.get("secUid") or author.get("sec_uid") or author.get("id") or "")
    source_url = f"{TIKTOK_ORIGIN}/@{username}/video/{video_id}" if username else f"{TIKTOK_ORIGIN}/video/{video_id}"
    content = {
        "platform": "tiktok", "remote_id": video_id, "task_id": task_id,
        "content_type": "video", "source_url": source_url,
        "title": str(item.get("desc") or ""), "description": str(item.get("desc") or ""),
        "creator_remote_id": creator_id, "creator_name": str(author.get("nickname") or username),
        "cover_url": _first_url(video.get("cover") or video.get("originCover") or video.get("dynamicCover")),
        "published_ts": _integer(item.get("createTime") or item.get("create_time")),
        "keyword": keyword,
        "metrics": {
            "play_count": _integer(stats.get("playCount") or stats.get("play_count")),
            "like_count": _integer(stats.get("diggCount") or stats.get("digg_count")),
            "comment_count": _integer(stats.get("commentCount") or stats.get("comment_count")),
            "share_count": _integer(stats.get("shareCount") or stats.get("share_count")),
        },
        "raw": item,
    }
    creator = normalize_creator(author, stats=item.get("authorStats") or {}, task_id=task_id)
    return content, creator


def normalize_creator(user: dict[str, Any], *, stats: dict[str, Any] | None = None,
                      task_id: str) -> dict:
    stats = stats or {}
    creator_id = str(user.get("secUid") or user.get("sec_uid") or user.get("id") or "")
    username = str(user.get("uniqueId") or user.get("unique_id") or "")
    if not creator_id and not username:
        return {}
    return {
        "platform": "tiktok", "remote_id": creator_id or username, "task_id": task_id,
        "name": str(user.get("nickname") or username),
        "profile_url": f"{TIKTOK_ORIGIN}/@{username}" if username else "",
        "avatar_url": _first_url(user.get("avatarLarger") or user.get("avatarMedium") or user.get("avatarThumb")),
        "bio": str(user.get("signature") or ""),
        "metrics": {
            "follower_count": _integer(stats.get("followerCount") or stats.get("follower_count")),
            "following_count": _integer(stats.get("followingCount") or stats.get("following_count")),
            "video_count": _integer(stats.get("videoCount") or stats.get("video_count")),
            "heart_count": _integer(stats.get("heartCount") or stats.get("heart_count")),
        },
        "raw": {"user": user, "stats": stats},
    }


def extract_profile_from_html(source: str) -> tuple[dict, dict]:
    """Safely parse current/legacy TikTok hydration JSON, never ``eval`` it."""
    for script_id in ("__UNIVERSAL_DATA_FOR_REHYDRATION__", "SIGI_STATE"):
        pattern = rf'<script[^>]+id=["\']{re.escape(script_id)}["\'][^>]*>(.*?)</script>'
        match = re.search(pattern, source or "", re.I | re.S)
        if not match:
            continue
        try:
            payload = json.loads(html.unescape(match.group(1)).strip())
        except (json.JSONDecodeError, TypeError):
            continue
        if script_id == "__UNIVERSAL_DATA_FOR_REHYDRATION__":
            scope = payload.get("__DEFAULT_SCOPE__", {}) if isinstance(payload, dict) else {}
            detail = scope.get("webapp.user-detail", {}) if isinstance(scope, dict) else {}
            info = detail.get("userInfo", detail) if isinstance(detail, dict) else {}
            user = info.get("user", {}) if isinstance(info, dict) else {}
            stats = info.get("stats", {}) if isinstance(info, dict) else {}
            if isinstance(user, dict) and user:
                return user, stats if isinstance(stats, dict) else {}
        elif isinstance(payload, dict):
            module = payload.get("UserModule", {})
            users = module.get("users", {}) if isinstance(module, dict) else {}
            stats_map = module.get("stats", {}) if isinstance(module, dict) else {}
            if isinstance(users, dict) and users:
                key, user = next(iter(users.items()))
                stats = stats_map.get(key, {}) if isinstance(stats_map, dict) else {}
                if isinstance(user, dict):
                    return user, stats if isinstance(stats, dict) else {}
    return {}, {}


def normalize_comment(item: dict[str, Any], *, video_id: str, task_id: str) -> dict:
    user = item.get("user") or {}
    return {
        "platform": "tiktok", "remote_id": str(item.get("cid") or item.get("id") or ""),
        "task_id": task_id, "content_remote_id": video_id, "parent_remote_id": "",
        "creator_remote_id": str(user.get("secUid") or user.get("sec_uid") or user.get("uid") or ""),
        "creator_name": str(user.get("nickname") or user.get("uniqueId") or ""),
        "text": str(item.get("text") or ""),
        "like_count": _integer(item.get("diggCount") or item.get("digg_count")),
        "sub_comment_count": _integer(item.get("replyCommentTotal") or item.get("reply_comment_total")),
        "published_ts": _integer(item.get("createTime") or item.get("create_time")),
        "ip_location": str(item.get("ipLabel") or item.get("ip_label") or ""), "raw": item,
    }


def _packet_json(packet: Any) -> dict:
    try:
        body = packet.response.body
        if isinstance(body, (bytes, bytearray)):
            body = body.decode("utf-8", "replace")
        if isinstance(body, str):
            body = json.loads(body)
        return body if isinstance(body, dict) else {}
    except (AttributeError, UnicodeError, json.JSONDecodeError, TypeError):
        return {}


def collect_video_comments(dp: Any, value: str, *, task_id: str, max_items: int,
                           emit_log: Callable[[str, str], None],
                           repository: ContentRepository | None = None) -> int:
    """Collect first-level public comments emitted by the real TikTok page."""
    video_id = extract_video_id(value)
    target = value if str(value).startswith(("http://", "https://")) else f"{TIKTOK_ORIGIN}/@_/video/{video_id}"
    repo = repository or ContentRepository()
    from social_media.tiktok.browser_api import check_page_access, TikTokBrowserAPIError

    # 评论任务不写空白作品占位，避免失败时报告“内容入库”，或覆盖已有标题。
    try:
        dp.listen.stop()
    except Exception:
        pass
    dp.listen.start(["/api/comment/list/"])
    seen: set[str] = set()
    saved = 0
    empty_rounds = 0
    received_page = False

    def save_page(data: dict) -> int:
        nonlocal saved, received_page
        added = 0
        if data.get('status_code') not in (None, 0, '0'):
            raise TikTokBrowserAPIError('TikTok 评论接口返回业务错误，未将其视作零评论')
        if not isinstance(data.get('comments'), list):
            return 0
        received_page = True
        comments = data.get("comments") or []
        for item in comments if isinstance(comments, list) else []:
            if saved >= max_items or not isinstance(item, dict):
                break
            record = normalize_comment(item, video_id=video_id, task_id=task_id)
            comment_id = record["remote_id"]
            if not comment_id or comment_id in seen:
                continue
            seen.add(comment_id)
            if repo.upsert_comment(record):
                saved += 1
                added += 1
        return added

    emit_log("INFO", f"[tiktok] 打开视频 {video_id}，通过浏览器登录态读取公开评论")
    try:
        dp.get(target, retry=0, timeout=25)
        time.sleep(3)
        check_page_access(dp)
        while saved < max(1, int(max_items)) and empty_rounds < 3:
            try:
                dp.run_js("window.scrollBy(0, Math.max(900, window.innerHeight));")
            except Exception:
                pass
            packet = dp.listen.wait(timeout=7)
            data = _packet_json(packet)
            added = save_page(data)
            emit_log("INFO", f"[tiktok] 评论采集进度 {saved}/{max_items}")
            if data.get("hasMore", data.get("has_more")) in (False, 0, "0"):
                break
            empty_rounds = 0 if added else empty_rounds + 1
            time.sleep(1)
    finally:
        try:
            dp.listen.stop()
        except Exception:
            pass
    js_fallback_enabled = os.getenv("TIKTOK_JS_HTTP_FALLBACK", "1").strip().lower() not in {
        "0", "false", "no", "off",
    }
    if saved == 0 and not received_page and js_fallback_enabled:
        check_page_access(dp)
        emit_log("INFO", "[tiktok] 浏览器未捕获评论包，尝试外置 JS X-Bogus HTTP 回退")
        try:
            from social_media.tiktok.js_http import iter_comment_pages

            for data in iter_comment_pages(
                dp, video_id, max_items=max_items, emit_log=emit_log,
            ):
                save_page(data)
                emit_log("INFO", f"[tiktok] JS HTTP 评论采集进度 {saved}/{max_items}")
                if saved >= max_items:
                    break
        except Exception as exc:
            emit_log("WARNING", f"[tiktok] JS HTTP 回退不可用：{type(exc).__name__}")
    if not received_page:
        raise TikTokBrowserAPIError(
            '未取得有效评论响应，不能判定为零评论；请确认采集专用浏览器可显示评论'
        )
    emit_log("INFO", f"[tiktok] 已写入一级评论 {saved} 条")
    return saved
