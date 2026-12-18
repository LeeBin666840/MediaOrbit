"""Integrated X search/detail/creator/comment crawler."""

from __future__ import annotations

import asyncio
import re

from common import crawler_settings as config
from common.crawler_context import source_keyword_var
from common.crawler_contracts import AsyncCrawler
from common.media_utils import logger

from . import repository as store
from .parser import (
    extract_cursor,
    extract_tweets,
    extract_users,
    normalize_comment,
    normalize_tweet,
    normalize_user,
)
from .x_client import XApiError, XReadClient


_STATUS_RE = re.compile(r"(?:twitter|x)\.com/(?:#!/)?[A-Za-z0-9_]+/status(?:es)?/(\d+)", re.I)
_PROFILE_RE = re.compile(r"(?:twitter|x)\.com/@?([A-Za-z0-9_]{1,15})(?:[/?#]|$)", re.I)


def parse_tweet_id(value: str) -> str:
    value = str(value or "").strip()
    if value.isdigit():
        return value
    match = _STATUS_RE.search(value)
    if not match:
        raise ValueError("X 详情模式需要推文 ID 或 /账号/status/ID 链接")
    return match.group(1)


def parse_screen_name(value: str) -> str:
    value = str(value or "").strip().rstrip("/")
    match = _PROFILE_RE.search(value)
    if match:
        return match.group(1).lower()
    candidate = value.lstrip("@").split("?", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", candidate):
        raise ValueError("X 创作者模式需要 @用户名、用户名或主页链接")
    return candidate.lower()


class TwitterEngine(AsyncCrawler):
    def __init__(self) -> None:
        self.client: XReadClient | None = None
        self.saved_content = 0

    @property
    def api(self) -> XReadClient:
        if self.client is None:
            raise RuntimeError("X client 尚未初始化")
        return self.client

    async def start(self) -> None:
        source_keyword_var.set(config.KEYWORDS)
        self.client, cookie_source = XReadClient.from_environment(
            config.COOKIES, use_cookie=config.LOGIN_TYPE == "cookie"
        )
        if cookie_source:
            logger.info("[X] 已读取本机 Cookie：%s（不记录明文）", cookie_source)
        else:
            logger.warning("[X] 未找到登录 Cookie，将尝试公开访客接口；搜索和评论通常需要登录")
        try:
            mode = config.CRAWLER_TYPE
            if mode == "search":
                await self.search(config.KEYWORDS)
            elif mode == "detail":
                await self.detail(parse_tweet_id(config.KEYWORDS))
            elif mode == "creator":
                await self.creator(parse_screen_name(config.KEYWORDS))
            else:
                raise ValueError(f"X 不支持采集模式: {mode}")
        finally:
            self.client.close()
        logger.info("[X] 数据采集完成，内容 %s 条", self.saved_content)

    async def _save_tweet(self, raw: dict) -> dict:
        item = normalize_tweet(raw)
        if not item["id"]:
            return item
        if await store.save_tweet(item):
            self.saved_content += 1
        await store.save_tweet_media(item["id"], item["media"])
        users = extract_users(raw)
        if users:
            await store.save_user(normalize_user(users[0]))
        return item

    async def search(self, query: str) -> None:
        logger.info("[X] 搜索 Latest：%s", query)
        cursor = ""
        seen_cursors = {cursor}
        while self.saved_content < config.CRAWLER_MAX_NOTES_COUNT:
            response = self.api.search(query, cursor=cursor, count=min(20, config.CRAWLER_MAX_NOTES_COUNT))
            tweets = extract_tweets(response)
            if not tweets:
                break
            for tweet in tweets:
                if self.saved_content >= config.CRAWLER_MAX_NOTES_COUNT:
                    break
                await self._save_tweet(tweet)
            next_cursor = extract_cursor(response)
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
            await asyncio.sleep(0.8)

    async def detail(self, tweet_id: str) -> None:
        logger.info("[X] 获取推文详情：%s", tweet_id)
        response = self.api.detail(tweet_id)
        tweets = extract_tweets(response)
        focal = next((tweet for tweet in tweets if str(tweet.get("rest_id")) == tweet_id), None)
        if focal is None:
            raise XApiError("X 详情响应中没有目标推文，可能已删除、不可见或 Cookie 失效")
        await self._save_tweet(focal)
        if config.ENABLE_GET_COMMENTS:
            await self._collect_comments(tweet_id, first_response=response)

    async def creator(self, screen_name: str) -> None:
        logger.info("[X] 获取创作者 @%s 的资料与作品", screen_name)
        user_response = self.api.user_info(screen_name)
        users = extract_users(user_response)
        if not users:
            raise XApiError(f"X 未返回创作者 @{screen_name}")
        user = users[0]
        await store.save_user(normalize_user(user))
        user_id = str(user.get("rest_id") or "")
        cursor = ""
        seen_cursors = {cursor}
        while self.saved_content < config.CRAWLER_MAX_NOTES_COUNT:
            response = self.api.user_timeline(
                user_id, cursor=cursor,
                count=min(20, config.CRAWLER_MAX_NOTES_COUNT - self.saved_content),
            )
            tweets = extract_tweets(response)
            if not tweets:
                break
            for tweet in tweets:
                if self.saved_content >= config.CRAWLER_MAX_NOTES_COUNT:
                    break
                item = await self._save_tweet(tweet)
                if config.ENABLE_GET_COMMENTS and item.get("id"):
                    await self._collect_comments(item["id"])
            next_cursor = extract_cursor(response)
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
            await asyncio.sleep(0.8)

    async def _collect_comments(self, tweet_id: str, *, first_response: dict | None = None) -> None:
        logger.info("[X] 采集推文 %s 的公开评论", tweet_id)
        cursor = ""
        seen_cursors = {cursor}
        response = first_response
        collected = 0
        seen: set[str] = set()
        limit = config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES
        while collected < limit:
            if response is None:
                response = self.api.detail(tweet_id, cursor=cursor)
            comments = []
            for raw in extract_tweets(response):
                item = normalize_tweet(raw)
                if item["id"] == tweet_id or item["id"] in seen:
                    continue
                is_direct = item["reply_to_id"] == tweet_id
                is_nested = item["conversation_id"] == tweet_id
                if not is_direct and not (config.ENABLE_GET_SUB_COMMENTS and is_nested):
                    continue
                seen.add(item["id"])
                comments.append(normalize_comment(raw, tweet_id))
                if collected + len(comments) >= limit:
                    break
            collected += await store.save_tweet_comments(comments)
            next_cursor = extract_cursor(response)
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor, response = next_cursor, None
            await asyncio.sleep(0.8)
        logger.info("[X] 推文 %s 已写入评论 %s 条", tweet_id, collected)
