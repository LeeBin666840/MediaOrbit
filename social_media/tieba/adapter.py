from core.registry import register
from common.integrated_adapter import IntegratedPlatformAdapter


@register
class TiebaCrawler(IntegratedPlatformAdapter):
    platform = "tieba"
    display_name = "Baidu Tieba"
    engine_module = "social_media.tieba.engine"
    engine_class = "TieBaCrawler"
