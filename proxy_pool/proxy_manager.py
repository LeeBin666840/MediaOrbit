#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
代理管理器
从Redis的'adsl'键获取代理
"""

import os
import redis
from typing import Optional, Dict, List
from loguru import logger
from common.env import load_project_env


load_project_env()


class DialVPSProxyManager:
    """代理管理器"""
    
    FALLBACK_PROXY = '127.0.0.1:7890'
    
    def __init__(self, redis_host: str = None, redis_port: int = None, 
                 redis_password: str = None, redis_key: str = 'adsl', redis_db: int = 0):
        self.redis_host = redis_host or os.getenv('REDIS_HOST', '127.0.0.1')
        self.redis_port = redis_port or int(os.getenv('REDIS_PORT', 6379))
        self.redis_password = redis_password or os.getenv('REDIS_PASSWORD') or None
        self.redis_key = redis_key
        self.redis_db = redis_db
        
        self.redis_client = None
        self.current_proxy = None
        self.current_index = 0
        self.region_indices = {}
        self._init_redis()
    
    def _init_redis(self):
        """初始化Redis连接"""
        try:
            self.redis_client = redis.StrictRedis(
                host=self.redis_host,
                port=self.redis_port,
                password=self.redis_password,
                db=self.redis_db,
                decode_responses=True
            )
            self.redis_client.ping()
            logger.info(f"[代理管理器] Redis连接成功: {self.redis_host}:{self.redis_port}")
        except Exception as e:
            logger.warning(f"[代理管理器] Redis连接失败: {e}")
            self.redis_client = None
    
    def _get_proxies_from_redis(self) -> Dict[str, str]:
        """从Redis获取所有代理"""
        try:
            if not self.redis_client:
                self._init_redis()
                if not self.redis_client:
                    return {}
            
            proxies_dict = self.redis_client.hgetall(self.redis_key)
            return proxies_dict if proxies_dict else {}
        except Exception as e:
            logger.warning(f"[代理管理器] 获取代理失败: {e}")
            return {}
    
    def _identify_region(self, key: str) -> tuple:
        """识别代理所属地区"""
        key_lower = key.lower()
        if 'tokyo' in key_lower or 'jp' in key_lower or '东京' in key_lower:
            return ('东京', 'JP01')
        elif 'hongkong' in key_lower or 'hk' in key_lower or '香港' in key_lower:
            return ('香港', 'HK01')
        elif (
                'us' in key_lower or 'usa' in key_lower or 'unitedstates' in key_lower or
                'united_states' in key_lower or 'america' in key_lower or '美国' in key_lower or
                'losangeles' in key_lower or 'la' in key_lower or 'newyork' in key_lower or 'ny' in key_lower
        ):
            return ('美国', 'US01')
        else:
            return ('未知', key)
    
    def get_available_proxies(self) -> List[Dict]:
        """获取所有可用代理"""
        proxies_dict = self._get_proxies_from_redis()
        if not proxies_dict:
            return []
        
        proxies = []
        for key, proxy_str in proxies_dict.items():
            region_name, label = self._identify_region(key)
            ip = proxy_str.split(':')[0] if ':' in proxy_str else proxy_str
            
            proxies.append({
                'proxy': proxy_str,
                'region_name': region_name,
                'label': label,
                'ip': ip,
            })
        
        return proxies
    
    def get_proxy(self, prefer_label: str = None) -> Optional[Dict]:
        """获取一个可用的代理（轮询：东京->香港->美国->...）"""
        proxies = self.get_available_proxies()
        if not proxies:
            return None
        
        # 按地区分组
        tokyo_proxies = [p for p in proxies if p.get('region_name') == '东京']
        hk_proxies = [p for p in proxies if p.get('region_name') == '香港']
        us_proxies = [p for p in proxies if p.get('region_name') == '美国']
        region_map = {
            '东京': tokyo_proxies,
            '香港': hk_proxies,
            '美国': us_proxies,
        }
        region_order = ['东京', '香港', '美国']
        available_regions = [r for r in region_order if region_map.get(r)]

        def _pick_from_region(region_name: str) -> Optional[Dict]:
            region_list = region_map.get(region_name) or []
            if not region_list:
                return None
            idx = self.region_indices.get(region_name, 0) % len(region_list)
            self.region_indices[region_name] = (idx + 1) % len(region_list)
            return region_list[idx]
        
        # 轮询策略
        if not self.current_proxy:
            # 第一次：按地区顺序优先取
            if available_regions:
                selected_proxy = _pick_from_region(available_regions[0])
                if selected_proxy:
                    self.current_proxy = selected_proxy
                    self.current_index = 0
                    return self.current_proxy

            self.current_proxy = proxies[0]
            self.current_index = 0
            return self.current_proxy
        
        # 轮询切换：东京->香港->美国->...
        current_region = self.current_proxy.get('region_name', '')
        if current_region in region_order and available_regions:
            start_idx = region_order.index(current_region)
            selected_proxy = None
            for i in range(1, len(region_order) + 1):
                next_region = region_order[(start_idx + i) % len(region_order)]
                selected_proxy = _pick_from_region(next_region)
                if selected_proxy:
                    break
            if not selected_proxy:
                selected_proxy = proxies[self.current_index % len(proxies)]
                self.current_index = (self.current_index + 1) % len(proxies)
        else:
            selected_proxy = proxies[self.current_index % len(proxies)]
            self.current_index = (self.current_index + 1) % len(proxies)
        
        self.current_proxy = selected_proxy
        return selected_proxy
    
    def switch_proxy(self) -> Optional[Dict]:
        """切换到下一个可用代理"""
        new_proxy = self.get_proxy()
        if new_proxy:
            logger.info(f"[代理切换] 切换到: {new_proxy.get('region_name', '未知')} | IP: {new_proxy.get('ip', '')}")
        return new_proxy
    
    def get_current_proxy_url(self) -> Optional[str]:
        """获取当前代理的URL"""
        if not self.current_proxy:
            return None
        
        proxy = self.current_proxy.get('proxy', '')
        if not proxy:
            return None
        
        return f"http://{proxy}" if not proxy.startswith('http://') else proxy
    
    def get_fallback_proxy_url(self) -> str:
        """获取备用代理URL"""
        return f"http://{self.FALLBACK_PROXY}"


_proxy_manager = None


def get_proxy_manager() -> DialVPSProxyManager:
    """获取全局代理管理器实例"""
    global _proxy_manager
    if _proxy_manager is None:
        _proxy_manager = DialVPSProxyManager()
    return _proxy_manager
