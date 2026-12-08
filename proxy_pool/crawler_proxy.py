"""Adapter exposing the project's proxy manager to async platform engines."""

from __future__ import annotations

from urllib.parse import urlparse

from pydantic import BaseModel

from proxy_pool.proxy_manager import get_proxy_manager


class IpInfoModel(BaseModel):
    ip: str
    port: int
    user: str = ""
    protocol: str = "http://"
    password: str = ""
    expired_time_ts: int | None = None


class ProjectProxyPool:
    async def get_proxy(self) -> IpInfoModel:
        manager = get_proxy_manager()
        item = manager.get_proxy()
        raw = (item or {}).get("proxy") or manager.get_fallback_proxy_url()
        if "://" not in raw:
            raw = "http://" + raw
        parsed = urlparse(raw)
        if not parsed.hostname or not parsed.port:
            raise RuntimeError(f"代理地址无效: {raw}")
        return IpInfoModel(
            ip=parsed.hostname, port=parsed.port, user=parsed.username or "",
            password=parsed.password or "", protocol=f"{parsed.scheme}://",
        )


async def create_ip_pool(ip_pool_count: int, enable_validate_ip: bool = True) -> ProjectProxyPool:
    # 代理可用性及轮换由现有 DialVPSProxyManager 负责，不再维护第二套 provider。
    return ProjectProxyPool()


ProxyIpPool = ProjectProxyPool


def httpx_proxy_value(value):
    """Convert legacy per-scheme dictionaries to httpx 0.28's single proxy value."""
    if isinstance(value, dict):
        return next(iter(value.values()), None)
    return value
