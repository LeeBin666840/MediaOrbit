"""
social_media.xiaohongshu.adapter
小红书统一 adapter：关键词媒体搜索、单条详情/评论、创作者主页。
"""
import os
from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.registry import register
from core.indexing import media_snapshot, index_files
from common.input_normalizer import normalize_platform_input, public_xhs_url


@register
class XhsCrawler(AbstractCrawler):
    platform = "xhs"
    display_name = "Xiaohongshu"
    needs_browser = True
    capabilities = PlatformCapabilities(
        modes=("search", "detail", "creator"), default_mode="search",
        login_methods=("browser_profile", "configured_cookie"),
        default_login_method="browser_profile",
        supports_comments=True, supports_sub_comments=True,
        browser_engine="drissionpage",
        input_kind="keyword_or_url",
        input_placeholder="搜索填关键词；详情填笔记链接；创作者壁纸下载填完整主页链接",
    )

    def requires_browser(self, *, mode: str, include_comments: bool) -> bool:
        return True

    def run(self, ctx: CrawlerContext) -> int:
        before = media_snapshot(ctx.output_dir)
        from social_media.xiaohongshu.collector import XhsBrowserCollector

        if ctx.login_type == "configured_cookie":
            from social_media.xiaohongshu.auth import apply_configured_cookies
            apply_configured_cookies(ctx.dp, ctx.emit_log)
        private_url = ctx.options.get("_xhs_private_urls", {}).get(ctx.keyword, ctx.keyword)
        mode, value, correction = normalize_platform_input(self.platform, ctx.mode, private_url)
        public_keyword = public_xhs_url(ctx.keyword)
        if correction:
            ctx.emit_log("INFO", correction)
        os.makedirs(ctx.output_dir, exist_ok=True)
        collector = XhsBrowserCollector(
            ctx.dp, task_id=ctx.task_id, keyword=public_keyword,
            output_dir=ctx.output_dir, emit_log=ctx.emit_log,
        )
        if ctx.include_comments and mode != "detail":
            raise ValueError("小红书评论采集仅支持“单条详情”模式，请输入完整笔记链接")
        if mode == "detail":
            return collector.collect_detail(
                value, include_comments=ctx.include_comments,
                include_sub_comments=ctx.include_sub_comments,
            )
        if mode == "creator":
            from social_media.xiaohongshu.crawler import download_note_images
            image_count = 0

            def save_creator_images(item):
                nonlocal image_count
                if image_count < ctx.max_items:
                    image_count += download_note_images(
                        ctx.dp, item, ctx.output_dir, ctx.emit_log,
                        max_images=ctx.max_items - image_count,
                        first_number=image_count + 1, source="pc_user",
                    )

            note_count = collector.collect_creator(
                value, max_items=ctx.max_items, on_note=save_creator_images,
            )
            safe = os.path.basename(ctx.output_dir)
            index_files(self.platform, ctx.output_dir, f"{self.platform}/{safe}",
                        ctx.task_id, public_keyword, ctx.emit_log, before=before)
            ctx.emit_log("INFO", f"创作者主页采集完成：笔记 {note_count} 篇 / 图片 {image_count} 张")
            return image_count
        if mode != "search":
            raise ValueError(f"不支持的小红书采集模式: {mode}")

        from social_media.xiaohongshu.crawler import run_xiaohongshu_scraper
        # 搜索媒体仍沿用项目原有下载实现，同时把搜索卡片标准化入库。
        count = run_xiaohongshu_scraper(ctx.dp, value, ctx.output_dir,
                                        ctx.emit_log, ctx.max_items,
                                        on_note=collector.save_search_item)
        # 原爬虫只写文件,补索引供展示页
        safe = os.path.basename(ctx.output_dir)
        index_files(self.platform, ctx.output_dir, f"{self.platform}/{safe}",
                    ctx.task_id, public_keyword, ctx.emit_log, before=before)
        return count or 0
