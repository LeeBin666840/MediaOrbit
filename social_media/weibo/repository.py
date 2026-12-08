import html
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

from common.crawler_context import source_keyword_var
from common.platform_repository import (
    save_comments,
    save_content,
    save_creator as _save_creator,
    save_media,
    save_remote_media,
)


def strip_html(value: Any) -> str:
    text = re.sub(r"<[^>]+>", "", str(value or ""))
    return html.unescape(text).strip()


def parse_weibo_timestamp(value: Any) -> int:
    """Parse the English RFC-like timestamp returned by m.weibo.cn."""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    try:
        parsed = parsedate_to_datetime(text)
        if parsed is not None:
            return int(parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(text, fmt).timestamp())
        except ValueError:
            continue
    return 0


def _first_media_url(media_info: dict) -> str:
    for key in (
        "mp4_720p_mp4", "mp4_hd_mp4", "mp4_hd_url", "hevc_mp4_hd",
        "mp4_sd_url", "mp4_ld_mp4", "stream_url_hd", "stream_url",
    ):
        if media_info.get(key):
            return str(media_info[key])
    return ""


def extract_weibo_media(mblog: dict, relation: str = "original") -> list[dict]:
    """Return normalized image/video/Live Photo assets from a mobile Weibo payload."""
    note_id = str(mblog.get("id") or mblog.get("mid") or "")
    assets: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def append(kind: str, url: Any, index: int) -> None:
        url_text = str(url or "").strip()
        marker = (kind, url_text)
        if not url_text or marker in seen:
            return
        seen.add(marker)
        assets.append({
            "remote_id": f"{note_id}_{relation}_{kind}_{index}",
            "content_remote_id": note_id,
            "media_type": kind,
            "remote_url": url_text,
            "raw": {"relation": relation, "index": index},
        })

    for index, pic in enumerate(mblog.get("pics") or [], start=1):
        if not isinstance(pic, dict):
            continue
        pic_type = str(pic.get("type") or "image").lower()
        if pic_type == "video":
            append("video", pic.get("videoSrc"), index)
            continue
        large = pic.get("large") if isinstance(pic.get("large"), dict) else {}
        append("image", large.get("url") or pic.get("url"), index)
        if pic_type == "livephoto":
            append("live_photo", pic.get("videoSrc"), index)

    page_info = mblog.get("page_info") if isinstance(mblog.get("page_info"), dict) else {}
    if page_info.get("type") == "video" and not any(row[0] == "video" for row in seen):
        media_info = page_info.get("urls") or page_info.get("media_info") or {}
        if isinstance(media_info, dict):
            append("video", _first_media_url(media_info), 1)
    return assets


def normalize_weibo_note(note_item: dict) -> dict:
    mblog = note_item.get("mblog") or note_item
    user = mblog.get("user") or {}
    note_id = str(mblog.get("id") or mblog.get("mid") or "")
    media = extract_weibo_media(mblog)
    retweeted = mblog.get("retweeted_status") if isinstance(mblog.get("retweeted_status"), dict) else {}
    text = strip_html(mblog.get("text") or mblog.get("text_raw"))
    page_info = mblog.get("page_info") if isinstance(mblog.get("page_info"), dict) else {}
    page_pic = page_info.get("page_pic") if isinstance(page_info.get("page_pic"), dict) else {}
    cover_url = next((item["remote_url"] for item in media if item["media_type"] == "image"), "")
    cover_url = cover_url or str(page_pic.get("url") or "")
    return {
        "note_id": note_id,
        "content_type": "repost" if retweeted else "post",
        "title": text[:80],
        "content": text,
        "create_time": parse_weibo_timestamp(mblog.get("created_at")),
        "liked_count": mblog.get("attitudes_count", 0),
        "comments_count": mblog.get("comments_count", 0),
        "shared_count": mblog.get("reposts_count", 0),
        "note_url": f"https://m.weibo.cn/detail/{note_id}",
        "cover_url": cover_url,
        "ip_location": (mblog.get("region_name") or "").replace("发布于 ", ""),
        "user_id": str(user.get("id") or ""),
        "nickname": user.get("screen_name", ""),
        "profile_url": user.get("profile_url", ""),
        "avatar": user.get("profile_image_url", ""),
        "source_keyword": source_keyword_var.get(),
        "bid": str(mblog.get("bid") or ""),
        "source_device": strip_html(mblog.get("source")),
        "topics": re.findall(r"#([^#]+)#", text),
        "mentions": re.findall(r"@([\w\-\u4e00-\u9fff]+)", text),
        "is_repost": bool(retweeted),
        "retweet_id": str(retweeted.get("id") or ""),
        "retweet": {
            "id": str(retweeted.get("id") or ""),
            "text": strip_html(retweeted.get("text") or retweeted.get("text_raw")),
            "user_id": str((retweeted.get("user") or {}).get("id") or ""),
            "nickname": (retweeted.get("user") or {}).get("screen_name", ""),
        } if retweeted else {},
        "media": media,
    }


async def update_weibo_note(note_item):
    if not note_item:
        return False
    return await save_content("weibo", normalize_weibo_note(note_item))


async def batch_update_weibo_notes(notes):
    for note in notes or []: await update_weibo_note(note)


async def batch_update_weibo_note_comments(note_id, comments):
    records = []
    for item in comments or []:
        user = item.get("user") or {}
        records.append({
            "comment_id": str(item.get("id") or ""),
            "create_time": parse_weibo_timestamp(item.get("created_at")),
            "note_id": note_id, "content": strip_html(item.get("text")),
            "sub_comment_count": item.get("total_number", 0), "comment_like_count": item.get("like_count", 0),
            "ip_location": (item.get("source") or "").replace("来自", ""),
            "parent_comment_id": item.get("rootid", ""), "user_id": str(user.get("id") or ""),
            "nickname": user.get("screen_name", ""),
        })
    return await save_comments("weibo", records)


async def save_creator(user_id, user_info):
    return await _save_creator("weibo", {
        "user_id": user_id, "nickname": user_info.get("screen_name"), "avatar": user_info.get("avatar_hd"),
        "desc": user_info.get("description"), "follows": user_info.get("follow_count", 0),
        "fans": user_info.get("followers_count", 0),
    })


async def update_weibo_note_image(pid, content, extension_file_name):
    return await save_media("weibo", str(pid), content, extension_file_name)


async def store_weibo_media(asset: dict, content: bytes | None = None, extension: str = "") -> bool:
    if content is None:
        return await save_remote_media("weibo", **asset)
    return await save_media(
        "weibo", asset["remote_id"], content, extension,
        content_remote_id=asset["content_remote_id"],
        remote_url=asset["remote_url"], media_type=asset["media_type"], raw=asset.get("raw"),
    )
