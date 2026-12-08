from core.registry import register
from common.integrated_adapter import IntegratedPlatformAdapter
from core.base import PlatformCapabilities


@register
class BilibiliCrawler(IntegratedPlatformAdapter):
    platform = "bilibili"
    display_name = "Bilibili"
    engine_module = "social_media.bilibili.engine"
    engine_class = "BilibiliCrawler"
    capabilities = PlatformCapabilities(
        modes=("search", "detail", "creator", "popular", "live"),
        default_mode="search",
        login_methods=("public", "cookie"),
        default_login_method="public",
        supports_comments=True,
        supports_sub_comments=True,
        supports_download=False,
        browser_engine="curl_cffi / WBI",
        input_kind="keyword_or_url",
        input_placeholder=(
            "搜索填关键词；详情填 BV/AV；创作者填 UID；热门填任意标记；直播填房间 ID/链接"
        ),
    )
