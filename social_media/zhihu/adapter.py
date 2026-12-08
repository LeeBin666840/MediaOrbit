from core.registry import register
from common.integrated_adapter import IntegratedPlatformAdapter


@register
class ZhihuCrawler(IntegratedPlatformAdapter):
    platform = "zhihu"
    display_name = "Zhihu"
    engine_module = "social_media.zhihu.engine"
    engine_class = "ZhihuCrawler"
