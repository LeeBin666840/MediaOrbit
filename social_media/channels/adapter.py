"""
social_media.channels.adapter
微信视频号 (channels.weixin.qq.com) 统一适配器，注册至 core.registry.SOURCE_FACTORY。
"""

import os
from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.indexing import media_snapshot, index_files
from core.registry import register


@register
class ChannelsCrawler(AbstractCrawler):
    platform = "channels"
    display_name = "微信视频号"
    needs_browser = True
    capabilities = PlatformCapabilities(
        modes=("creator", "search", "detail"),
        default_mode="creator",
        login_methods=("browser_profile", "configured_cookie"),
        default_login_method="browser_profile",
        supports_comments=True,
        supports_sub_comments=False,
        browser_engine="drissionpage",
        input_kind="keyword_or_url",
        input_placeholder="创作者作品列表可填任意标记或视频号助手链接；搜索填关键词过滤；详情填作品 objectId",
    )

    def requires_browser(self, *, mode: str, include_comments: bool) -> bool:
        return True

    def run(self, ctx: CrawlerContext) -> int:
        before = media_snapshot(ctx.output_dir)
        from social_media.channels.crawler import apply_configured_cookies, run_channels_scraper

        if ctx.login_type == "configured_cookie":
            apply_configured_cookies(ctx.dp, ctx.emit_log)

        os.makedirs(ctx.output_dir, exist_ok=True)
        count = run_channels_scraper(
            ctx.dp,
            mode=ctx.mode,
            target=ctx.keyword,
            output_dir=ctx.output_dir,
            task_id=ctx.task_id,
            max_items=ctx.max_items,
            include_comments=ctx.include_comments,
            emit_log=ctx.emit_log,
        )
        safe = os.path.basename(ctx.output_dir)
        index_files(
            self.platform,
            ctx.output_dir,
            f"{self.platform}/{safe}",
            ctx.task_id,
            ctx.keyword,
            ctx.emit_log, before=before,
        )
        return count
