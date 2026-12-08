"""
core.base
轻量爬虫骨架的抽象契约。借鉴 Visual_MediaCrawler 的分层思想，但精简到 2 个 ABC。

- AbstractCrawler : 爬虫生命周期（run）
- AbstractSink    : 数据落盘动作（save）
- CrawlerContext  : 单次抓取上下文（显式传递，避免可变全局 config 在并发任务间串味）
- PlatformCapabilities : 平台能力声明，驱动统一 API 和前端表单
- TaskInfo        : 可持久化的任务状态

设计要点：
- run(ctx) 是同步的。DrissionPage 是同步阻塞 API，现有爬虫都是同步，
  batch_runner 跑在 threading.Thread 里；Visual_MediaCrawler 的 async 是 Playwright 的产物，这里不需要。
- task_id / keyword 通过 ctx 显式传入，不写全局可变 config（并发任务会串味）。
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional, Dict, List


@dataclass(frozen=True)
class PlatformCapabilities:
    """平台向任务 API 和前端声明的能力，不把平台差异硬编码进页面。"""

    modes: tuple[str, ...] = ("search",)
    default_mode: str = "search"
    login_methods: tuple[str, ...] = ("public",)
    default_login_method: str = "public"
    supports_comments: bool = False
    supports_sub_comments: bool = False
    supports_download: bool = True
    browser_engine: str = "none"
    input_kind: str = "keyword"
    input_placeholder: str = "每行输入一个关键词"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CrawlerContext:
    """单次抓取的上下文，由控制台构造后显式传入爬虫。"""
    keyword: str
    output_dir: str                          # 该关键词的文件输出目录（绝对路径）
    sink: "AbstractSink"
    emit_log: Callable[[str, str], None]     # (level, msg) → 推 SSE 日志
    max_items: int
    task_id: str
    dp: Optional[object] = None              # DrissionPage 实例；纯 HTTP 源为 None
    mode: str = "search"
    login_type: str = "public"
    include_comments: bool = False
    include_sub_comments: bool = False
    options: Dict[str, Any] = field(default_factory=dict)


class AbstractSink(ABC):
    """数据落盘策略。save(record) 写一条标准化记录（文件 + JSONL 索引）。"""

    @abstractmethod
    def save(self, record: dict) -> bool:
        """写入一条记录，返回是否成功（用于计数/去重）。"""


class AbstractCrawler(ABC):
    """平台爬虫契约。子类设置 platform / needs_browser，实现 run。"""

    platform: str = ""            # 平台标识，对应 JSONL 的 source 字段
    display_name: str = ""        # 前端展示名；为空时回退到 platform
    needs_browser: bool = False   # 是否需要 DrissionPage 浏览器（b站=False，抖音=True）
    capabilities: PlatformCapabilities = PlatformCapabilities()

    def requires_browser(self, *, mode: str, include_comments: bool) -> bool:
        """本次任务是否需要 core 创建浏览器；混合后端平台可按模式覆盖。"""
        return self.needs_browser

    @abstractmethod
    def run(self, ctx: CrawlerContext) -> int:
        """执行抓取，返回成功落盘的数量。"""


@dataclass
class TaskInfo:
    """任务状态记录。pending → running → completed | partial | failed"""
    task_id: str
    platform: str
    keywords: List[str]
    mode: str = "search"
    login_type: str = "public"
    max_items: int = 50
    include_comments: bool = False
    include_sub_comments: bool = False
    options: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # pending|running|completed|partial|failed|cancelled
    counts: Dict[str, int] = field(default_factory=dict)     # keyword -> 抓取数量
    message: str = ""
    start_ts: float = 0.0
    end_ts: float = 0.0

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "platform": self.platform,
            "keywords": self.keywords,
            "inputs": self.keywords,
            "mode": self.mode,
            "login_type": self.login_type,
            "max_items": self.max_items,
            "include_comments": self.include_comments,
            "include_sub_comments": self.include_sub_comments,
            "options": self.options,
            "status": self.status,
            "counts": self.counts,
            "message": self.message,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
        }
