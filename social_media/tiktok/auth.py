"""TikTok 本机 Cookie 登录态管理。

Cookie 从环境变量、指定文件或默认私有文件读取，支持请求头和 JSON。
导入时使用严格白名单，避免把同一请求头里混入的其它站点 Cookie
写进 TikTok 浏览器配置。
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from common.paths import PROJECT_ROOT, browser_data_dir


DEFAULT_COOKIE_FILE = browser_data_dir("tiktok") / "cookie.txt"
COOKIE_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")

# 仅保留 TikTok 网页登录、设备绑定和请求校验所需字段。主题、埋点、
# Facebook 等第三方字段即使出现在复制内容里也不会写入本地配置。
TIKTOK_COOKIE_ALLOWLIST = frozenset({
    "cmpl_token",
    "csrf_session_id",
    "living_user_id",
    "msToken",
    "s_v_web_id",
    "multi_sids",
    "odin_tt",
    "passport_auth_status",
    "passport_auth_status_ads",
    "passport_auth_status_ss",
    "passport_auth_status_ss_ads",
    "passport_csrf_token",
    "passport_csrf_token_default",
    "passport_fe_beating_status",
    "sessionid",
    "sessionid_ss",
    "sid_guard",
    "sid_guard_ads",
    "sid_tt",
    "sid_ucp_v1",
    "ssid_ucp_v1",
    "store-country-code",
    "store-country-code-src",
    "store-country-sign",
    "store-idc",
    "tt_chain_token",
    "tt_csrf_token",
    "tt_session_tlb_tag",
    "tt_ticket_guard_has_set_public_key",
    "tt-target-idc",
    "tt-target-idc-sign",
    "tta_attr_id_mirror",
    "ttwid",
    "uid_tt",
    "uid_tt_ss",
})
LOGIN_COOKIE_NAMES = frozenset({
    "sessionid", "sessionid_ss", "sid_tt", "multi_sids",
})


def parse_cookie_header(raw: str, *, preserve_all: bool = False) -> dict[str, str]:
    """解析单行 Cookie，只返回 TikTok 白名单字段。"""
    raw = raw.strip()
    if raw.lower().startswith("cookie:"):
        raw = raw[7:].strip()
    if "\n" in raw or "\r" in raw:
        raise ValueError("TikTok Cookie 请保存为单行请求头")

    cookies: dict[str, str] = {}
    for field in raw.split(";"):
        if not field.strip():
            continue
        name, sep, value = field.strip().partition("=")
        if not sep or not COOKIE_NAME.fullmatch(name):
            raise ValueError("TikTok Cookie 格式无效，请复制完整的 Cookie 请求头")
        if (preserve_all or name in TIKTOK_COOKIE_ALLOWLIST) and value:
            # 浏览器请求头可能重复出现同名字段；取最靠后的新值。
            cookies[name] = value

    if not LOGIN_COOKIE_NAMES.intersection(cookies):
        raise ValueError(
            "TikTok Cookie 缺少 sessionid/sid_tt/multi_sids，当前不是有效登录态"
        )
    if not cookies.get("ttwid") or not cookies.get("msToken"):
        raise ValueError("TikTok Cookie 缺少 ttwid 或 msToken，请从已登录网页重新复制")
    return cookies


def load_configured_cookies(*, preserve_all: bool = False) -> tuple[dict[str, str], str]:
    """优先读取环境变量，其次读取指定文件，最后读取项目私有文件。"""
    raw = os.getenv("TIKTOK_COOKIE", "").strip()
    if raw:
        return parse_cookie_input(raw, preserve_all=preserve_all), "TIKTOK_COOKIE 环境变量"
    configured = os.getenv("TIKTOK_COOKIE_FILE", "").strip()
    path = Path(configured) if configured else DEFAULT_COOKIE_FILE
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.is_file():
        raise FileNotFoundError(
            "未找到 TikTok Cookie：请设置 TIKTOK_COOKIE 或 TIKTOK_COOKIE_FILE，"
            f"也可将 Cookie 请求头保存到 {DEFAULT_COOKIE_FILE}"
        )
    return parse_cookie_input(path.read_text(encoding="utf-8-sig"), preserve_all=preserve_all), str(path)


def parse_cookie_input(raw: str, *, preserve_all: bool = False) -> dict[str, str]:
    """兼容请求头、名称到值的 JSON 对象及浏览器导出的 Cookie 数组。"""
    raw = raw.lstrip("\ufeff").strip()
    if not raw.startswith(("{", "[")):
        return parse_cookie_header(raw, preserve_all=preserve_all)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # 不透传包含原始凭据的解析上下文。
        raise ValueError("TikTok Cookie JSON 格式无效，请检查文件格式") from None

    if isinstance(data, dict):
        pairs = list(data.items())
    else:
        pairs = []
        for entry in data:
            if not isinstance(entry, dict):
                raise ValueError("TikTok Cookie JSON 数组元素必须包含 name 和 value")
            domain = entry.get("domain", "")
            if not isinstance(domain, str):
                raise ValueError("TikTok Cookie JSON 的 domain 必须是字符串")
            if domain:
                domain = domain.lower().lstrip(".")
                if domain != "tiktok.com" and not domain.endswith(".tiktok.com"):
                    continue
            pairs.append((entry.get("name"), entry.get("value")))

    fields = []
    for name, value in pairs:
        if not isinstance(name, str) or not COOKIE_NAME.fullmatch(name):
            raise ValueError("TikTok Cookie JSON 包含无效字段名称")
        if not isinstance(value, str) or any(char in value for char in "\r\n;"):
            raise ValueError("TikTok Cookie JSON 的值必须是无换行、无分号的字符串")
        fields.append(f"{name}={value}")
    # 复用白名单、必需字段校验及重复字段处理，避免两种格式规则不一致。
    return parse_cookie_header("; ".join(fields), preserve_all=preserve_all)


def import_cookie_file(source: str | Path, destination: str | Path = DEFAULT_COOKIE_FILE) -> Path:
    """把浏览器导出的 Cookie 清洗后保存为项目本机私有登录态。"""
    source_path = Path(source)
    destination_path = Path(destination)
    cookies = parse_cookie_input(source_path.read_text(encoding="utf-8-sig"))
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    destination_path.write_text(
        "; ".join(f"{name}={value}" for name, value in cookies.items()),
        encoding="utf-8",
    )
    return destination_path


def apply_configured_cookies(page, emit_log) -> None:
    """清除旧 TikTok 浏览器 Cookie，再导入用户配置的白名单会话。"""
    cookies, source = load_configured_cookies()
    entries = [
        {
            "name": name,
            "value": value,
            "domain": ".tiktok.com",
            "path": "/",
            "secure": True,
        }
        for name, value in cookies.items()
    ]
    try:
        # 独立配置本就不应保留游客态；完整清理还能移除会造成 403 的旧
        # _waftokenid，让 TikTok 在新会话中重新下发匹配当前出口的 WAF 状态。
        page.browser.set.cookies.clear()
        page.browser.set.cookies(entries)
    except Exception:
        # DrissionPage 的原始异常可能携带 Cookie 明文，禁止透传到日志。
        raise RuntimeError("导入 TikTok Cookie 失败，请检查文件格式或浏览器状态") from None
    emit_log(
        "INFO",
        f"[tiktok] 已从{source}载入登录态（{len(entries)} 个白名单字段，未记录明文）",
    )


def _main() -> int:
    parser = argparse.ArgumentParser(description="导入本机 TikTok Cookie")
    parser.add_argument("--import-file", required=True, help="Cookie 文本文件")
    parser.add_argument("--output", default=str(DEFAULT_COOKIE_FILE))
    args = parser.parse_args()
    target = import_cookie_file(args.import_file, args.output)
    cookies, _ = load_configured_cookies() if target == DEFAULT_COOKIE_FILE else (
        parse_cookie_header(target.read_text(encoding="utf-8-sig")), str(target)
    )
    print(f"TikTok Cookie 已安全导入：{target}（{len(cookies)} 个白名单字段）")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
