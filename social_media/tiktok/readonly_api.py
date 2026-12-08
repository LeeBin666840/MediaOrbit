"""Isolated, opt-in bridge to a pinned cv-cat/TiktokApis checkout.

Only public read operations are exposed. Session secrets travel over stdin,
never argv, logs or task options. No upstream code is vendored in this package.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from common.paths import PROJECT_ROOT, browser_data_dir

UPSTREAM_REVISION = 'b3b2a448800e4ca9e061203b9ba1f53d1d6d3082'
METHODS = frozenset({'get_user_info', 'get_user_posted', 'get_video_detail',
                     'get_comments', 'get_comment_replies'})
RUNTIME_FIELDS = frozenset({
    'cookie', 'document_cookie', 'device_id', 'odin_id', 'user_agent',
    'sec_ch_ua', 'sec_ch_ua_platform', 'accept_language', 'region', 'priority_region',
    'web_id_last_time', 'client_ab_versions', 'local_storage', 'session_storage',
    'browser_metrics', 'root_referer',
})


class TikTokReadError(RuntimeError):
    """Safe error text; never include upstream exception bodies or request URLs."""


def tiktok_url(value: str, *, video: bool = False) -> str:
    import re
    parsed = urlsplit(str(value))
    pattern = r'/@[\w.-]+/video/\d{10,30}/?' if video else r'/@[\w.-]+/?'
    if (parsed.scheme != 'https' or parsed.hostname not in {'www.tiktok.com', 'tiktok.com'}
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not re.fullmatch(pattern, parsed.path)):
        raise ValueError('请使用完整的 TikTok 作者主页/视频 HTTPS 链接')
    return 'https://www.tiktok.com' + parsed.path.rstrip('/')


def _local_path(value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


def load_runtime(path: Path) -> dict:
    if not path.is_file():
        raise TikTokReadError(
            '缺少 TikTok API 会话文件；请设置 TIKTOK_RUNTIME_FILE。'
            '此模式需要正常浏览器同会话信息，不能只填 Cookie；参见 tiktok/README.md'
        )
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        raise TikTokReadError('TikTok API 会话文件无法读取或 JSON 格式无效') from None
    if not isinstance(data, dict):
        raise TikTokReadError('TikTok API 会话文件必须是 JSON 对象')
    required = ('cookie', 'document_cookie', 'device_id', 'odin_id', 'user_agent')
    missing = [key for key in required if not isinstance(data.get(key), str) or not data[key].strip()]
    for key in ('local_storage', 'session_storage', 'browser_metrics'):
        if not isinstance(data.get(key), dict):
            missing.append(key)
    if missing:
        raise TikTokReadError('TikTok API 会话缺少字段：' + ', '.join(missing))
    for key in required:
        if '\r' in data[key] or '\n' in data[key]:
            raise TikTokReadError('TikTok API 会话字段不能包含换行')
    # No ticket-guard private keys, write credentials or captured signatures.
    return {key: data[key] for key in RUNTIME_FIELDS if key in data}


class TikTokReadClient:
    def __init__(self, *, auth_mode='api_session', runtime_file=None, checkout=None, timeout=35):
        if auth_mode == 'api_cookie':
            from social_media.tiktok.auth import load_configured_cookies
            try:
                # The SDK signer uses the exact configured TikTok Cookie string.
                # Browser-import filtering changes its input; preserve all fields
                # here, still validate syntax/domain and send only to tiktok.com.
                cookies, _ = load_configured_cookies(preserve_all=True)
            except (OSError, ValueError):
                raise TikTokReadError('TikTok API Cookie 无效或缺失；请检查 TIKTOK_COOKIE / TIKTOK_COOKIE_FILE') from None
            if not cookies.get('s_v_web_id') or not cookies.get('multi_sids'):
                raise TikTokReadError('TikTok API Cookie 缺少 s_v_web_id 或 multi_sids；请更新完整 Cookie，或使用 api_session')
            self.runtime = {'cookie': '; '.join(f'{name}={value}' for name, value in cookies.items())}
        elif auth_mode == 'api_session':
            self.runtime = load_runtime(_local_path(runtime_file or os.getenv(
                'TIKTOK_RUNTIME_FILE', str(browser_data_dir('tiktok') / 'api_runtime.json'))))
        else:
            raise ValueError('不支持的 TikTok API 认证方式')
        self.root_referer = self.runtime.pop('root_referer', '')
        self.checkout = _local_path(checkout or os.getenv(
            'TIKTOK_APIS_PATH', 'output/reference-tiktokapis-20261023')).resolve()
        self.timeout = timeout
        self._verify_checkout()

    def _verify_checkout(self):
        try:
            revision = subprocess.check_output(
                ['git', '-C', str(self.checkout), 'rev-parse', 'HEAD'],
                stderr=subprocess.DEVNULL, text=True, timeout=10).strip()
            dirty = subprocess.check_output(
                ['git', '-C', str(self.checkout), 'status', '--porcelain', '--untracked-files=normal'],
                stderr=subprocess.DEVNULL, text=True, timeout=10).strip()
        except (OSError, subprocess.SubprocessError):
            raise TikTokReadError('找不到 TiktokApis 参考仓库，请按 README 配置 TIKTOK_APIS_PATH') from None
        if revision != UPSTREAM_REVISION or dirty:
            raise TikTokReadError('TiktokApis 版本不匹配或源码有改动；请使用 README 指定的干净提交')

    def call(self, method: str, **kwargs) -> dict:
        if method not in METHODS:
            raise TikTokReadError('TikTok API 后端只允许作品、作者、评论和回复读取')
        proxy = os.getenv('TIKTOK_PROXY', 'http://127.0.0.1:7890').strip()
        payload = {'checkout': str(self.checkout), 'runtime': self.runtime, 'method': method,
                   'kwargs': kwargs, 'proxy': proxy, 'timeout': self.timeout}
        try:
            child = subprocess.run(
                [sys.executable, '-I', str(Path(__file__).with_name('readonly_worker.py'))],
                input=json.dumps(payload, ensure_ascii=False), text=True, encoding='utf-8',
                capture_output=True, timeout=self.timeout + 15,
            )
        except subprocess.TimeoutExpired:
            raise TikTokReadError('TikTok API 请求超时，已停止本次请求') from None
        except OSError:
            raise TikTokReadError('TikTok API 独立进程启动失败') from None
        try:
            result = json.loads(child.stdout)
        except ValueError:
            raise TikTokReadError('TikTok API 子进程无有效结果；未输出其原始日志以保护会话') from None
        if not isinstance(result, dict) or not result.get('ok'):
            code = result.get('code') if isinstance(result, dict) else None
            messages = {
                'dependency': 'TikTok API 缺少依赖，请安装 tiktok/requirements-api.txt',
                'session': 'TikTok API 会话信息不完整或与接口不匹配，请重新取得同会话资料',
                'empty': 'TikTok API 返回空响应，并非没有数据；请检查会话和访问状态',
                'waf': 'TikTok 返回风控页面而非数据；请检查当前 Cookie 和代理出口，不自动启动浏览器',
                'http': 'TikTok API 返回 HTTP 错误，请检查访问权限、代理或频率限制',
                'network': 'TikTok API 网络连接失败，请检查 TIKTOK_PROXY',
                'blocked': 'TikTok API 请求被只读边界拒绝，未发送',
                'upstream': 'TikTok API 上游解析/签名失败，未将其当成空数据',
            }
            raise TikTokReadError(messages.get(code, 'TikTok API 执行失败，原始异常已隐藏'))
        data = result.get('data')
        if not isinstance(data, dict):
            raise TikTokReadError('TikTok API 返回格式错误：需要 JSON 对象')
        if isinstance(result.get('cookie_update'), str) and result['cookie_update']:
            self.runtime['cookie'] = result['cookie_update']
        return data
