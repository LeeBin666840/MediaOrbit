"""
social_media.facebook.adapter
Facebook adapter。原 run_facebook_scraper 日志走 loguru,落盘目录 output/facebook.com/<owner>。
用 capture_logs 接管日志,跑完扫描实际目录补索引。
输入语义:keyword 是 Facebook Reel/视频 URL,或主页/Reels 页 URL。
首次需在弹出的浏览器登录 Facebook。
"""
import os
from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.registry import register
from core.indexing import media_snapshot, capture_logs, index_files, OUTPUT_DIR


@register
class FacebookCrawler(AbstractCrawler):
    platform = "facebook"
    display_name = "Facebook"
    needs_browser = True
    capabilities = PlatformCapabilities(
        modes=("detail", "creator"), default_mode="detail",
        login_methods=("browser_profile",), default_login_method="browser_profile",
        browser_engine="drissionpage", input_kind="url",
        input_placeholder="每行输入一个 Facebook Reel、视频或主页 URL",
    )

    def run(self, ctx: CrawlerContext) -> int:
        from social_media.facebook.crawler import run_facebook_scraper, extract_facebook_owner

        owner = extract_facebook_owner(ctx.keyword)
        item_dir = os.path.join(OUTPUT_DIR, "facebook.com", owner)

        before = media_snapshot(item_dir)
        with capture_logs(ctx.emit_log, modules=["social_media.facebook.crawler"]):
            count = run_facebook_scraper(ctx.dp, ctx.keyword, item_dir, ctx.max_items)

        index_files(self.platform, item_dir, f"facebook.com/{owner}",
                    ctx.task_id, ctx.keyword, ctx.emit_log, before=before)
        return count or 0
