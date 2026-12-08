"""In-process adapter shared by migrated platform engines."""

from __future__ import annotations

import asyncio
import importlib
from dataclasses import replace

from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from common.crawler_settings import activate
from common.input_normalizer import normalize_platform_input


class IntegratedPlatformAdapter(AbstractCrawler):
    needs_browser = False
    engine_module = ""
    engine_class = ""
    capabilities = PlatformCapabilities(
        modes=("search", "detail", "creator"), default_mode="search",
        login_methods=("public", "qrcode", "phone", "cookie"), default_login_method="public",
        supports_comments=True, supports_sub_comments=True, supports_download=False,
        browser_engine="playwright", input_kind="keyword_or_url",
        input_placeholder="搜索填关键词；详情/创作者模式填 ID 或 URL（每行一个）",
    )

    def run(self, ctx: CrawlerContext) -> int:
        mode, value, correction = normalize_platform_input(self.platform, ctx.mode, ctx.keyword)
        if correction:
            ctx.emit_log("INFO", correction)
        effective_ctx = replace(ctx, mode=mode, keyword=value)
        with activate(effective_ctx, self.platform) as runtime:
            ctx.emit_log("INFO", f"[{self.display_name}] 使用项目 Python 环境启动内置采集引擎")
            module = importlib.import_module(self.engine_module)
            engine = getattr(module, self.engine_class)()
            asyncio.run(engine.start())
            ctx.emit_log("INFO", f"[{self.display_name}] 已写入统一内容仓库 {runtime.saved} 条")
            return runtime.saved
