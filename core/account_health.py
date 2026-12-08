"""
core.account_health
全平台账号登录态健康巡检、一键浏览器补登/Cookie 同步、后台会话保活（Session Keepalive）
以及海外代理连通性测速服务。

设计目标（借鉴 CreatorHub 本地工作台运维能力）：
1. 12 大社媒平台 Cookie / Chromium Profile 过期时间自动诊断（只读安全，不弹窗）。
2. Web 端一键唤起对应平台独立浏览器 Profile 扫码补登、自动提取写入 cookie.txt，或手动粘贴 Cookie 立即生效。
3. 后台轻量会话保活心跳（SessionKeepaliveManager），定时探测并刷新第一方会话状态。
4. 海外代理（127.0.0.1:7890 等）出口 IP 与 5 大海外站点 TLS/HTTP 延迟一键并发测速。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests
from fastapi import APIRouter, HTTPException
from loguru import logger
from pydantic import BaseModel, Field

from common.paths import BROWSER_DATA_ROOT, PROJECT_ROOT
from setting import ConfigKey, Setting


@dataclass(frozen=True)
class PlatformHealthSpec:
    platform: str
    name: str
    short_code: str
    region: str  # "cn" | "global"
    color: str
    workspace_url: str
    login_url: str
    profile_folder: str
    env_keys: tuple[str, ...]
    key_cookies: tuple[str, ...]
    cookie_domains: tuple[str, ...]
    supports_public: bool = False
    heartbeat_url: str = ""
    extra_cookie_json: str = ""


PLATFORM_SPECS: tuple[PlatformHealthSpec, ...] = (
    PlatformHealthSpec(
        platform="douyin",
        name="抖音",
        short_code="抖",
        region="cn",
        color="#25f4ee",
        workspace_url="/douyin",
        login_url="https://www.douyin.com/",
        profile_folder="douyin",
        env_keys=("DOUYIN_COOKIE",),
        key_cookies=("sessionid", "sid_tt", "ttwid"),
        cookie_domains=("douyin.com",),
        supports_public=False,
        heartbeat_url="https://www.douyin.com/",
    ),
    PlatformHealthSpec(
        platform="xhs",
        name="小红书",
        short_code="小",
        region="cn",
        color="#ff3655",
        workspace_url="/xhs",
        login_url="https://www.xiaohongshu.com/explore",
        profile_folder="xiaohongshu",
        env_keys=("XHS_COOKIE",),
        key_cookies=("web_session", "a1"),
        cookie_domains=("xiaohongshu.com",),
        supports_public=False,
        heartbeat_url="https://www.xiaohongshu.com/explore",
    ),
    PlatformHealthSpec(
        platform="bilibili",
        name="哔哩哔哩",
        short_code="哔",
        region="cn",
        color="#22b9f1",
        workspace_url="/workspace/bilibili",
        login_url="https://www.bilibili.com/",
        profile_folder="bilibili",
        env_keys=("BILIBILI_COOKIE",),
        key_cookies=("SESSDATA", "DedeUserID"),
        cookie_domains=("bilibili.com",),
        supports_public=True,
        heartbeat_url="https://api.bilibili.com/x/web-interface/nav",
    ),
    PlatformHealthSpec(
        platform="kuaishou",
        name="快手",
        short_code="快",
        region="cn",
        color="#ff5b22",
        workspace_url="/workspace/kuaishou",
        login_url="https://www.kuaishou.com/",
        profile_folder="kuaishou",
        env_keys=("KUAISHOU_COOKIE",),
        key_cookies=("passToken", "userId", "kuaishou.server.webday7_st"),
        cookie_domains=("kuaishou.com",),
        supports_public=False,
        heartbeat_url="https://www.kuaishou.com/",
    ),
    PlatformHealthSpec(
        platform="weibo",
        name="微博",
        short_code="微",
        region="cn",
        color="#ff6a2a",
        workspace_url="/workspace/weibo",
        login_url="https://m.weibo.cn/",
        profile_folder="weibo",
        env_keys=("WEIBO_COOKIE",),
        key_cookies=("SUB", "SUBP"),
        cookie_domains=("weibo.cn", "weibo.com"),
        supports_public=True,
        heartbeat_url="https://m.weibo.cn/api/config",
    ),
    PlatformHealthSpec(
        platform="zhihu",
        name="知乎",
        short_code="知",
        region="cn",
        color="#2f7cf6",
        workspace_url="/workspace/zhihu",
        login_url="https://www.zhihu.com/",
        profile_folder="zhihu",
        env_keys=("ZHIHU_COOKIE",),
        key_cookies=("z_c0", "d_c0"),
        cookie_domains=("zhihu.com",),
        supports_public=False,
        heartbeat_url="https://www.zhihu.com/api/v4/me",
    ),
    PlatformHealthSpec(
        platform="tieba",
        name="百度贴吧",
        short_code="吧",
        region="cn",
        color="#4c8dff",
        workspace_url="/workspace/tieba",
        login_url="https://tieba.baidu.com/",
        profile_folder="tieba",
        env_keys=("TIEBA_COOKIE",),
        key_cookies=("BDUSS", "STOKEN", "BAIDUID"),
        cookie_domains=("baidu.com",),
        supports_public=False,
        heartbeat_url="https://tieba.baidu.com/",
    ),
    PlatformHealthSpec(
        platform="channels",
        name="微信视频号",
        short_code="视",
        region="cn",
        color="#fa9d3b",
        workspace_url="/workspace/channels",
        login_url="https://channels.weixin.qq.com/platform",
        profile_folder="channels",
        env_keys=("CHANNELS_COOKIE", "WECHAT_CHANNELS_COOKIE"),
        key_cookies=("sessionid", "wxuin", "finder_username"),
        cookie_domains=("weixin.qq.com",),
        supports_public=False,
        heartbeat_url="https://channels.weixin.qq.com/platform",
    ),
    PlatformHealthSpec(
        platform="tiktok",
        name="TikTok",
        short_code="Tk",
        region="global",
        color="#fe2c55",
        workspace_url="/tiktok",
        login_url="https://www.tiktok.com/login",
        profile_folder="tiktok",
        env_keys=("TIKTOK_COOKIE",),
        key_cookies=("sessionid", "sid_tt"),
        cookie_domains=("tiktok.com",),
        supports_public=False,
        heartbeat_url="https://www.tiktok.com/",
        extra_cookie_json="trends/cookie.json",
    ),
    PlatformHealthSpec(
        platform="twitter",
        name="X / Twitter",
        short_code="𝕏",
        region="global",
        color="#38bdf8",
        workspace_url="/twitter",
        login_url="https://x.com/home",
        profile_folder="twitter",
        env_keys=("X_COOKIES", "X_COOKIE"),
        key_cookies=("auth_token", "ct0"),
        cookie_domains=("x.com", "twitter.com"),
        supports_public=False,
        heartbeat_url="https://x.com/",
    ),
    PlatformHealthSpec(
        platform="youtube",
        name="YouTube",
        short_code="Yt",
        region="global",
        color="#ff3030",
        workspace_url="/youtube",
        login_url="https://www.youtube.com/",
        profile_folder="youtube",
        env_keys=("YOUTUBE_COOKIE",),
        key_cookies=("SID", "HSID", "SAPISID"),
        cookie_domains=("youtube.com",),
        supports_public=True,
        heartbeat_url="https://www.youtube.com/",
    ),
    PlatformHealthSpec(
        platform="ins",
        name="Instagram",
        short_code="In",
        region="global",
        color="#d946ef",
        workspace_url="/ins",
        login_url="https://www.instagram.com/",
        profile_folder="instagram",
        env_keys=("INSTAGRAM_COOKIE",),
        key_cookies=("sessionid", "ds_user_id", "csrftoken"),
        cookie_domains=("instagram.com",),
        supports_public=False,
        heartbeat_url="https://www.instagram.com/",
    ),
    PlatformHealthSpec(
        platform="facebook",
        name="Facebook",
        short_code="Fb",
        region="global",
        color="#4b9bff",
        workspace_url="/facebook",
        login_url="https://www.facebook.com/",
        profile_folder="facebook",
        env_keys=("FACEBOOK_COOKIE",),
        key_cookies=("c_user", "xs"),
        cookie_domains=("facebook.com",),
        supports_public=True,
        heartbeat_url="https://www.facebook.com/",
    ),
)

PLATFORM_SPEC_MAP: dict[str, PlatformHealthSpec] = {s.platform: s for s in PLATFORM_SPECS}

PROXY_PROBE_TARGETS: tuple[dict[str, Any], ...] = (
    {"id": "youtube", "name": "YouTube", "url": "https://www.youtube.com/generate_204", "use_proxy": True, "region": "global"},
    {"id": "tiktok", "name": "TikTok", "url": "https://www.tiktok.com/", "use_proxy": True, "region": "global"},
    {"id": "twitter", "name": "X / Twitter", "url": "https://x.com/", "use_proxy": True, "region": "global"},
    {"id": "ins", "name": "Instagram", "url": "https://www.instagram.com/", "use_proxy": True, "region": "global"},
    {"id": "facebook", "name": "Facebook", "url": "https://www.facebook.com/", "use_proxy": True, "region": "global"},
    {"id": "bilibili", "name": "B站 (直连基准)", "url": "https://api.bilibili.com/x/web-interface/nav", "use_proxy": False, "region": "cn"},
)


def _webkit_to_unix(expires_utc: int) -> float:
    """Chromium Cookies 表的 expires_utc 为自 1601-01-01 起的微秒数。"""
    if not expires_utc or expires_utc <= 0:
        return 0.0
    return (expires_utc / 1_000_000.0) - 11644473600.0


def _parse_cookie_string(raw: str) -> dict[str, str]:
    result: dict[str, str] = {}
    if not raw:
        return result
    first_line = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    if first_line.startswith("# Netscape"):
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                result[parts[5].strip()] = parts[6].strip()
        return result
    for pair in first_line.split(";"):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k, v = k.strip(), v.strip()
        if k:
            result[k] = v
    return result


def _read_cookie_json(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        if isinstance(data, dict):
            if "cookies" in data and isinstance(data["cookies"], list):
                return {str(c["name"]): str(c.get("value", "")) for c in data["cookies"] if isinstance(c, dict) and c.get("name")}
            return {str(k): str(v) for k, v in data.items() if isinstance(v, (str, int, float))}
        if isinstance(data, list):
            return {str(c["name"]): str(c.get("value", "")) for c in data if isinstance(c, dict) and c.get("name")}
    except Exception:
        pass
    return {}


def _read_chromium_cookie_metadata(profile_dir: Path, domains: tuple[str, ...]) -> list[dict[str, Any]]:
    """只读拷贝 Chromium Cookies SQLite，读取域名匹配的 Cookie 名称与过期时间戳（无需解密密文）。"""
    db_path = profile_dir / "Default" / "Network" / "Cookies"
    if not db_path.is_file():
        alt = profile_dir / "Default" / "Cookies"
        if alt.is_file():
            db_path = alt
        else:
            return []

    rows: list[dict[str, Any]] = []
    tmp_dir = tempfile.mkdtemp(prefix="orbit_ck_")
    try:
        tmp_db = Path(tmp_dir) / "Cookies"
        shutil.copy2(db_path, tmp_db)
        conn = sqlite3.connect(str(tmp_db))
        try:
            cur = conn.cursor()
            cur.execute("SELECT host_key, name, expires_utc, last_access_utc FROM cookies")
            for host_key, name, expires_utc, last_access_utc in cur.fetchall():
                host = str(host_key or "").lower().lstrip(".")
                if any(host == d or host.endswith("." + d) for d in domains):
                    rows.append({
                        "host": host,
                        "name": str(name or ""),
                        "expires_ts": _webkit_to_unix(int(expires_utc or 0)),
                        "last_access_ts": _webkit_to_unix(int(last_access_utc or 0)),
                    })
        finally:
            conn.close()
    except Exception:
        return []
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return rows


def detect_local_proxy() -> str:
    for key in ("HTTP_PROXY_URL", "HTTPS_PROXY_URL", "YOUTUBE_PROXY", "TIKTOK_PROXY", "X_PROXY"):
        val = os.getenv(key, "").strip()
        if val:
            return val
    try:
        proxies = Setting.get(ConfigKey.PROXIES) or {}
        candidate = proxies.get("http") or proxies.get("https")
        if candidate:
            return str(candidate).strip()
    except Exception:
        pass
    try:
        with socket.create_connection(("127.0.0.1", 7890), timeout=0.5):
            return "http://127.0.0.1:7890"
    except OSError:
        return ""


def _fmt_date(ts: float) -> str:
    if not ts or ts <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (OSError, ValueError):
        return ""


class AccountHealthService:
    """12 平台账号登录态健康检查、手动保存 Cookie、一键浏览器补登与后台会话保活服务。"""

    def __init__(self, emit_log: Callable[[str, str], None] | None = None):
        self.emit_log = emit_log or (lambda level, msg: logger.info(f"[{level}] {msg}"))
        self._lock = threading.Lock()
        self._keepalive_enabled = True
        self._keepalive_interval_sec = 1800  # 默认 30 分钟
        self._keepalive_last_ts = 0.0
        self._keepalive_results: dict[str, dict[str, Any]] = {}
        self._keepalive_logs: list[dict[str, Any]] = []
        self._proxy_last_probe: dict[str, Any] | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start_background_keepalive(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._keepalive_loop,
            name="session-keepalive",
            daemon=True,
        )
        self._thread.start()

    def stop_background_keepalive(self) -> None:
        self._stop_event.set()

    def _keepalive_loop(self) -> None:
        # 启动后延迟 20 秒再跑首轮轻保活，避免抢占 FastAPI 启动期资源
        if self._stop_event.wait(20):
            return
        while not self._stop_event.is_set():
            if self._keepalive_enabled:
                try:
                    self.run_keepalive_cycle(platforms=None, trigger="auto")
                except Exception as exc:
                    logger.warning(f"[SessionKeepalive] 定时保活异常: {exc}")
            # 每 5 秒检查一次停止信号或周期变更
            waited = 0
            while waited < self._keepalive_interval_sec and not self._stop_event.is_set():
                if self._stop_event.wait(5):
                    return
                waited += 5

    def _append_log(self, platform: str, status: str, message: str) -> None:
        entry = {
            "ts": time.time(),
            "time_str": datetime.now().strftime("%H:%M:%S"),
            "platform": platform,
            "status": status,
            "message": message,
        }
        with self._lock:
            self._keepalive_logs.insert(0, entry)
            self._keepalive_logs = self._keepalive_logs[:60]

    def _load_platform_cookie_header(self, spec: PlatformHealthSpec) -> tuple[str, str]:
        """返回 (cookie_header_str, source_name)。"""
        for env_key in spec.env_keys:
            val = os.getenv(env_key, "").strip()
            if val and "=" in val:
                return val, f".env ({env_key})"
        profile_dir = BROWSER_DATA_ROOT / spec.profile_folder
        cookie_txt = profile_dir / "cookie.txt"
        if cookie_txt.is_file():
            try:
                text = cookie_txt.read_text(encoding="utf-8", errors="ignore").strip()
                if text and "=" in text:
                    return text.splitlines()[0].strip(), "cookie.txt"
            except OSError:
                pass
        if spec.extra_cookie_json:
            extra_path = profile_dir / spec.extra_cookie_json
            kv = _read_cookie_json(extra_path)
            if kv:
                return "; ".join(f"{k}={v}" for k, v in kv.items()), spec.extra_cookie_json
        return "", "none"

    def inspect_platform(self, platform: str) -> dict[str, Any]:
        spec = PLATFORM_SPEC_MAP.get(platform)
        if spec is None:
            raise ValueError(f"未知平台: {platform}")

        now = time.time()
        profile_dir = BROWSER_DATA_ROOT / spec.profile_folder
        cookie_str, source = self._load_platform_cookie_header(spec)
        parsed_kv = _parse_cookie_string(cookie_str)
        browser_rows = _read_chromium_cookie_metadata(profile_dir, spec.cookie_domains)

        # 汇总已发现的关键 Cookie 与过期状态
        found_in_text = [k for k in spec.key_cookies if k in parsed_kv and parsed_kv[k]]
        browser_by_name: dict[str, dict[str, Any]] = {}
        for r in browser_rows:
            nm = r["name"]
            if nm not in browser_by_name or r["expires_ts"] > browser_by_name[nm]["expires_ts"]:
                browser_by_name[nm] = r

        browser_valid_keys: list[str] = []
        browser_expired_keys: list[str] = []
        earliest_valid_exp = 0.0
        latest_expired_ts = 0.0

        for k in spec.key_cookies:
            row = browser_by_name.get(k)
            if not row:
                continue
            exp = row["expires_ts"]
            if exp <= 0 or exp > now:
                browser_valid_keys.append(k)
                if exp > 0 and (earliest_valid_exp == 0.0 or exp < earliest_valid_exp):
                    earliest_valid_exp = exp
            else:
                browser_expired_keys.append(k)
                if exp > latest_expired_ts:
                    latest_expired_ts = exp

        # 综合判定健康状态
        status = "expired"
        status_label = "未配置 / 已过期"
        detail_msg = "未检测到有效登录 Cookie，点击「补登 / Cookie」快速配置"
        days_left: int | None = None
        expires_at = ""
        effective_source = source

        if found_in_text:
            # 有文本/环境变量 Cookie（如 cookie.txt、trends/cookie.json 或 .env）
            # 若同时浏览器库里标记该 key 已过期且 cookie.txt 修改时间早于过期时间，则提示预警
            cookie_txt_path = profile_dir / "cookie.txt"
            txt_mtime = cookie_txt_path.stat().st_mtime if cookie_txt_path.is_file() else 0.0
            if browser_expired_keys and not browser_valid_keys and txt_mtime < latest_expired_ts and source == "cookie.txt":
                status = "warning"
                status_label = "可能已过期"
                expires_at = _fmt_date(latest_expired_ts)
                detail_msg = f"检测到 {source}（含 {', '.join(found_in_text[:2])}），但关联浏览器会话已于 {expires_at} 过期，建议重新补登"
            else:
                status = "healthy"
                status_label = "在线可用"
                if earliest_valid_exp > now:
                    days_left = max(0, int((earliest_valid_exp - now) // 86400))
                    expires_at = _fmt_date(earliest_valid_exp)
                detail_msg = f"已从 {source} 加载 {len(parsed_kv)} 项凭证（含 {', '.join(found_in_text)}）"
        elif browser_valid_keys:
            effective_source = "browser_profile"
            days_left = max(0, int((earliest_valid_exp - now) // 86400)) if earliest_valid_exp > now else None
            expires_at = _fmt_date(earliest_valid_exp)
            if days_left is not None and days_left <= 7:
                status = "warning"
                status_label = f"即将过期 ({days_left}天)"
                detail_msg = f"浏览器持久化登录态将于 {expires_at} 过期，建议尽快续期"
            else:
                status = "healthy"
                status_label = "在线可用"
                detail_msg = f"浏览器持久化 Profile 在线（{', '.join(browser_valid_keys)} 有效" + (f"，至 {expires_at}" if expires_at else "") + "）"
        elif browser_expired_keys:
            effective_source = "browser_profile"
            expires_at = _fmt_date(latest_expired_ts)
            if spec.supports_public:
                status = "warning"
                status_label = "仅公开模式"
                detail_msg = f"登录态已于 {expires_at} 过期，当前仅支持公开协议采集（建议补登解锁完整权限）"
            else:
                status = "expired"
                status_label = "登录已过期"
                detail_msg = f"关键凭证 {', '.join(browser_expired_keys)} 已于 {expires_at} 过期，需扫码补登"
        elif spec.supports_public:
            effective_source = "public_protocol"
            status = "warning"
            status_label = "免登录公开态"
            detail_msg = "当前支持免登录公开采集（补充 Cookie 可解锁创作者列表/高阶接口）"

        # 合并最近一次保活探测结果（若保活明确返回登录态失效则降级提示）
        with self._lock:
            ka = self._keepalive_results.get(platform)
        if ka:
            if ka.get("verified_logged_in") is True and status != "healthy":
                status = "healthy"
                status_label = "保活验证在线"
            elif ka.get("verified_logged_in") is False and status == "healthy":
                status = "warning"
                status_label = "会话疑似掉线"
                detail_msg = ka.get("message") or detail_msg

        all_found = sorted(set(found_in_text) | set(browser_valid_keys))
        missing = [k for k in spec.key_cookies if k not in all_found]

        return {
            "platform": spec.platform,
            "name": spec.name,
            "short_code": spec.short_code,
            "region": spec.region,
            "color": spec.color,
            "workspace_url": spec.workspace_url,
            "login_url": spec.login_url,
            "status": status,
            "status_label": status_label,
            "source": effective_source,
            "cookie_count": max(len(parsed_kv), len(browser_rows)),
            "key_cookies_found": all_found,
            "missing_keys": missing,
            "expires_at": expires_at,
            "days_left": days_left,
            "detail_message": detail_msg,
            "supports_public": spec.supports_public,
            "keepalive": ka or None,
        }

    def inspect_all(self) -> dict[str, Any]:
        items = [self.inspect_platform(spec.platform) for spec in PLATFORM_SPECS]
        summary = {
            "total": len(items),
            "healthy": sum(1 for x in items if x["status"] == "healthy"),
            "warning": sum(1 for x in items if x["status"] == "warning"),
            "expired": sum(1 for x in items if x["status"] == "expired"),
            "cn_total": sum(1 for x in items if x["region"] == "cn"),
            "global_total": sum(1 for x in items if x["region"] == "global"),
        }
        with self._lock:
            keepalive_meta = {
                "enabled": self._keepalive_enabled,
                "interval_minutes": int(self._keepalive_interval_sec // 60),
                "last_run_ts": self._keepalive_last_ts,
                "last_run_str": datetime.fromtimestamp(self._keepalive_last_ts).strftime("%H:%M:%S") if self._keepalive_last_ts else "尚未执行",
                "logs": list(self._keepalive_logs[:25]),
            }
        return {
            "summary": summary,
            "platforms": items,
            "keepalive": keepalive_meta,
            "proxy": detect_local_proxy(),
        }

    def save_cookie(self, platform: str, cookie_text: str) -> dict[str, Any]:
        spec = PLATFORM_SPEC_MAP.get(platform)
        if spec is None:
            raise ValueError(f"未知平台: {platform}")
        cleaned = (cookie_text or "").strip().replace("\r", "").replace("\n", "; ")
        parsed = _parse_cookie_string(cleaned)
        if not parsed:
            raise ValueError("Cookie 格式无效，请粘贴标准的 `key=value; key2=value2` 字符串")

        profile_dir = BROWSER_DATA_ROOT / spec.profile_folder
        profile_dir.mkdir(parents=True, exist_ok=True)
        cookie_file = profile_dir / "cookie.txt"
        normalized_line = "; ".join(f"{k}={v}" for k, v in parsed.items())
        cookie_file.write_text(normalized_line, encoding="utf-8")

        # 同步注入当前进程环境变量，确保立即可用无需重启
        if spec.env_keys:
            os.environ[spec.env_keys[0]] = normalized_line

        self._append_log(platform, "ok", f"手动写入 {len(parsed)} 项 Cookie 至 {cookie_file.name}")
        self.emit_log("INFO", f"[账号管理] 已更新 {spec.name} Cookie（{len(parsed)} 项）并即时生效")
        return self.inspect_platform(platform)

    def launch_relogin_browser(self, platform: str) -> dict[str, Any]:
        """为指定平台唤起独立的 Chromium 登录窗口（挂载对应 user-data-dir 与海外代理）。"""
        spec = PLATFORM_SPEC_MAP.get(platform)
        if spec is None:
            raise ValueError(f"未知平台: {platform}")

        profile_dir = BROWSER_DATA_ROOT / spec.profile_folder
        profile_dir.mkdir(parents=True, exist_ok=True)
        proxy = detect_local_proxy() if spec.region == "global" else ""

        chrome_candidates = [
            shutil.which("chrome"),
            shutil.which("msedge"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        ]
        browser_exe = next((p for p in chrome_candidates if p and os.path.isfile(p)), None)
        if not browser_exe:
            raise RuntimeError("未在本机找到 Chrome 或 Edge 浏览器可执行文件，请手动粘贴 Cookie")

        cmd = [
            browser_exe,
            f"--user-data-dir={str(profile_dir)}",
            "--no-first-run",
            "--no-default-browser-check",
            spec.login_url,
        ]
        if proxy:
            cmd.insert(-1, f"--proxy-server={proxy}")

        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._append_log(platform, "info", f"已唤起独立浏览器窗口前往 {spec.login_url}")
        self.emit_log("INFO", f"[账号补登] 已打开 {spec.name} 独立登录窗口 ({spec.login_url})")
        return {
            "platform": spec.platform,
            "name": spec.name,
            "login_url": spec.login_url,
            "profile_dir": str(profile_dir),
            "proxy_used": proxy,
            "message": f"已在本机打开 {spec.name} 独立浏览器窗口，请扫码登录后点击「刷新健康状态」或直接粘贴 Cookie。",
        }

    def _keepalive_one(self, spec: PlatformHealthSpec) -> dict[str, Any]:
        cookie_str, source = self._load_platform_cookie_header(spec)
        proxy = detect_local_proxy() if spec.region == "global" else ""
        proxies = {"http": proxy, "https": proxy} if proxy else None
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
        }
        if cookie_str:
            headers["Cookie"] = cookie_str

        t0 = time.perf_counter()
        verified_logged_in: bool | None = None
        ok = False
        msg = ""
        status_code = 0

        try:
            if spec.platform == "bilibili":
                r = requests.get(spec.heartbeat_url, headers=headers, timeout=8)
                status_code = r.status_code
                data = r.json().get("data") or {}
                is_login = bool(data.get("isLogin"))
                uname = data.get("uname") or ""
                verified_logged_in = is_login if cookie_str else None
                ok = status_code == 200
                msg = f"已登录 ({uname})" if is_login else "匿名 WBI 公开通道正常 (200 OK)"
            elif spec.platform == "zhihu":
                if not cookie_str:
                    msg = "未配置 Cookie，跳过在线续期"
                else:
                    r = requests.get(spec.heartbeat_url, headers=headers, timeout=8)
                    status_code = r.status_code
                    verified_logged_in = status_code == 200
                    ok = status_code == 200
                    uname = (r.json().get("name") or "") if ok else ""
                    msg = f"会话活跃 ({uname})" if ok else f"登录校验返回 HTTP {status_code}"
            elif spec.platform == "weibo":
                m_headers = {
                    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1",
                    "X-Requested-With": "XMLHttpRequest",
                }
                if cookie_str:
                    m_headers["Cookie"] = cookie_str
                r = requests.get(spec.heartbeat_url, headers=m_headers, timeout=8)
                status_code = r.status_code
                data = r.json().get("data") or {}
                is_login = bool(data.get("login"))
                verified_logged_in = is_login if cookie_str else None
                ok = status_code == 200
                msg = "微博登录态有效" if is_login else "访客通道正常（搜索/完整权限需登录）"
            else:
                r = requests.get(
                    spec.heartbeat_url,
                    headers=headers,
                    proxies=proxies,
                    timeout=8,
                    allow_redirects=True,
                )
                status_code = r.status_code
                ok = status_code < 400
                msg = f"连通正常 (HTTP {status_code})" if ok else f"源站返回 HTTP {status_code}"
        except Exception as exc:
            err_short = str(exc)
            if "EOF" in err_short or "SSL" in err_short:
                msg = f"代理 TLS 握手抖动 ({proxy or 'direct'})"
            else:
                msg = err_short[:90]

        latency_ms = int((time.perf_counter() - t0) * 1000)
        result = {
            "platform": spec.platform,
            "ok": ok,
            "http_status": status_code,
            "latency_ms": latency_ms,
            "verified_logged_in": verified_logged_in,
            "message": msg,
            "checked_at": datetime.now().strftime("%H:%M:%S"),
            "ts": time.time(),
        }
        with self._lock:
            self._keepalive_results[spec.platform] = result
        self._append_log(spec.platform, "ok" if ok else "warn", f"{spec.name}: {msg} ({latency_ms}ms)")
        return result

    def run_keepalive_cycle(self, platforms: list[str] | None = None, trigger: str = "manual") -> dict[str, Any]:
        specs = [PLATFORM_SPEC_MAP[p] for p in platforms if p in PLATFORM_SPEC_MAP] if platforms else list(PLATFORM_SPECS)
        results: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(self._keepalive_one, spec): spec.platform for spec in specs}
            for fut in as_completed(futs):
                plat = futs[fut]
                try:
                    results[plat] = fut.result()
                except Exception as exc:
                    results[plat] = {"platform": plat, "ok": False, "message": str(exc)[:100]}
        with self._lock:
            self._keepalive_last_ts = time.time()
        ok_cnt = sum(1 for r in results.values() if r.get("ok"))
        self.emit_log("INFO", f"[SessionKeepalive] ({trigger}) 完成 {len(results)} 平台保活探测，{ok_cnt} 个通道正常")
        return {
            "trigger": trigger,
            "checked": len(results),
            "ok_count": ok_cnt,
            "results": results,
        }

    def set_keepalive_config(self, enabled: bool | None = None, interval_minutes: int | None = None) -> dict[str, Any]:
        with self._lock:
            if enabled is not None:
                self._keepalive_enabled = bool(enabled)
            if interval_minutes is not None:
                self._keepalive_interval_sec = max(5, min(360, int(interval_minutes))) * 60
            return {
                "enabled": self._keepalive_enabled,
                "interval_minutes": int(self._keepalive_interval_sec // 60),
            }

    def probe_proxy_connectivity(self) -> dict[str, Any]:
        """并发测速本机代理出口 IP 与 5 大海外社媒 + B 站直连基准的连通性与 TLS 延迟。"""
        proxy = detect_local_proxy()
        proxies = {"http": proxy, "https": proxy} if proxy else None

        exit_ip = ""
        exit_region = ""
        proxy_alive = False
        if proxy:
            try:
                parsed = urlparse(proxy)
                if parsed.hostname and parsed.port:
                    with socket.create_connection((parsed.hostname, parsed.port), timeout=1.0):
                        proxy_alive = True
            except OSError:
                proxy_alive = False

        if proxy_alive:
            try:
                r = requests.get("http://ip-api.com/json/?fields=status,country,countryCode,city,query", proxies=proxies, timeout=5)
                if r.status_code == 200:
                    j = r.json()
                    exit_ip = str(j.get("query") or "")
                    exit_region = " · ".join(x for x in (j.get("countryCode"), j.get("city") or j.get("country")) if x)
            except Exception:
                try:
                    r = requests.get("https://api.ipify.org?format=json", proxies=proxies, timeout=5)
                    if r.status_code == 200:
                        exit_ip = str(r.json().get("ip") or "")
                except Exception:
                    pass

        def _probe_target(target: dict[str, Any]) -> dict[str, Any]:
            t0 = time.perf_counter()
            use_p = proxies if target["use_proxy"] else None
            if target["use_proxy"] and not proxy_alive:
                return {
                    **target,
                    "reachable": False,
                    "latency_ms": 0,
                    "http_status": 0,
                    "status": "error",
                    "message": "未检测到本地代理端口 (127.0.0.1:7890)",
                }
            last_err = ""
            for attempt in range(2):
                try:
                    r = requests.get(
                        target["url"],
                        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"},
                        proxies=use_p,
                        timeout=7,
                        allow_redirects=True,
                    )
                    ms = int((time.perf_counter() - t0) * 1000)
                    ok = r.status_code < 400
                    return {
                        **target,
                        "reachable": ok,
                        "latency_ms": ms,
                        "http_status": r.status_code,
                        "status": "ok" if (ok and ms < 2500) else ("warn" if ok else "error"),
                        "message": f"HTTP {r.status_code} · {ms}ms" + (" (第2次重试成功)" if attempt > 0 else ""),
                    }
                except Exception as exc:
                    last_err = str(exc)
            ms = int((time.perf_counter() - t0) * 1000)
            friendly = "TLS 握手被重置（建议切换 Clash 稳定节点）" if ("EOF" in last_err or "SSL" in last_err) else last_err[:75]
            return {
                **target,
                "reachable": False,
                "latency_ms": ms,
                "http_status": 0,
                "status": "error",
                "message": friendly,
            }

        results: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_probe_target, t) for t in PROXY_PROBE_TARGETS]
            for fut in futs:
                results.append(fut.result())

        report = {
            "proxy": proxy or "未检测到本地代理",
            "proxy_alive": proxy_alive,
            "exit_ip": exit_ip or "未知",
            "exit_region": exit_region or ("直连" if not proxy_alive else "已连接"),
            "checked_at": datetime.now().strftime("%H:%M:%S"),
            "targets": results,
            "ok_count": sum(1 for x in results if x["reachable"]),
            "total": len(results),
        }
        with self._lock:
            self._proxy_last_probe = report
        return report

    def get_last_proxy_probe(self) -> dict[str, Any] | None:
        with self._lock:
            return self._proxy_last_probe


class SaveCookieRequest(BaseModel):
    cookie: str = Field(..., description="单行 Cookie 字符串（key=value; key2=value2）")


class KeepaliveConfigRequest(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = None


class KeepaliveRunRequest(BaseModel):
    platforms: list[str] | None = None


def create_health_router(
    emit_log: Callable[[str, str], None] | None = None,
) -> tuple[APIRouter, AccountHealthService]:
    router = APIRouter(prefix="/api/health", tags=["account-health"])
    service = AccountHealthService(emit_log=emit_log)

    @router.get("/accounts")
    async def api_health_accounts():
        return {"code": 200, "data": service.inspect_all()}

    @router.post("/cookie/{platform}")
    async def api_health_save_cookie(platform: str, req: SaveCookieRequest):
        try:
            updated = service.save_cookie(platform, req.cookie)
            return {"code": 200, "data": updated}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/relogin/{platform}")
    async def api_health_relogin(platform: str):
        try:
            info = service.launch_relogin_browser(platform)
            return {"code": 200, "data": info}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/keepalive/run")
    async def api_health_keepalive_run(req: KeepaliveRunRequest | None = None):
        plats = req.platforms if req else None
        result = service.run_keepalive_cycle(platforms=plats, trigger="manual")
        return {"code": 200, "data": result, "snapshot": service.inspect_all()}

    @router.post("/keepalive/config")
    async def api_health_keepalive_config(req: KeepaliveConfigRequest):
        cfg = service.set_keepalive_config(enabled=req.enabled, interval_minutes=req.interval_minutes)
        return {"code": 200, "data": cfg}

    @router.get("/proxy-probe")
    async def api_health_proxy_probe_cached():
        return {"code": 200, "data": service.get_last_proxy_probe()}

    @router.post("/proxy-probe")
    async def api_health_proxy_probe_run():
        report = service.probe_proxy_connectivity()
        return {"code": 200, "data": report}

    return router, service
