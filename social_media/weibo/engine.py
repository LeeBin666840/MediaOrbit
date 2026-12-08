import asyncio
import os
import random
from asyncio import Task
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import (BrowserContext, BrowserType, Page, Playwright,
                                  async_playwright)

from common import crawler_settings as config
from common.crawler_contracts import AsyncCrawler as AbstractCrawler
from proxy_pool.crawler_proxy import IpInfoModel, create_ip_pool
from . import repository as weibo_store
from common import media_utils as utils
from common.cdp_browser import CDPBrowserManager
from common.crawler_context import crawler_type_var, current_runtime, source_keyword_var

from .client import WeiboClient
from .exception import DataFetchError
from .field import SearchType
from .help import filter_search_result_card
from .login import WeiboLogin


class WeiboCrawler(AbstractCrawler):
    context_page: Page
    wb_client: WeiboClient
    browser_context: BrowserContext
    cdp_manager: Optional[CDPBrowserManager]

    def __init__(self):
        self.index_url = "https://www.weibo.com"
        self.mobile_index_url = "https://m.weibo.cn"
        self.user_agent = utils.get_user_agent()
        self.mobile_user_agent = utils.get_mobile_user_agent()
        self.cdp_manager = None
        self._selected_note_ids: List[str] = []

    async def start(self):
        playwright_proxy_format, httpx_proxy_format = None, None
        if config.ENABLE_IP_PROXY:
            ip_proxy_pool = await create_ip_pool(config.IP_PROXY_POOL_COUNT, enable_validate_ip=True)
            ip_proxy_info: IpInfoModel = await ip_proxy_pool.get_proxy()
            playwright_proxy_format, httpx_proxy_format = self.format_proxy_info(ip_proxy_info)

        async with async_playwright() as playwright:
            # 根据配置选择启动模式
            if config.ENABLE_CDP_MODE:
                utils.logger.info("[WeiboCrawler] 使用CDP模式启动浏览器")
                self.browser_context = await self.launch_browser_with_cdp(
                    playwright, playwright_proxy_format, self.mobile_user_agent,
                    headless=config.CDP_HEADLESS
                )
            else:
                utils.logger.info("[WeiboCrawler] 使用标准模式启动浏览器")
                # Launch a browser context.
                chromium = playwright.chromium
                self.browser_context = await self.launch_browser(
                    chromium,
                    None,
                    self.mobile_user_agent,
                    headless=config.HEADLESS
                )
            # stealth.min.js is a js script to prevent the website from detecting the crawler.
            await self.browser_context.add_init_script(path=str(config.STEALTH_JS_PATH))
            self.context_page = await self.browser_context.new_page()
            await self.context_page.goto(self.mobile_index_url)

            # Create a client to interact with the xiaohongshu website.
            self.wb_client = await self.create_weibo_client(httpx_proxy_format)
            if not await self.wb_client.pong() and config.LOGIN_TYPE != "public":
                login_obj = WeiboLogin(
                    login_type=config.LOGIN_TYPE,
                    login_phone="",  # your phone number
                    browser_context=self.browser_context,
                    context_page=self.context_page,
                    cookie_str=config.COOKIES
                )
                await login_obj.begin()

                # 登录成功后重定向到手机端的网站，再更新手机端登录成功的cookie
                utils.logger.info("[WeiboCrawler.start] redirect weibo mobile homepage and update cookies on mobile platform")
                await self.context_page.goto(self.mobile_index_url)
                await asyncio.sleep(2)
                await self.wb_client.update_cookies(browser_context=self.browser_context)

            crawler_type_var.set(config.CRAWLER_TYPE)
            if config.CRAWLER_TYPE == "search":
                # Search for video and retrieve their comment information.
                await self.search()
            elif config.CRAWLER_TYPE == "detail":
                # Get the information and comments of the specified post
                await self.get_specified_notes()
            elif config.CRAWLER_TYPE == "creator":
                # Get creator's information and their notes and comments
                await self.get_creators_and_notes()
            else:
                pass
            utils.logger.info("[WeiboCrawler.start] Weibo Crawler finished ...")

    @staticmethod
    def _mblog(note_item: Dict) -> Dict:
        return note_item.get("mblog") or note_item

    def _select_note(self, note_item: Dict) -> Tuple[bool, bool]:
        """Return (include, older_than_start); unknown dates remain collectable."""
        mblog = self._mblog(note_item)
        timestamp = weibo_store.parse_weibo_timestamp(mblog.get("created_at"))
        if timestamp:
            day = datetime.fromtimestamp(
                timestamp, timezone(timedelta(hours=8))
            ).date().isoformat()
            if config.WEIBO_START_DATE and day < config.WEIBO_START_DATE:
                return False, True
            if config.WEIBO_END_DATE and day > config.WEIBO_END_DATE:
                return False, False
        if config.WEIBO_ONLY_ORIGINAL and mblog.get("retweeted_status"):
            return False, False
        return True, False

    @staticmethod
    def _content_limit_reached() -> bool:
        runtime = current_runtime()
        return runtime.counts.get("content", 0) >= runtime.ctx.max_items

    @staticmethod
    def _media_extension(asset: Dict) -> str:
        suffix = PurePosixPath(urlparse(asset.get("remote_url", "")).path).suffix.lstrip(".").lower()
        if suffix in {"jpg", "jpeg", "png", "gif", "webp", "mp4", "mov", "m4v"}:
            return suffix
        return "jpg" if asset.get("media_type") == "image" else "mp4"

    async def _store_note_media(self, note_item: Dict) -> None:
        mblog = self._mblog(note_item)
        parent_note_id = str(mblog.get("id") or "")
        asset_groups = [(mblog, "original")]
        retweeted = mblog.get("retweeted_status")
        if config.WEIBO_INCLUDE_RETWEET_MEDIA and isinstance(retweeted, dict):
            asset_groups.append((retweeted, "retweet"))
        for payload, relation in asset_groups:
            for asset in weibo_store.extract_weibo_media(payload, relation=relation):
                if relation == "retweet":
                    source_content_id = asset["content_remote_id"]
                    asset["content_remote_id"] = parent_note_id
                    asset["raw"]["source_content_remote_id"] = source_content_id
                download = (
                    asset["media_type"] == "image" and config.WEIBO_DOWNLOAD_IMAGES
                ) or (
                    asset["media_type"] in {"video", "live_photo"}
                    and config.WEIBO_DOWNLOAD_VIDEOS
                )
                content = None
                if download:
                    try:
                        content = await self.wb_client.get_media(asset["remote_url"])
                    except Exception as exc:
                        utils.logger.warning(
                            f"[WeiboCrawler] 媒体下载失败，保留远程地址: {exc}"
                        )
                await weibo_store.store_weibo_media(
                    asset, content=content,
                    extension=self._media_extension(asset) if content else "",
                )

    async def _persist_note(self, note_item: Dict, *, apply_filters: bool = True) -> Tuple[bool, bool]:
        include, older_than_start = self._select_note(note_item) if apply_filters else (True, False)
        if not include:
            return False, older_than_start
        saved = await weibo_store.update_weibo_note(note_item)
        mblog = self._mblog(note_item)
        note_id = str(mblog.get("id") or "")
        if saved and note_id:
            self._selected_note_ids.append(note_id)
        await self._store_note_media(note_item)
        return bool(saved), older_than_start

    async def search(self):
        """
        search weibo note with keywords
        :return:
        """
        utils.logger.info("[WeiboCrawler.search] Begin search weibo keywords")
        start_page = config.START_PAGE

        # Set the search type based on the configuration for weibo
        if config.WEIBO_SEARCH_TYPE == "default":
            search_type = SearchType.DEFAULT
        elif config.WEIBO_SEARCH_TYPE == "real_time":
            search_type = SearchType.REAL_TIME
        elif config.WEIBO_SEARCH_TYPE == "popular":
            search_type = SearchType.POPULAR
        elif config.WEIBO_SEARCH_TYPE == "video":
            search_type = SearchType.VIDEO
        else:
            utils.logger.error(f"[WeiboCrawler.search] Invalid WEIBO_SEARCH_TYPE: {config.WEIBO_SEARCH_TYPE}")
            return

        for keyword in config.KEYWORDS.split(","):
            source_keyword_var.set(keyword)
            utils.logger.info(f"[WeiboCrawler.search] Current search keyword: {keyword}")
            page = 1
            while not self._content_limit_reached():
                if page < start_page:
                    utils.logger.info(f"[WeiboCrawler.search] Skip page: {page}")
                    page += 1
                    continue
                utils.logger.info(f"[WeiboCrawler.search] search weibo keyword: {keyword}, page: {page}")
                search_res = await self.wb_client.get_note_by_keyword(
                    keyword=keyword,
                    page=page,
                    search_type=search_type
                )
                note_id_list: List[str] = []
                note_list = filter_search_result_card(search_res.get("cards"))
                if not note_list:
                    break
                for note_item in note_list:
                    if note_item:
                        mblog: Dict = note_item.get("mblog")
                        if mblog:
                            saved, _ = await self._persist_note(note_item)
                            if saved:
                                note_id_list.append(str(mblog.get("id") or ""))
                            if self._content_limit_reached():
                                break

                await self.batch_get_notes_comments(note_id_list)
                if self._content_limit_reached():
                    break
                page += 1
                await asyncio.sleep(random.uniform(
                    config.WEIBO_REQUEST_DELAY_MIN, config.WEIBO_REQUEST_DELAY_MAX
                ))

    async def get_specified_notes(self):
        """
        get specified notes info
        :return:
        """
        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        task_list = [
            self.get_note_info_task(note_id=note_id, semaphore=semaphore) for note_id in
            config.WEIBO_SPECIFIED_ID_LIST
        ]
        video_details = await asyncio.gather(*task_list)
        selected_ids: List[str] = []
        for note_item in video_details:
            if note_item:
                saved, _ = await self._persist_note(note_item, apply_filters=False)
                if saved:
                    selected_ids.append(str(self._mblog(note_item).get("id") or ""))
        await self.batch_get_notes_comments(selected_ids)

    async def get_note_info_task(self, note_id: str, semaphore: asyncio.Semaphore) -> Optional[Dict]:
        """
        Get note detail task
        :param note_id:
        :param semaphore:
        :return:
        """
        async with semaphore:
            try:
                result = await self.wb_client.get_note_info_by_id(note_id)
                return result
            except DataFetchError as ex:
                utils.logger.error(f"[WeiboCrawler.get_note_info_task] Get note detail error: {ex}")
                return None
            except KeyError as ex:
                utils.logger.error(
                    f"[WeiboCrawler.get_note_info_task] have not fund note detail note_id:{note_id}, err: {ex}")
                return None

    async def batch_get_notes_comments(self, note_id_list: List[str]):
        """
        batch get notes comments
        :param note_id_list:
        :return:
        """
        if not config.ENABLE_GET_COMMENTS:
            utils.logger.info(f"[WeiboCrawler.batch_get_note_comments] Crawling comment mode is not enabled")
            return

        utils.logger.info(f"[WeiboCrawler.batch_get_notes_comments] note ids:{note_id_list}")
        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        task_list: List[Task] = []
        for note_id in note_id_list:
            task = asyncio.create_task(self.get_note_comments(note_id, semaphore), name=note_id)
            task_list.append(task)
        await asyncio.gather(*task_list)

    async def get_note_comments(self, note_id: str, semaphore: asyncio.Semaphore):
        """
        get comment for note id
        :param note_id:
        :param semaphore:
        :return:
        """
        async with semaphore:
            try:
                utils.logger.info(f"[WeiboCrawler.get_note_comments] begin get note_id: {note_id} comments ...")
                await self.wb_client.get_note_all_comments(
                    note_id=note_id,
                    crawl_interval=random.randint(1,3), # 微博对API的限流比较严重，所以延时提高一些
                    callback=weibo_store.batch_update_weibo_note_comments,
                    max_count=config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES
                )
            except DataFetchError as ex:
                utils.logger.error(f"[WeiboCrawler.get_note_comments] get note_id: {note_id} comment error: {ex}")
            except Exception as e:
                utils.logger.error(f"[WeiboCrawler.get_note_comments] may be been blocked, err:{e}")

    async def get_creators_and_notes(self) -> None:
        """
        Get creator's information and their notes and comments
        Returns:

        """
        utils.logger.info("[WeiboCrawler.get_creators_and_notes] Begin get weibo creators")
        for user_id in config.WEIBO_CREATOR_ID_LIST:
            createor_info_res: Dict = await self.wb_client.get_creator_info_by_id(creator_id=user_id)
            if createor_info_res:
                createor_info: Dict = createor_info_res.get("userInfo", {})
                utils.logger.info(f"[WeiboCrawler.get_creators_and_notes] creator info: {createor_info}")
                if not createor_info:
                    raise DataFetchError("Get creator info error")
                await weibo_store.save_creator(user_id, user_info=createor_info)

                # Get all note information of the creator
                self._selected_note_ids = []
                async def store_page(notes):
                    entire_page_older = bool(notes) and bool(config.WEIBO_START_DATE)
                    for note_item in notes:
                        _, older = await self._persist_note(note_item)
                        if not older:
                            entire_page_older = False
                        if self._content_limit_reached():
                            return False
                    # 主页可能把一条很旧的置顶微博放在第一页；只有整页都早于
                    # 开始日期时才停止，避免因为置顶内容漏掉后面的新微博。
                    return not entire_page_older

                await self.wb_client.get_all_notes_by_creator_id(
                    creator_id=user_id,
                    container_id=createor_info_res.get("lfid_container_id"),
                    crawl_interval=random.uniform(
                        config.WEIBO_REQUEST_DELAY_MIN, config.WEIBO_REQUEST_DELAY_MAX
                    ),
                    callback=store_page,
                    # callback 根据实际写入条数和开始日期停止；不能按原始页条数截断，
                    # 因为原创筛选可能跳过大量转发内容。
                    max_count=0,
                )
                await self.batch_get_notes_comments(self._selected_note_ids)

            else:
                utils.logger.error(
                    f"[WeiboCrawler.get_creators_and_notes] get creator info error, creator_id:{user_id}")



    async def create_weibo_client(self, httpx_proxy: Optional[str]) -> WeiboClient:
        """Create the authenticated mobile Weibo API client."""
        utils.logger.info("[WeiboCrawler.create_weibo_client] Begin create weibo API client ...")
        cookie_str, cookie_dict = utils.convert_cookies(await self.browser_context.cookies())
        weibo_client_obj = WeiboClient(
            proxies=httpx_proxy,
            headers={
                "User-Agent": self.mobile_user_agent,
                "X-Requested-With": "XMLHttpRequest",
                "Cookie": cookie_str,
                "Origin": "https://m.weibo.cn",
                "Referer": "https://m.weibo.cn",
                "Content-Type": "application/json;charset=UTF-8"
            },
            playwright_page=self.context_page,
            cookie_dict=cookie_dict,
        )
        return weibo_client_obj

    @staticmethod
    def format_proxy_info(ip_proxy_info: IpInfoModel) -> Tuple[Optional[Dict], Optional[Dict]]:
        """format proxy info for playwright and httpx"""
        playwright_proxy = {
            "server": f"{ip_proxy_info.protocol}{ip_proxy_info.ip}:{ip_proxy_info.port}",
            "username": ip_proxy_info.user,
            "password": ip_proxy_info.password,
        }
        httpx_proxy = {
            f"{ip_proxy_info.protocol}": f"http://{ip_proxy_info.user}:{ip_proxy_info.password}@{ip_proxy_info.ip}:{ip_proxy_info.port}"
        }
        return playwright_proxy, httpx_proxy

    async def launch_browser(
            self,
            chromium: BrowserType,
            playwright_proxy: Optional[Dict],
            user_agent: Optional[str],
            headless: bool = True
    ) -> BrowserContext:
        """Launch browser and create browser context"""
        utils.logger.info("[WeiboCrawler.launch_browser] Begin create browser context ...")
        if config.SAVE_LOGIN_STATE:
            user_data_dir = os.path.join(os.getcwd(), "browser_data",
                                         config.USER_DATA_DIR % config.PLATFORM)  # type: ignore
            browser_context = await chromium.launch_persistent_context(
                executable_path=str(config.BROWSER_EXECUTABLE),
                user_data_dir=user_data_dir,
                accept_downloads=True,
                headless=headless,
                proxy=playwright_proxy,  # type: ignore
                viewport={"width": 1920, "height": 1080},
                user_agent=user_agent
            )
            return browser_context
        else:
            browser = await chromium.launch(executable_path=str(config.BROWSER_EXECUTABLE), headless=headless, proxy=playwright_proxy)  # type: ignore
            browser_context = await browser.new_context(
                viewport={"width": 1920, "height": 1080},
                user_agent=user_agent
            )
            return browser_context

    async def launch_browser_with_cdp(self, playwright: Playwright, playwright_proxy: Optional[Dict],
                                     user_agent: Optional[str], headless: bool = True) -> BrowserContext:
        """
        使用CDP模式启动浏览器
        """
        try:
            self.cdp_manager = CDPBrowserManager()
            browser_context = await self.cdp_manager.launch_and_connect(
                playwright=playwright,
                playwright_proxy=playwright_proxy,
                user_agent=user_agent,
                headless=headless
            )

            # 显示浏览器信息
            browser_info = await self.cdp_manager.get_browser_info()
            utils.logger.info(f"[WeiboCrawler] CDP浏览器信息: {browser_info}")

            return browser_context

        except Exception as e:
            utils.logger.error(f"[WeiboCrawler] CDP模式启动失败，回退到标准模式: {e}")
            # 回退到标准模式
            chromium = playwright.chromium
            return await self.launch_browser(chromium, playwright_proxy, user_agent, headless)

    async def close(self):
        """Close browser context"""
        # 如果使用CDP模式，需要特殊处理
        if self.cdp_manager:
            await self.cdp_manager.cleanup()
            self.cdp_manager = None
        else:
            await self.browser_context.close()
        utils.logger.info("[WeiboCrawler.close] Browser context closed ...")



