"""Guarded, single-target Douyin account actions through the logged-in page.

This module intentionally avoids reverse-engineered write APIs and never
persists message/comment text.  Every invocation is limited to one target and
must be confirmed by the caller before the browser performs the action.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from common.paths import LOG_ROOT
from social_media.douyin.comments import extract_aweme_id
from social_media.douyin.discovery import LIVE_ORIGIN, WWW_ORIGIN, extract_live_id


WRITE_MODES = frozenset({"like", "favorite", "comment", "direct_message", "live_chat"})
TEXT_LIMITS = {"comment": 200, "direct_message": 500, "live_chat": 50}


class DouyinActionError(RuntimeError):
    pass


_ACTION_LOCK = threading.RLock()
_AUDIT_LOCK = threading.Lock()
_last_action_at = 0.0


def validate_action_request(mode: str, target: str, text: str = "", *,
                            confirmed: bool = False) -> tuple[str, str]:
    if mode not in WRITE_MODES:
        raise ValueError(f"未知抖音操作模式：{mode}")
    if not confirmed:
        raise ValueError("账号写操作必须勾选人工确认")
    clean_text = str(text or "").strip()
    if mode in TEXT_LIMITS:
        if not clean_text:
            raise ValueError("当前操作必须填写发送内容")
        if len(clean_text) > TEXT_LIMITS[mode]:
            raise ValueError(f"内容最多 {TEXT_LIMITS[mode]} 个字符")
    elif clean_text:
        raise ValueError("点赞和收藏操作不应携带文本")

    value = str(target or "").strip()
    if mode in {"like", "favorite", "comment"}:
        aweme_id = extract_aweme_id(value)
        return f"{WWW_ORIGIN}/video/{aweme_id}", clean_text
    if mode == "live_chat":
        return f"{LIVE_ORIGIN}/{extract_live_id(value)}", clean_text
    match = re.search(r"(?:https?://www\.douyin\.com)?/user/([^/?#]+)", value, re.I)
    if not match:
        raise ValueError("私信模式必须填写抖音用户主页链接")
    return f"{WWW_ORIGIN}/user/{match.group(1)}", clean_text


def _visible(element: Any) -> bool:
    if not element:
        return False
    try:
        return bool(element.states.is_displayed)
    except Exception:
        return True


def _find(dp: Any, locators: tuple[str, ...], *, timeout: float = 1.5):
    for locator in locators:
        try:
            element = dp.ele(locator, timeout=timeout)
        except Exception:
            element = None
        if _visible(element):
            return element
    return None


def _page_requires_attention(dp: Any) -> str:
    for text in ("安全验证", "验证码", "扫码登录", "登录后即可"):
        try:
            if dp.ele(f"text:{text}", timeout=0.4):
                return text
        except Exception:
            continue
    return ""


def _click(element: Any, name: str) -> None:
    if not element:
        raise DouyinActionError(f"页面未找到{name}控件；可能页面结构已变化或账号权限不足")
    try:
        element.click()
    except Exception as exc:
        raise DouyinActionError(f"{name}控件点击失败：{type(exc).__name__}") from exc


def _fill(element: Any, text: str, name: str) -> None:
    if not element:
        raise DouyinActionError(f"页面未找到{name}输入框；可能未登录或页面结构已变化")
    try:
        element.click()
        element.input(text, clear=True)
    except Exception as exc:
        raise DouyinActionError(f"{name}内容输入失败：{type(exc).__name__}") from exc


def _wait_rate_limit(emit_log: Callable[[str, str], None], seconds: float = 3.0) -> None:
    remaining = seconds - (time.monotonic() - _last_action_at)
    if remaining > 0:
        emit_log("INFO", f"[douyin] 写操作冷却 {remaining:.1f} 秒")
        time.sleep(remaining)


def _record_audit(mode: str, target: str, text: str, result: str) -> None:
    LOG_ROOT.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": int(time.time()), "platform": "douyin", "action": mode,
        "target": target, "result": result, "text_length": len(text),
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else "",
    }
    path = Path(LOG_ROOT) / "douyin_actions.jsonl"
    with _AUDIT_LOCK, path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def _safe_record_audit(mode: str, target: str, text: str, result: str,
                       emit_log: Callable[[str, str], None]) -> None:
    """Audit failure must not turn a completed external action into a retryable task failure."""
    try:
        _record_audit(mode, target, text, result)
    except Exception as exc:
        emit_log("WARNING", f"[douyin] 账号操作审计日志写入失败：{type(exc).__name__}")


def _video_toggle(dp: Any, mode: str, emit_log: Callable[[str, str], None]) -> str:
    if mode == "like":
        already = (
            'xpath://*[contains(@aria-label,"取消点赞")]',
            'css:[data-e2e="browse-like-icon-active"]',
        )
        controls = (
            'css:[data-e2e="browse-like-icon"]', 'css:[data-e2e="like-icon"]',
            'xpath://button[contains(@aria-label,"点赞")]',
            'xpath://*[contains(@aria-label,"点赞")]',
        )
        label = "点赞"
    else:
        already = (
            'xpath://*[contains(@aria-label,"取消收藏")]',
            'css:[data-e2e="browse-favorite-icon-active"]',
        )
        controls = (
            'css:[data-e2e="browse-favorite-icon"]', 'css:[data-e2e="favorite-icon"]',
            'xpath://button[contains(@aria-label,"收藏")]',
            'xpath://*[contains(@aria-label,"收藏")]',
        )
        label = "收藏"
    if _find(dp, already, timeout=0.6):
        emit_log("INFO", f"[douyin] 当前视频已经{label}，未重复点击")
        return "already_active"
    _click(_find(dp, controls), label)
    time.sleep(1)
    return "executed"


def _submit_text(dp: Any, text: str, *, kind: str) -> str:
    input_locators = {
        "comment": (
            'css:textarea[placeholder*="评论"]', 'css:div[contenteditable="true"][data-e2e*="comment"]',
            'xpath://*[(@contenteditable="true") and contains(@class,"comment")]',
        ),
        "direct_message": (
            'css:textarea[placeholder*="消息"]', 'css:input[placeholder*="消息"]',
            'css:div[contenteditable="true"]',
        ),
        "live_chat": (
            'css:textarea[placeholder*="说点什么"]', 'css:input[placeholder*="说点什么"]',
            'css:div[contenteditable="true"]',
        ),
    }[kind]
    send_locators = {
        "comment": (
            'xpath://button[normalize-space()="发布"]',
            'xpath://*[(@role="button") and normalize-space()="发布"]',
        ),
        "direct_message": (
            'xpath://button[normalize-space()="发送"]',
            'xpath://*[(@role="button") and normalize-space()="发送"]',
        ),
        "live_chat": (
            'xpath://button[normalize-space()="发送"]',
            'xpath://*[(@role="button") and normalize-space()="发送"]',
        ),
    }[kind]
    labels = {"comment": "评论", "direct_message": "私信", "live_chat": "弹幕"}
    _fill(_find(dp, input_locators, timeout=2), text, labels[kind])
    time.sleep(0.5)
    _click(_find(dp, send_locators, timeout=2), f"{labels[kind]}发送")
    time.sleep(1)
    return "executed"


def perform_action(dp: Any, *, mode: str, target: str, text: str,
                   confirmed: bool, emit_log: Callable[[str, str], None]) -> int:
    """Perform exactly one confirmed write action and return ``1`` on success."""
    if dp is None:
        raise DouyinActionError("账号写操作必须使用项目的抖音浏览器登录态")
    canonical, clean_text = validate_action_request(
        mode, target, text, confirmed=confirmed,
    )
    global _last_action_at
    with _ACTION_LOCK:
        _wait_rate_limit(emit_log)
        emit_log("WARNING", f"[douyin] 即将执行单次账号操作：{mode} → {canonical}")
        try:
            dp.get(canonical)
            time.sleep(2)
            attention = _page_requires_attention(dp)
            if attention:
                raise DouyinActionError(f"页面要求处理“{attention}”；请在浏览器完成后重新提交")

            if mode in {"like", "favorite"}:
                result = _video_toggle(dp, mode, emit_log)
            elif mode == "comment":
                result = _submit_text(dp, clean_text, kind="comment")
            elif mode == "live_chat":
                result = _submit_text(dp, clean_text, kind="live_chat")
            else:
                _click(_find(dp, (
                    'xpath://button[normalize-space()="私信"]',
                    'xpath://*[(@role="button") and normalize-space()="私信"]',
                ), timeout=2), "私信")
                time.sleep(2)
                result = _submit_text(dp, clean_text, kind="direct_message")
        except Exception as exc:
            _safe_record_audit(
                mode, canonical, clean_text, f"error:{type(exc).__name__}", emit_log,
            )
            raise
        finally:
            _last_action_at = time.monotonic()

        _safe_record_audit(mode, canonical, clean_text, result, emit_log)
        emit_log("INFO", f"[douyin] 单次账号操作完成：{mode}（{result}）")
        return 1
