"""Lightweight read-only Bilibili Web API client.

The client intentionally exposes only public retrieval endpoints.  Account
actions (posting, liking, gifting, messaging, and login automation) do not
belong in the crawler integration.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import secrets
import time
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import quote

from curl_cffi import requests

from common.env import load_project_env
from .help import BilibiliSign


load_project_env()


MAIN_API = "https://api.bilibili.com"
LIVE_API = "https://api.live.bilibili.com"


class BilibiliApiError(RuntimeError):
    """A public endpoint returned an HTTP or Bilibili application error."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


def _cookie_dict(raw_cookie: str) -> dict[str, str]:
    parsed = SimpleCookie()
    parsed.load(raw_cookie or "")
    return {name: morsel.value for name, morsel in parsed.items()}


def _b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


def _browser_fingerprint_params() -> dict[str, str]:
    """Return the empty-interaction fingerprint sent by a freshly opened page."""
    offset = random.randint(40, 320)
    interaction = {
        "ds": [],
        "wh": [random.randint(7550, 7850), random.randint(9000, 9200), 0],
        "of": [offset, offset * 2, offset],
    }
    webgl_version = "WebGL 1.0 (OpenGL ES 2.0 Chromium)"
    renderer = (
        "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 Direct3D11 vs_5_0 ps_5_0, D3D11)"
        "Google Inc. (NVIDIA)"
    )
    return {
        "dm_img_list": "[]",
        "dm_img_str": _b64(webgl_version),
        "dm_cover_img_str": _b64(renderer[:-1]),
        "dm_img_inter": json.dumps(interaction, separators=(",", ":")),
    }


class BilibiliPublicClient:
    """Small synchronous client used from the platform worker thread."""

    def __init__(
        self,
        *,
        cookie: str = "",
        proxy: str = "",
        timeout: float = 20.0,
        retries: int = 3,
    ) -> None:
        self.timeout = timeout
        self.retries = max(1, retries)
        self.proxy = proxy.strip()
        self.session = requests.Session(impersonate="chrome")
        self.session.trust_env = False
        self.headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Origin": "https://www.bilibili.com",
            "Referer": "https://www.bilibili.com/",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        }
        if cookie:
            self.session.cookies.update(_cookie_dict(cookie))
        self._signer: BilibiliSign | None = None
        self._signer_created_at = 0.0
        self._bootstrap_device()

    @classmethod
    def from_environment(cls, configured_cookie: str = "") -> "BilibiliPublicClient":
        cookie = configured_cookie or os.getenv("BILIBILI_COOKIE", "")
        proxy = os.getenv("BILIBILI_PROXY", "")
        return cls(cookie=cookie, proxy=proxy)

    def close(self) -> None:
        self.session.close()

    def _request_options(self) -> dict[str, Any]:
        if not self.proxy or self.proxy.lower() == "direct":
            return {}
        return {"proxies": {"http": self.proxy, "https": self.proxy}}

    def _bootstrap_device(self) -> None:
        """Acquire server-issued anonymous device identifiers when available."""
        try:
            response = self.session.get(
                f"{MAIN_API}/x/frontend/finger/spi",
                headers=self.headers,
                timeout=self.timeout,
                **self._request_options(),
            )
            document = response.json()
            device = document.get("data") or {}
            cookies = {
                "buvid3": device.get("b_3", ""),
                "buvid4": device.get("b_4", ""),
                "b_nut": str(int(time.time())),
                "browser_resolution": "1920-1080",
                "CURRENT_FNVAL": "4048",
                "b_lsid": f"{secrets.token_hex(4).upper()}_{int(time.time() * 1000):X}",
            }
            self.session.cookies.update({key: value for key, value in cookies.items() if value})
        except Exception:
            # Search/detail/live still work when the optional fingerprint endpoint
            # is temporarily unavailable, so initialization must not be fatal.
            return

    def _json_get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        referer: str | None = None,
        allowed_codes: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        headers = dict(self.headers)
        if referer:
            headers["Referer"] = referer
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                response = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                    **self._request_options(),
                )
                if response.status_code in {412, 429} or response.status_code >= 500:
                    raise BilibiliApiError(
                        f"HTTP {response.status_code}，B站触发限流或服务暂不可用",
                        code=response.status_code,
                    )
                response.raise_for_status()
                try:
                    document = response.json()
                except Exception as error:
                    raise BilibiliApiError(
                        f"接口返回非 JSON 内容（HTTP {response.status_code}）"
                    ) from error
                code = int(document.get("code", 0))
                if code != 0 and code not in allowed_codes:
                    message = document.get("message") or document.get("msg") or "未知错误"
                    raise BilibiliApiError(f"B站接口错误 {code}: {message}", code=code)
                return document
            except Exception as error:
                last_error = error
                retryable = not isinstance(error, BilibiliApiError) or error.code in {
                    -352, -412, -799, 412, 429, 500, 502, 503, 504,
                }
                if attempt >= self.retries or not retryable:
                    break
                time.sleep(min(6.0, 1.25 * attempt + random.random()))
        if isinstance(last_error, BilibiliApiError):
            raise last_error
        raise BilibiliApiError(f"请求失败: {last_error}") from last_error

    def _get_signer(self, *, force: bool = False) -> BilibiliSign:
        if self._signer and not force and time.time() - self._signer_created_at < 600:
            return self._signer
        nav = self._json_get(
            f"{MAIN_API}/x/web-interface/nav",
            allowed_codes=(-101,),
        )
        wbi = (nav.get("data") or {}).get("wbi_img") or {}
        img_key = str(wbi.get("img_url") or "").rsplit("/", 1)[-1].split(".", 1)[0]
        sub_key = str(wbi.get("sub_url") or "").rsplit("/", 1)[-1].split(".", 1)[0]
        if not img_key or not sub_key:
            raise BilibiliApiError("无法从导航接口取得 WBI 密钥")
        self._signer = BilibiliSign(img_key, sub_key)
        self._signer_created_at = time.time()
        return self._signer

    def _signed_get(
        self,
        url: str,
        params: dict[str, Any],
        *,
        referer: str | None = None,
    ) -> dict[str, Any]:
        signed = self._get_signer().sign(dict(params))
        try:
            return self._json_get(url, params=signed, referer=referer)
        except BilibiliApiError as error:
            if error.code not in {-352, -403}:
                raise
            signed = self._get_signer(force=True).sign(dict(params))
            return self._json_get(url, params=signed, referer=referer)

    def search(self, keyword: str, *, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        params = {
            "keyword": keyword,
            "search_type": "video",
            "page": page,
            "page_size": min(50, max(1, page_size)),
            "order": "totalrank",
            "platform": "pc",
        }
        return self._signed_get(
            f"{MAIN_API}/x/web-interface/wbi/search/type",
            params,
            referer=f"https://search.bilibili.com/all?keyword={quote(keyword)}",
        ).get("data") or {}

    def video_detail(self, identifier: str | int) -> dict[str, Any]:
        value = str(identifier).strip()
        if re.match(r"https?://b23\.tv/", value, re.I):
            response = self.session.get(
                value,
                headers=self.headers,
                timeout=self.timeout,
                allow_redirects=True,
                **self._request_options(),
            )
            match = re.search(
                r"/video/((?:BV[0-9A-Za-z]+)|(?:av\d+))", str(response.url), re.I
            )
            if not match:
                raise BilibiliApiError("B站短链接未跳转到可识别的视频地址")
            value = match.group(1)
        params = {"bvid": value} if re.fullmatch(r"BV[0-9A-Za-z]+", value, re.I) else {
            "aid": value.removeprefix("av").removeprefix("AV")
        }
        return self._json_get(
            f"{MAIN_API}/x/web-interface/view/detail",
            params=params,
            referer=f"https://www.bilibili.com/video/{value}",
        ).get("data") or {}

    def comments(self, aid: int | str, *, page: int = 1, mode: int = 3) -> dict[str, Any]:
        params: dict[str, Any] = {
            "oid": aid,
            "type": 1,
            "mode": mode,
            "plat": 1,
            "seek_rpid": "",
            "pagination_str": '{"offset":""}',
            "web_location": "1315875",
        }
        if page > 1:
            params["next"] = page
        return self._signed_get(
            f"{MAIN_API}/x/v2/reply/wbi/main",
            params,
            referer="https://www.bilibili.com/",
        ).get("data") or {}

    def sub_comments(self, aid: int | str, root: int | str, *, page: int = 1) -> dict[str, Any]:
        return self._json_get(
            f"{MAIN_API}/x/v2/reply/reply",
            params={"oid": aid, "type": 1, "root": root, "pn": page, "ps": 20},
            referer="https://www.bilibili.com/",
        ).get("data") or {}

    def creator_info(self, mid: int | str) -> dict[str, Any]:
        params = {
            "mid": mid,
            "token": "",
            "platform": "web",
            "web_location": "1550101",
            **_browser_fingerprint_params(),
        }
        return self._signed_get(
            f"{MAIN_API}/x/space/wbi/acc/info",
            params,
            referer=f"https://space.bilibili.com/{mid}",
        ).get("data") or {}

    def creator_videos(
        self,
        mid: int | str,
        *,
        page: int = 1,
        page_size: int = 30,
    ) -> dict[str, Any]:
        params = {
            "mid": mid,
            "pn": page,
            "ps": min(50, max(1, page_size)),
            "tid": 0,
            "special_type": "",
            "order": "pubdate",
            "index": 0,
            "keyword": "",
            "order_avoided": "true",
            "platform": "web",
            "web_location": "333.1387",
            **_browser_fingerprint_params(),
        }
        return self._signed_get(
            f"{MAIN_API}/x/space/wbi/arc/search",
            params,
            referer=f"https://space.bilibili.com/{mid}/video",
        ).get("data") or {}

    def popular(self, *, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        return self._signed_get(
            f"{MAIN_API}/x/web-interface/popular",
            {"pn": page, "ps": min(50, max(1, page_size)), "web_location": "333.934"},
            referer="https://www.bilibili.com/v/popular/all/",
        ).get("data") or {}

    def live_room_init(self, room_id: int | str) -> dict[str, Any]:
        return self._json_get(
            f"{LIVE_API}/room/v1/Room/room_init",
            params={"id": room_id},
            referer=f"https://live.bilibili.com/{room_id}",
        ).get("data") or {}

    def live_room_info(self, room_id: int | str) -> dict[str, Any]:
        params = {"room_id": room_id, "web_location": "444.8"}
        return self._signed_get(
            f"{LIVE_API}/xlive/web-room/v1/index/getInfoByRoom",
            params,
            referer=f"https://live.bilibili.com/{room_id}",
        ).get("data") or {}
