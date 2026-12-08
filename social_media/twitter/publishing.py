"""Confirmed text-only publishing. No automatic mutation retry or rollback.

Request shape is independently integrated from the public cv-cat/XApis reference:
https://github.com/cv-cat/XApis/blob/master/x_apis/x_write_api.py
Draft bodies and credentials remain in memory. Receipts contain only hashes,
account identity, progress and public links, under the ignored output/state tree.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from common.paths import OUTPUT_ROOT
from .x_client import XApiError, XReadClient, GRAPHQL_BASE, X_ORIGIN


class PublishRejected(XApiError):
    """Explicit server rejection; no automatic retry even in this case."""


class PublishUncertain(XApiError):
    """A mutation may have succeeded; the user must check X before resending."""


_URL = re.compile(r"https?://[^\s\u3000-\u303f\uff00-\uffef]+", re.I)
_LIGHT = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))


def tweet_weight(text: str) -> int:
    """Local v3-style estimate; X still makes the authoritative length check."""
    def plain(value):
        weight, joined, flag = 0, False, False
        for char in value:
            cp = ord(char)
            if cp == 0x200D:
                joined = True
                continue
            if cp in {0xFE0E, 0xFE0F, 0x20E3} or 0x1F3FB <= cp <= 0x1F3FF:
                if cp == 0x20E3:
                    weight += 1  # digit/keycap base weighs 1; sequence weighs 2
                continue
            if joined:
                joined = False
                continue
            if 0x1F1E6 <= cp <= 0x1F1FF:
                weight += 0 if flag else 2
                flag = not flag
                continue
            flag = False
            weight += 1 if any(lo <= cp <= hi for lo, hi in _LIGHT) else 2
        return weight

    text = unicodedata.normalize("NFC", text)
    weight, cursor = 0, 0
    for match in _URL.finditer(text):
        url = match.group().rstrip(".,!?;:)]}")
        weight += plain(text[cursor:match.start()]) + 23
        cursor = match.start() + len(url)
    return weight + plain(text[cursor:])


def parse_reply_target(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if value.isdigit() and len(value) <= 25:
        return value
    parsed = urlsplit(value)
    if parsed.scheme in {"http", "https"} and parsed.hostname in {
        "x.com", "www.x.com", "twitter.com", "www.twitter.com",
    }:
        match = re.fullmatch(r"/(?:[A-Za-z0-9_]{1,15}|i)/status/(\d{1,25})/?", parsed.path)
        if match:
            return match.group(1)
    raise ValueError("回复目标必须是 X 推文链接或数字 ID")


def validate_draft(mode: str, text: str, reply_to: str = "", interval: float = 2,
                   allow_long: bool = False) -> dict:
    if mode not in {"thread", "post", "reply"}:
        raise ValueError("发布模式只能是 Thread、单条发帖或回复")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or len(text) > 100000:
        raise ValueError("请输入正文，总长度不能超过 100000 字符")
    parts = re.split(r"(?m)^\s*---[ \t]*$", text) if mode == "thread" else [text]
    parts = [unicodedata.normalize("NFC", part.strip()) for part in parts]
    if any(not part for part in parts):
        raise ValueError("分隔符之间不能有空帖，请移除开头、结尾或连续的 ---")
    if mode == "thread" and not 2 <= len(parts) <= 25:
        raise ValueError("Thread 需要 2～25 条，用单独一行 --- 分隔；一条请选单条发帖")
    weights = [tweet_weight(part) for part in parts]
    for index, (part, weight) in enumerate(zip(parts, weights), 1):
        if any(char in part for char in ("\x00", "\ufffe", "\uffff")):
            raise ValueError(f"第 {index} 条含有不允许的字符")
        if len(part) > 25000:
            raise ValueError(f"第 {index} 条超过本工具的 25000 字符上限")
        if weight > 280 and not allow_long:
            raise ValueError(f"第 {index} 条预计权重 {weight}，超过 280；请拆分或确认账号支持 Premium 长推")
    interval = float(interval)
    if not math.isfinite(interval) or not 2 <= interval <= 60:
        raise ValueError("发布间隔必须在 2～60 秒之间")
    parent = parse_reply_target(reply_to)
    if mode == "reply" and not parent:
        raise ValueError("回复模式必须填写目标推文")
    if mode == "post" and parent:
        raise ValueError("单条发帖不应设置回复目标，请改选回复模式")
    return {"mode": mode, "posts": parts, "weights": weights, "reply_to": parent,
            "interval": interval, "allow_long": bool(allow_long)}


class XPublishClient(XReadClient):
    def viewer(self) -> dict:
        if not self.logged_in:
            raise PublishRejected("发布需要本机 X Cookie：auth_token 和 ct0")
        payload = self._request("Viewer", {"withCommunitiesMemberships": True})
        user = (((payload.get("data") or {}).get("viewer") or {}).get("user_results") or {}).get("result") or {}
        legacy = user.get("legacy") or {}
        core = user.get("core") or {}
        account_id = str(user.get("rest_id") or legacy.get("id_str") or "")
        handle = str(core.get("screen_name") or legacy.get("screen_name") or "")
        if not account_id.isdigit() or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
            raise PublishRejected("无法核对当前 X 账号，请更新 Cookie 后重新预览")
        return {"id": account_id, "handle": handle, "name": str(core.get("name") or legacy.get("name") or handle)}

    def create_post(self, text: str, *, reply_to: str = "", long: bool = False) -> str:
        if not self.logged_in:
            raise PublishRejected("不能使用访客登录发布")
        operation = "CreateNoteTweet" if long else "CreateTweet"
        query_id, features = self._operation(operation)
        path = f"/i/api/graphql/{query_id}/{operation}"
        variables = {
            "tweet_text": text,
            "media": {"media_entities": [], "possibly_sensitive": False},
            "semantic_annotation_ids": [], "disallowed_reply_options": None,
            "semantic_annotation_options": {"source": "UniversalLink"},
        }
        if reply_to:
            variables["reply"] = {"in_reply_to_tweet_id": reply_to, "exclude_reply_user_ids": []}
        # Prepare/sign BEFORE issuing the mutation. Never use _request(): its
        # read-only 404 refresh/retry is unsafe for mutations.
        headers = self._headers("POST", path, f"{X_ORIGIN}/home")
        try:
            response = self.session.post(
                f"{GRAPHQL_BASE}/{query_id}/{operation}", headers=headers,
                cookies=self.cookies, json={"variables": variables, "features": features, "queryId": query_id},
                proxies=self.proxies, timeout=30,
            )
        except Exception as exc:
            raise PublishUncertain("发布请求网络中断，结果未知；请先去 X 检查，禁止直接重发") from exc
        if response.status_code in {400, 401, 403, 404, 429}:
            raise PublishRejected(f"X 拒绝发布（HTTP {response.status_code}）；已停止，不会自动重试")
        if response.status_code != 200:
            raise PublishUncertain(f"发布返回 HTTP {response.status_code}，结果未知；请先检查 X")
        try:
            payload = response.json()
            data = payload.get("data") or {}
            created = data.get("notetweet_create" if long else "create_tweet") or {}
            result = (created.get("tweet_results") or {}).get("result") or {}
            result = result.get("tweet") or result
            tweet_id = str(result.get("rest_id") or (result.get("legacy") or {}).get("id_str") or "")
            if tweet_id.isdigit():
                return tweet_id
            if payload.get("errors") and not data:
                codes = [str(item.get("code", "unknown")) for item in payload["errors"] if isinstance(item, dict)]
                raise PublishRejected(f"X 发布被拒绝（错误码 {', '.join(codes)}），请检查账号权限、正文或登录态")
        except PublishRejected:
            raise
        except Exception as exc:
            raise PublishUncertain("发布响应无法解析，结果未知；请先检查 X") from exc
        raise PublishUncertain("响应没有新推文 ID，结果未知；请先检查 X")


class PublicationService:
    """Single-use previews + durable receipts; restart never resumes mutations."""
    def __init__(self, submit, directory: Path | None = None, client_factory=None):
        self.submit = submit
        self.directory = directory or OUTPUT_ROOT / "state" / "twitter_publish"
        self.client_factory = client_factory or (lambda: XPublishClient.from_environment()[0])
        self._drafts: dict[str, dict] = {}
        self._active: set[str] = set()
        self._lock = threading.RLock()

    def _path(self, token: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("无效的发布凭据")
        return self.directory / f"{token}.json"

    def _write(self, receipt):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(receipt["id"])
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    def get(self, token: str) -> dict:
        with self._lock:
            receipt = json.loads(self._path(token).read_text(encoding="utf-8"))
            if receipt["status"] in {"queued", "running"} and token not in self._active:
                receipt.update(status="uncertain", uncertain=True,
                               message="服务已中断；不会自动续发，请核对 X 主页及已发布链接")
                self._write(receipt)
            return receipt

    def history(self) -> list[dict]:
        if not self.directory.exists():
            return []
        paths = sorted(self.directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]
        return [self.get(path.stem) for path in paths]

    @staticmethod
    def _cookie_hash(client) -> str:
        return hashlib.sha256(json.dumps(client.cookies, sort_keys=True).encode()).hexdigest()

    def prepare(self, draft: dict) -> dict:
        client = self.client_factory()
        try:
            account = client.viewer()
            # Discover current mutation IDs before any external write; a failed
            # refresh stops the preview instead of retrying a submitted post.
            operations = {"CreateNoteTweet" if weight > 280 else "CreateTweet" for weight in draft["weights"]}
            client.refresh_operations(required_operations=operations)
            cookie_hash = self._cookie_hash(client)
        finally:
            client.close()
        token = secrets.token_hex(16)
        with self._lock:
            now = time.time()
            self._drafts = {key: value for key, value in self._drafts.items() if value["expires"] > now}
            if len(self._drafts) >= 100:
                raise ValueError("预览数量过多，请稍后重试")
            self._drafts[token] = {"draft": draft, "account": account, "cookie_hash": cookie_hash, "expires": now + 900}
        return {"token": token, "account": account, "posts": draft["posts"], "weights": draft["weights"],
                "reply_to": draft["reply_to"], "mode": draft["mode"], "expires_in": 900}

    def start(self, token: str, *, confirmed: bool, expected_account: str) -> dict:
        if not confirmed:
            raise ValueError("请先预览并人工确认发布账号和正文")
        with self._lock:
            if self._path(token).exists():
                return self.get(token)  # repeated request cannot resend
            prepared = self._drafts.get(token)
            if not prepared or prepared["expires"] <= time.time():
                raise ValueError("预览已过期或服务已重启，请重新预览并确认")
            if expected_account != prepared["account"]["id"]:
                raise ValueError("确认账号与预览账号不一致")
            draft = prepared["draft"]
            receipt = {
                "id": token, "status": "queued", "account": prepared["account"], "mode": draft["mode"],
                "total": len(draft["posts"]), "published": [], "reply_to": draft["reply_to"],
                "text_sha256": hashlib.sha256(json.dumps(draft["posts"], ensure_ascii=False).encode()).hexdigest(),
                "created_at": time.time(), "failed_index": None, "uncertain": False, "message": "已确认，等待发布",
            }
            self._write(receipt)  # persist before enqueue/send
            self._active.add(token)
            try:
                self.submit(self._run, token, prepared)
            except Exception:
                self._active.discard(token)
                receipt.update(status="failed", message="无法加入发布队列，未发送任何帖子")
                self._write(receipt)
                raise ValueError(receipt["message"])
            finally:
                self._drafts.pop(token, None)
            return self.get(token)

    def _run(self, token: str, prepared: dict):
        client, receipt = None, self.get(token)
        index, mutation_started = 0, False
        try:
            client = self.client_factory()
            if self._cookie_hash(client) != prepared["cookie_hash"]:
                raise PublishRejected("Cookie 在预览后发生变化，请重新核对账号")
            account = client.viewer()
            if account["id"] != prepared["account"]["id"]:
                raise PublishRejected("登录账号已变化，已停止发布")
            draft, parent = prepared["draft"], prepared["draft"]["reply_to"]
            for index, (text, weight) in enumerate(zip(draft["posts"], draft["weights"]), 1):
                if index > 1:
                    time.sleep(draft["interval"])
                receipt.update(status="running", current_index=index, message=f"正在发布第 {index}/{receipt['total']} 条")
                self._write(receipt)
                mutation_started = True
                tweet_id = client.create_post(text, reply_to=parent, long=weight > 280)
                parent = tweet_id
                receipt["published"].append({"index": index, "id": tweet_id,
                                             "url": f"https://x.com/{account['handle']}/status/{tweet_id}"})
                self._write(receipt)
                mutation_started = False
            receipt.update(status="completed", message=f"已发布 {receipt['total']} 条；可打开下方链接查看")
        except Exception as exc:
            uncertain = isinstance(exc, PublishUncertain) or (mutation_started and not isinstance(exc, PublishRejected))
            # Never put raw HTTP errors or credentials in the receipt/UI.
            message = str(exc) if isinstance(exc, (PublishUncertain, PublishRejected)) else "发布流程异常，已停止；请检查 X 主页，不会自动重试"
            receipt.update(status="uncertain" if uncertain else ("partial" if receipt["published"] else "failed"),
                           failed_index=index or None, uncertain=uncertain, message=message)
        finally:
            with self._lock:
                try:
                    receipt["finished_at"] = time.time()
                    self._write(receipt)
                finally:
                    self._active.discard(token)
                    if client is not None:
                        client.close()
