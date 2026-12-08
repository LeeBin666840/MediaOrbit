"""Context-local settings facade for integrated crawler engines.

The imported engines read ``config.NAME``.  This module keeps that familiar read
surface while values come from the current ``CrawlerContext`` instead of mutable
process-wide globals.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
import os
from pathlib import Path

from common.paths import BROWSER_DATA_ROOT, PROJECT_ROOT
from common.crawler_context import RuntimeState, runtime_state_var


ASSET_ROOT = PROJECT_ROOT / "common" / "assets"
STEALTH_JS_PATH = ASSET_ROOT / "stealth.min.js"
ZHIHU_JS_PATH = ASSET_ROOT / "zhihu.js"


def _system_browser() -> Path:
    candidates = (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    )
    return next((path for path in candidates if path.is_file()), Path())

_values: ContextVar[dict] = ContextVar("crawler_settings", default={})

_DEFAULTS = {
    "PLATFORM": "",
    "KEYWORDS": "",
    "CRAWLER_TYPE": "search",
    "LOGIN_TYPE": "qrcode",
    "COOKIES": "",
    "HEADLESS": False,
    "CDP_HEADLESS": False,
    "CDP_DEBUG_PORT": 9222,
    "CUSTOM_BROWSER_PATH": "",
    "BROWSER_EXECUTABLE": _system_browser(),
    "BROWSER_LAUNCH_TIMEOUT": 30,
    "AUTO_CLOSE_BROWSER": True,
    "ENABLE_CDP_MODE": False,
    "SAVE_LOGIN_STATE": True,
    "USER_DATA_DIR": str(BROWSER_DATA_ROOT / "%s"),
    "ENABLE_IP_PROXY": False,
    "IP_PROXY_POOL_COUNT": 1,
    "MAX_CONCURRENCY_NUM": 1,
    "CRAWLER_MAX_NOTES_COUNT": 20,
    "CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES": 200,
    "CRAWLER_MAX_CONTACTS_COUNT_SINGLENOTES": 200,
    "CRAWLER_MAX_DYNAMICS_COUNT_SINGLENOTES": 200,
    "START_PAGE": 1,
    "START_CONTACTS_PAGE": 1,
    "ENABLE_GET_COMMENTS": False,
    "ENABLE_GET_SUB_COMMENTS": False,
    "ENABLE_GET_IMAGES": False,
    "ALL_DAY": True,
    "START_DAY": str(date.today()),
    "END_DAY": str(date.today()),
    "CREATOR_MODE": True,
    "WEIBO_SEARCH_TYPE": "default",
    "WEIBO_START_DATE": "",
    "WEIBO_END_DATE": "",
    "WEIBO_ONLY_ORIGINAL": False,
    "WEIBO_DOWNLOAD_IMAGES": False,
    "WEIBO_DOWNLOAD_VIDEOS": False,
    "WEIBO_INCLUDE_RETWEET_MEDIA": True,
    "WEIBO_REQUEST_DELAY_MIN": 0.8,
    "WEIBO_REQUEST_DELAY_MAX": 1.8,
    "CRAWLER_TARGET_COUNT": 20,
    "BILI_SPECIFIED_ID_LIST": [],
    "BILI_CREATOR_ID_LIST": [],
    "KS_SPECIFIED_ID_LIST": [],
    "KS_CREATOR_ID_LIST": [],
    "WEIBO_SPECIFIED_ID_LIST": [],
    "WEIBO_CREATOR_ID_LIST": [],
    "TIEBA_SPECIFIED_ID_LIST": [],
    "TIEBA_CREATOR_URL_LIST": [],
    "TIEBA_NAME_LIST": [],
    "ZHIHU_SPECIFIED_ID_LIST": [],
    "ZHIHU_CREATOR_URL_LIST": [],
}


def __getattr__(name: str):
    values = _values.get()
    if name in values:
        return values[name]
    if name in _DEFAULTS:
        return _DEFAULTS[name]
    raise AttributeError(name)


def _resolve_platform_cookies(platform: str, explicit_cookies: str = "") -> str:
    cookie_text = str(explicit_cookies or "").strip()
    if cookie_text:
        return cookie_text
    upper = (platform or "").upper()
    for env_key in (f"{upper}_COOKIE", f"{upper}_COOKIES"):
        env_val = os.getenv(env_key, "").strip()
        if env_val:
            return env_val
    cookie_file = BROWSER_DATA_ROOT / platform.lower() / "cookie.txt"
    if cookie_file.is_file():
        try:
            text = cookie_file.read_text(encoding="utf-8-sig").strip()
            if text.lower().startswith("cookie:"):
                text = text[7:].strip()
            if text:
                return text
        except OSError:
            pass
    return ""


@contextmanager
def activate(ctx, platform: str):
    mode = ctx.mode
    value = ctx.keyword.strip()
    values = dict(_DEFAULTS)
    values.update({
        "PLATFORM": platform,
        "KEYWORDS": value,
        "CRAWLER_TYPE": mode,
        "LOGIN_TYPE": ctx.login_type,
        "HEADLESS": bool(ctx.options.get("headless", False)),
        "CDP_HEADLESS": bool(ctx.options.get("headless", False)),
        "ENABLE_CDP_MODE": bool(ctx.options.get("cdp", False)),
        "ENABLE_IP_PROXY": bool(ctx.options.get("use_proxy", False)),
        # Most upstream endpoints use pages of 10-20; the repository below still
        # enforces the exact user-facing max_items value.
        "CRAWLER_MAX_NOTES_COUNT": max(20, int(ctx.max_items)),
        "CRAWLER_TARGET_COUNT": max(1, int(ctx.max_items)),
        "CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES": max(1, int(ctx.options.get("max_comments", 200))),
        "ENABLE_GET_COMMENTS": bool(ctx.include_comments),
        "ENABLE_GET_SUB_COMMENTS": bool(ctx.include_sub_comments),
        "ENABLE_GET_IMAGES": bool(ctx.options.get("download_images", False)),
        "COOKIES": _resolve_platform_cookies(platform, ctx.options.get("cookies", "")),
    })
    if platform == "weibo":
        values.update({
            "WEIBO_SEARCH_TYPE": str(ctx.options.get("search_type", "default")),
            "WEIBO_START_DATE": str(ctx.options.get("start_date", "") or ""),
            "WEIBO_END_DATE": str(ctx.options.get("end_date", "") or ""),
            "WEIBO_ONLY_ORIGINAL": bool(ctx.options.get("only_original", False)),
            "WEIBO_DOWNLOAD_IMAGES": bool(ctx.options.get("download_images", False)),
            "WEIBO_DOWNLOAD_VIDEOS": bool(ctx.options.get("download_videos", False)),
            "WEIBO_INCLUDE_RETWEET_MEDIA": bool(ctx.options.get("include_retweet_media", True)),
        })
    detail_key = {
        "bilibili": "BILI_SPECIFIED_ID_LIST", "kuaishou": "KS_SPECIFIED_ID_LIST",
        "weibo": "WEIBO_SPECIFIED_ID_LIST", "tieba": "TIEBA_SPECIFIED_ID_LIST",
        "zhihu": "ZHIHU_SPECIFIED_ID_LIST",
    }.get(platform)
    creator_key = {
        "bilibili": "BILI_CREATOR_ID_LIST", "kuaishou": "KS_CREATOR_ID_LIST",
        "weibo": "WEIBO_CREATOR_ID_LIST", "tieba": "TIEBA_CREATOR_URL_LIST",
        "zhihu": "ZHIHU_CREATOR_URL_LIST",
    }.get(platform)
    if detail_key:
        values[detail_key] = [value]
    if creator_key:
        values[creator_key] = [value]
    setting_token = _values.set(values)
    runtime_token = runtime_state_var.set(RuntimeState(ctx=ctx))
    try:
        yield runtime_state_var.get()
    finally:
        runtime_state_var.reset(runtime_token)
        _values.reset(setting_token)
