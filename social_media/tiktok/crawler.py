import os
import hashlib
import json
import requests
import time
import random
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger
from DrissionPage import ChromiumPage, ChromiumOptions
from common.paths import OUTPUT_ROOT, PROJECT_ROOT, browser_data_dir

BASE_OUTPUT_DIR = str(OUTPUT_ROOT / "tiktok.com")
STANDALONE_BROWSER_DATA = str(browser_data_dir("tiktok"))

TIKTOK_PROXY = os.getenv("TIKTOK_PROXY", "http://127.0.0.1:7890").strip()
proxies = None if not TIKTOK_PROXY or TIKTOK_PROXY.lower() == "direct" else {
    'http': TIKTOK_PROXY,
    'https': TIKTOK_PROXY,
}

# 浏览器特征伪装脚本
STEALTH_JS = """
(function() {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
})();
"""



def safe_video_stem(text, max_len=40):
    text = re.sub(r'[\\/:*?"<>|\r\n]+', '', str(text or '')).strip()
    text = re.sub(r'\s+', '_', text).strip('._')
    return text[:max_len]


def build_video_filename(index, video_id, title=''):
    vid = safe_video_stem(video_id or f'vid{index}', 48)
    title = safe_video_stem(title, 40)
    if title and title != vid:
        return f"{int(index):03d}_{vid}_{title}.mp4"
    return f"{int(index):03d}_{vid}.mp4"


def find_existing_video(save_dir, video_id):
    token = safe_video_stem(video_id, 48)
    if not token or not os.path.isdir(save_dir):
        return None
    for name in os.listdir(save_dir):
        if not name.lower().endswith('.mp4'):
            continue
        if re.match(rf'^\d+_{re.escape(token)}(?:_|$)', name[:-4]):
            return os.path.join(save_dir, name)
    return None


def extract_tiktok_id(play_addr, item=None):
    if item:
        vid = str(item.get('id') or item.get('video', {}).get('id') or '')
        if vid:
            return vid
    url = (play_addr or '').encode('utf-8').decode('unicode_escape').replace('\\', '')
    m = re.search(r'(?:item_ids?|video_id)=(\d+)', url)
    if m:
        return m.group(1)
    return hashlib.md5(url.encode('utf-8')).hexdigest()[:12]


def inject_stealth(dp):
    """注入反指纹脚本"""
    try:
        dp.run_js(STEALTH_JS)
    except Exception:
        pass


def advanced_scroll(dp):
    """TikTok 专用的拟人化阻尼感滚动，触发视频瀑布流加载"""
    current_scroll = dp.run_js("return window.pageYOffset")
    scroll_distance = random.randint(600, 1000)
    steps = random.randint(15, 30)
    step_size = scroll_distance / steps
    for i in range(steps):
        next_pos = current_scroll + (step_size * (i + 1))
        dp.run_js(f"window.scrollTo(0, {next_pos});")
        time.sleep(random.uniform(0.02, 0.05))
    time.sleep(random.uniform(1.0, 2.0))


def download_video(url, filename, dp, max_attempts=3):
    """使用浏览器凭证下载，并通过 .part 文件实现有限重试和断点续传。"""
    # 1. 核心清洗：干掉 JSON 残留的反斜杠，将 \u0026 等符号彻底还原
    clean_url = url.encode('utf-8').decode('unicode_escape').replace('\\', '')

    # 2. 动态同步：直接从当前的浏览器实例里拿基础凭证
    browser_ua = dp.run_js("return navigator.userAgent")

    try:
        browser_cookies = {c['name']: c['value'] for c in dp.cookies()}
    except Exception:
        browser_cookies = dp.cookies().as_dict()

    base_headers = {
        'User-Agent': browser_ua,
        'Referer': 'https://www.tiktok.com/',
        'Accept': '*/*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Connection': 'keep-alive'
    }

    if os.path.exists(filename) and os.path.getsize(filename) > 200 * 1024:
        logger.info(f"已存在, 跳过: {os.path.basename(filename)}")
        return True

    part_filename = f"{filename}.part"
    for attempt in range(1, max_attempts + 1):
        existing_size = os.path.getsize(part_filename) if os.path.exists(part_filename) else 0
        headers = dict(base_headers)
        headers['Range'] = f'bytes={existing_size}-'
        try:
            with requests.get(
                clean_url,
                headers=headers,
                cookies=browser_cookies,
                proxies=proxies,
                stream=True,
                timeout=(15, 45),
            ) as response:
                if response.status_code == 416 and existing_size:
                    content_range = response.headers.get('content-range', '')
                    total_match = re.search(r'\*/(\d+)', content_range)
                    if total_match and existing_size == int(total_match.group(1)):
                        os.replace(part_filename, filename)
                        logger.success(f"视频断点文件已完整: {os.path.basename(filename)}")
                        return True
                if response.status_code not in (200, 206):
                    raise requests.HTTPError(f"视频直链返回 HTTP {response.status_code}")

                # 服务器忽略 Range 并返回 200 时必须重写，避免把完整文件追加到半文件后。
                append_mode = response.status_code == 206 and existing_size > 0
                write_mode = 'ab' if append_mode else 'wb'
                start_size = existing_size if append_mode else 0
                content_range = response.headers.get('content-range', '')
                total_match = re.search(r'/(\d+)$', content_range)
                if total_match:
                    expected_size = int(total_match.group(1))
                else:
                    content_length = int(response.headers.get('content-length') or 0)
                    expected_size = start_size + content_length if content_length else 0

                if expected_size:
                    logger.info(
                        f"正在下载视频：{start_size / 1024 / 1024:.2f}/"
                        f"{expected_size / 1024 / 1024:.2f} MB（尝试 {attempt}/{max_attempts}）"
                    )
                with open(part_filename, write_mode) as file:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        if chunk:
                            file.write(chunk)

            actual_size = os.path.getsize(part_filename)
            if expected_size and actual_size != expected_size:
                raise IOError(f"下载不完整: {actual_size}/{expected_size} bytes")
            if actual_size < 200 * 1024:
                raise IOError(f"视频文件异常过小: {actual_size} bytes")
            os.replace(part_filename, filename)
            logger.success(f"视频下载成功: {os.path.basename(filename)}")
            return True
        except (requests.RequestException, OSError) as error:
            logger.warning(
                f"视频下载失败（尝试 {attempt}/{max_attempts}），"
                f"已保留断点 {os.path.getsize(part_filename) if os.path.exists(part_filename) else 0} bytes: {error}"
            )
            if attempt < max_attempts:
                time.sleep(attempt * 2)
    logger.error(f"视频连续 {max_attempts} 次下载失败，保留 .part 供下次续传。")
    return False


def normalize_play_addr(value):
    """兼容 TikTok 将播放地址从字符串改成 urlList 对象的情况。"""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ""
    for key in ("urlList", "url_list", "UrlList"):
        urls = value.get(key)
        if isinstance(urls, list) and urls:
            return str(urls[0])
    return str(value.get("url") or value.get("uri") or "")


def visible_video_links(dp, username=""):
    """读取目标作者的 DOM 视频链接，排除通知栏和推荐账号的视频。"""
    links = []
    try:
        hrefs = dp.run_js(
            "return Array.from(document.links).map(a => a.href)"
            ".filter(h => h && h.includes('/video/'));"
        ) or []
    except Exception:
        try:
            hrefs = [element.attr("href") for element in dp.eles("tag:a", timeout=3)]
        except Exception:
            return links
    for href in hrefs:
        if not href or "/video/" not in href:
            continue
        if username and f"/@{username.lower()}/video/" not in href.lower():
            continue
        if href not in links:
            links.append(href)
    return links


def is_access_denied_page(dp):
    """识别 Chromium 的 HTTP 403 错误页，避免把错误页当作有效 DOM。"""
    try:
        body = dp.ele("tag:body", timeout=.5)
        text = (body.text if body else "").lower()
    except Exception:
        text = ""
    return "http error 403" in text or "request is denied" in text


def wait_for_tiktok_verification(dp, timeout=120):
    """验证码允许人工处理，但设置上限，避免后台任务永久占用执行器。"""
    try:
        has_captcha = bool(
            dp.ele('text:Verify to continue', timeout=1)
            or dp.ele('.captcha_verify_container', timeout=1)
        )
    except Exception:
        has_captcha = False
    if not has_captcha:
        return True

    logger.warning("检测到 TikTok 验证，请在浏览器中完成；最多等待 120 秒...")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(2)
        try:
            if not (
                dp.ele('text:Verify to continue', timeout=.5)
                or dp.ele('.captcha_verify_container', timeout=.5)
            ):
                logger.info("TikTok 验证已通过，继续抓取。")
                return True
        except Exception:
            return True
    logger.error("TikTok 验证等待超时，本次任务停止。")
    return False


def run_tiktok_scraper(dp, target_url: str, max_videos: int = 999999,
                       on_item=None, on_profile_html=None):
    """抓取 TikTok 博主主页视频；API 优先，SSR/详情页作为兜底。"""
    match = re.search(r'@([\w.-]+)', target_url)
    username = match.group(1) if match else "unknown_user"
    user_save_dir = os.path.join(BASE_OUTPUT_DIR, username)
    os.makedirs(user_save_dir, exist_ok=True)
    max_videos = max(1, int(max_videos))

    logger.info(f"========== 开始全量采集 TikTok 博主: @{username} ==========")
    logger.info(f"视频将自动分类保存至: {os.path.abspath(user_save_dir)}")
    seen_ids = set()
    saved_count = 0
    next_index = 1
    attempted_count = 0
    candidate_limit = max_videos * 3
    listener_started = False

    def save_candidate(play_addr, video_id="", title=""):
        nonlocal saved_count, next_index, attempted_count
        play_addr = normalize_play_addr(play_addr)
        if not play_addr or saved_count >= max_videos or attempted_count >= candidate_limit:
            return False
        video_id = str(video_id or extract_tiktok_id(play_addr))
        if video_id in seen_ids:
            return False
        seen_ids.add(video_id)
        attempted_count += 1
        existing = find_existing_video(user_save_dir, video_id)
        if existing:
            logger.info(f"已存在, 跳过下载: {os.path.basename(existing)}")
            saved_count += 1
            next_index += 1
            return True
        filename = build_video_filename(next_index, video_id, title)
        save_path = os.path.join(user_save_dir, filename)
        if download_video(play_addr, save_path, dp):
            saved_count += 1
            next_index += 1
            return True
        return False

    def process_body(body):
        """返回 (是否含视频条目, has_more, next_cursor)。"""
        try:
            if isinstance(body, str):
                body = json.loads(body)
            if not isinstance(body, dict):
                logger.warning(f"TikTok API 返回类型异常: {type(body).__name__}")
                return False, None, None
            items = body.get("itemList") or body.get("item_list") or []
            if not isinstance(items, list):
                return False, body.get("hasMore"), body.get("cursor")
            for item in items:
                if (
                    saved_count >= max_videos
                    or attempted_count >= candidate_limit
                    or not isinstance(item, dict)
                ):
                    break
                if on_item is not None:
                    try:
                        on_item(item)
                    except Exception as error:
                        logger.warning(f"TikTok 结构化数据写入失败，继续下载视频: {error}")
                video = item.get("video") or {}
                play_addr = video.get("playAddr") or video.get("downloadAddr")
                video_id = item.get("id") or video.get("id") or ""
                save_candidate(play_addr, video_id, item.get("desc") or "")
            has_more = body.get("hasMore", body.get("has_more"))
            next_cursor = body.get("cursor")
            logger.info(
                f"TikTok API 本页条目={len(items)}, 已获取={saved_count}/{max_videos}, "
                f"hasMore={has_more}"
            )
            return bool(items), has_more, next_cursor
        except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as error:
            logger.warning(f"TikTok API 数据解析失败，已跳过该包: {error}")
            return False, None, None

    def process_packet(packet):
        if not packet:
            return False, None, None
        try:
            return process_body(packet.response.body)
        except AttributeError:
            return False, None, None

    try:
        try:
            dp.listen.stop()
        except Exception:
            pass
        try:
            # 使用真实的持久化 Chromium 配置时无需篡改 webdriver。旧脚本会让
            # TikTok 登录主页走空壳响应，因此先清理本进程注册的初始化脚本。
            dp.remove_init_js()
        except Exception:
            pass
        initial_packet = None
        raw_addrs = []
        dom_links = []
        got_api_items = False
        has_more = None
        api_cursor = "0"
        for attempt in range(1, 3):
            logger.info(f"正在打开 TikTok 主页（尝试 {attempt}/2）...")
            try:
                load_ok = dp.get(target_url, retry=0, timeout=25)
            except Exception as error:
                logger.warning(f"TikTok 主页导航异常: {error}")
                load_ok = False
            time.sleep(4)
            from social_media.tiktok.browser_api import check_page_access, TikTokBrowserAPIError
            check_page_access(dp)
            if not wait_for_tiktok_verification(dp):
                raise TikTokBrowserAPIError('TikTok 人工验证尚未完成，停止采集')

            html_source = dp.html or ""
            if on_profile_html is not None:
                try:
                    on_profile_html(html_source)
                except Exception as error:
                    logger.warning(f"TikTok 作者资料写入失败，继续采集视频: {error}")
            raw_addrs = list(dict.fromkeys(re.findall(r'"playAddr":"([^"]+)"', html_source)))
            access_denied = is_access_denied_page(dp)
            if access_denied:
                logger.warning("TikTok 主页返回 HTTP 403，当前出口或登录态已被拒绝。")
                dom_links = []
            else:
                dom_links = visible_video_links(dp, username)
            # 页面环境会在发送瞬间追加当前版本的全部动态签名；Python 只提供
            # 业务参数，避免静态重放 X-Gnarly/X-Dynosaur 得到 200 空响应。
            if not access_denied:
                try:
                    from social_media.tiktok.browser_api import get_post_page
                    api_body = get_post_page(
                        dp, username=username, cursor="0",
                        count=min(35, max_videos),
                    )
                    got_api_items, has_more, next_cursor = process_body(api_body)
                    if next_cursor not in (None, ""):
                        api_cursor = str(next_cursor)
                except Exception as error:
                    logger.warning(f"TikTok 页面实时签名 API 不可用，继续使用 DOM 兜底: {error}")
            # 登录后的正常页面 DOM 最稳定。只有首轮 DOM/SSR 都为空时，才在
            # 下一次加载前开启接口监听，避免监听器干扰作品卡片挂载。
            if (
                not got_api_items and not raw_addrs and not dom_links
                and not listener_started and attempt < 2
            ):
                dp.listen.start(['/api/post/item_list/'])
                listener_started = True
                logger.info("首轮 DOM 暂无作品，下一次加载启用 TikTok API 监听。")
                time.sleep(3)
                continue
            if listener_started:
                initial_packet = dp.listen.wait(timeout=8)
                got_api_items, has_more, next_cursor = process_packet(initial_packet)
                if next_cursor not in (None, ""):
                    api_cursor = str(next_cursor)
            if got_api_items or raw_addrs or dom_links:
                logger.info(
                    f"主页有效：API条目={got_api_items}, SSR={len(raw_addrs)}, "
                    f"DOM视频链接={len(dom_links)}"
                )
                break
            logger.warning(
                f"TikTok 返回空壳主页（load_ok={load_ok}, HTML={len(html_source)} bytes），"
                "可能是临时软风控。"
            )
            if attempt < 2:
                time.sleep(8)
                if not listener_started:
                    dp.listen.start(['/api/post/item_list/'])
                    listener_started = True
        else:
            logger.error("连续两次未取得主页视频数据，已停止任务；请稍后重试或检查网络/登录态。")
            raise TikTokBrowserAPIError('连续两次未取得主页作品数据，请检查采集浏览器的页面和登录状态')

        # 旧版 SSR 只作为补充；当前主页通常已不再直接包含 playAddr。
        for raw_addr in raw_addrs:
            if saved_count >= max_videos:
                break
            save_candidate(raw_addr)

        # 有 DOM 视频卡片但主页接口未返回时，逐个打开详情页提取首屏播放地址。
        if not got_api_items and not raw_addrs and dom_links:
            logger.warning("主页 API 未返回，改用可见视频详情页兜底。")
            for detail_url in dom_links:
                if saved_count >= max_videos:
                    break
                video_match = re.search(r'/video/(\d+)', detail_url)
                try:
                    dp.get(detail_url, retry=0, timeout=20)
                    time.sleep(2)
                    if is_access_denied_page(dp):
                        logger.warning(f"详情页返回 HTTP 403，已跳过视频 {video_match.group(1) if video_match else ''}")
                        continue
                    detail_addrs = re.findall(r'"playAddr":"([^"]+)"', dp.html or "")
                    if detail_addrs:
                        save_candidate(
                            detail_addrs[0],
                            video_match.group(1) if video_match else "",
                        )
                except Exception as error:
                    logger.warning(f"详情页兜底失败，已跳过 {detail_url}: {error}")
            logger.info(f"详情页兜底结束，已获取 {saved_count}/{max_videos} 个视频。")
            return saved_count

        page_no = 1
        empty_rounds = 0
        while saved_count < max_videos:
            if attempted_count >= candidate_limit:
                logger.warning(
                    f"已尝试 {attempted_count} 个候选仍未达到目标，停止本次任务，避免持续失败请求。"
                )
                break
            if has_more in (False, 0, "0"):
                logger.info("TikTok API 返回 hasMore=0，主页已到底。")
                break
            page_no += 1
            logger.info(f"=== 请求第 {page_no} 页，已获取 {saved_count}/{max_videos} ===")
            try:
                from social_media.tiktok.browser_api import get_post_page
                body = get_post_page(
                    dp, username=username, cursor=api_cursor,
                    count=min(35, max_videos - saved_count),
                )
                got_items, next_has_more, next_cursor = process_body(body)
                if next_cursor not in (None, ""):
                    api_cursor = str(next_cursor)
            except Exception as error:
                logger.warning(f"页面实时签名分页失败，尝试滚动监听兜底: {error}")
                if not listener_started:
                    dp.listen.start(['/api/post/item_list/'])
                    listener_started = True
                advanced_scroll(dp)
                packet = dp.listen.wait(timeout=8)
                got_items, next_has_more, next_cursor = process_packet(packet)
                if next_cursor not in (None, ""):
                    api_cursor = str(next_cursor)
            if next_has_more is not None:
                has_more = next_has_more
            if got_items:
                empty_rounds = 0
            else:
                empty_rounds += 1
                logger.warning(f"本轮没有主页 API 数据（{empty_rounds}/3）。")
                if empty_rounds >= 3:
                    logger.warning("连续三轮无数据，停止分页，避免任务无限挂起。")
                    break
            if saved_count < max_videos and has_more not in (False, 0, "0"):
                time.sleep(random.uniform(2.0, 4.0))

        logger.success(f"博主【@{username}】抓取结束，共获得 {saved_count} 个视频。")
        return saved_count
    finally:
        if listener_started:
            try:
                dp.listen.stop()
            except Exception:
                pass

if __name__ == "__main__":
    logger.info("正在初始化.")

    co = ChromiumOptions()
    # 独立运行时，Cookie 数据会被永久记录在这个专属文件夹中
    co.set_user_data_path(STANDALONE_BROWSER_DATA)

    browser = ChromiumPage(co)

    target_account = "https://www.tiktok.com/@fantasy.cn.mytholo"
    run_tiktok_scraper(browser, target_url=target_account)
