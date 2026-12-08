"""Project-wide .env loading and credential helpers."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
_lock = threading.Lock()
_loaded = False


def load_project_env(*, override: bool = False) -> Path:
    """Load the repository-root .env once without overwriting process variables."""
    global _loaded
    with _lock:
        if not _loaded or override:
            load_dotenv(PROJECT_ENV_FILE, override=override)
            _loaded = True
    return PROJECT_ENV_FILE


def env(name: str, default: str = "") -> str:
    load_project_env()
    return os.getenv(name, default).strip()


def required_env(name: str) -> str:
    value = env(name)
    if not value:
        raise RuntimeError(f"缺少环境变量 {name}，请在 {PROJECT_ENV_FILE} 中配置")
    return value


def parse_cookie_header(value: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in (value or "").split(";"):
        if "=" not in part:
            continue
        key, item = part.strip().split("=", 1)
        if key:
            cookies[key] = item
    return cookies


def cookie_dict(name: str, default: str = "") -> dict[str, str]:
    return parse_cookie_header(env(name, default))

