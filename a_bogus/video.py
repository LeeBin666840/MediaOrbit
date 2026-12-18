"""输入抖音单条视频链接，将视频保存到本目录的 video/。

先尝试纯算详情接口，被拒绝时用临时浏览器运行官方 SDK 并读取详情响应。
"""

import hashlib
import os
import re
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit

import requests
from tqdm import tqdm

from 抖音评论爬取 import UA, build_signed_url, load_cookies, safe_name


VIDEO_DIR = Path(__file__).resolve().parent / 'video'
DETAIL_PATH = '/aweme/v1/web/aweme/detail/'


def resolve_video_id(raw):
    url = re.search(r'https?://[^\s<>"，。]+', raw)
    if not url:
        raise ValueError('请输入抖音视频链接')
    url = url.group().rstrip('.,;!?)]）】')
    parsed = urlsplit(url)
    if parsed.hostname == 'v.douyin.com':
        with requests.get(url, headers={'User-Agent': UA}, stream=True, timeout=15) as response:
            response.raise_for_status()
            parsed = urlsplit(response.url)

    host = parsed.hostname or ''
    if not any(host == domain or host.endswith(f'.{domain}') for domain in ('douyin.com', 'iesdouyin.com')):
        raise ValueError('仅支持抖音视频链接')

    match = re.search(r'/video/(\d+)(?:/|$)', parsed.path)
    video_id = match.group(1) if match else parse_qs(parsed.query).get('modal_id', [''])[0]
    if not re.fullmatch(r'[0-9]{15,25}', video_id):
        raise ValueError('未找到视频 ID，请粘贴单条视频的链接')
    return video_id


def validate_detail(data, video_id):
    if not isinstance(data, dict):
        raise ValueError('详情接口返回的 JSON 格式不正确')
    status = data.get('status_code')
    if status != 0:
        raise ValueError(f'详情接口 status_code={status}')
    detail = data.get('aweme_detail') or {}
    if str(detail.get('aweme_id')) != video_id:
        raise ValueError('详情接口未返回目标作品，作品可能不可访问')
    return detail


def fetch_api_detail(video_id, cookies):
    params = {'aweme_id': video_id, 'support_dash': '0', 'support_h265': '1'}
    headers = {'User-Agent': UA, 'Referer': f'https://www.douyin.com/video/{video_id}',
               'Accept': 'application/json, text/plain, */*'}
    if cookies.get('UIFID'):
        params['uifid'] = cookies['UIFID']
        headers['uifid'] = cookies['UIFID']
    url = build_signed_url(DETAIL_PATH, params, cookies)
    try:
        response = requests.get(url, headers=headers, cookies=cookies, timeout=15)
    except requests.RequestException as exc:
        # requests 的原始异常可能包含完整签名 URL，不直接输出。
        raise ValueError(f'详情接口网络请求失败（{type(exc).__name__}）') from None
    if response.status_code != 200:
        reason = re.search(r'Blocked by ArgusSecurityPlugin ([A-Za-z ]{1,80})', response.text)
        suffix = f'，{reason.group(1).strip()}' if reason else ''
        raise ValueError(f'详情接口 HTTP {response.status_code}{suffix}')
    try:
        data = response.json()
    except ValueError:
        raise ValueError('详情接口返回空响应或非 JSON 内容') from None
    return validate_detail(data, video_id)


def fetch_browser_detail(video_id, cookies=None, timeout_ms=30000):
    """让官方页面生成 SDK 签名，只接收目标作品的详情接口响应。"""
    try:
        from playwright.sync_api import sync_playwright, Error as PlaywrightError
    except ImportError:
        raise ValueError('浏览器详情流程需要 playwright，请安装 requirements.txt 中的依赖') from None

    try:
        with sync_playwright() as playwright:
            candidates = [
                playwright.chromium.executable_path,
                str(Path(os.environ.get('PROGRAMFILES', 'C:/Program Files')) /
                    'Google/Chrome/Application/chrome.exe'),
                str(Path(os.environ.get('PROGRAMFILES(X86)', 'C:/Program Files (x86)')) /
                    'Microsoft/Edge/Application/msedge.exe'),
            ]
            executable = next((path for path in candidates if Path(path).is_file()), None)
            if not executable:
                raise ValueError('未找到 Chromium、Chrome 或 Edge，请运行 python -m playwright install chromium')
            with playwright.chromium.launch(executable_path=executable, headless=True) as browser:
                # 公开作品先用全新会话，避免旧 Cookie 干扰 SDK 初始化。
                sessions = [{}, cookies] if cookies else [{}]
                for index, session_cookies in enumerate(sessions):
                    with browser.new_context(user_agent=UA) as context:
                        if session_cookies:
                            context.add_cookies([
                                {'name': name, 'value': value, 'domain': '.douyin.com', 'path': '/'}
                                for name, value in session_cookies.items()
                            ])
                        page = context.new_page()
                        details = []
                        failures = []

                        def receive(response):
                            if urlsplit(response.url).path != DETAIL_PATH:
                                return
                            try:
                                if response.status != 200:
                                    failures.append(f'详情接口 HTTP {response.status}')
                                    return
                                data = response.json()
                                # 页面可能加载推荐作品，不能将其保存为目标视频。
                                if str((data.get('aweme_detail') or {}).get('aweme_id')) == video_id:
                                    details.append(validate_detail(data, video_id))
                                else:
                                    failures.append(f'详情接口未返回目标作品，status_code={data.get("status_code")}')
                            except (ValueError, PlaywrightError):
                                failures.append('详情接口返回非 JSON 内容或响应读取失败')

                        page.on('response', receive)
                        # 不加载视频流，详情获取阶段无需下载电影。
                        page.route('**/*', lambda route: route.abort()
                                   if route.request.resource_type == 'media' else route.continue_())
                        try:
                            page.goto(f'https://www.douyin.com/video/{video_id}',
                                      wait_until='commit', timeout=timeout_ms)
                            deadline = monotonic() + timeout_ms / 1000
                            while not details and monotonic() < deadline:
                                page.wait_for_timeout(250)
                        except PlaywrightError:
                            failures.append('浏览器页面加载失败或超时')
                        if details:
                            return details[0]
                        if index == len(sessions) - 1:
                            reason = failures[-1] if failures else '超时未收到目标作品详情'
                            raise ValueError(
                                f'{reason}。请在浏览器确认作品可以打开；若出现登录或验证提示，'
                                '完成后更新本目录 cookie.txt 再运行'
                            )
    except PlaywrightError:
        raise ValueError('浏览器详情流程启动或运行失败，请检查 Chrome/Edge 或 Playwright 浏览器安装') from None


def fetch_video_detail(video_id):
    try:
        cookies = load_cookies()
    except (OSError, ValueError):
        cookies = {}
    if cookies:
        try:
            return fetch_api_detail(video_id, cookies)
        except ValueError as exc:
            tqdm.write(f'{exc}，切换浏览器 SDK 获取详情')
    else:
        tqdm.write('未读取到有效 cookie.txt，使用临时浏览器获取公开作品详情')
    return fetch_browser_detail(video_id, cookies)


def select_video_address(video):
    def number(value):
        try:
            return max(0, int(value or 0))
        except (ValueError, TypeError):
            return 0

    variants = []
    for variant in video.get('bit_rate') or []:
        # DASH 可能只有画面，单文件下载只选择 MP4。
        if variant.get('format') not in (None, '', 'mp4'):
            continue
        addr = variant.get('play_addr') or {}
        if addr.get('url_list'):
            pixels = number(addr.get('width')) * number(addr.get('height'))
            variants.append(((pixels, number(variant.get('bit_rate'))), addr))
    if variants:
        return max(variants, key=lambda item: item[0])[1]
    for field in ('play_addr_h264', 'play_addr', 'play_addr_265', 'download_addr'):
        addr = video.get(field) or {}
        if addr.get('url_list'):
            return addr
    raise ValueError('未找到可下载的视频地址，请确认链接指向视频而非图文')


def download_video(raw, save_dir=VIDEO_DIR):
    video_id = resolve_video_id(raw)
    save_dir = Path(save_dir)
    existing = next((path for path in save_dir.glob(f'{video_id}*.mp4')
                     if path.stem.split('_', 1)[0] == video_id and path.is_file() and path.stat().st_size), None)
    if existing:
        tqdm.write(f'视频已存在：{existing}')
        return existing

    detail = fetch_video_detail(video_id)
    address = select_video_address(detail.get('video') or {})
    urls = [url.replace('http://', 'https://', 1) for url in address['url_list']
            if isinstance(url, str) and url.startswith(('http://', 'https://'))]
    if not urls:
        raise ValueError('未找到有效的视频下载地址')
    title = safe_name(detail.get('desc') or '')
    target = save_dir / (f'{video_id}_{title}.mp4' if title else f'{video_id}.mp4')
    save_dir.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix('.mp4.part')
    headers = {'User-Agent': UA, 'Referer': f'https://www.douyin.com/video/{video_id}',
               'Accept-Encoding': 'identity'}
    for index, media_url in enumerate(urls):
        try:
            with requests.get(media_url, headers=headers, stream=True, timeout=(10, 30)) as response:
                response.raise_for_status()
                if response.status_code == 206:
                    bounds = re.fullmatch(r'bytes 0-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                    if not bounds or int(bounds[1]) + 1 != int(bounds[2]):
                        raise ValueError('服务器只返回了视频片段')
                content_type = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                if content_type and not (content_type.startswith('video/') or content_type == 'application/octet-stream'):
                    raise ValueError(f'服务器未返回视频：{content_type}')
                length = response.headers.get('Content-Length', '')
                total = int(length) if length.isdecimal() else None
                checksum = hashlib.md5()
                with partial.open('wb') as output, tqdm(
                    desc='下载视频', total=total, unit='B', unit_scale=True, unit_divisor=1024,
                ) as progress:
                    for chunk in response.iter_content(chunk_size=128 * 1024):
                        if chunk:
                            output.write(chunk)
                            checksum.update(chunk)
                            progress.update(len(chunk))
                    if response.status_code == 206 and progress.n != int(bounds[2]):
                        raise ValueError('视频分段长度不一致')
                    if not progress.n or (total is not None and progress.n != total):
                        raise ValueError('视频为空或下载不完整')
                    if address.get('data_size') and progress.n != int(address['data_size']):
                        raise ValueError('视频大小与详情接口不一致')
                expected_hash = address.get('file_hash') or ''
                if re.fullmatch(r'[0-9a-fA-F]{32}', expected_hash) and checksum.hexdigest() != expected_hash.lower():
                    raise ValueError('视频 MD5 校验失败')
            partial.replace(target)
            tqdm.write(f'下载完成：{target}')
            return target
        except (ValueError, requests.RequestException) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else f'网络请求失败（{type(exc).__name__}）'
            if index == len(urls) - 1:
                raise ValueError(f'所有视频下载地址均失败，最后错误：{reason}') from None
            tqdm.write(f'{reason}，尝试下一个视频地址')
        finally:
            partial.unlink(missing_ok=True)


def main():
    try:
        download_video(input('请输入抖音视频链接：').strip())
    except (OSError, ValueError, requests.RequestException) as exc:
        tqdm.write(f'下载失败：{exc}')
        return 1
    except (KeyboardInterrupt, EOFError):
        tqdm.write('\n已取消')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
