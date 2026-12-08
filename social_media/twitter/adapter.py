"""X/Twitter unified data collection adapter."""

from common.integrated_adapter import IntegratedPlatformAdapter
from core.base import PlatformCapabilities
from core.registry import register


@register
class TwitterCrawler(IntegratedPlatformAdapter):
    platform = "twitter"
    display_name = "X / Twitter"
    engine_module = "social_media.twitter.engine"
    engine_class = "TwitterEngine"
    capabilities = PlatformCapabilities(
        modes=("search", "detail", "creator"),
        default_mode="search",
        login_methods=("cookie", "public"),
        default_login_method="cookie",
        supports_comments=True,
        supports_sub_comments=True,
        supports_download=False,
        browser_engine="curl_cffi / XCTID",
        input_kind="keyword_or_url",
        input_placeholder="搜索填关键词；详情填推文 ID/链接；创作者填 @用户名/主页链接",
    )
