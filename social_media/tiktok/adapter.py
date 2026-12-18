"""TikTok adapter：主页媒体/元数据采集与单视频一级评论采集。

主页媒体仍落到 ``output/tiktok.com/<username>``，统一媒体索引写入
``output/tiktok/_index.jsonl``；作者、作品和评论写入统一内容仓库。
"""
import os
import re
from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.content_repository import ContentRepository
from core.registry import register
from core.indexing import media_snapshot, capture_logs, index_files, OUTPUT_DIR


@register
class TiktokCrawler(AbstractCrawler):
    platform = "tiktok"
    display_name = "TikTok"
    needs_browser = True
    capabilities = PlatformCapabilities(
        modes=("creator", "detail"), default_mode="creator",
        login_methods=("api_cookie", "api_session", "configured_cookie", "browser_profile"),
        default_login_method="api_cookie",
        supports_comments=True, supports_sub_comments=True,
        browser_engine="drissionpage / optional-tiktokapis-readonly", input_kind="url",
        input_placeholder="创作者模式填主页 URL；详情模式填视频 URL 或 ID",
    )

    def run(self, ctx: CrawlerContext) -> int:
        if ctx.login_type in {'api_cookie', 'api_session'}:
            if ctx.login_type == 'api_cookie' and ctx.include_sub_comments:
                raise ValueError('二级回复需要 api_session 的完整导航会话；API Cookie 模式当前只采集一级评论')
            from social_media.tiktok.read_collector import ReadCollector
            ctx.emit_log('INFO', '[tiktok] TiktokApis 只读后端：不启动浏览器、不下载媒体，记录作品/评论和媒体链接')
            return ReadCollector(ctx).run()
        if ctx.include_sub_comments:
            raise ValueError('TikTok 二级回复请使用 api_session；浏览器模式目前仅支持一级评论')
        if ctx.mode == 'creator' and ctx.include_comments:
            raise ValueError('TikTok 作者作品逐条采集评论请使用 api_session')
        if ctx.login_type == "configured_cookie":
            from social_media.tiktok.auth import apply_configured_cookies
            apply_configured_cookies(ctx.dp, ctx.emit_log)

        if ctx.mode == "detail":
            if not ctx.include_comments:
                raise ValueError("TikTok 单条详情模式用于评论采集，请勾选“采集一级评论”")
            from social_media.tiktok.web_data import collect_video_comments
            return collect_video_comments(
                ctx.dp, ctx.keyword, task_id=ctx.task_id, max_items=ctx.max_items,
                emit_log=ctx.emit_log,
            )

        from social_media.tiktok.crawler import run_tiktok_scraper
        from social_media.tiktok.web_data import (
            extract_profile_from_html, normalize_creator, normalize_post,
        )
        repository = ContentRepository()

        def store_item(item):
            content, creator = normalize_post(item, task_id=ctx.task_id, keyword=ctx.keyword)
            repository.upsert_content(content)
            if creator:
                repository.upsert_creator(creator)

        def store_profile(source):
            user, stats = extract_profile_from_html(source)
            creator = normalize_creator(user, stats=stats, task_id=ctx.task_id)
            if creator:
                repository.upsert_creator(creator)

        # 实际落盘目录:output/tiktok.com/<username>(username 从 @xxx 提取)
        match = re.search(r'@([\w.-]+)', ctx.keyword)
        username = match.group(1) if match else "unknown_user"
        item_dir = os.path.join(OUTPUT_DIR, "tiktok.com", username)
        before = media_snapshot(item_dir)
        with capture_logs(ctx.emit_log, modules=["social_media.tiktok.crawler"]):
            count = run_tiktok_scraper(
                ctx.dp, ctx.keyword, ctx.max_items,
                on_item=store_item, on_profile_html=store_profile,
            )

        index_files(self.platform, item_dir, f"tiktok.com/{username}",
                    ctx.task_id, ctx.keyword, ctx.emit_log, before=before)
        ctx.emit_log("INFO", "[tiktok] 视频、作品指标与作者资料已统一写入数据资产")
        return count or 0
