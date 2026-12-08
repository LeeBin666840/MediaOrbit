"""Read-only Douyin search, live-room, product and event collection.

The module deliberately contains no account mutation endpoints.  It reuses
the project's local a_bogus implementation, private Cookie file, proxy
setting and unified SQLite repository.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import random
import re
import string
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, quote_plus, urlencode, urlparse

import requests

from common.env import load_project_env
from core.content_repository import ContentRepository
from social_media.douyin.a_bogus import get_ab
from social_media.douyin.comments import DEFAULT_WEBID, UA, load_cookies
from social_media.douyin.protobuf_wire import ProtobufDecodeError, decode_live_response


load_project_env()


WWW_ORIGIN = "https://www.douyin.com"
LIVE_ORIGIN = "https://live.douyin.com"
MAIN_PAGE_ID = 11881
LIVE_PAGE_ID = 7571


class DouyinReadError(RuntimeError):
    pass


def _integer(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _first_url(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for item in value:
            found = _first_url(item)
            if found:
                return found
        return ""
    if isinstance(value, dict):
        for key in ("url_list", "urlList", "url", "uri"):
            found = _first_url(value.get(key))
            if found:
                return found
    return ""


def _random_ms_token(length: int = 107) -> str:
    alphabet = string.ascii_letters + string.digits + "="
    return "".join(random.choice(alphabet) for _ in range(length))


def _packet_body(packet: Any) -> dict[str, Any]:
    try:
        body = packet.response.body
    except Exception:
        return {}
    if isinstance(body, dict):
        return body
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _browser_cookies(dp: Any) -> dict[str, str]:
    try:
        values = dp.cookies()
        if hasattr(values, "as_dict"):
            return dict(values.as_dict())
        return {str(item["name"]): str(item["value"]) for item in values}
    except Exception:
        return {}


def browser_search(dp: Any, keyword: str, *, mode: str, max_items: int,
                   emit_log: Callable[[str, str], None]) -> list[dict[str, Any]]:
    """Collect search responses generated and signed by the logged-in page."""
    config = {
        "search": ("general", "/aweme/v1/web/general/search/single/", _aweme_from),
        "user_search": ("user", "/aweme/v1/web/discover/search/", _user_from),
        "live_search": ("live", "/aweme/v1/web/live/search/", _live_from),
    }
    if mode not in config:
        raise ValueError(f"不支持的浏览器搜索模式：{mode}")
    page_type, target, accept = config[mode]
    try:
        dp.listen.stop()
    except Exception:
        pass
    dp.listen.start(target)
    url = f"{WWW_ORIGIN}/search/{quote(keyword)}?type={page_type}"
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    empty_rounds = 0
    try:
        dp.get(url)
        while len(rows) < max_items and empty_rounds < 3:
            packet = dp.listen.wait(timeout=8)
            body = _packet_body(packet) if packet else {}
            if mode == "user_search":
                page = body.get("user_list") or body.get("data") or []
            else:
                page = body.get("data") or []
            added = 0
            for item in page:
                value = accept(item)
                if not value:
                    continue
                if mode == "search":
                    key = str(value.get("aweme_id") or value.get("group_id") or "")
                elif mode == "user_search":
                    key = str(value.get("sec_uid") or value.get("uid") or value.get("id_str") or "")
                else:
                    key = str(value.get("id_str") or value.get("room_id") or value.get("id") or "")
                if not key or key in seen:
                    continue
                seen.add(key)
                rows.append(item)
                added += 1
                if len(rows) >= max_items:
                    break
            emit_log("INFO", f"[douyin] 浏览器搜索已捕获 {len(rows)}/{max_items} 条")
            if body and not body.get("has_more"):
                break
            empty_rounds = 0 if added else empty_rounds + 1
            try:
                dp.run_js("window.scrollTo(0, document.body.scrollHeight)")
            except Exception:
                pass
            time.sleep(1.2)
    finally:
        try:
            dp.listen.stop()
        except Exception:
            pass
    if not rows:
        raise DouyinReadError("浏览器未捕获到搜索结果；请确认已登录、完成验证码后重试")
    return rows[:max_items]


def extract_live_id(value: str) -> str:
    parsed = urlparse(value if "://" in value else "")
    if parsed.netloc and parsed.netloc.lower() not in {"live.douyin.com", "www.live.douyin.com"}:
        raise ValueError("直播模式只接受 live.douyin.com 链接或纯数字直播间 ID")
    candidate = parsed.path.strip("/").split("/")[0] if parsed.netloc else value.strip()
    match = re.fullmatch(r"\d{5,25}", candidate)
    if not match:
        raise ValueError("未能解析抖音直播间 ID；请填写 live.douyin.com 链接或纯数字 ID")
    return match.group(0)


def _match(text: str, *patterns: str) -> str:
    for pattern in patterns:
        found = re.search(pattern, text, re.S)
        if found:
            return html.unescape(found.group(1))
    return ""


def parse_live_page(page_text: str, web_rid: str) -> dict[str, Any]:
    """Extract stable identifiers from the server-rendered live page."""
    text = (page_text or "").replace(r'\"', '"')
    room_id = _match(text, r'"roomId"\s*:\s*"(\d+)"', r'"room_id"\s*:\s*"(\d+)"')
    user_id = _match(text, r'"user_unique_id"\s*:\s*"(\d+)"')
    anchor_id = _match(
        text,
        r'"anchor"\s*:\s*\{.{0,12000}?"id_str"\s*:\s*"(\d+)"',
        r'"owner"\s*:\s*\{.{0,12000}?"id_str"\s*:\s*"(\d+)"',
    )
    sec_uid = _match(
        text,
        r'"anchor"\s*:\s*\{.{0,12000}?"sec_uid"\s*:\s*"([^"]+)"',
        r'"owner"\s*:\s*\{.{0,12000}?"sec_uid"\s*:\s*"([^"]+)"',
    )
    title = _match(
        text,
        r'"roomInfo"\s*:\s*\{\s*"room"\s*:\s*\{.{0,8000}?"title"\s*:\s*"([^"]*)"',
        r'"room"\s*:\s*\{.{0,8000}?"title"\s*:\s*"([^"]*)"',
    )
    status = _integer(_match(
        text,
        r'"roomInfo"\s*:\s*\{\s*"room"\s*:\s*\{.{0,5000}?"status"\s*:\s*(\d+)',
        r'"room"\s*:\s*\{.{0,5000}?"status"\s*:\s*(\d+)',
    ))
    nickname = _match(
        text,
        r'"anchor"\s*:\s*\{.{0,12000}?"nickname"\s*:\s*"([^"]*)"',
        r'"owner"\s*:\s*\{.{0,12000}?"nickname"\s*:\s*"([^"]*)"',
    )
    if not room_id:
        raise DouyinReadError("直播页已返回，但未解析到 roomId；可能未开播或页面触发验证")
    return {
        "web_rid": web_rid,
        "room_id": room_id,
        "user_unique_id": user_id or DEFAULT_WEBID,
        "anchor_id": anchor_id,
        "sec_uid": sec_uid,
        "nickname": nickname,
        "title": title,
        "status": status,
    }


class DouyinReadClient:
    def __init__(self, cookies: dict[str, str] | None = None, *, timeout: float = 20,
                 cookie_file: str | Path | None = None,
                 request_delay: tuple[float, float] = (0.6, 1.2)):
        if cookies is None:
            cookies, source = load_cookies(cookie_file)
        else:
            cookies, source = dict(cookies), "调用方提供"
        self.cookies = cookies
        self.cookie_source = source
        self.timeout = timeout
        self.request_delay = request_delay
        self.webid = cookies.get("webid") or cookies.get("ttwid", "").split("%7C", 1)[0] or DEFAULT_WEBID
        self.fp = cookies.get("s_v_web_id", "")
        self.ms_token = cookies.get("msToken") or _random_ms_token()
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.cookies.update(cookies)
        proxy = os.getenv("DOUYIN_PROXY", "").strip()
        if proxy and proxy.lower() != "direct":
            self.session.proxies.update({"http": proxy, "https": proxy})

    @staticmethod
    def _headers(referer: str, *, live: bool = False) -> dict[str, str]:
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
            "referer": referer,
            "user-agent": UA,
        }
        if live:
            headers["origin"] = LIVE_ORIGIN
        return headers

    @staticmethod
    def _platform_params(*, live: bool = False, version_code: str = "170400",
                         version_name: str = "17.4.0") -> dict[str, str]:
        return {
            "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
            "update_version_code": "170400", "pc_client_type": "1",
            "pc_libra_divert": "Windows", "support_h265": "1",
            "support_dash": "0" if live else "1", "cpu_core_num": "20",
            "version_code": "320100" if live else version_code,
            "version_name": "32.1.0" if live else version_name,
            "cookie_enabled": "true", "screen_width": "2134", "screen_height": "1200",
            "browser_language": "zh-CN", "browser_platform": "Win32",
            "browser_name": "Edge", "browser_version": "142.0.0.0",
            "browser_online": "true", "engine_name": "Blink", "engine_version": "142.0.0.0",
            "os_name": "Windows", "os_version": "10", "device_memory": "8",
            "platform": "PC", "downlink": "10", "effective_type": "4g",
            "round_trip_time": "50" if live else "0",
        }

    def _identity_params(self, *, include_fp: bool = True) -> dict[str, str]:
        params = {"webid": self.webid}
        if self.cookies.get("UIFID"):
            params["uifid"] = self.cookies["UIFID"]
        params["msToken"] = self.ms_token
        if include_fp and self.fp:
            params.update({"verifyFp": self.fp, "fp": self.fp})
        return params

    def _signed_url(self, origin: str, path: str, params: dict[str, Any], *, page_id: int) -> str:
        query = urlencode(params)
        signature = get_ab(query, UA, page_id=page_id)
        return f"{origin}{path}?{query}&a_bogus={quote_plus(signature)}"

    def _request_json(self, origin: str, path: str, params: dict[str, Any], *,
                      referer: str, page_id: int, live: bool = False) -> dict[str, Any]:
        url = self._signed_url(origin, path, params, page_id=page_id)
        try:
            response = self.session.get(
                url, headers=self._headers(referer, live=live), timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DouyinReadError(f"抖音接口网络请求失败：{type(exc).__name__}") from exc
        if response.status_code != 200:
            raise DouyinReadError(f"抖音接口返回 HTTP {response.status_code}")
        stripped = (response.text or "").lstrip()
        if not stripped.startswith(("{", "[")):
            if "__ac_nonce" in stripped or "_$jsvmprt" in stripped:
                raise DouyinReadError("抖音接口触发网页验证，请刷新 Cookie、降低频率或更换网络")
            raise DouyinReadError("抖音接口返回空内容或非 JSON，可能被风控拦截")
        try:
            data = response.json()
        except ValueError as exc:
            raise DouyinReadError("抖音接口响应不是有效 JSON") from exc
        status = _integer(data.get("status_code")) if isinstance(data, dict) else 0
        if status:
            raise DouyinReadError(
                f"抖音接口拒绝请求：status_code={status}，"
                f"{data.get('status_msg') or '请检查 Cookie 与网络环境'}"
            )
        return data

    def pause(self) -> None:
        low, high = self.request_delay
        if high > 0:
            time.sleep(random.uniform(max(0, low), max(low, high)))

    def search_videos(self, keyword: str, max_items: int) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        offset, search_id = 0, ""
        while len(results) < max_items:
            params: dict[str, Any] = {
                "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
                "search_channel": "aweme_general", "enable_history": "1", "keyword": keyword,
                "search_source": "normal_search", "query_correct_type": "1",
                "is_filter_search": "0", "from_group_id": "", "disable_rs": "0",
                "offset": str(offset), "count": "15", "need_filter_settings": "1" if offset == 0 else "0",
                "list_type": "single", "pc_search_top_1_params": '{"enable_ai_search_top_1":1}',
                "search_id": search_id,
            }
            params.update(self._platform_params(version_code="190600", version_name="19.6.0"))
            params.update(self._identity_params())
            data = self._request_json(
                WWW_ORIGIN, "/aweme/v1/web/general/search/single/", params,
                referer=f"{WWW_ORIGIN}/search/{quote_plus(keyword)}?type=general",
                page_id=MAIN_PAGE_ID,
            )
            page = data.get("data") or []
            results.extend(item for item in page if _aweme_from(item))
            if not data.get("has_more") or not page:
                break
            offset += len(page)
            search_id = str(data.get("search_id") or search_id)
            self.pause()
        return results[:max_items]

    def search_users(self, keyword: str, max_items: int) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        offset = 0
        while len(results) < max_items:
            params: dict[str, Any] = {
                "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
                "search_channel": "aweme_user_web", "keyword": keyword,
                "search_source": "normal_search", "query_correct_type": "1",
                "is_filter_search": "0", "from_group_id": "", "disable_rs": "0",
                "offset": str(offset), "count": "25", "need_filter_settings": "1" if offset == 0 else "0",
                "list_type": "single", "pc_search_top_1_params": '{"enable_ai_search_top_1":1}',
            }
            params.update(self._platform_params())
            params.update(self._identity_params())
            data = self._request_json(
                WWW_ORIGIN, "/aweme/v1/web/discover/search/", params,
                referer=f"{WWW_ORIGIN}/search/{quote_plus(keyword)}?type=user",
                page_id=MAIN_PAGE_ID,
            )
            page = data.get("user_list") or data.get("data") or []
            results.extend(page)
            if not data.get("has_more") or not page:
                break
            offset += len(page)
            self.pause()
        return results[:max_items]

    def search_lives(self, keyword: str, max_items: int) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        offset = 0
        while len(results) < max_items:
            params: dict[str, Any] = {
                "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
                "search_channel": "aweme_live", "keyword": keyword,
                "search_source": "normal_search", "query_correct_type": "1",
                "is_filter_search": "0", "from_group_id": "", "disable_rs": "0",
                "offset": str(offset), "count": "15", "need_filter_settings": "1" if offset == 0 else "0",
                "list_type": "single", "pc_search_top_1_params": '{"enable_ai_search_top_1":1}',
            }
            params.update(self._platform_params())
            params.update(self._identity_params())
            data = self._request_json(
                WWW_ORIGIN, "/aweme/v1/web/live/search/", params,
                referer=f"{WWW_ORIGIN}/search/{quote_plus(keyword)}?type=live",
                page_id=MAIN_PAGE_ID,
            )
            page = data.get("data") or []
            results.extend(item for item in page if _live_from(item))
            if not data.get("has_more") or not page:
                break
            offset += len(page)
            self.pause()
        return results[:max_items]

    def get_live_room(self, value: str) -> dict[str, Any]:
        web_rid = extract_live_id(value)
        url = f"{LIVE_ORIGIN}/{web_rid}"
        headers = self._headers(f"{LIVE_ORIGIN}/")
        headers["accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        try:
            response = self.session.get(url, headers=headers, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise DouyinReadError(f"直播页请求失败：{type(exc).__name__}") from exc
        return parse_live_page(response.text, web_rid)

    def get_live_products(self, room: dict[str, Any]) -> list[dict[str, Any]]:
        room_id = room["room_id"]
        anchor_id = room.get("anchor_id") or ""
        referer = f"{LIVE_ORIGIN}/{room['web_rid']}"
        entrance = json.dumps({
            "room_id": room_id, "anchor_id": anchor_id,
            "carrier_type": "live_popup_card", "ecom_scene_id": "1001",
        }, ensure_ascii=False, separators=(",", ":"))
        params: dict[str, Any] = {
            "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
            "room_id": room_id, "author_id": anchor_id, "live_scene_id": "0",
            "entrance_info": entrance,
        }
        params.update(self._platform_params(live=True))
        params.update(self._identity_params(include_fp=False))
        data = self._request_json(
            LIVE_ORIGIN, "/live/promotions/pop/v3/", params,
            referer=referer, page_id=LIVE_PAGE_ID, live=True,
        )
        return data.get("promotions") or (data.get("data") or {}).get("promotions") or []

    def fetch_live_events(self, room: dict[str, Any], *, cursor: str = "",
                          internal_ext: str = ""):
        referer = f"{LIVE_ORIGIN}/{room['web_rid']}"
        params: dict[str, Any] = {
            "resp_content_type": "protobuf", "did_rule": "3", "device_id": "",
            "app_name": "douyin_web", "endpoint": "live_pc", "support_wrds": "1",
            "user_unique_id": room.get("user_unique_id") or self.webid,
            "identity": "audience", "need_persist_msg_count": "15", "insert_task_id": "",
            "live_reason": "", "room_id": room["room_id"], "version_code": "180800",
            "last_rtt": "0", "live_id": "1", "aid": "6383", "fetch_rule": "1",
            "cursor": cursor, "internal_ext": internal_ext, "device_platform": "web",
            "cookie_enabled": "true", "screen_width": "2134", "screen_height": "1200",
            "browser_language": "zh-CN", "browser_platform": "Win32",
            "browser_name": "Mozilla", "browser_version": UA.replace("Mozilla/", "", 1),
            "browser_online": "true", "tz_name": "Asia/Shanghai", "msToken": self.ms_token,
        }
        url = self._signed_url(
            LIVE_ORIGIN, "/webcast/im/fetch/", params, page_id=LIVE_PAGE_ID,
        )
        try:
            response = self.session.get(
                url, headers=self._headers(referer, live=True), timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DouyinReadError(f"直播事件请求失败：{type(exc).__name__}") from exc
        if response.status_code != 200:
            raise DouyinReadError(f"直播事件接口返回 HTTP {response.status_code}")
        content = response.content or b""
        if not content:
            raise DouyinReadError("直播事件接口返回空内容，可能未开播或 Cookie 已失效")
        if content.lstrip().startswith((b"{", b"<")):
            raise DouyinReadError("直播事件接口未返回 protobuf，可能触发验证")
        try:
            return decode_live_response(content)
        except (ProtobufDecodeError, OSError) as exc:
            raise DouyinReadError("直播事件 protobuf 解析失败") from exc


def _aweme_from(item: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    for candidate in (
        item.get("aweme_info"), item.get("aweme"),
        (item.get("data") or {}).get("aweme_info") if isinstance(item.get("data"), dict) else None,
    ):
        if isinstance(candidate, dict):
            return candidate
    return item if item.get("aweme_id") else {}


def _user_from(item: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    for key in ("user_info", "user", "author", "owner", "anchor"):
        if isinstance(item.get(key), dict):
            return item[key]
    return item


def _live_from(item: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    candidate: Any = item
    lives = item.get("lives")
    if isinstance(lives, list) and lives:
        candidate = lives[0]
    elif isinstance(lives, dict):
        candidate = lives
    if isinstance(candidate, dict) and isinstance(candidate.get("rawdata"), str):
        try:
            candidate = json.loads(candidate["rawdata"])
        except json.JSONDecodeError:
            return {}
    if isinstance(candidate, dict) and isinstance(candidate.get("room"), dict):
        candidate = candidate["room"]
    return candidate if isinstance(candidate, dict) else {}


def normalize_aweme(item: dict[str, Any], *, task_id: str, keyword: str) -> tuple[dict, dict]:
    aweme = _aweme_from(item)
    author = aweme.get("author") or {}
    aweme_id = str(aweme.get("aweme_id") or aweme.get("group_id") or "")
    if not aweme_id:
        raise ValueError("搜索结果缺少 aweme_id")
    creator_id = str(author.get("sec_uid") or author.get("uid") or "")
    stats = aweme.get("statistics") or aweme.get("stats") or {}
    cover = _first_url(
        (aweme.get("video") or {}).get("cover")
        or (aweme.get("video") or {}).get("dynamic_cover")
        or aweme.get("cover")
    )
    content = {
        "platform": "douyin", "remote_id": aweme_id, "task_id": task_id,
        "content_type": "video", "source_url": f"{WWW_ORIGIN}/video/{aweme_id}",
        "title": str(aweme.get("desc") or aweme.get("title") or ""),
        "description": str(aweme.get("desc") or ""),
        "creator_remote_id": creator_id, "creator_name": str(author.get("nickname") or ""),
        "cover_url": cover, "published_ts": _integer(aweme.get("create_time")),
        "keyword": keyword,
        "metrics": {
            "play_count": _integer(stats.get("play_count")),
            "like_count": _integer(stats.get("digg_count")),
            "comment_count": _integer(stats.get("comment_count")),
            "share_count": _integer(stats.get("share_count")),
        },
        "raw": aweme,
    }
    creator = normalize_user(author, task_id=task_id)
    return content, creator


def normalize_user(item: dict[str, Any], *, task_id: str) -> dict[str, Any]:
    user = _user_from(item)
    user_id = str(user.get("sec_uid") or user.get("uid") or user.get("id_str") or "")
    if not user_id:
        raise ValueError("用户结果缺少 uid/sec_uid")
    return {
        "platform": "douyin", "remote_id": user_id, "task_id": task_id,
        "name": str(user.get("nickname") or user.get("unique_id") or ""),
        "profile_url": f"{WWW_ORIGIN}/user/{user_id}",
        "avatar_url": _first_url(user.get("avatar_thumb") or user.get("avatar_medium")),
        "bio": str(user.get("signature") or ""),
        "metrics": {
            "follower_count": _integer(user.get("follower_count")),
            "following_count": _integer(user.get("following_count")),
            "aweme_count": _integer(user.get("aweme_count")),
            "total_favorited": _integer(user.get("total_favorited")),
        },
        "raw": user,
    }


def normalize_live(item: dict[str, Any], *, task_id: str, keyword: str) -> tuple[dict, dict]:
    room = _live_from(item)
    owner = room.get("owner") or room.get("anchor") or room.get("user") or {}
    room_id = str(room.get("id_str") or room.get("room_id") or room.get("id") or "")
    if not room_id:
        raise ValueError("直播搜索结果缺少 room_id")
    web_rid = str(owner.get("web_rid") or room.get("web_rid") or room_id)
    creator_id = str(owner.get("sec_uid") or owner.get("id_str") or owner.get("id") or "")
    stats = room.get("stats") or room.get("room_view_stats") or {}
    content = {
        "platform": "douyin", "remote_id": room_id, "task_id": task_id,
        "content_type": "live", "source_url": f"{LIVE_ORIGIN}/{web_rid}",
        "title": str(room.get("title") or ""), "description": str(room.get("title") or ""),
        "creator_remote_id": creator_id, "creator_name": str(owner.get("nickname") or ""),
        "cover_url": _first_url(room.get("cover") or room.get("background")),
        "published_ts": _integer(room.get("create_time") or room.get("start_time")),
        "keyword": keyword,
        "metrics": {
            "status": _integer(room.get("status")),
            "viewer_count": _integer(stats.get("user_count") or stats.get("display_value")),
        },
        "raw": room,
    }
    creator = normalize_user(owner, task_id=task_id) if creator_id else {}
    return content, creator


def normalize_product(product: dict[str, Any], *, room: dict[str, Any],
                      task_id: str, keyword: str) -> dict[str, Any]:
    promotion_id = str(product.get("promotion_id") or product.get("promotionId") or "")
    product_id = str(product.get("product_id") or product.get("productId") or promotion_id)
    remote_id = promotion_id or product_id
    if not remote_id:
        raise ValueError("直播商品缺少 promotion_id/product_id")
    return {
        "platform": "douyin", "remote_id": f"live_product:{remote_id}", "task_id": task_id,
        "content_type": "live_product",
        "source_url": str(product.get("detail_url") or f"{LIVE_ORIGIN}/{room['web_rid']}"),
        "title": str(product.get("title") or product.get("name") or ""),
        "description": str(product.get("short_title") or ""),
        "creator_remote_id": str(room.get("anchor_id") or ""),
        "creator_name": str(room.get("nickname") or ""),
        "cover_url": _first_url(product.get("cover") or product.get("cover_url")),
        "published_ts": 0, "keyword": keyword,
        "metrics": {
            "room_id": room["room_id"], "promotion_id": promotion_id,
            "product_id": product_id, "shop_id": str(product.get("shop_id") or ""),
            "min_price": _integer(product.get("min_price")),
            "max_price": _integer(product.get("max_price")),
            "in_stock": product.get("in_stock"), "status": product.get("status"),
        },
        "raw": product,
    }


def normalize_live_event(event: dict[str, Any], *, room_id: str,
                         task_id: str) -> dict[str, Any]:
    user = event.get("user") or {}
    event_type = event.get("type") or "event"
    if event_type == "chat":
        text = str(event.get("text") or "")
    elif event_type == "gift":
        text = f"送出 {event.get('gift_name') or event.get('gift_id') or '礼物'} ×{event.get('count') or 1}"
    elif event_type == "member":
        text = "进入直播间"
    elif event_type == "like":
        text = f"点赞 {event.get('count') or 0} 次（累计 {event.get('total') or 0}）"
    elif event_type == "social":
        text = "关注主播" if event.get("action") == 1 else f"直播互动 action={event.get('action') or 0}"
    else:
        text = str(event.get("text") or f"直播统计 {event.get('total') or 0}")
    message_id = str(event.get("message_id") or "")
    if message_id and message_id != "0":
        remote_id = f"live:{room_id}:{message_id}"
    else:
        digest = hashlib.sha1(
            json.dumps(event, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:24]
        remote_id = f"live:{room_id}:{digest}"
    return {
        "platform": "douyin", "remote_id": remote_id, "task_id": task_id,
        "content_remote_id": room_id, "parent_remote_id": "",
        "creator_remote_id": str(user.get("sec_uid") or user.get("id") or ""),
        "creator_name": str(user.get("nickname") or ""), "text": text,
        "like_count": _integer(event.get("count")) if event_type == "like" else 0,
        "sub_comment_count": 0, "published_ts": int(time.time()), "ip_location": "",
        "raw": event,
    }


def _store_pairs(pairs: Iterable[tuple[dict, dict]], repository: ContentRepository,
                 emit_log: Callable[[str, str], None]) -> tuple[int, int]:
    content_count = creator_count = 0
    for content, creator in pairs:
        content_count += int(repository.upsert_content(content))
        if creator:
            creator_count += int(repository.upsert_creator(creator))
    emit_log("INFO", f"[douyin] 已写入内容 {content_count} / 作者 {creator_count} 条")
    return content_count, creator_count


def collect_search(keyword: str, *, mode: str, task_id: str, max_items: int,
                   emit_log: Callable[[str, str], None],
                   repository: ContentRepository | None = None,
                   client: DouyinReadClient | None = None,
                   dp: Any = None,
                   cookie_file: str | Path | None = None) -> int:
    repo = repository or ContentRepository()
    api = client
    if dp is not None:
        emit_log("INFO", f"[douyin] {mode}：{keyword}（使用浏览器登录态与页面签名）")
        rows = browser_search(dp, keyword, mode=mode, max_items=max_items, emit_log=emit_log)
    else:
        api = api or DouyinReadClient(cookie_file=cookie_file)
        emit_log("INFO", f"[douyin] {mode}：{keyword}（登录信息：{api.cookie_source}）")
        rows = []
    if mode == "search":
        rows = rows or api.search_videos(keyword, max_items)
        pairs = (normalize_aweme(row, task_id=task_id, keyword=keyword) for row in rows)
        return _store_pairs(pairs, repo, emit_log)[0]
    if mode == "user_search":
        count = 0
        for row in (rows or api.search_users(keyword, max_items)):
            try:
                count += int(repo.upsert_creator(normalize_user(row, task_id=task_id)))
            except ValueError as exc:
                emit_log("WARNING", f"[douyin] 跳过无效用户结果：{exc}")
        emit_log("INFO", f"[douyin] 已写入用户 {count} 条")
        return count
    if mode == "live_search":
        rows = rows or api.search_lives(keyword, max_items)
        pairs = (normalize_live(row, task_id=task_id, keyword=keyword) for row in rows)
        return _store_pairs(pairs, repo, emit_log)[0]
    raise ValueError(f"不支持的抖音搜索模式：{mode}")


def collect_live(value: str, *, task_id: str, max_events: int, live_seconds: int,
                 emit_log: Callable[[str, str], None],
                 repository: ContentRepository | None = None,
                 client: DouyinReadClient | None = None,
                 dp: Any = None,
                 cookie_file: str | Path | None = None) -> int:
    repo = repository or ContentRepository()
    api = client
    if dp is not None and api is None:
        web_rid = extract_live_id(value)
        live_url = f"{LIVE_ORIGIN}/{web_rid}"
        dp.get(live_url)
        time.sleep(2)
        room = parse_live_page(str(dp.html or ""), web_rid)
        browser_cookies = _browser_cookies(dp)
        api = DouyinReadClient(cookies=browser_cookies) if browser_cookies else DouyinReadClient(
            cookie_file=cookie_file
        )
        emit_log("INFO", "[douyin] 已从浏览器同步直播登录态")
    else:
        api = api or DouyinReadClient(cookie_file=cookie_file)
        room = api.get_live_room(value)
    source_url = f"{LIVE_ORIGIN}/{room['web_rid']}"
    emit_log("INFO", f"[douyin] 直播间 {room['room_id']}：{room.get('title') or '未命名'}")
    room_record = {
        "platform": "douyin", "remote_id": room["room_id"], "task_id": task_id,
        "content_type": "live", "source_url": source_url,
        "title": room.get("title") or "", "description": room.get("title") or "",
        "creator_remote_id": room.get("sec_uid") or room.get("anchor_id") or "",
        "creator_name": room.get("nickname") or "", "cover_url": "", "published_ts": 0,
        "keyword": value, "metrics": {"status": room.get("status", 0)}, "raw": room,
    }
    total = int(repo.upsert_content(room_record))
    if room.get("sec_uid") or room.get("anchor_id"):
        repo.upsert_creator({
            "platform": "douyin", "remote_id": room.get("sec_uid") or room.get("anchor_id"),
            "task_id": task_id, "name": room.get("nickname") or "",
            "profile_url": f"{WWW_ORIGIN}/user/{room.get('sec_uid')}" if room.get("sec_uid") else "",
            "avatar_url": "", "bio": "", "metrics": {}, "raw": room,
        })

    try:
        products = api.get_live_products(room)
    except DouyinReadError as exc:
        products = []
        emit_log("WARNING", f"[douyin] 直播商品读取失败，继续监听事件：{exc}")
    product_count = 0
    for product in products:
        try:
            record = normalize_product(product, room=room, task_id=task_id, keyword=value)
            product_count += int(repo.upsert_content(record))
        except ValueError as exc:
            emit_log("WARNING", f"[douyin] 跳过无效商品：{exc}")
    total += product_count
    emit_log("INFO", f"[douyin] 已写入直播商品 {product_count} 条")

    deadline = time.monotonic() + max(1, live_seconds)
    cursor = internal_ext = ""
    event_count = 0
    seen: set[str] = set()
    while event_count < max_events and time.monotonic() < deadline:
        envelope = api.fetch_live_events(room, cursor=cursor, internal_ext=internal_ext)
        cursor = envelope.cursor or cursor
        internal_ext = envelope.internal_ext or internal_ext
        for event in envelope.events:
            record = normalize_live_event(event, room_id=room["room_id"], task_id=task_id)
            if record["remote_id"] in seen:
                continue
            seen.add(record["remote_id"])
            event_count += int(repo.upsert_comment(record))
            if event_count >= max_events:
                break
        emit_log("INFO", f"[douyin] 直播事件 {event_count}/{max_events}，剩余监听约 "
                 f"{max(0, int(deadline - time.monotonic()))} 秒")
        if event_count >= max_events or time.monotonic() >= deadline:
            break
        interval = envelope.fetch_interval_ms / 1000 if envelope.fetch_interval_ms else 1.0
        time.sleep(min(3.0, max(0.25, interval)))
    emit_log("INFO", f"[douyin] 直播采集完成：商品 {product_count} / 事件 {event_count}")
    return total + event_count
