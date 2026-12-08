from core.registry import register
from common.integrated_adapter import IntegratedPlatformAdapter


@register
class KuaishouCrawler(IntegratedPlatformAdapter):
    platform = "kuaishou"
    display_name = "Kuaishou"
    engine_module = "social_media.kuaishou.engine"
    engine_class = "KuaishouCrawler"
