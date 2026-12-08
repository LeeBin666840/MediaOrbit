from dataclasses import replace

from core.registry import register
from common.integrated_adapter import IntegratedPlatformAdapter


@register
class WeiboCrawler(IntegratedPlatformAdapter):
    platform = "weibo"
    display_name = "Weibo"
    engine_module = "social_media.weibo.engine"
    engine_class = "WeiboCrawler"
    capabilities = replace(IntegratedPlatformAdapter.capabilities, supports_download=True)
