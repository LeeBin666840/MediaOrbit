"""
social_media.instagram.adapter
Instagram adapter。run_instagram_scraper 接受 url 和数量上限,日志走 loguru,
落盘目录 output/instagram.com/<username>(scraper.py 已改为绝对路径)。
用 capture_logs 接管日志,跑完扫描实际目录补索引。
输入语义:keyword 字段是 ins 主页 URL(如 https://www.instagram.com/xxx/)。
按本次实际保存数量统计。
"""
import os
import re
from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.registry import register
from core.indexing import media_snapshot, capture_logs, index_files, OUTPUT_DIR


@register
class InsCrawler(AbstractCrawler):
    platform = "ins"
    display_name = "Instagram"
    needs_browser = False
    capabilities = PlatformCapabilities(
        modes=("creator",), default_mode="creator",
        login_methods=("configured_cookie",), default_login_method="configured_cookie",
        input_kind="url", input_placeholder="每行输入一个 Instagram 主页 URL",
    )

    def run(self, ctx: CrawlerContext) -> int:
        from social_media.instagram.crawler import run_instagram_scraper
        # 实际落盘目录:output/instagram.com/<username>
        match = re.search(r'instagram\.com/([^/?#]+)', ctx.keyword)
        username = match.group(1) if match else "unknown"
        item_dir = os.path.join(OUTPUT_DIR, "instagram.com", username)
        before = media_snapshot(item_dir)
        with capture_logs(ctx.emit_log, modules=["social_media.instagram.crawler"]):
            count = run_instagram_scraper(ctx.keyword, max_items=ctx.max_items)
        index_files(self.platform, item_dir, f"instagram.com/{username}",
                           ctx.task_id, ctx.keyword, ctx.emit_log, before=before)
        return count
