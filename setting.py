"""MediaOrbit local network settings; no company backend configuration."""
import os
import time
import socket
from enum import Enum
from typing import Optional, Dict
from urllib.parse import urlparse
from loguru import logger
from common.env import load_project_env

load_project_env()

class ConfigKey(Enum):
    PROXIES = "PROXIES"

class Config:
    PROXIES = None

class DevConfig(Config):
    _HTTP_PROXY = os.getenv("HTTP_PROXY_URL", "http://127.0.0.1:7890").strip()
    _HTTPS_PROXY = os.getenv("HTTPS_PROXY_URL", _HTTP_PROXY).strip()
    PROXIES = {"http": _HTTP_PROXY, "https": _HTTPS_PROXY} if _HTTP_PROXY else None

class ProdConfig(Config):
    pass

class Setting:
    _config = None
    _cached_proxies: Optional[Dict[str, str]] = None
    _cached_proxies_at: float = 0.0

    @classmethod
    def _get_config(cls):
        """私有方法，用于获取当前环境的配置"""
        if cls._config is None:
            env = os.getenv('ENV', 'dev').lower()
            config_mapping = {
                'dev': DevConfig,
                'prod': ProdConfig,
            }
            cls._config = config_mapping.get(env, DevConfig)()
            logger.info(f"当前环境-->{env}")
        return cls._config

    @classmethod
    def get(cls, key: ConfigKey):
        if not isinstance(key, ConfigKey):
            raise ValueError(f"Invalid config: {key}")

        if cls._config is None:
            cls._get_config()

        if key == ConfigKey.PROXIES:
            proxies = cls._get_proxies_prefer_dial_vps()
            if proxies is not None:
                return proxies

        return getattr(cls._config, key.value, None)

    @classmethod
    def _get_proxies_prefer_dial_vps(cls) -> Optional[Dict[str, str]]:
        """
        优先使用本地配置的代理；本地不可用时，再尝试拨号VPS代理。

        优先级：
        1. 本地 PROXIES（DevConfig / ProdConfig）
           - 如果配置了，并且（可达性检查通过或未开启检查），直接返回本地代理
        2. 拨号VPS代理（Redis）
           - 仅在 DIAL_VPS_ENABLE=1 且本地不可用时使用
        3. 最终回退：仍然返回本地 PROXIES（即使可能不可达），避免返回 None
        """
        base_proxies = getattr(cls._config, ConfigKey.PROXIES.value, None)

        # 1) 先尝试本地代理（如果有配置）
        if base_proxies:
            # 是否对本地代理做连通性检查，默认检查
            do_local_check = os.getenv('DIAL_VPS_LOCAL_CHECK', '1').lower() not in ('0', 'false', 'no', 'off')
            use_local = True

            if do_local_check:
                # 任选一个URL做TCP探测（http/https 任意一个）
                test_url = base_proxies.get('http') or base_proxies.get('https')
                if test_url and not cls._is_proxy_reachable(test_url):
                    logger.warning(f"本地代理不可达: {test_url}，尝试使用拨号VPS代理")
                    use_local = False

            if use_local:
                cls._cached_proxies = base_proxies
                cls._cached_proxies_at = time.time()
                return base_proxies

        # 2) 本地不可用时，再根据开关决定是否启用拨号VPS
        enable = os.getenv('DIAL_VPS_ENABLE', '1').lower() not in ('0', 'false', 'no', 'off')
        if not enable:
            # 拨号关闭时，直接返回本地配置（可能为 None）
            return base_proxies

        ttl = float(os.getenv('DIAL_VPS_PROXY_CACHE_TTL', '10'))
        now = time.time()
        if cls._cached_proxies is not None and (now - cls._cached_proxies_at) < ttl:
            return cls._cached_proxies

        try:
            from proxy_pool import get_proxy_manager

            manager = get_proxy_manager()
            do_check = os.getenv('DIAL_VPS_CONNECT_CHECK', '1').lower() not in ('0', 'false', 'no', 'off')

            # 尝试获取可用的拨号代理，最多尝试若干次
            max_attempts = 10
            attempted_proxies = set()

            proxy = manager.get_proxy(prefer_label=os.getenv('DIAL_VPS_PREFER_LABEL') or None)

            for _ in range(max_attempts):
                if not proxy:
                    break

                proxy_url = manager.get_current_proxy_url()
                if not proxy_url:
                    break

                proxy_str = proxy.get('proxy', '')
                if proxy_str in attempted_proxies:
                    # 已经尝试过该代理，避免死循环
                    break
                attempted_proxies.add(proxy_str)

                # 拨号代理连通性检查
                if do_check and (not cls._is_proxy_reachable(proxy_url)):
                    logger.warning(f"拨号代理不可达: {proxy_url}，尝试切换到下一个拨号代理")
                    proxy = manager.switch_proxy()
                    continue

                # 拨号代理可用，返回
                proxies = {
                    'http': proxy_url,
                    'https': proxy_url,
                }
                cls._cached_proxies = proxies
                cls._cached_proxies_at = now
                return proxies

            # 所有拨号代理都不可用
            raise RuntimeError("所有拨号VPS代理均不可用")
        except Exception as e:
            logger.warning(f"dial_vps 代理不可用，回退到本地代理/直连: {e}")

        # 3) 拨号也不可用时，最终回退到本地配置（可能为 None）
        cls._cached_proxies = base_proxies
        cls._cached_proxies_at = time.time()
        return cls._cached_proxies

    @classmethod
    def _is_proxy_reachable(cls, proxy_url: str) -> bool:
        """仅测试 TCP 端口连通性，不做 HTTP 握手。"""
        try:
            parsed = urlparse(proxy_url)
            host = parsed.hostname
            port = parsed.port
            if not host or not port:
                return False

            timeout = float(os.getenv('DIAL_VPS_CONNECT_TIMEOUT', '2'))
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except Exception:
            return False


