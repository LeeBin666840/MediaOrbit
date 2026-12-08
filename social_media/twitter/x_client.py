"""X Web GraphQL 只读客户端。

实现参考 X Web 公开请求结构与 cv-cat/XApis 的动态 XCTID 思路，但保持为本项目
原生模块：只读取本机 Cookie，支持搜索、作品详情、评论和作者时间线，不包含发帖、
点赞、关注或私信等写操作。
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import math
import os
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import quote

from curl_cffi import requests

from common.paths import BROWSER_DATA_ROOT


X_ORIGIN = "https://x.com"
GRAPHQL_BASE = f"{X_ORIGIN}/i/api/graphql"
PUBLIC_BEARER = (
    "Bearer AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs"
    "%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36"
)
SHELL_URL = f"{X_ORIGIN}/i/flow/login"
ASSET_BASE = "https://abs.twimg.com/responsive-web/client-web/"

# 这些 queryId 和 feature 基线取自 2026-09-23 的公开 X Web 前端。
# queryId 漂移时会给出明确报错，避免把空响应当成采集成功。
_COMMON_FEATURES = {
    "rweb_video_screen_enabled": False,
    "rweb_cashtags_enabled": True,
    "profile_label_improvements_pcf_label_in_post_enabled": True,
    "responsive_web_profile_redirect_enabled": True,
    "rweb_tipjar_consumption_enabled": False,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "premium_content_api_read_enabled": False,
    "communities_web_enable_tweet_community_results_fetch": True,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "responsive_web_grok_analyze_button_fetch_trends_enabled": False,
    "responsive_web_grok_analyze_post_followups_enabled": True,
    "rweb_cashtags_composer_attachment_enabled": True,
    "responsive_web_jetfuel_frame": True,
    "rweb_sports_post_context_enabled": True,
    "responsive_web_grok_share_attachment_enabled": True,
    "responsive_web_grok_annotations_enabled": True,
    "articles_preview_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "rweb_conversational_replies_downvote_enabled": False,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "content_disclosure_indicator_enabled": True,
    "content_disclosure_ai_generated_indicator_enabled": True,
    "responsive_web_grok_show_grok_translated_post": True,
    "responsive_web_grok_analysis_button_from_backend": True,
    "post_ctas_fetch_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": False,
    "responsive_web_nested_quote_preview_enabled": False,
    "responsive_web_grok_image_annotation_enabled": True,
    "responsive_web_grok_imagine_annotation_enabled": True,
    "responsive_web_grok_community_note_auto_translation_is_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}

_OPERATIONS = {
    "TweetDetail": ("zoF7_t363wZyzylk-BLfZQ", _COMMON_FEATURES),
    "SearchTimeline": ("auLkqtmHqYEpRvflfvLhyQ", _COMMON_FEATURES),
    "UserOriginalsTimeline": ("Yr8749ieoUptxRqQv766Fw", _COMMON_FEATURES),
    "UserByScreenName": (
        "KybxDj9RrADIITXlGG8kpw",
        {
            "hidden_profile_subscriptions_enabled": True,
            "profile_label_improvements_pcf_label_in_post_enabled": True,
            "responsive_web_profile_redirect_enabled": True,
            "rweb_tipjar_consumption_enabled": False,
            "verified_phone_label_enabled": False,
            "subscriptions_verification_info_is_identity_verified_enabled": True,
            "subscriptions_verification_info_verified_since_enabled": True,
            "highlights_tweets_tab_ui_enabled": True,
            "responsive_web_twitter_article_notes_tab_enabled": True,
            "subscriptions_feature_can_gift_premium": True,
            "creator_subscriptions_tweet_preview_api_enabled": True,
            "responsive_web_graphql_timeline_navigation_enabled": True,
        },
    ),
}

_TOGGLES = {
    "TweetDetail": {
        "withPayments": False,
        "withArticleRichContentState": True,
        "withArticlePlainText": False,
        "withArticleSummaryText": True,
        "withArticleVoiceOver": True,
        "withGrokAnalyze": False,
        "withDisallowedReplyControls": False,
    },
    "UserByScreenName": {"withPayments": False, "withAuxiliaryUserLabels": True},
    "UserOriginalsTimeline": {"withPayments": False, "withArticlePlainText": False},
}


class XApiError(RuntimeError):
    pass


def parse_cookies(value: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in (value or "").split(";"):
        if "=" not in part:
            continue
        key, item = part.strip().split("=", 1)
        if key:
            cookies[key] = item
    return cookies


def load_cookie_string(explicit: str = "") -> tuple[str, str]:
    """按显式参数、环境变量、本地忽略文件的顺序读取 Cookie。"""
    if explicit.strip():
        return explicit.strip(), "任务配置"
    for env_name in ("X_COOKIES", "X_COOKIE"):
        value = os.getenv(env_name, "").strip()
        if value:
            return value, env_name
    configured_file = os.getenv("X_COOKIE_FILE", "").strip()
    candidates = []
    if configured_file:
        candidates.append(Path(configured_file).expanduser())
    legacy = os.getenv("TWITTER_COOKIES", "").strip()
    if legacy and Path(legacy).expanduser().is_file():
        candidates.append(Path(legacy).expanduser())
    candidates.extend([
        BROWSER_DATA_ROOT / "twitter" / "cookie.txt",
        BROWSER_DATA_ROOT / "x" / "cookie.txt",
    ])
    for path in candidates:
        if path.is_file():
            value = path.read_text(encoding="utf-8-sig").strip()
            if value:
                return value, str(path)
    return "", ""


def _proxy_mapping(proxy: str) -> dict[str, str] | None:
    proxy = proxy.strip()
    return {"http": proxy, "https": proxy} if proxy else None


def _shell_headers() -> dict[str, str]:
    return {
        "user-agent": USER_AGENT,
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
    }


_META_RE = re.compile(
    r'<meta[^>]+name=["\']twitter-site-verification["\'][^>]+content=["\']([^"\']+)["\']'
)
_ANIM_RE = re.compile(r'id=["\']loading-x-anim-(\d)["\'][^>]*>(.*?)</svg>', re.S)
_PATH_RE = re.compile(r'<path[^>]*\bd=["\']([^"\']+)["\']')
_CHUNK_RE = re.compile(r'([0-9]+(?:e[0-9]+)?):"([^"]*)"')
_INDEX_RE = re.compile(r'\(\w\[(\d{1,2})\],\s*16\)')
_ENTRY_SCRIPT_RE = re.compile(
    r'https://abs\.twimg\.com/responsive-web/client-web/([\w.~\-/]+\.js)'
)
_OPERATION_RE = re.compile(
    r'queryId:"(?P<qid>[\w-]+)",operationName:"(?P<name>\w+)",'
    r'operationType:"(?P<type>\w+)",metadata:\{featureSwitches:\[(?P<fs>[^\]]*)\],'
    r'fieldToggles:\[(?P<ft>[^\]]*)\]\}'
)
_STRING_RE = re.compile(r'"([^"]+)"')
_REQUIRED_OPERATIONS = frozenset(_OPERATIONS)
# Publishing shares signing/registry discovery, but read-only refreshes must not
# start requiring mutation bundles. Baselines checked against cv-cat/XApis.
_OPERATIONS.update({
    "GenericTimelineById": ("cW93hZ3nlNYbYcUROF5r5A", _COMMON_FEATURES),
    "Viewer": ("9t128XgFic52jPUEkJMf6w", {
        **_OPERATIONS["UserByScreenName"][1], "subscriptions_upsells_api_enabled": False,
    }),
    "CreateTweet": ("GYdIGqVWfZNho79bQ2XDoA", _COMMON_FEATURES),
    "CreateNoteTweet": ("u-Vsy3HZId2j10nbdqMI0A", _COMMON_FEATURES),
})
_TOGGLES["Viewer"] = {"isDelegate": False, "withPayments": False, "withAuxiliaryUserLabels": False}
_REGISTRY_CACHE = BROWSER_DATA_ROOT / "twitter" / "graphql_registry.json"


def _enclosing_object(text: str, position: int) -> str:
    start = text.rindex("{", 0, position)
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    raise XApiError("X 前端 chunk 表结构不完整")


def _chunk_id(value: str) -> str:
    if "e" not in value:
        return value
    coefficient, exponent = value.split("e", 1)
    return str(int(coefficient) * (10 ** int(exponent)))


def _ondemand_url(shell: str) -> str:
    name_anchor = re.search(r'\d{1,6}:"ondemand\.s"', shell)
    if not name_anchor:
        raise XApiError("X 登录页缺少 ondemand.s 映射")
    names = {
        _chunk_id(key): value
        for key, value in _CHUNK_RE.findall(_enclosing_object(shell, name_anchor.start()))
    }
    hash_anchor = re.search(
        r'\{[0-9]+(?:e[0-9]+)?:"[0-9a-f]{8,64}",[0-9]+(?:e[0-9]+)?:"[0-9a-f]{8,64}"',
        shell[name_anchor.end():],
    )
    if not hash_anchor:
        raise XApiError("X 登录页缺少 chunk hash 映射")
    absolute = name_anchor.end() + hash_anchor.start() + 1
    hashes = {
        _chunk_id(key): value
        for key, value in _CHUNK_RE.findall(_enclosing_object(shell, absolute))
    }
    for chunk_id, name in names.items():
        if name == "ondemand.s" and chunk_id in hashes:
            return f"{ASSET_BASE}{name}.{hashes[chunk_id]}a.js"
    raise XApiError("无法组合 ondemand.s 地址")


def _asset_urls(shell: str) -> list[str]:
    """Return entry scripts first, then named webpack chunks from the current shell."""
    urls = [ASSET_BASE + name for name in _ENTRY_SCRIPT_RE.findall(shell)]
    name_anchor = re.search(r'\d{1,6}:"ondemand\.s"', shell)
    if not name_anchor:
        return list(dict.fromkeys(urls))
    names = {
        _chunk_id(key): value
        for key, value in _CHUNK_RE.findall(_enclosing_object(shell, name_anchor.start()))
    }
    hash_anchor = re.search(
        r'\{[0-9]+(?:e[0-9]+)?:"[0-9a-f]{8,64}",[0-9]+(?:e[0-9]+)?:"[0-9a-f]{8,64}"',
        shell[name_anchor.end():],
    )
    if hash_anchor:
        absolute = name_anchor.end() + hash_anchor.start() + 1
        hashes = {
            _chunk_id(key): value
            for key, value in _CHUNK_RE.findall(_enclosing_object(shell, absolute))
        }
        urls.extend(
            f"{ASSET_BASE}{names.get(chunk_id, chunk_id)}.{digest}a.js"
            for chunk_id, digest in hashes.items()
        )
    return list(dict.fromkeys(urls))


def _feature_defaults(shell: str) -> dict[str, bool]:
    anchor = shell.find('"featureSwitch":')
    if anchor < 0:
        return {}
    start = shell.find("{", anchor)
    depth = 0
    end = start
    for end in range(start, len(shell)):
        if shell[end] == "{":
            depth += 1
        elif shell[end] == "}":
            depth -= 1
            if depth == 0:
                break
    try:
        value = json.loads(shell[start:end + 1])
    except (json.JSONDecodeError, TypeError):
        return {}
    defaults = {
        name: bool(item.get("value"))
        for name, item in (value.get("defaultConfig") or {}).items()
        if isinstance(item, dict) and "value" in item
    }
    for name, item in ((value.get("user") or {}).get("config") or {}).items():
        if isinstance(item, dict) and "value" in item:
            defaults[name] = bool(item["value"])
    return defaults


def _operations_from_script(script: str) -> dict[str, dict[str, Any]]:
    found = {}
    for match in _OPERATION_RE.finditer(script):
        name = match.group("name")
        if name not in _OPERATIONS:
            continue
        found[name] = {
            "queryId": match.group("qid"),
            "operationType": match.group("type"),
            "featureSwitches": _STRING_RE.findall(match.group("fs")),
            "fieldToggles": _STRING_RE.findall(match.group("ft")),
        }
    return found


def _bezier(a: float, b: float, value: float) -> float:
    return 3 * a * (1 - value) ** 2 * value + 3 * b * (1 - value) * value ** 2 + value ** 3


def _cubic(curves: list[float], target: float) -> float:
    start, end, mid = 0.0, 1.0, 0.0
    while start < end:
        mid = (start + end) / 2
        estimate = _bezier(curves[0], curves[2], mid)
        if abs(target - estimate) < 0.00001:
            break
        if estimate < target:
            start = mid
        else:
            end = mid
    return _bezier(curves[1], curves[3], mid)


def _solve(value: float, minimum: float, maximum: float, floor: bool = False) -> float:
    result = value * (maximum - minimum) / 255 + minimum
    return math.floor(result) if floor else round(result, 2)


def _float_hex(value: float) -> str:
    # 对齐前端 Number 的逐位十六进制转换；不能使用 float.hex()。
    result: list[str] = []
    quotient = int(value)
    fraction = value - quotient
    while quotient > 0:
        quotient = int(value / 16)
        remainder = int(value - quotient * 16)
        result.insert(0, chr(remainder + 55) if remainder > 9 else str(remainder))
        value = float(quotient)
    if fraction == 0:
        return "".join(result)
    result.append(".")
    while fraction > 0:
        fraction *= 16
        integer = int(fraction)
        fraction -= integer
        result.append(chr(integer + 55) if integer > 9 else str(integer))
    return "".join(result)


class ClientTransaction:
    def __init__(self, key: str, frames: list[str], indices: list[int]):
        self.key_bytes = list(base64.b64decode(key))
        self.frames = frames
        self.indices = indices
        self.animation_key = self._animation_key()

    @classmethod
    def from_network(cls, session: requests.Session, proxies: dict[str, str] | None,
                     cookies: dict[str, str] | None = None):
        shell = ""
        candidates = [f"{X_ORIGIN}/home", SHELL_URL] if cookies else [SHELL_URL]
        for candidate in candidates:
            for _ in range(6):
                response = session.get(
                    candidate, headers=_shell_headers(), cookies=cookies or {},
                    proxies=proxies, timeout=30,
                )
                response.raise_for_status()
                shell = response.text
                if "responsive-web/client-web" in shell:
                    break
            if "responsive-web/client-web" in shell:
                break
        if "responsive-web/client-web" not in shell:
            raise XApiError("X 连续返回新版营销页，未取得签名素材")
        key_match = _META_RE.search(shell)
        if not key_match:
            raise XApiError("X 登录页缺少 site verification")
        frames: dict[int, str] = {}
        for index, body in _ANIM_RE.findall(shell):
            paths = _PATH_RE.findall(body)
            if len(paths) >= 2:
                frames[int(index)] = html_lib.unescape(paths[1])
        if len(frames) != 4:
            raise XApiError(f"X 登录页只解析到 {len(frames)} 个动画帧")
        script = session.get(
            _ondemand_url(shell), headers={"user-agent": USER_AGENT, "referer": X_ORIGIN},
            proxies=proxies, timeout=60,
        )
        script.raise_for_status()
        indices = [int(value) for value in _INDEX_RE.findall(script.text)[:4]]
        if len(indices) != 4:
            raise XApiError("X ondemand.s 未解析到完整签名下标")
        return cls(key_match.group(1), [frames[i] for i in range(4)], indices)

    @classmethod
    def from_cached_profile(cls):
        from .x_transaction_profile import PROFILE

        return cls(PROFILE["key"], PROFILE["frames"], PROFILE["indices"])

    def _animation_key(self) -> str:
        frame = self.frames[self.key_bytes[5] % 4]
        rows = [
            [int(value) for value in re.sub(r"[^\d]+", " ", part).strip().split()]
            for part in frame[9:].split("C")
        ]
        row = rows[self.key_bytes[self.indices[0]] % 16]
        frame_time = math.prod(self.key_bytes[index] % 16 for index in self.indices[1:])
        start_color = [float(value) for value in (*row[:3], 1)]
        end_color = [float(value) for value in (*row[3:6], 1)]
        rotation = _solve(float(row[6]), 60, 360, True)
        curves = [_solve(float(value), -1 if index % 2 else 0, 1) for index, value in enumerate(row[7:])]
        progress = _cubic(curves, frame_time / 4096)
        color = [max(a * (1 - progress) + b * progress, 0) for a, b in zip(start_color, end_color)]
        radians = math.radians(rotation * progress)
        matrix = [math.cos(radians), -math.sin(radians), math.sin(radians), math.cos(radians)]
        parts = [format(round(value), "x") for value in color[:-1]]
        for value in matrix:
            encoded = _float_hex(abs(round(value, 2)))
            parts.append(("0" + encoded if encoded.startswith(".") else encoded or "0").lower())
        return re.sub(r"[.-]", "", "".join([*parts, "0", "0"]))

    def generate(self, method: str, path: str) -> str:
        relative_time = math.floor(time.time()) - 1682924400
        time_bytes = [(relative_time >> (index * 8)) & 0xFF for index in range(4)]
        message = f"{method.upper()}!{path}!{relative_time}obfiowerehiring{self.animation_key}"
        digest = hashlib.sha256(message.encode()).digest()
        payload = [*self.key_bytes, *time_bytes, *digest[:16], 3]
        mask = secrets.randbelow(256)
        return base64.b64encode(bytes([mask, *[value ^ mask for value in payload]])).decode().rstrip("=")


class XReadClient:
    def __init__(self, cookie_string: str = "", proxy: str = ""):
        self.cookies = parse_cookies(cookie_string)
        if self.cookies.get("auth_token") and not self.cookies.get("ct0"):
            raise XApiError("X Cookie 含 auth_token 但缺少 ct0，请重新复制完整 Cookie")
        self.cookies.setdefault("ct0", secrets.token_hex(16))
        self.cookies.setdefault("lang", "zh-cn")
        self.proxy = proxy.strip()
        self.proxies = _proxy_mapping(self.proxy)
        self.session = requests.Session(impersonate="chrome")
        self._transaction: ClientTransaction | None = None
        self._guest_token = ""
        self._registry = self._load_registry_cache()

    @classmethod
    def from_environment(cls, explicit_cookie: str = "", *, use_cookie: bool = True) -> tuple["XReadClient", str]:
        cookie, source = load_cookie_string(explicit_cookie) if use_cookie else ("", "")
        proxy = os.getenv("X_PROXY", os.getenv("TWITTER_PROXY", "http://127.0.0.1:7890"))
        return cls(cookie, proxy), source

    @property
    def logged_in(self) -> bool:
        return bool(self.cookies.get("auth_token"))

    @property
    def transaction(self) -> ClientTransaction:
        if self._transaction is None:
            try:
                self._transaction = ClientTransaction.from_cached_profile()
            except Exception:
                self._transaction = ClientTransaction.from_network(
                    self.session, self.proxies, self.cookies if self.logged_in else None
                )
        return self._transaction

    def _guest(self) -> str:
        if self._guest_token:
            return self._guest_token
        response = None
        for attempt in range(3):
            try:
                response = self.session.post(
                    "https://api.x.com/1.1/guest/activate.json",
                    headers={"authorization": PUBLIC_BEARER, "user-agent": USER_AGENT},
                    proxies=self.proxies, timeout=30,
                )
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(0.6 * (attempt + 1))
        response.raise_for_status()
        self._guest_token = str(response.json().get("guest_token") or "")
        if not self._guest_token:
            raise XApiError("X 未返回 guest_token")
        return self._guest_token

    def _headers(self, method: str, path: str, referer: str) -> dict[str, str]:
        headers = {
            "content-type": "application/json",
            "authorization": PUBLIC_BEARER,
            "x-csrf-token": self.cookies["ct0"],
            "x-twitter-client-language": self.cookies.get("lang", "zh-cn"),
            "x-twitter-active-user": "yes",
            "x-client-transaction-id": self.transaction.generate(method, path),
            "origin": X_ORIGIN,
            "referer": referer,
            "user-agent": USER_AGENT,
            "accept": "*/*",
        }
        if self.logged_in:
            headers["x-twitter-auth-type"] = "OAuth2Session"
        else:
            headers["x-guest-token"] = self._guest()
        return headers

    @staticmethod
    def _load_registry_cache() -> dict[str, Any]:
        if not _REGISTRY_CACHE.is_file():
            return {}
        try:
            payload = json.loads(_REGISTRY_CACHE.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _operation(self, name: str) -> tuple[str, dict[str, bool]]:
        meta = (self._registry.get("operations") or {}).get(name)
        defaults = self._registry.get("featureDefaults") or {}
        if isinstance(meta, dict) and meta.get("queryId"):
            fallback_defaults = _OPERATIONS[name][1]
            features = {
                key: bool(defaults.get(key, fallback_defaults.get(key, False)))
                for key in meta.get("featureSwitches") or []
            }
            return str(meta["queryId"]), features
        return _OPERATIONS[name]

    def refresh_operations(self, required_operations=None) -> dict[str, Any]:
        """Extract requested queryIds without requiring unrelated bundles."""
        required = frozenset(required_operations or _REQUIRED_OPERATIONS)
        if not self.logged_in:
            raise XApiError(
                "X queryId 已更新；公开访客无法读取登录态前端，请先配置 auth_token + ct0 Cookie"
            )
        response = self.session.get(
            f"{X_ORIGIN}/home", headers=_shell_headers(), cookies=self.cookies,
            proxies=self.proxies, timeout=30,
        )
        response.raise_for_status()
        shell = response.text
        assets = _asset_urls(shell)
        if not assets:
            raise XApiError("X Home 页面没有返回 client-web 前端资源，请检查 Cookie 是否有效")
        found: dict[str, dict[str, Any]] = {}

        def fetch(url: str) -> dict[str, dict[str, Any]]:
            result = requests.get(
                url, headers={"user-agent": USER_AGENT, "referer": f"{X_ORIGIN}/home"},
                cookies=self.cookies, proxies=self.proxies, timeout=45, impersonate="chrome",
            )
            if result.status_code != 200:
                return {}
            return _operations_from_script(result.text)

        # Entry bundles usually contain the operations. A bounded pool avoids scanning
        # hundreds of chunks sequentially after every frontend release.
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(fetch, url) for url in assets]
            for future in as_completed(futures):
                try:
                    found.update(future.result())
                except Exception:
                    continue
                if required.issubset(found):
                    for pending in futures:
                        pending.cancel()
                    break
        missing = sorted(required - set(found))
        if missing:
            raise XApiError(f"X 当前前端仍缺少 GraphQL 操作：{', '.join(missing)}")
        registry = {
            "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            # A Viewer refresh must not discard freshly discovered mutation
            # IDs (or vice versa). Each refresh can stop at a different bundle.
            "operations": {**(self._registry.get("operations") or {}), **found},
            "featureDefaults": {**(self._registry.get("featureDefaults") or {}), **_feature_defaults(shell)},
        }
        _REGISTRY_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _REGISTRY_CACHE.write_text(
            json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._registry = registry
        return registry

    def _request(self, operation: str, variables: dict[str, Any], *, post: bool = False,
                 referer: str = f"{X_ORIGIN}/home", allow_refresh: bool = True) -> dict[str, Any]:
        query_id, features = self._operation(operation)
        path = f"/i/api/graphql/{query_id}/{operation}"
        url = GRAPHQL_BASE + path.removeprefix("/i/api/graphql")
        method = "POST" if post else "GET"
        toggles = _TOGGLES.get(operation)
        response = None
        for attempt in range(3):
            headers = self._headers(method, path, referer)
            try:
                if post:
                    body: dict[str, Any] = {"variables": variables, "features": features, "queryId": query_id}
                    if toggles:
                        body["fieldToggles"] = toggles
                    response = self.session.post(
                        url, headers=headers, cookies=self.cookies, json=body,
                        proxies=self.proxies, timeout=30,
                    )
                else:
                    params = {
                        "variables": json.dumps(variables, separators=(",", ":"), ensure_ascii=False),
                        "features": json.dumps(features, separators=(",", ":")),
                    }
                    if toggles:
                        params["fieldToggles"] = json.dumps(toggles, separators=(",", ":"))
                    response = self.session.get(
                        url, headers=headers, cookies=self.cookies, params=params,
                        proxies=self.proxies, timeout=30,
                    )
                break
            except Exception as exc:
                if attempt == 2:
                    raise XApiError(f"X {operation} 网络连接失败：{exc}") from exc
                time.sleep(0.6 * (attempt + 1))
        if response.status_code == 403 and allow_refresh:
            try:
                self._transaction = ClientTransaction.from_network(
                    self.session, self.proxies, self.cookies if self.logged_in else None
                )
                return self._request(
                    operation, variables, post=post, referer=referer, allow_refresh=False
                )
            except Exception:
                pass
        if response.status_code == 404:
            if allow_refresh:
                self.refresh_operations(required_operations={operation})
                return self._request(
                    operation, variables, post=post, referer=referer, allow_refresh=False
                )
            raise XApiError(f"X GraphQL 操作 {operation} 刷新后仍返回 HTTP 404")
        try:
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            body = (response.text or "")[:300]
            raise XApiError(f"X {operation} 请求失败：HTTP {response.status_code} {body}") from exc
        if payload.get("errors") and not payload.get("data"):
            messages = "; ".join(str(error.get("message") or error) for error in payload["errors"])
            raise XApiError(f"X {operation} 返回错误：{messages}")
        return payload

    def search(self, query: str, *, cursor: str = "", count: int = 20,
               product: str = "Latest") -> dict[str, Any]:
        variables: dict[str, Any] = {
            "rawQuery": query, "count": count, "querySource": "typed_query",
            "product": product, "withGrokTranslatedBio": True,
            "withQuickPromoteEligibilityTweetFields": False,
        }
        if cursor:
            variables["cursor"] = cursor
        return self._request(
            "SearchTimeline", variables, post=True,
            referer=f"{X_ORIGIN}/search?q={quote(query)}&src=typed_query&f=live",
        )

    def detail(self, tweet_id: str, *, cursor: str = "") -> dict[str, Any]:
        variables: dict[str, Any] = {
            "focalTweetId": str(tweet_id), "with_rux_injections": False,
            "rankingMode": "Relevance", "includePromotedContent": True,
            "withCommunity": True, "withQuickPromoteEligibilityTweetFields": True,
            "withBirdwatchNotes": True, "withVoice": True,
        }
        if cursor:
            variables["cursor"] = cursor
        return self._request(
            "TweetDetail", variables, referer=f"{X_ORIGIN}/i/status/{tweet_id}"
        )

    def user_info(self, screen_name: str) -> dict[str, Any]:
        return self._request(
            "UserByScreenName",
            {"screen_name": screen_name, "withGrokTranslatedBio": True},
            referer=f"{X_ORIGIN}/{screen_name}",
        )

    def user_timeline(self, user_id: str, *, cursor: str = "", count: int = 20) -> dict[str, Any]:
        variables: dict[str, Any] = {
            "userId": str(user_id), "count": count, "includePromotedContent": True,
            "withQuickPromoteEligibilityTweetFields": True, "withVoice": True,
        }
        if cursor:
            variables["cursor"] = cursor
        return self._request("UserOriginalsTimeline", variables, referer=f"{X_ORIGIN}/home")

    def close(self) -> None:
        self.session.close()
