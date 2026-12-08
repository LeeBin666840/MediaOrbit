#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
拨号VPS代理池模块
提供代理管理、自动切换等功能
"""

from .proxy_manager import DialVPSProxyManager, get_proxy_manager

__all__ = [
    'DialVPSProxyManager',
    'get_proxy_manager',
]



