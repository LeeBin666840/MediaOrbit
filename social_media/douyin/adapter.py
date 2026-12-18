"""
social_media.douyin.adapter
抖音 adapter。原 run_douyin_scraper 日志走 loguru,落盘目录 output/douyin.com/<sec_user_id>。
用 capture_logs 接管日志,跑完扫描实际目录补索引(与 tiktok/youtube adapter 同构)。
输入语义:keyword 字段是抖音博主主页 URL(如 https://www.douyin.com/user/MS4w...)。
评论链路使用项目自带的纯 Python a_bogus 签名，不再调用旧版 MediaCrawler。
搜索、直播间、直播商品和实时事件同样使用本项目的只读 HTTP 实现。
"""
import os
import re
from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.registry import register
from core.indexing import media_snapshot, capture_logs, index_files, OUTPUT_DIR


@register
class DouyinCrawler(AbstractCrawler):
    platform = "douyin"
    display_name = "Douyin"
    needs_browser = True
    capabilities = PlatformCapabilities(
        modes=(
            "search", "user_search", "live_search", "creator", "detail", "live",
            "like", "favorite", "comment", "direct_message", "live_chat",
        ),
        default_mode="search",
        login_methods=("browser_profile", "configured_cookie"),
        default_login_method="browser_profile",
        supports_comments=True, supports_sub_comments=True,
        browser_engine="drissionpage / pure-http-a_bogus", input_kind="keyword_or_url",
        input_placeholder="搜索模式填关键词；直播间模式填 live.douyin.com 链接或房间 ID",
    )

    def requires_browser(self, *, mode: str, include_comments: bool) -> bool:
        browser_modes = {
            "creator", "search", "user_search", "live_search", "live",
            "like", "favorite", "comment", "direct_message", "live_chat",
        }
        return mode in browser_modes and not include_comments

    def run(self, ctx: CrawlerContext) -> int:
        if ctx.mode in {"like", "favorite", "comment", "direct_message", "live_chat"}:
            from social_media.douyin.actions import perform_action
            return perform_action(
                ctx.dp, mode=ctx.mode, target=ctx.keyword,
                text=str(ctx.options.get("action_text") or ""),
                confirmed=ctx.options.get("confirm_write") is True,
                emit_log=ctx.emit_log,
            )
        if ctx.include_comments:
            if ctx.mode != "detail":
                raise ValueError("抖音评论采集只允许在“单条详情”模式启用")
            from social_media.douyin.comments import collect_video_comments
            counts = collect_video_comments(
                ctx.keyword, task_id=ctx.task_id,
                include_sub_comments=ctx.include_sub_comments,
                # 评论模式按接口 has_more 全量翻页；max_items 只约束视频下载。
                max_items=None, emit_log=ctx.emit_log,
                cookie_file=ctx.options.get("cookie_file"),
            )
            # 任务看板的“已抓”显示评论/回复数量，不把视频占位记录额外加 1。
            return counts["comment"]
        if ctx.mode in {"search", "user_search", "live_search"}:
            from social_media.douyin.discovery import collect_search
            return collect_search(
                ctx.keyword, mode=ctx.mode, task_id=ctx.task_id,
                max_items=ctx.max_items, emit_log=ctx.emit_log,
                dp=ctx.dp,
                cookie_file=ctx.options.get("cookie_file"),
            )
        if ctx.mode == "live":
            from social_media.douyin.discovery import collect_live
            try:
                live_seconds = int(ctx.options.get("live_seconds", 30))
            except (TypeError, ValueError):
                live_seconds = 30
            live_seconds = min(3600, max(5, live_seconds))
            return collect_live(
                ctx.keyword, task_id=ctx.task_id, max_events=ctx.max_items,
                live_seconds=live_seconds, emit_log=ctx.emit_log,
                dp=ctx.dp,
                cookie_file=ctx.options.get("cookie_file"),
            )
        if ctx.mode == "detail":
            raise ValueError("抖音详情模式用于评论采集，请勾选“采集评论”")
        from social_media.douyin.crawler import run_douyin_scraper

        # 抖音博主主页 URL 形如 https://www.douyin.com/user/<sec_user_id>?from_tab_name=...
        # 必须用正则只取 /user/ 后的 sec_user_id([\w-] 在 ? 处自然停止),不能 split('/')[-1]——
        # 否则 query 里的 ?&= 会进路径名,Windows 拒建目录(WinError 123),首个视频即 OSError 中断。
        # 与前端 secUidOf 的 /user\/([^\/\?]+)/ 同义。nickname 由日志输出。
        match = re.search(r'/user/([\w-]+)', ctx.keyword)
        sec_uid = match.group(1) if match else "unknown_user"
        item_dir = os.path.join(OUTPUT_DIR, "douyin.com", sec_uid)

        before = media_snapshot(item_dir)
        with capture_logs(ctx.emit_log, modules=["social_media.douyin.crawler"]):
            count = run_douyin_scraper(ctx.dp, ctx.keyword, item_dir, ctx.max_items)

        index_files(self.platform, item_dir, f"douyin.com/{sec_uid}",
                    ctx.task_id, ctx.keyword, ctx.emit_log, before=before)
        return count or 0
