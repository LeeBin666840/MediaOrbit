"""安全验证 TikTok 页面实时签名作品接口。

本脚本不保存 Cookie、不重放抓包签名，也不会输出动态签名值。Cookie 从
``output/.browser_data/tiktok/cookie.txt`` 或 ``TIKTOK_COOKIE`` 读取。
"""

from __future__ import annotations

import argparse
import html
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from prettytable import PrettyTable


PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.indexing import get_browser
from social_media.tiktok.auth import apply_configured_cookies
from social_media.tiktok.browser_api import get_post_page


def _first_url(value: Any) -> str:
    """从 TikTok 的字符串或 UrlList 地址对象中取出第一个 URL。"""
    if isinstance(value, str):
        url = value
    elif isinstance(value, dict):
        url = ""
        for key in ("urlList", "url_list", "UrlList"):
            urls = value.get(key)
            if isinstance(urls, list) and urls:
                url = str(urls[0])
                break
        if not url:
            url = str(value.get("url") or value.get("uri") or "")
    else:
        return ""
    return html.unescape(url.replace(r"\u0026", "&").replace(r"\/", "/"))


def _integer(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _best_video_url(item: dict[str, Any]) -> str:
    """优先返回 bitrateInfo 中分辨率和码率最高的公开视频地址。"""
    video = item.get("video") or {}
    if not isinstance(video, dict):
        return ""

    candidates: list[tuple[tuple[int, int, int], str]] = []
    variants = video.get("bitrateInfo") or video.get("bitrate_info") or []
    if isinstance(variants, list):
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            address = (
                variant.get("PlayAddr")
                or variant.get("playAddr")
                or variant.get("play_addr")
            )
            url = _first_url(address)
            if not url:
                continue
            address = address if isinstance(address, dict) else {}
            width = _integer(
                variant.get("Width") or variant.get("width")
                or address.get("Width") or address.get("width")
            )
            height = _integer(
                variant.get("Height") or variant.get("height")
                or address.get("Height") or address.get("height")
            )
            bitrate = _integer(variant.get("Bitrate") or variant.get("bitrate"))
            data_size = _integer(address.get("DataSize") or address.get("dataSize"))
            candidates.append(((width * height, bitrate, data_size), url))

    if candidates:
        return max(candidates, key=lambda candidate: candidate[0])[1]
    return _first_url(video.get("playAddr") or video.get("play_addr")) or _first_url(
        video.get("downloadAddr") or video.get("download_addr")
    )


def _format_time(value: Any) -> str:
    timestamp = _integer(value)
    if not timestamp:
        return "-"
    try:
        return datetime.fromtimestamp(timestamp).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "-"


def _display_author(item: dict[str, Any], fallback: str) -> str:
    author = item.get("author") or {}
    if not isinstance(author, dict):
        return fallback
    unique_id = str(author.get("uniqueId") or author.get("unique_id") or fallback)
    nickname = str(author.get("nickname") or "").strip()
    return f"{nickname} (@{unique_id})" if nickname else f"@{unique_id}"


def _print_results(items: list[dict[str, Any]], fallback_username: str) -> None:
    table = PrettyTable()
    table.field_names = [
        "序号", "作品 ID", "作者", "发布时间", "播放", "点赞", "评论", "分享", "文案",
    ]
    table.align = "l"
    for field in ("序号", "播放", "点赞", "评论", "分享"):
        table.align[field] = "r"
    table.max_width["作者"] = 28
    table.max_width["文案"] = 50

    for index, item in enumerate(items, 1):
        stats = item.get("stats") or {}
        if not isinstance(stats, dict):
            stats = {}
        description = " ".join(str(item.get("desc") or "").split()) or "-"
        table.add_row([
            index,
            item.get("id") or "-",
            _display_author(item, fallback_username),
            _format_time(item.get("createTime") or item.get("create_time")),
            _integer(stats.get("playCount") or stats.get("play_count")),
            _integer(stats.get("diggCount") or stats.get("digg_count")),
            _integer(stats.get("commentCount") or stats.get("comment_count")),
            _integer(stats.get("shareCount") or stats.get("share_count")),
            description,
        ])
    print(table)

    print("\n作品与视频 URL（完整地址，可直接复制）：")
    for index, item in enumerate(items, 1):
        author = item.get("author") or {}
        unique_id = (
            author.get("uniqueId") or author.get("unique_id") or fallback_username
            if isinstance(author, dict) else fallback_username
        )
        item_id = str(item.get("id") or "")
        page_url = (
            f"https://www.tiktok.com/@{unique_id}/video/{item_id}"
            if item_id else "-"
        )
        print(f"\n[{index}] 作品 ID: {item_id or '-'}")
        print(f"作品页: {page_url}")
        print(f"视频 URL: {_best_video_url(item) or '接口未返回可用地址'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="验证 TikTok 页面实时签名作品接口")
    parser.add_argument(
        "url", nargs="?", default="https://www.tiktok.com/@mrbeast",
        help="TikTok 作者主页 URL",
    )
    parser.add_argument("--count", type=int, default=16, help="输出数量（1-35）")
    args = parser.parse_args()
    if not 1 <= args.count <= 35:
        parser.error("--count 必须在 1 到 35 之间")
    match = re.search(r"@([\w.-]+)", args.url)
    if not match:
        parser.error("请提供包含 @username 的 TikTok 作者主页 URL")
    username = match.group(1)

    page = get_browser("tiktok_cookie")
    apply_configured_cookies(page, lambda level, message: print(f"[{level}] {message}"))
    page.get(args.url, retry=0, timeout=25)
    time.sleep(8)
    data = get_post_page(page, username=username, cursor="0", count=args.count)
    items = data.get("itemList") or data.get("item_list") or []
    print(
        f"HTTP 页面签名接口正常：作品 {len(items)} 条，"
        f"hasMore={data.get('hasMore', data.get('has_more'))}"
    )
    _print_results(items, username)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
