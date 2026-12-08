"""Task-local state for in-process async platform engines."""

from __future__ import annotations

from asyncio import Task
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from core.base import CrawlerContext
from core.content_repository import ContentRepository


request_keyword_var: ContextVar[str] = ContextVar("request_keyword", default="")
crawler_type_var: ContextVar[str] = ContextVar("crawler_type", default="")
source_keyword_var: ContextVar[str] = ContextVar("source_keyword", default="")
comment_tasks_var: ContextVar[list[Task]] = ContextVar("comment_tasks", default=[])


@dataclass
class RuntimeState:
    ctx: CrawlerContext
    repository: ContentRepository = field(default_factory=ContentRepository)
    saved: int = 0
    counts: dict[str, int] = field(default_factory=dict)


runtime_state_var: ContextVar[RuntimeState | None] = ContextVar("runtime_state", default=None)


def current_runtime() -> RuntimeState:
    state = runtime_state_var.get()
    if state is None:
        raise RuntimeError("平台数据写入发生在任务上下文之外")
    return state


def to_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    return vars(value)
