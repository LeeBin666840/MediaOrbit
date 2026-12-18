"""Bilibili read-only crawler backed by the lightweight public API client."""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any

from common import crawler_settings as config
from common.crawler_context import source_keyword_var
from common.crawler_contracts import AsyncCrawler as AbstractCrawler
from common.media_utils import logger

from . import repository as store
from .public_client import BilibiliApiError, BilibiliPublicClient


def _text(value: Any) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", str(value or ""))).strip()


def _int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def normalize_video(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize detail, search, popular, and creator-list response shapes."""
    if raw.get("View"):
        return raw

    owner = raw.get("owner") or {}
    stat = raw.get("stat") or {}
    view = {
        "aid": _int(raw.get("aid") or raw.get("id")),
        "bvid": str(raw.get("bvid") or ""),
        "cid": _int(raw.get("cid")),
        "title": _text(raw.get("title")),
        "desc": _text(raw.get("desc") or raw.get("description")),
        "pubdate": _int(raw.get("pubdate") or raw.get("created") or raw.get("senddate")),
        "pic": str(raw.get("pic") or raw.get("cover") or ""),
        "owner": {
            "mid": str(owner.get("mid") or raw.get("mid") or ""),
            "name": str(owner.get("name") or raw.get("author") or ""),
            "face": str(owner.get("face") or ""),
        },
        "stat": {
            "view": _int(stat.get("view") or raw.get("play")),
            "danmaku": _int(stat.get("danmaku") or raw.get("video_review")),
            "reply": _int(stat.get("reply") or raw.get("comment") or raw.get("review")),
            "favorite": _int(stat.get("favorite") or raw.get("favorites")),
            "coin": _int(stat.get("coin") or raw.get("coins")),
            "share": _int(stat.get("share")),
            "like": _int(stat.get("like") or raw.get("like")),
        },
    }
    return {"View": view, "Card": raw.get("Card") or {}}


class BilibiliCrawler(AbstractCrawler):
    """Adapter-compatible async shell around synchronous public GET requests."""

    def __init__(self) -> None:
        self.client: BilibiliPublicClient | None = None
        self.saved_content = 0

    async def start(self) -> None:
        source_keyword_var.set(config.KEYWORDS)
        self.client = BilibiliPublicClient.from_environment(config.COOKIES)
        try:
            mode = config.CRAWLER_TYPE
            if mode == "search":
                await self.search(config.KEYWORDS)
            elif mode == "detail":
                await self.detail(config.KEYWORDS)
            elif mode == "creator":
                await self.creator(config.KEYWORDS)
            elif mode == "popular":
                await self.popular()
            elif mode == "live":
                await self.live(config.KEYWORDS)
            else:
                raise ValueError(f"Bilibili 不支持采集模式: {mode}")
        finally:
            self.client.close()
        logger.info("[Bilibili] 公开数据采集完成，内容 %s 条", self.saved_content)

    @property
    def api(self) -> BilibiliPublicClient:
        if self.client is None:
            raise RuntimeError("Bilibili client 尚未初始化")
        return self.client

    async def _pause(self, seconds: float = 0.45) -> None:
        await asyncio.sleep(seconds)

    async def _save_video(self, raw: dict[str, Any]) -> dict[str, Any]:
        item = normalize_video(raw)
        saved = await store.update_bilibili_video(item)
        if saved:
            self.saved_content += 1
        return item

    async def search(self, keyword: str) -> None:
        logger.info("[Bilibili] 搜索关键词: %s", keyword)
        page = 1
        seen = set()
        page_size = min(20, config.CRAWLER_MAX_NOTES_COUNT)
        while self.saved_content < config.CRAWLER_MAX_NOTES_COUNT:
            data = self.api.search(keyword, page=page, page_size=page_size)
            items = [item for item in data.get("result") or [] if item.get("bvid")]
            if not items:
                break
            before = len(seen)
            for raw in items:
                key = raw.get("bvid") or raw.get("aid")
                if not key or key in seen:
                    continue
                seen.add(key)
                if self.saved_content >= config.CRAWLER_MAX_NOTES_COUNT:
                    break
                item = await self._save_video(raw)
                if config.ENABLE_GET_COMMENTS:
                    await self._collect_comments((item.get("View") or {}).get("aid"))
            if len(seen) == before or self.saved_content >= config.CRAWLER_MAX_NOTES_COUNT:
                break
            total_pages = _int(data.get("numPages"))
            if total_pages and page >= total_pages:
                break
            page += 1
            await self._pause()

    async def detail(self, identifier: str) -> None:
        logger.info("[Bilibili] 获取视频详情: %s", identifier)
        detail = self.api.video_detail(identifier)
        if not detail.get("View"):
            raise BilibiliApiError("视频详情响应缺少 View 数据")
        item = await self._save_video(detail)
        await store.update_up_info(detail)
        if config.ENABLE_GET_COMMENTS:
            await self._collect_comments((item.get("View") or {}).get("aid"))

    async def creator(self, creator_id: str) -> None:
        if not str(creator_id).isdigit():
            raise ValueError("创作者模式需要数字 UID 或 space.bilibili.com/<UID> 链接")
        logger.info("[Bilibili] 获取 UP 主 %s 的公开资料与投稿", creator_id)
        try:
            creator = self.api.creator_info(creator_id)
            if creator:
                await store.update_creator_info(creator)
        except BilibiliApiError as error:
            logger.warning("[Bilibili] UP 主资料接口受限，继续尝试投稿列表: %s", error)

        page = 1
        seen = set()
        page_size = min(30, config.CRAWLER_MAX_NOTES_COUNT)
        while self.saved_content < config.CRAWLER_MAX_NOTES_COUNT:
            data = self.api.creator_videos(creator_id, page=page, page_size=page_size)
            items = (data.get("list") or {}).get("vlist") or []
            if not items:
                break
            before = len(seen)
            for raw in items:
                key = raw.get("bvid") or raw.get("aid")
                if not key or key in seen:
                    continue
                seen.add(key)
                if self.saved_content >= config.CRAWLER_MAX_NOTES_COUNT:
                    break
                item = await self._save_video(raw)
                if config.ENABLE_GET_COMMENTS:
                    await self._collect_comments((item.get("View") or {}).get("aid"))
            total = _int((data.get("page") or {}).get("count"))
            if len(seen) == before or (total and page * page_size >= total) or len(items) < page_size:
                break
            page += 1
            await self._pause(0.8)

    async def popular(self) -> None:
        logger.info("[Bilibili] 获取全站热门视频")
        page = 1
        seen = set()
        page_size = min(20, config.CRAWLER_MAX_NOTES_COUNT)
        while self.saved_content < config.CRAWLER_MAX_NOTES_COUNT:
            data = self.api.popular(page=page, page_size=page_size)
            items = data.get("list") or []
            if not items:
                break
            before = len(seen)
            for raw in items:
                key = raw.get("bvid") or raw.get("aid")
                if not key or key in seen:
                    continue
                seen.add(key)
                if self.saved_content >= config.CRAWLER_MAX_NOTES_COUNT:
                    break
                item = await self._save_video(raw)
                if config.ENABLE_GET_COMMENTS:
                    await self._collect_comments((item.get("View") or {}).get("aid"))
            if len(seen) == before or data.get("no_more") or len(items) < page_size:
                break
            page += 1
            await self._pause()

    async def live(self, value: str) -> None:
        match = re.search(r"live\.bilibili\.com/(\d+)", value, re.I)
        room_id = match.group(1) if match else value.strip()
        if not room_id.isdigit():
            raise ValueError("直播模式需要直播间数字 ID 或 live.bilibili.com/<ID> 链接")
        initialized = self.api.live_room_init(room_id)
        actual_room_id = str(initialized.get("room_id") or room_id)
        info = self.api.live_room_info(actual_room_id)
        room = info.get("room_info") or {}
        anchor = ((info.get("anchor_info") or {}).get("base_info") or {})
        record = {
            "video_id": f"live:{actual_room_id}",
            "video_type": "live",
            "title": room.get("title", ""),
            "desc": " / ".join(filter(None, [room.get("parent_area_name"), room.get("area_name")])),
            "create_time": room.get("live_start_time") or 0,
            "user_id": str(anchor.get("uid") or initialized.get("uid") or ""),
            "nickname": anchor.get("uname", ""),
            "avatar": anchor.get("face", ""),
            "video_play_count": room.get("online") or 0,
            "video_url": f"https://live.bilibili.com/{actual_room_id}",
            "video_cover_url": room.get("cover") or room.get("keyframe") or "",
            "source_keyword": config.KEYWORDS,
            "live_status": initialized.get("live_status"),
        }
        if await store.update_bilibili_public_record(record):
            self.saved_content += 1
        await store.update_creator_info({
            "mid": record["user_id"],
            "name": record["nickname"],
            "face": record["avatar"],
            "sign": "",
        })

    async def _collect_comments(self, aid: Any) -> None:
        if not aid:
            return
        max_count = config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES
        collected = 0
        page = 1
        seen: set[str] = set()
        while collected < max_count:
            data = self.api.comments(aid, page=page)
            replies = data.get("replies") or []
            if not replies:
                break
            fresh = [reply for reply in replies if str(reply.get("rpid")) not in seen]
            for reply in fresh:
                seen.add(str(reply.get("rpid")))
            if not fresh:
                break
            remaining = max_count - collected
            await store.batch_update_bilibili_video_comments(aid, fresh[:remaining])
            collected += min(len(fresh), remaining)

            if config.ENABLE_GET_SUB_COMMENTS and collected < max_count:
                for reply in fresh:
                    collected += await self._collect_sub_comments(
                        aid, reply, max_count - collected, seen
                    )
                    if collected >= max_count:
                        break
            if collected >= max_count or len(replies) < 20:
                break
            page += 1
            await self._pause()
        logger.info("[Bilibili] 视频 %s 已保存评论/回复 %s 条", aid, collected)

    async def _collect_sub_comments(
        self,
        aid: Any,
        root_reply: dict[str, Any],
        remaining: int,
        seen: set[str],
    ) -> int:
        if remaining <= 0 or _int(root_reply.get("rcount")) <= 0:
            return 0
        saved = 0
        page = 1
        root_id = root_reply.get("rpid")
        while saved < remaining:
            data = self.api.sub_comments(aid, root_id, page=page)
            replies = data.get("replies") or []
            fresh = [reply for reply in replies if str(reply.get("rpid")) not in seen]
            if not fresh:
                break
            for reply in fresh:
                seen.add(str(reply.get("rpid")))
            batch = fresh[: remaining - saved]
            await store.batch_update_bilibili_video_comments(aid, batch)
            saved += len(batch)
            if len(replies) < 20:
                break
            page += 1
            await self._pause(0.25)
        return saved
