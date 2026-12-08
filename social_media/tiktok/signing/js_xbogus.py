"""Lazy Python wrapper for the external TikTok X-Bogus JavaScript.

The JavaScript is intentionally stored beside this module instead of being
embedded in the crawler.  Compilation is lazy so ordinary browser-driven
TikTok downloads do not require Node.js unless the HTTP fallback is used.
"""
from __future__ import annotations

import threading
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit


SIGNING_DIR = Path(__file__).resolve().parent
SCRIPT_PATH = SIGNING_DIR / "tiktok.js"
_LOCK = threading.RLock()
_CONTEXT = None


class TikTokSigningError(RuntimeError):
    """The local JavaScript runtime could not produce a valid signature."""


def _context():
    global _CONTEXT
    with _LOCK:
        if _CONTEXT is not None:
            return _CONTEXT
        try:
            import execjs

            runtime = execjs.get()
            source = SCRIPT_PATH.read_text(encoding="utf-8")
            _CONTEXT = runtime.compile(source, cwd=str(SIGNING_DIR))
        except Exception as exc:
            raise TikTokSigningError(
                "TikTok JS 签名器初始化失败；请确认 Node.js 可用且 tiktok.js 完整"
            ) from exc
        return _CONTEXT


def generate_x_bogus(query: str) -> str:
    """Generate the legacy 28-character X-Bogus for an ordered query."""
    ordered_query = str(query or "").lstrip("?")
    if not ordered_query:
        raise ValueError("TikTok X-Bogus 签名需要非空查询字符串")
    try:
        with _LOCK:
            value = _context().call("getXBogus", ordered_query)
    except Exception as exc:
        raise TikTokSigningError("TikTok JS X-Bogus 计算失败") from exc
    if not isinstance(value, str) or len(value) != 28:
        raise TikTokSigningError("TikTok JS X-Bogus 返回值长度异常")
    return value


def sign_url(url: str) -> str:
    """Append a freshly calculated X-Bogus while preserving query order."""
    parsed = urlsplit(str(url or ""))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.query:
        raise ValueError("TikTok 签名 URL 必须包含完整协议、主机和查询参数")
    unsigned = "&".join(
        part for part in parsed.query.split("&")
        if not part.startswith(("X-Bogus=", "_signature="))
    )
    signature = generate_x_bogus(unsigned)
    signed_query = f"{unsigned}&X-Bogus={quote(signature, safe='')}"
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, signed_query, parsed.fragment))
