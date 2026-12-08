"""
social_media.channels.crawler
微信视频号 (channels.weixin.qq.com) 作品、评论与媒体采集引擎。

支持三种采集模式：
1. creator：通过 DrissionPage 持久化登录态访问视频号助手作品列表页，监听
   `mmfinderassistant-bin/post/post_list` 响应包，自动翻页提取作品元数据、互动数据、封面与视频直链，
   下载落盘并写入统一 SQLite 内容仓库（ContentRepository）。
2. detail：按作品 ID 或关键词监听 `post/post_list` 与 `comment/comment_list` 接口，采集指定作品与评论。
3. search：按关键词过滤/采集视频号列表与搜索响应流中的匹配作品。
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import requests
from loguru import logger

from common.paths import BROWSER_DATA_ROOT
from core.content_repository import ContentRepository


CHANNELS_HOME_URL = "https://channels.weixin.qq.com/platform"
CHANNELS_POST_LIST_URL = "https://channels.weixin.qq.com/platform/post/list"
CHANNELS_COMMENT_URL = "https://channels.weixin.qq.com/platform/comment"


def _safe_filename(text: str, max_len: int = 48) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\r\n]+', "_", str(text or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned[:max_len] or f"channels_{int(time.time())}"


def load_channels_cookie_string() -> str:
    for key in ("CHANNELS_COOKIE", "WECHAT_CHANNELS_COOKIE"):
        val = os.getenv(key, "").strip()
        if val and "=" in val:
            return val
    cookie_file = BROWSER_DATA_ROOT / "channels" / "cookie.txt"
    if cookie_file.is_file():
        text = cookie_file.read_text(encoding="utf-8", errors="ignore").strip()
        if text and "=" in text:
            return text.splitlines()[0].strip()
    return ""


def apply_configured_cookies(dp: Any, emit_log: Callable[[str, str], None]) -> None:
    raw = load_channels_cookie_string()
    if not raw:
        raise FileNotFoundError(
            "未找到微信视频号 Cookie：请在页面右上角点击「🔑 补登 / Cookie」粘贴，"
            "或保存到 output/.browser_data/channels/cookie.txt"
        )
    dp.get("https://channels.weixin.qq.com/")
    cookies = []
    for pair in raw.split(";"):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k, v = k.strip(), v.strip()
        if k:
            cookies.append({"name": k, "value": v, "domain": ".weixin.qq.com", "path": "/"})
    if cookies:
        dp.set.cookies(cookies)
        emit_log("INFO", f"[视频号] 已注入 {len(cookies)} 项本地配置 Cookie")


def extract_post_record(item: dict[str, Any], task_id: str, keyword: str) -> dict[str, Any]:
    """将视频号助手 post_list / feed JSON 条目归一化为统一 ContentRepository 结构。"""
    desc_obj = item.get("desc") if isinstance(item.get("desc"), dict) else {}
    media_list = desc_obj.get("media") if isinstance(desc_obj.get("media"), list) else []
    first_media = media_list[0] if media_list and isinstance(media_list[0], dict) else {}

    object_id = str(item.get("objectId") or item.get("exportId") or item.get("id") or "")
    title = str(
        desc_obj.get("description")
        or item.get("description")
        or item.get("title")
        or f"视频号作品_{object_id[:10]}"
    ).strip()
    cover_url = str(
        first_media.get("thumbUrl")
        or first_media.get("coverUrl")
        or first_media.get("fullThumbUrl")
        or item.get("coverUrl")
        or ""
    )
    video_url = str(
        first_media.get("url")
        or first_media.get("fullUrl")
        or item.get("videoUrl")
        or ""
    )
    media_type = int(first_media.get("mediaType") or 4)
    content_type = "image" if media_type == 2 else "video"
    creator_name = str(
        item.get("nickname")
        or item.get("authorName")
        or (item.get("contact") or {}).get("nickname")
        or "微信视频号作者"
    )
    published_ts = int(item.get("createTime") or item.get("publishTime") or 0)

    metrics = {
        "plays": int(item.get("readCount") or item.get("playCount") or 0),
        "likes": int(item.get("likeCount") or 0),
        "comments": int(item.get("commentCount") or 0),
        "shares": int(item.get("forwardCount") or 0),
        "favorites": int(item.get("favCount") or 0),
        "duration_ms": int(first_media.get("videoPlayLen") or 0) * 1000,
    }

    return {
        "platform": "channels",
        "remote_id": object_id,
        "task_id": task_id,
        "keyword": keyword,
        "content_type": content_type,
        "title": title[:200],
        "description": title,
        "source_url": f"https://channels.weixin.qq.com/platform/post/list?objectId={object_id}" if object_id else CHANNELS_POST_LIST_URL,
        "cover_url": cover_url,
        "video_url": video_url,
        "creator_name": creator_name,
        "published_ts": published_ts,
        "metrics": metrics,
        "raw": item,
    }


def extract_comment_record(item: dict[str, Any], task_id: str, content_remote_id: str) -> dict[str, Any]:
    cid = str(item.get("commentId") or item.get("id") or "")
    return {
        "platform": "channels",
        "remote_id": cid,
        "task_id": task_id,
        "content_remote_id": str(item.get("objectId") or content_remote_id or ""),
        "creator_name": str(item.get("commentNickname") or item.get("nickname") or "微信用户"),
        "text": str(item.get("commentContent") or item.get("content") or ""),
        "published_ts": int(item.get("commentCreatetime") or item.get("createTime") or 0),
        "metrics": {"likes": int(item.get("commentLikeCount") or item.get("likeCount") or 0)},
        "raw": item,
    }


def parse_channels_payload(body: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从视频号 JSON 响应中提取 (posts, comments)。"""
    if not isinstance(body, dict):
        return [], []
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    posts: list[dict[str, Any]] = []
    comments: list[dict[str, Any]] = []
    for key in ("list", "objectList", "feedList", "items"):
        val = data.get(key)
        if isinstance(val, list) and val:
            first = val[0]
            if isinstance(first, dict) and ("commentContent" in first or "commentId" in first):
                comments.extend(x for x in val if isinstance(x, dict))
            elif isinstance(first, dict) and ("objectId" in first or "desc" in first or "exportId" in first):
                posts.extend(x for x in val if isinstance(x, dict))
    if isinstance(data.get("commentList"), list):
        comments.extend(x for x in data["commentList"] if isinstance(x, dict))
    return posts, comments


def _download_media_file(url: str, output_dir: str, stem: str, ext: str, emit_log: Callable[[str, str], None]) -> str:
    if not url or not url.startswith(("http://", "https://")):
        return ""
    os.makedirs(output_dir, exist_ok=True)
    target = Path(output_dir) / f"{stem}.{ext}"
    if target.is_file() and target.stat().st_size > 1024:
        return str(target)
    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                "Referer": "https://channels.weixin.qq.com/",
            },
            timeout=25,
            stream=True,
        )
        if resp.status_code == 200:
            with target.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
            if target.stat().st_size > 512:
                return str(target)
    except Exception as exc:
        emit_log("WARNING", f"[视频号] 媒体下载跳过 ({stem}): {exc}")
    return ""


def _wait_for_channels_login(dp: Any, emit_log: Callable[[str, str], None], timeout: int = 120) -> bool:
    deadline = time.time() + timeout
    notified = False
    while time.time() < deadline:
        cur = str(getattr(dp, "url", "") or "")
        if "channels.weixin.qq.com/platform" in cur and "login" not in cur:
            return True
        if not notified:
            emit_log("WARNING", "[视频号] 检测到未登录，请在弹出的浏览器窗口中使用微信扫码登录视频号助手（等待 120 秒）...")
            notified = True
        time.sleep(2)
    return False


def run_channels_scraper(
    dp: Any,
    *,
    mode: str,
    target: str,
    output_dir: str,
    task_id: str,
    max_items: int = 30,
    include_comments: bool = False,
    emit_log: Callable[[str, str], None] | None = None,
) -> int:
    emit = emit_log or (lambda lvl, msg: logger.info(f"[{lvl}] {msg}"))
    repo = ContentRepository()
    os.makedirs(output_dir, exist_ok=True)

    listen_targets = [
        "mmfinderassistant-bin/post/post_list",
        "mmfinderassistant-bin/comment/comment_list",
        "mmfinderassistant-bin/helper/helper_search",
    ]
    dp.listen.start(listen_targets)

    dest_url = target if target.startswith(("http://", "https://")) else (
        CHANNELS_COMMENT_URL if mode == "detail" and include_comments else CHANNELS_POST_LIST_URL
    )
    emit("INFO", f"[视频号] 正在打开 {dest_url} (模式: {mode}, 上限: {max_items})")
    dp.get(dest_url)
    time.sleep(2.5)

    if not _wait_for_channels_login(dp, emit, timeout=120):
        raise RuntimeError("微信视频号登录超时，请先通过右上角「🔑 补登 / Cookie」完成微信扫码登录")

    if "post/list" not in str(dp.url or "") and mode in {"creator", "search"}:
        dp.get(CHANNELS_POST_LIST_URL)
        time.sleep(2)

    seen_posts: set[str] = set()
    seen_comments: set[str] = set()
    saved_count = 0
    kw_filter = target.strip().lower() if mode == "search" and not target.startswith("http") else ""
    target_id_filter = target.strip() if mode == "detail" and target.strip().isdigit() else ""

    idle_rounds = 0
    max_rounds = max(6, min(30, (max_items // 5) + 4))

    for round_idx in range(max_rounds):
        if saved_count >= max_items:
            break
        got_packet = False
        for packet in dp.listen.steps(timeout=4):
            got_packet = True
            body = getattr(getattr(packet, "response", None), "body", None)
            posts, comments = parse_channels_payload(body)

            for raw_post in posts:
                if saved_count >= max_items:
                    break
                rec = extract_post_record(raw_post, task_id=task_id, keyword=target)
                oid = rec["remote_id"]
                if not oid or oid in seen_posts:
                    continue
                if kw_filter and kw_filter not in (rec["title"] + " " + rec["creator_name"]).lower():
                    continue
                if target_id_filter and target_id_filter not in oid:
                    continue
                seen_posts.add(oid)

                stem = f"{saved_count + 1:03d}_{_safe_filename(rec['title'], 32)}_{oid[-8:]}"
                local_path = ""
                if rec.get("video_url"):
                    local_path = _download_media_file(rec["video_url"], output_dir, stem, "mp4", emit)
                elif rec.get("cover_url"):
                    local_path = _download_media_file(rec["cover_url"], output_dir, stem, "jpg", emit)

                repo.upsert_content({
                    "platform": "channels",
                    "remote_id": oid,
                    "task_id": task_id,
                    "keyword": target,
                    "content_type": rec["content_type"],
                    "title": rec["title"],
                    "description": rec["description"],
                    "source_url": rec["source_url"],
                    "cover_url": rec["cover_url"],
                    "creator_name": rec["creator_name"],
                    "published_ts": rec["published_ts"],
                    "metrics": rec["metrics"],
                })
                if local_path or rec.get("video_url") or rec.get("cover_url"):
                    repo.upsert_media({
                        "platform": "channels",
                        "remote_id": f"{oid}_media",
                        "task_id": task_id,
                        "content_remote_id": oid,
                        "media_type": rec["content_type"],
                        "remote_url": rec.get("video_url") or rec.get("cover_url") or "",
                        "local_path": local_path,
                    })
                saved_count += 1
                emit("INFO", f"[视频号] 已采集 ({saved_count}/{max_items}): {rec['title'][:36]}")

            if include_comments or mode == "detail":
                for raw_cmt in comments:
                    cmt = extract_comment_record(raw_cmt, task_id=task_id, content_remote_id=target_id_filter)
                    cid = cmt["remote_id"]
                    if not cid or cid in seen_comments:
                        continue
                    seen_comments.add(cid)
                    repo.upsert_comment(cmt)

        if not got_packet:
            idle_rounds += 1
            if idle_rounds >= 3:
                break
        else:
            idle_rounds = 0

        # 尝试点击「下一页」或滚动页面触发新批次请求
        try:
            next_btn = dp.ele('css:.weui-desktop-pagination__nav .weui-desktop-btn_mini:last-child', timeout=1)
            if next_btn and "disabled" not in str(next_btn.attr("class") or ""):
                next_btn.click()
            else:
                dp.run_js("window.scrollBy(0, 900);")
        except Exception:
            try:
                dp.run_js("window.scrollBy(0, 900);")
            except Exception:
                pass
        time.sleep(2)

    dp.listen.stop()
    emit("INFO", f"[视频号] 采集任务完成，共入库作品 {saved_count} 条，评论 {len(seen_comments)} 条")
    return saved_count + len(seen_comments)
