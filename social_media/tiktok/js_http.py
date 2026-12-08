"""Read-only TikTok HTTP fallback backed by the external JavaScript signer."""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable, Iterator
from urllib.parse import unquote, urlencode

import requests

from common.env import load_project_env
from social_media.tiktok.signing import sign_url


load_project_env()


class TikTokHTTPError(RuntimeError):
    pass


def _browser_cookies(dp: Any) -> dict[str, str]:
    try:
        values = dp.cookies()
        if hasattr(values, "as_dict"):
            return {str(k): str(v) for k, v in values.as_dict().items()}
        return {
            str(item.get("name")): str(item.get("value", ""))
            for item in values if isinstance(item, dict) and item.get("name")
        }
    except Exception:
        return {}


def _run_js(dp: Any, script: str, default: Any = "") -> Any:
    try:
        value = dp.run_js(script)
        return default if value is None else value
    except Exception:
        return default


def _browser_identity(dp: Any) -> dict[str, Any]:
    token_json = _run_js(dp, """
        return (() => {
          for (const key of Object.keys(localStorage)) {
            if (!key.startsWith('__tea_cache_tokens_')) continue;
            try {
              const value = JSON.parse(localStorage.getItem(key) || '{}');
              if (value.web_id) return JSON.stringify(value);
            } catch (_) {}
          }
          return '';
        })();
    """)
    try:
        token_state = json.loads(token_json) if token_json else {}
    except (TypeError, json.JSONDecodeError):
        token_state = {}
    return {
        "user_agent": str(_run_js(dp, "return navigator.userAgent", "")),
        "language": str(_run_js(dp, "return navigator.language", "en-US")),
        "platform": str(_run_js(dp, "return navigator.platform", "Win32")),
        "screen_width": int(_run_js(dp, "return screen.width", 1920) or 1920),
        "screen_height": int(_run_js(dp, "return screen.height", 1080) or 1080),
        "history_len": int(_run_js(dp, "return history.length", 3) or 3),
        "device_id": str(token_state.get("web_id") or ""),
        "web_id_last_time": str(token_state.get("web_id_created_time") or int(time.time())),
    }


class TikTokJSCommentClient:
    """Small, fail-closed client for the legacy comment-list endpoint.

    It is not the primary crawler.  It is invoked only after the real browser
    produced no comment packets, and it uses cookies/fingerprint values from
    that same browser session instead of fixed upstream account identifiers.
    """

    def __init__(self, dp: Any, *, timeout: float = 15.0):
        self.cookies = _browser_cookies(dp)
        self.identity = _browser_identity(dp)
        self.timeout = timeout
        self.session = requests.Session()
        self.session.trust_env = False
        proxy = os.getenv("TIKTOK_PROXY", "http://127.0.0.1:7890").strip()
        if proxy and proxy.lower() != "direct":
            self.session.proxies.update({"http": proxy, "https": proxy})
        self.session.cookies.update(self.cookies)
        if not self.identity["user_agent"]:
            raise TikTokHTTPError("浏览器未返回 User-Agent，不能执行 TikTok JS HTTP 回退")
        if not self.cookies.get("msToken"):
            raise TikTokHTTPError("当前 TikTok 浏览器登录态缺少 msToken")

    def _odin_id(self) -> str:
        value = unquote(self.cookies.get("multi_sids", ""))
        match = re.search(r"(\d{10,30}):", value)
        return match.group(1) if match else ""

    def build_comment_url(self, video_id: str, cursor: str, count: int = 20) -> str:
        region = os.getenv("TIKTOK_REGION", "US").strip().upper() or "US"
        language = self.identity["language"] or "en-US"
        params = {
            "WebIdLastTime": self.identity["web_id_last_time"],
            "aid": "1988", "app_language": language, "app_name": "tiktok_web",
            "aweme_id": video_id, "browser_language": language,
            "browser_name": "Mozilla", "browser_online": "true",
            "browser_platform": self.identity["platform"],
            "browser_version": self.identity["user_agent"], "channel": "tiktok_web",
            "cookie_enabled": "true", "count": str(count), "current_region": region,
            "cursor": str(cursor), "data_collection_enabled": "false",
            "device_platform": "web_pc", "enter_from": "tiktok_web",
            "focus_state": "true", "fromWeb": "1", "from_page": "video",
            "history_len": str(self.identity["history_len"]), "is_fullscreen": "false",
            "is_non_personalized": "false", "is_page_visible": "true",
            "os": "windows", "priority_region": region, "referer": "",
            "region": region, "screen_height": str(self.identity["screen_height"]),
            "screen_width": str(self.identity["screen_width"]),
            "tz_name": os.getenv("TIKTOK_TIMEZONE", "Asia/Shanghai"),
            "user_is_login": "true", "webcast_language": language,
            "verifyFp": self.cookies.get("s_v_web_id", ""),
            "msToken": self.cookies["msToken"],
        }
        if self.identity["device_id"]:
            params["device_id"] = self.identity["device_id"]
        odin_id = self._odin_id()
        if odin_id:
            params["odinId"] = odin_id
        unsigned = "https://www.tiktok.com/api/comment/list/?" + urlencode(params)
        return sign_url(unsigned)

    def get_comment_page(self, video_id: str, cursor: str, count: int = 20) -> dict:
        referer = f"https://www.tiktok.com/@tiktok/video/{video_id}"
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": self.identity["language"],
            "referer": referer,
            "user-agent": self.identity["user_agent"],
        }
        try:
            response = self.session.get(
                self.build_comment_url(video_id, cursor, count),
                headers=headers, timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise TikTokHTTPError(f"TikTok JS HTTP 评论请求失败：{type(exc).__name__}") from exc
        if response.status_code != 200:
            raise TikTokHTTPError(f"TikTok JS HTTP 评论接口返回 HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise TikTokHTTPError("TikTok JS HTTP 评论响应不是 JSON") from exc
        if not isinstance(data, dict) or int(data.get("status_code") or 0) != 0:
            raise TikTokHTTPError("TikTok JS HTTP 评论接口拒绝了请求")
        return data


def iter_comment_pages(dp: Any, video_id: str, *, max_items: int,
                       emit_log: Callable[[str, str], None]) -> Iterator[dict]:
    client = TikTokJSCommentClient(dp)
    cursor = "0"
    seen_cursors: set[str] = set()
    yielded = 0
    while yielded < max(1, int(max_items)):
        if cursor in seen_cursors:
            raise TikTokHTTPError("TikTok JS HTTP 评论接口返回了重复 cursor")
        seen_cursors.add(cursor)
        data = client.get_comment_page(video_id, cursor, min(20, max_items - yielded))
        comments = data.get("comments") or []
        yielded += len(comments) if isinstance(comments, list) else 0
        yield data
        has_more = data.get("has_more", data.get("hasMore"))
        next_cursor = data.get("cursor")
        if has_more in (False, 0, "0", None) or next_cursor in (None, ""):
            break
        cursor = str(next_cursor)
        emit_log("INFO", f"[tiktok] JS HTTP 评论翻页 cursor={cursor}")
        time.sleep(1)
