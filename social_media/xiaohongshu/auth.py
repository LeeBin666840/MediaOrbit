"""小红书可选 Cookie 登录态，仅从本机私有配置读取。"""

from __future__ import annotations

import os
import re
from pathlib import Path

from common.paths import PROJECT_ROOT, browser_data_dir


DEFAULT_COOKIE_FILE = browser_data_dir("xiaohongshu") / "cookie.txt"
COOKIE_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


def parse_cookie_header(raw: str) -> dict[str, str]:
    """读取浏览器请求头中的单行 Cookie，不接受不完整的登录信息。"""
    raw = raw.strip()
    if raw.lower().startswith("cookie:"):
        raw = raw[7:].strip()
    if "\n" in raw or "\r" in raw:
        raise ValueError("小红书 Cookie 请保存为单行请求头")
    cookies = {}
    for field in raw.split(";"):
        if not field.strip():
            continue
        name, sep, value = field.strip().partition("=")
        if not sep or not COOKIE_NAME.fullmatch(name) or not value:
            raise ValueError("小红书 Cookie 格式无效，请复制完整的 Cookie 请求头")
        cookies[name] = value
    if not cookies.get("web_session"):
        raise ValueError("小红书 Cookie 缺少 web_session，请从已登录的网页请求重新复制")
    return cookies


def load_configured_cookies() -> tuple[dict[str, str], str]:
    """优先使用 XHS_COOKIE，其次 XHS_COOKIE_FILE，最后使用项目的私有文件。"""
    raw = os.getenv("XHS_COOKIE", "").strip()
    if raw:
        return parse_cookie_header(raw), "XHS_COOKIE 环境变量"
    configured = os.getenv("XHS_COOKIE_FILE", "").strip()
    path = Path(configured) if configured else DEFAULT_COOKIE_FILE
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.is_file():
        raise FileNotFoundError(
            "未找到小红书 Cookie：请设置 XHS_COOKIE 或 XHS_COOKIE_FILE，"
            f"也可将 Cookie 请求头保存到 {DEFAULT_COOKIE_FILE}"
        )
    return parse_cookie_header(path.read_text(encoding="utf-8-sig")), str(path)


def apply_configured_cookies(page, emit_log) -> None:
    """在访问目标页面前，将用户提供的会话导入该平台专属浏览器。"""
    cookies, source = load_configured_cookies()
    entries = []
    for name, value in cookies.items():
        entry = {"name": name, "value": value, "path": "/", "secure": True}
        if name.startswith("__Host-"):
            entry["url"] = "https://www.xiaohongshu.com/"
        else:
            entry["domain"] = ".xiaohongshu.com"
        entries.append(entry)
    try:
        page.browser.set.cookies(entries)
    except Exception:
        # DrissionPage 的原始异常可能包含 Cookie 明文，不向任务日志透传。
        raise RuntimeError("导入小红书 Cookie 失败，请检查文件格式或切换浏览器登录态") from None
    emit_log("INFO", f"已从{source}载入小红书登录态（不记录 Cookie 明文）")
