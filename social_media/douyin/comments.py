"""抖音网页版评论采集。

使用项目自带的纯 Python a_bogus 实现，不依赖 Visual_MediaCrawler。运行时登录信息
只从环境变量或本地忽略文件读取，不写入源码和统一数据库的 raw 字段。
"""

from __future__ import annotations

import os
import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import quote_plus, urlencode

import requests

from common.paths import PROJECT_ROOT, browser_data_dir
from core.content_repository import ContentRepository
from social_media.douyin.a_bogus import get_ab


UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 "
    "Safari/537.36 Edg/142.0.0.0"
)
DEFAULT_WEBID = "7614497065755166254"
DEFAULT_COOKIE_FILE = browser_data_dir("douyin") / "cookie.txt"
LEGACY_COOKIE_FILE = PROJECT_ROOT / "a_bogus" / "cookie.txt"


class DouyinCommentError(RuntimeError):
    pass


def extract_aweme_id(value: str) -> str:
    value = str(value or "").strip()
    # URL 只能从明确的视频路径或 modal_id 取值，不能从 search_id、时间戳等
    # 任意查询参数中猜数字；直播分享链接中经常包含 15 位搜索时间戳。
    match = (
        re.search(r"/(?:video|note)/(\d{15,25})(?:[/?#]|$)", value, re.I)
        or re.search(r"(?:^|[?&])modal_id=(\d{15,25})(?:[&#]|$)", value, re.I)
    )
    if match:
        return match.group(1)
    if re.fullmatch(r"\d{15,25}", value):
        return value
    raise ValueError(
        "未能解析抖音视频 ID；请填写 /video/<ID>、modal_id=<ID> 链接或纯视频 ID"
    )


def parse_cookie_string(cookie_string: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for item in (cookie_string or "").split(";"):
        if "=" not in item:
            continue
        key, value = item.strip().split("=", 1)
        if key:
            cookies[key] = value
    return cookies


def load_cookies(cookie_file: str | Path | None = None) -> tuple[dict[str, str], str]:
    """按环境变量、显式文件、统一 output 文件、旧文件的顺序读取登录信息。"""
    cookie_string = os.getenv("DOUYIN_COOKIE", "").strip()
    if cookie_string:
        cookies = parse_cookie_string(cookie_string)
        if cookies:
            return cookies, "DOUYIN_COOKIE 环境变量"

    configured = os.getenv("DOUYIN_COOKIE_FILE", "").strip()
    candidates = [Path(cookie_file)] if cookie_file else []
    if configured:
        candidates.append(Path(configured))
    candidates.extend((DEFAULT_COOKIE_FILE, LEGACY_COOKIE_FILE))
    for path in candidates:
        path = path if path.is_absolute() else PROJECT_ROOT / path
        if not path.is_file():
            continue
        cookies = parse_cookie_string(path.read_text(encoding="utf-8").strip())
        if cookies:
            return cookies, str(path)
    raise FileNotFoundError(
        "未找到抖音 Cookie。请设置 DOUYIN_COOKIE，或把 cookie.txt 放到 "
        f"{DEFAULT_COOKIE_FILE}"
    )


class DouyinWebCommentClient:
    def __init__(self, cookies: dict[str, str], *, timeout: float = 15,
                 request_delay: tuple[float, float] = (0.8, 1.5)):
        self.cookies = cookies
        self.timeout = timeout
        self.request_delay = request_delay
        self.session = requests.Session()
        # requests 在 Windows 会继承注册表中的系统代理；失效代理会让本可直连的请求报
        # ProxyError。默认显式直连，仅在 DOUYIN_PROXY 配置后使用代理。
        self.session.trust_env = False
        proxy = os.getenv("DOUYIN_PROXY", "").strip()
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})
        self.session.cookies.update(cookies)
        self.webid = cookies.get("s_v_web_id") or DEFAULT_WEBID

    def build_signed_url(self, path: str, biz_params: dict[str, Any]) -> str:
        params: dict[str, Any] = {
            "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
            "pc_client_type": "1", "version_code": "170400", "version_name": "17.4.0",
            "cookie_enabled": "true", "screen_width": "2134", "screen_height": "1200",
            "browser_language": "zh-CN", "browser_platform": "Win32", "browser_name": "Edge",
            "browser_version": "142.0.0.0", "browser_online": "true", "engine_name": "Blink",
            "engine_version": "142.0.0.0", "os_name": "Windows", "os_version": "10",
            "cpu_core_num": "20", "device_memory": "8", "platform": "PC",
            "downlink": "10", "effective_type": "4g", "round_trip_time": "0",
            "webid": self.webid,
        }
        params.update(biz_params)
        fp = self.cookies.get("s_v_web_id", "")
        params.update({"verifyFp": fp, "fp": fp, "msToken": ""})
        query = urlencode(params)
        signature = get_ab(query, UA)
        return f"https://www.douyin.com{path}?{query}&a_bogus={quote_plus(signature)}"

    def request_json(self, url: str, referer: str, retries: int = 3) -> dict[str, Any]:
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
            "referer": referer,
            "user-agent": UA,
        }
        last_error = ""
        for attempt in range(1, retries + 1):
            try:
                response = self.session.get(url, headers=headers, timeout=self.timeout)
                if response.status_code != 200:
                    last_error = f"HTTP {response.status_code}"
                else:
                    data = response.json()
                    status_code = int(data.get("status_code") or 0)
                    if status_code == 0:
                        return data
                    last_error = (
                        f"status_code={status_code}, "
                        f"status_msg={data.get('status_msg') or '目标平台拒绝请求'}"
                    )
            except requests.RequestException as exc:
                # requests 的异常字符串包含完整签名 URL，不写入日志。
                last_error = f"{type(exc).__name__}: 网络请求失败"
            except ValueError as exc:
                last_error = f"响应不是有效 JSON：{exc}"
            if attempt < retries:
                time.sleep(random.uniform(1.5, 3.0))
        raise DouyinCommentError(f"抖音评论接口请求失败：{last_error}")

    def fetch_comment_page(self, aweme_id: str, cursor: int) -> dict[str, Any]:
        url = self.build_signed_url("/aweme/v1/web/comment/list/", {
            "aweme_id": aweme_id, "cursor": str(cursor), "count": "20",
            "item_type": "0", "insert_ids": "", "whale_cut_token": "",
            "cut_version": "1", "rcFT": "",
        })
        return self.request_json(url, f"https://www.douyin.com/video/{aweme_id}")

    def fetch_reply_page(self, aweme_id: str, comment_id: str,
                         cursor: int) -> dict[str, Any]:
        url = self.build_signed_url("/aweme/v1/web/comment/list/reply/", {
            "item_id": aweme_id, "comment_id": comment_id, "cut_version": "1",
            "cursor": str(cursor), "count": "20", "item_type": "0",
        })
        return self.request_json(url, f"https://www.douyin.com/video/{aweme_id}")

    def pause(self) -> None:
        low, high = self.request_delay
        if high > 0:
            time.sleep(random.uniform(max(0, low), max(low, high)))


def _normalized_comment(item: dict[str, Any], *, aweme_id: str, task_id: str,
                        parent_id: str = "") -> dict[str, Any]:
    user = item.get("user") or {}
    return {
        "platform": "douyin",
        "remote_id": str(item.get("cid") or item.get("comment_id") or ""),
        "task_id": task_id,
        "content_remote_id": aweme_id,
        "parent_remote_id": parent_id,
        "creator_remote_id": str(user.get("sec_uid") or user.get("uid") or ""),
        "creator_name": str(user.get("nickname") or ""),
        "text": str(item.get("text") or ""),
        "like_count": int(item.get("digg_count") or 0),
        "sub_comment_count": int(item.get("reply_comment_total") or 0),
        "published_ts": int(item.get("create_time") or 0),
        "ip_location": str(item.get("ip_label") or ""),
        "raw": item,
    }


def iter_comments(client: DouyinWebCommentClient, aweme_id: str, *, task_id: str,
                  include_sub_comments: bool, max_items: int | None,
                  emit_log: Callable[[str, str], None]) -> Iterator[dict[str, Any]]:
    cursor = 0
    seen_cursors = {cursor}
    seen_comments = set()
    total = 0
    reached_limit = lambda: max_items is not None and total >= max_items
    while not reached_limit():
        data = client.fetch_comment_page(aweme_id, cursor)
        comments = data.get("comments") or []
        if not comments:
            break
        for item in comments:
            if reached_limit():
                break
            comment_id = str(item.get("cid") or "")
            if not comment_id or comment_id in seen_comments:
                continue
            seen_comments.add(comment_id)
            yield _normalized_comment(item, aweme_id=aweme_id, task_id=task_id)
            total += 1
            if include_sub_comments and comment_id and item.get("reply_comment_total"):
                reply_cursor = 0
                reply_cursors = {reply_cursor}
                while not reached_limit():
                    reply_data = client.fetch_reply_page(aweme_id, comment_id, reply_cursor)
                    replies = reply_data.get("comments") or []
                    if not replies:
                        break
                    for reply in replies:
                        if reached_limit():
                            break
                        reply_id = str(reply.get("cid") or reply.get("comment_id") or "")
                        if not reply_id or reply_id in seen_comments:
                            continue
                        seen_comments.add(reply_id)
                        yield _normalized_comment(
                            reply, aweme_id=aweme_id, task_id=task_id, parent_id=comment_id,
                        )
                        total += 1
                    if not reply_data.get("has_more"):
                        break
                    next_cursor = int(reply_data.get("cursor") or 0)
                    if next_cursor in reply_cursors:
                        break
                    reply_cursors.add(next_cursor)
                    reply_cursor = next_cursor
                    client.pause()
        progress = f"{total}/{max_items}" if max_items is not None else str(total)
        emit_log("INFO", f"[douyin] 已读取 {progress} 条评论及回复")
        if not data.get("has_more"):
            break
        next_cursor = int(data.get("cursor") or 0)
        if next_cursor in seen_cursors:
            emit_log("WARNING", "[douyin] 评论游标未变化，已停止以避免重复请求")
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
        client.pause()


def collect_video_comments(value: str, *, task_id: str, include_sub_comments: bool,
                           max_items: int | None, emit_log: Callable[[str, str], None],
                           repository: ContentRepository | None = None,
                           cookie_file: str | Path | None = None,
                           request_delay: tuple[float, float] = (0.8, 1.5)) -> dict[str, int]:
    aweme_id = extract_aweme_id(value)
    cookies, cookie_source = load_cookies(cookie_file)
    if "sessionid" not in cookies and "ttwid" not in cookies:
        emit_log("WARNING", "抖音 Cookie 缺少 sessionid/ttwid，接口可能拒绝请求")
    emit_log("INFO", f"[douyin] 使用本地 a_bogus 纯算采集视频 {aweme_id} 评论")
    emit_log("INFO", f"[douyin] 登录信息来源：{cookie_source}")
    if max_items is None:
        emit_log("INFO", "[douyin] 全量评论模式：持续翻页到接口返回 has_more=0")
    client = DouyinWebCommentClient(cookies, request_delay=request_delay)
    repo = repository or ContentRepository()
    content_count = int(repo.upsert_content({
        "platform": "douyin", "remote_id": aweme_id, "task_id": task_id,
        "content_type": "video", "source_url": f"https://www.douyin.com/video/{aweme_id}",
        "title": "", "description": "", "creator_remote_id": "", "creator_name": "",
        "cover_url": "", "published_ts": 0, "keyword": value, "metrics": {}, "raw": {},
    }))
    effective_max = max(1, max_items) if max_items is not None else None
    # 全量抓取时逐条写库，避免热门视频的评论全部堆在内存中。
    comment_count = sum(
        1 for record in iter_comments(
            client, aweme_id, task_id=task_id,
            include_sub_comments=include_sub_comments,
            max_items=effective_max, emit_log=emit_log,
        )
        if repo.upsert_comment(record)
    )
    emit_log("INFO", f"[douyin] 已写入内容 {content_count} / 评论与回复 {comment_count} 条")
    return {"content": content_count, "creator": 0, "comment": comment_count, "media": 0}
