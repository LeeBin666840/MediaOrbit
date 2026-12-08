"""
core.registry
平台工厂注册。新增平台 = 写个 AbstractCrawler 子类 + @register 一行。

借鉴 Visual_MediaCrawler 的 CrawlerFactory 字典注册，改用装饰器更省事。
"""
from typing import Dict, List
from core.base import AbstractCrawler

# platform -> 爬虫类
SOURCE_FACTORY: Dict[str, type[AbstractCrawler]] = {}


def register(cls):
    """类装饰器：把爬虫类按 platform 注册进工厂。"""
    if not getattr(cls, "platform", ""):
        raise ValueError(f"{cls.__name__} 必须定义非空类属性 platform")
    SOURCE_FACTORY[cls.platform] = cls
    return cls


def get_crawler(platform: str) -> AbstractCrawler:
    """实例化指定平台的爬虫。"""
    cls = SOURCE_FACTORY.get(platform)
    if cls is None:
        raise KeyError(f"未注册的平台: {platform}，可用: {list(SOURCE_FACTORY.keys())}")
    return cls()


def list_sources() -> List[dict]:
    """供前端下拉用。"""
    return [
        {
            "platform": k,
            "display_name": getattr(v, "display_name", "") or k,
            "needs_browser": getattr(v, "needs_browser", False),
            "capabilities": v.capabilities.to_dict(),
        }
        for k, v in SOURCE_FACTORY.items()
    ]


def any_needs_browser() -> bool:
    """是否任一已注册源需要浏览器（控制台据此决定是否启动 Chromium）。"""
    return any(getattr(v, "needs_browser", False) for v in SOURCE_FACTORY.values())
