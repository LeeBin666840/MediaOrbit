"""Normalize platform share URLs to the mode and identifier each engine expects."""

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit


def public_xhs_url(value: str) -> str:
    """任务持久化时去掉小红书分享链接中的临时访问令牌。"""
    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.netloc:
        return value
    query = parse_qsl(parsed.query, keep_blank_values=True)
    if not any(key.lower() == 'xsec_token' for key, _ in query):
        return value
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                       urlencode([(key, val) for key, val in query if key.lower() != 'xsec_token']),
                       parsed.fragment))


def normalize_platform_input(platform: str, mode: str, value: str) -> tuple[str, str, str]:
    original_mode, original_value = mode, value
    value = value.strip()
    parsed = urlparse(value) if "://" in value else None
    path = parsed.path if parsed else ""
    if platform == "bilibili":
        short_link = re.search(r"https?://b23\.tv/[0-9A-Za-z]+", value, re.I)
        video = (
            re.search(r"/video/((?:BV[0-9A-Za-z]+)|(?:av\d+))", path, re.I)
            or re.fullmatch(r"((?:BV[0-9A-Za-z]+)|(?:av\d+))", value, re.I)
        )
        creator = re.search(r"(?:space\.bilibili\.com/|/space/)(\d+)", value, re.I)
        live = re.search(r"live\.bilibili\.com/(\d+)", value, re.I)
        if short_link: mode, value = "detail", short_link.group(0)
        elif live: mode, value = "live", live.group(1)
        elif video: mode, value = "detail", video.group(1)
        elif creator: mode, value = "creator", creator.group(1)
        elif mode in {"popular", "live"}: pass
        elif mode == "creator" and value.isdigit(): pass
        elif mode == "detail" and (value.isdigit() or re.fullmatch(r"(?:BV[0-9A-Za-z]+)|(?:av\d+)", value, re.I)): pass
        elif mode != "search": mode = "search"
    elif platform == "douyin":
        video = re.search(r"/(?:video|note)/(\d+)", path) or re.search(r"(?:^|[?&])modal_id=(\d+)", value)
        creator = re.search(r"/user/([^/?]+)", path)
        live = re.search(r"live\.douyin\.com/(\d+)", value, re.I)
        if live: mode, value = "live", live.group(1)
        elif video: mode, value = "detail", video.group(1)
        elif creator: mode, value = "creator", creator.group(1)
        elif mode == "detail" and value.isdigit(): pass
        elif mode == "live" and value.isdigit(): pass
        elif mode == "creator" and value and not parsed: pass
        elif mode not in {"search", "user_search", "live_search"}: mode = "search"
    elif platform == "xiaohongshu" or platform == "xhs":
        note = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{24})", path)
        creator = re.search(r"/user/profile/([0-9a-fA-F]{24})", path)
        if note: mode = "detail"
        elif creator: mode = "creator"  # 保留 xsec_token，主页入口可能依赖完整分享链接
        elif mode == "detail" and re.fullmatch(r"[0-9a-fA-F]{24}", value): pass
        elif mode == "creator" and re.fullmatch(r"[0-9a-fA-F]{24}", value): pass
        elif mode != "search": mode = "search"
    elif platform == "kuaishou":
        video = re.search(r"/(?:short-video|photo)/([^/?]+)", path)
        creator = re.search(r"/profile/([^/?]+)", path)
        if video: mode, value = "detail", video.group(1)
        elif creator: mode, value = "creator", creator.group(1)
        elif mode != "search" and (not value or any("\u4e00" <= char <= "\u9fff" for char in value)): mode = "search"
    elif platform == "weibo":
        clean = value.split("?")[0]
        creator = (
            re.search(r"(?:www\.)?weibo\.com/(?:u/)?(\d+)/?$", clean, re.I)
            or re.search(r"m\.weibo\.cn/(?:u|profile)/(\d+)/?$", clean, re.I)
            or re.search(r"weibo\.cn/u/(\d+)/?$", clean, re.I)
        )
        detail = (
            re.search(r"m\.weibo\.cn/(?:detail|status)/(\d+)/?$", clean, re.I)
            or re.search(r"(?:www\.)?weibo\.com/(?:\d+/)?([0-9A-Za-z]+)/?$", clean, re.I)
        )
        if creator: mode, value = "creator", creator.group(1)
        elif detail and parsed: mode, value = "detail", detail.group(1)
        elif mode in {"detail", "creator"} and re.fullmatch(r"[0-9A-Za-z]+", value): pass
        elif mode != "search" and any("\u4e00" <= char <= "\u9fff" for char in value): mode = "search"
    elif platform == "tieba":
        detail = re.search(r"/p/(\d+)", path)
        if detail: mode, value = "detail", detail.group(1)
        elif parsed and "/home/" in path: mode = "creator"
        elif mode == "detail" and value.isdigit(): pass
        elif mode != "search" and not parsed: mode = "search"
    elif platform == "zhihu":
        if parsed and (re.search(r"/question/\d+/answer/\d+", path) or re.search(r"/p/\d+", path) or re.search(r"/zvideo/\d+", path)):
            mode = "detail"
        elif parsed and "/people/" in path:
            mode = "creator"
        elif mode != "search" and not parsed:
            mode = "search"
    elif platform == "twitter":
        detail = re.search(r"/(?:#!/)?[A-Za-z0-9_]+/status(?:es)?/(\d+)", path, re.I)
        creator = re.fullmatch(r"/@?([A-Za-z0-9_]{1,15})/?", path, re.I) if parsed else None
        if detail:
            mode, value = "detail", detail.group(1)
        elif creator:
            mode, value = "creator", creator.group(1)
        elif mode == "detail" and value.isdigit():
            pass
        elif mode == "creator" and re.fullmatch(r"@?[A-Za-z0-9_]{1,15}", value):
            value = value.lstrip("@")
        elif mode != "search":
            mode = "search"
    correction = ""
    if (mode, value) != (original_mode, original_value):
        if platform in ("xiaohongshu", "xhs"):
            def safe_url(text):
                return re.sub(r"(?i)(xsec_token=)[^&#\s]+", r"\1[REDACTED]", text)
            correction = f"输入已校正：{original_mode}/{safe_url(original_value)} → {mode}/{safe_url(value)}"
        else:
            correction = f"输入已校正：{original_mode}/{original_value} → {mode}/{value}"
    return mode, value, correction
