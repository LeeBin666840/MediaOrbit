"""
social_media.youtube.adapter
YouTube adapter。原 run_youtube_scraper 日志走 loguru,落盘目录 output/youtube.com/<channel>。
用 capture_logs 接管日志,跑完扫描实际目录补索引(与 tiktok adapter 同构)。
输入语义:keyword 字段是频道 URL(如 https://www.youtube.com/@xxx/videos)。
使用 yt-dlp 和 FFmpeg，代理由 YOUTUBE_PROXY 配置。
"""
import os
import re
from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.registry import register
from core.indexing import media_snapshot, capture_logs, index_files, OUTPUT_DIR


@register
class YoutubeCrawler(AbstractCrawler):
    platform = "youtube"
    display_name = "YouTube"
    needs_browser = True
    capabilities = PlatformCapabilities(
        modes=("creator",), default_mode="creator",
        login_methods=("browser_profile",), default_login_method="browser_profile",
        browser_engine="drissionpage", input_kind="url",
        input_placeholder="每行输入一个 YouTube 频道 URL",
    )

    def run(self, ctx: CrawlerContext) -> int:
        from social_media.youtube.crawler import run_youtube_scraper

        # 实际落盘目录:output/youtube.com/<channel>(channel 从 @xxx 提取)
        match = re.search(r'@([\w.-]+)', ctx.keyword)
        channel = match.group(1) if match else "unknown_channel"
        item_dir = os.path.join(OUTPUT_DIR, "youtube.com", channel)

        before = media_snapshot(item_dir)
        with capture_logs(ctx.emit_log, modules=["social_media.youtube.crawler"]):
            count = run_youtube_scraper(ctx.dp, ctx.keyword, item_dir, ctx.max_items)

        index_files(self.platform, item_dir, f"youtube.com/{channel}",
                    ctx.task_id, ctx.keyword, ctx.emit_log, before=before)
        return count or 0
