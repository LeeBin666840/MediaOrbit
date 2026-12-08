"""Explicit local session export from an already-open, working TikTok tab.

Does not open browsers, decrypt profiles, log in, or bypass challenge pages.
The file is sensitive and stays under the git-ignored output directory.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.paths import browser_data_dir
from social_media.tiktok.browser_api import check_page_access
from social_media.tiktok.readonly_api import TikTokReadError


CAPTURE_SCRIPT = """return (() => {
    const permitted = /^(g_exp|msToken|__tea_cache_tokens_.*)$/;
    const storage = obj => Object.fromEntries(Object.keys(obj).filter(k=>permitted.test(k)).map(k=>[k,obj.getItem(k)]));
    const entries = performance.getEntriesByType('resource')
      .map(x=>new URL(x.name)).filter(x=>x.origin===location.origin &&
      ['/api/comment/list/', '/api/comment/list/reply/', '/api/post/item_list/'].includes(x.pathname));
    const latest = entries.at(-1);
    const query = latest ? latest.searchParams : new URLSearchParams();
    return {cookie:document.cookie, local_storage:storage(localStorage), session_storage:storage(sessionStorage),
      user_agent:navigator.userAgent, device_id:query.get('device_id') || '', odin_id:query.get('odinId') || '',
      ms_token:query.get('msToken') || '', root_referer:query.get('root_referer') || '',
      region:query.get('region') || '', priority_region:query.get('priority_region') || '',
      web_id_last_time:query.get('WebIdLastTime') || '', client_ab_versions:query.get('clientABVersions') || '',
      browser_metrics:{screen_width:screen.width,screen_height:screen.height,history_len:history.length},
      has_body:!!document.body, has_observed_request:!!latest,
      client_hints:navigator.userAgentData ? navigator.userAgentData.brands : [],
      platform:navigator.userAgentData?.platform || ''};
})();"""


def build_runtime(capture, cookies):
    if not isinstance(capture, dict) or not capture.get('has_body') or not capture.get('has_observed_request'):
        raise TikTokReadError('页面尚未产生作品/评论请求，不能导出有效 API 会话；请先在该窗口打开评论')
    pairs = []
    for row in cookies:
        domain = str(row.get('domain') or '').lower().lstrip('.')
        if domain != 'tiktok.com' and not domain.endswith('.tiktok.com'):
            continue
        name, value = row.get('name'), row.get('value')
        if isinstance(name, str) and isinstance(value, str):
            pairs.append(f'{name}={value}')
    result = {key: capture.get(key) for key in (
        'local_storage', 'session_storage', 'user_agent', 'device_id', 'odin_id',
        'root_referer', 'region', 'priority_region', 'web_id_last_time',
        'client_ab_versions', 'browser_metrics',
    )}
    result.update(cookie='; '.join(pairs), document_cookie=capture.get('cookie', ''),
                  captured_at=time.time())
    if capture.get('ms_token'):
        result['session_storage'] = {**result['session_storage'], 'msToken': capture['ms_token']}
    hints = capture.get('client_hints') or []
    if hints:
        result['sec_ch_ua'] = ', '.join(f'"{v["brand"]}";v="{v["version"]}"' for v in hints)
    if capture.get('platform'):
        result['sec_ch_ua_platform'] = json.dumps(capture['platform'])
    # Do not silently substitute account IDs or random IDs for browser device state.
    for key in ('cookie', 'document_cookie', 'device_id', 'odin_id', 'user_agent'):
        if not result.get(key):
            raise TikTokReadError(f'当前页面缺少 {key}，未导出不完整会话')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='显式导出本机 TikTok 调试浏览器的 API 会话（文件含登录凭据，禁止分享）')
    parser.add_argument('--port', type=int, default=9223)
    parser.add_argument('--tab-id', help='多个 TikTok 标签页时，明确选择要授权读取的标签页')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error('端口必须在 1–65535')
    try:
        import requests
        from DrissionPage import ChromiumOptions, ChromiumPage
        session = requests.Session()
        session.trust_env = False
        with session:
            tabs = session.get(f'http://127.0.0.1:{args.port}/json/list', timeout=3).json()
        tabs = [t for t in tabs if t.get('type') == 'page' and
                urlsplit(t.get('url', '')).hostname in ('www.tiktok.com', 'tiktok.com') and
                (not args.tab_id or t.get('id') == args.tab_id)]
        if len(tabs) != 1:
            raise TikTokReadError('未找到唯一 TikTok 标签页，请只保留目标标签或使用 --tab-id 指定')
        page = ChromiumPage(ChromiumOptions().set_local_port(args.port).existing_only()).get_tab(tabs[0]['id'])
        check_page_access(page)
        capture = page.run_js(CAPTURE_SCRIPT)
        cookies = page.cookies(all_info=True)
        runtime = build_runtime(capture, cookies)
        target = browser_data_dir('tiktok') / 'api_runtime.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'已导出 API 会话到 {target}；文件含登录凭据，不要上传或发送。尚未验证接口可用性。')
        return 0
    except TikTokReadError as exc:
        print(str(exc))
    except Exception as exc:
        print(f'会话导出失败（{type(exc).__name__}），未输出原始异常以保护登录信息')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
