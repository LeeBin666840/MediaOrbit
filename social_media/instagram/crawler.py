import inspect
from io import BytesIO
import json
import os
import random
import re
import time

from loguru import logger
from PIL import Image
import requests
from common.media_file import save_chunks
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from common.paths import OUTPUT_ROOT
from setting import ConfigKey, Setting


def get_real_extension(data):
    if not isinstance(data, bytes):
        return '.jpg'
    if data.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if data.startswith(b'GIF8'):
        return '.gif'
    if data.startswith(b'RIFF') and b'WEBP' in data[:16]:
        return '.webp'
    return '.jpg'


def get_highest_quality_ig_url(url):
    if not url:
        return url
    clean_url = re.sub(r'/[sp]\d+x\d+/', '/', url)
    clean_url = re.sub(r'/c\d+(?:\.\d+)+/', '/', clean_url)
    clean_url = re.sub(r'/sh\d+\.\d+/', '/', clean_url)
    return clean_url


def extract_absolute_best_url(item_node):
    candidates_pool = []

    for res in item_node.get('display_resources', []):
        if res.get('src'):
            candidates_pool.append({
                'url': res.get('src'),
                'area': res.get('config_width', 0) * res.get('config_height', 0),
            })

    for cand in item_node.get('image_versions2', {}).get('candidates', []):
        if cand.get('url'):
            candidates_pool.append({
                'url': cand.get('url'),
                'area': cand.get('width', 0) * cand.get('height', 0),
            })

    display_url = item_node.get('display_url')
    if display_url:
        dims = item_node.get('dimensions', {})
        candidates_pool.append({
            'url': display_url,
            'area': dims.get('width', 0) * dims.get('height', 0) + 1,
        })

    if not candidates_pool:
        return None

    candidates_pool.sort(key=lambda x: x['area'], reverse=True)
    return candidates_pool[0]['url']


def parse_ig_graphql_json(raw_text: str) -> dict:
    """剥离 Instagram 反爬响应的 for (;;); 前缀并解析 JSON。"""
    cleaned = re.sub(r'^\s*for\s*\(\s*;\s*;\s*\)\s*;\s*', '', str(raw_text or '')).strip()
    if not cleaned:
        raise ValueError("Instagram GraphQL 返回空响应体")
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Instagram GraphQL 响应不是 JSON 对象")
    return data


def _build_retry_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        connect=3,
        read=2,
        backoff_factor=0.6,
        status_forcelist=(502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def extract_ig_page_tokens(html_text: str, cookie_str: str = "") -> dict[str, str]:
    """从 Instagram 主页 HTML 动态提取 fb_dtsg、lsd 与 av(viewerId)。"""
    tokens: dict[str, str] = {}
    if html_text:
        dtsg_m = (
            re.search(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"\}', html_text)
            or re.search(r'"fb_dtsg":"([^"]+)"', html_text)
        )
        if dtsg_m:
            tokens["fb_dtsg"] = dtsg_m.group(1)
        lsd_m = (
            re.search(r'"LSD",\[\],\{"token":"([^"]+)"\}', html_text)
            or re.search(r'"lsd":"([^"]+)"', html_text)
        )
        if lsd_m:
            tokens["lsd"] = lsd_m.group(1)
        viewer_m = (
            re.search(r'"viewerId":"(\d+)"', html_text)
            or re.search(r'"actorID":"(\d+)"', html_text)
        )
        if viewer_m and viewer_m.group(1) != "0":
            tokens["av"] = viewer_m.group(1)
    if "av" not in tokens and cookie_str:
        uid_m = re.search(r'(?:^|;\s*)ds_user_id=(\d+)', cookie_str)
        if uid_m:
            tokens["av"] = uid_m.group(1)
    return tokens


def _resolve_max_items(explicit_max_items: int | None) -> int | None:
    if isinstance(explicit_max_items, int) and explicit_max_items > 0:
        return explicit_max_items
    frame = inspect.currentframe()
    try:
        caller = frame.f_back if frame else None
        while caller is not None:
            ctx = caller.f_locals.get("ctx")
            max_val = getattr(ctx, "max_items", None)
            if isinstance(max_val, int) and max_val > 0:
                return max_val
            caller = caller.f_back
    finally:
        del frame
    return None


def run_instagram_scraper(url: str, max_items: int | None = None) -> int:
    saved_this_run = 0
    try:
        effective_max_items = _resolve_max_items(max_items)
        # 1. 从 FastAPI 传过来的 url 中提取账号名
        match = re.search(r'instagram\.com/([^/?#]+)', url)
        if not match:
            logger.error(f"无法从 URL 提取用户名，请检查链接格式: {url}")
            return 0

        username = match.group(1)
        logger.info(
            f"========== 🚀 开始抓取任务，目标账号: {username} "
            f"(上限: {effective_max_items or '不限'}) =========="
        )

        save_dir = str(OUTPUT_ROOT / "instagram.com" / username)
        if not os.path.exists(save_dir):
            os.makedirs(save_dir)

        cache_file_path = os.path.join(save_dir, f"{username}_resume_state.json")
        cookie_str = os.getenv("INSTAGRAM_COOKIE", "")
        csrf_token = os.getenv("INSTAGRAM_CSRF_TOKEN", "")
        if not csrf_token and cookie_str:
            csrf_m = re.search(r'(?:^|;\s*)csrftoken=([^;]+)', cookie_str)
            if csrf_m:
                csrf_token = csrf_m.group(1).strip()

        headers = {
            'accept': '*/*',
            'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8,id;q=0.7,sq;q=0.6,ja;q=0.5',
            'cache-control': 'no-cache',
            'content-type': 'application/x-www-form-urlencoded',
            'origin': 'https://www.instagram.com',
            'pragma': 'no-cache',
            'priority': 'u=1, i',
            'referer': f'https://www.instagram.com/{username}/',
            'sec-ch-prefers-color-scheme': 'dark',
            'sec-ch-ua': '"Not:A-Brand";v="99", "Google Chrome";v="145", "Chromium";v="145"',
            'sec-ch-ua-full-version-list': '"Not:A-Brand";v="99.0.0.0", "Google Chrome";v="145.0.7632.109", "Chromium";v="145.0.7632.109"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"Windows"',
            'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36',
            'x-asbd-id': '359341',
            'x-csrftoken': csrf_token,
            'x-fb-friendly-name': 'PolarisProfilePostsQuery',
            'x-ig-app-id': '936619743392459',
            'cookie': cookie_str,
        }

        data_template = {
            'av': os.getenv("INSTAGRAM_AV", ""),
            '__d': 'www',
            '__user': '0',
            '__a': '1',
            '__req': '5',
            'fb_dtsg': os.getenv("INSTAGRAM_FB_DTSG", ""),
            'jazoest': '26271',
            'lsd': os.getenv("INSTAGRAM_FB_LSD", ""),
            'fb_api_caller_class': 'RelayModern',
            'fb_api_req_friendly_name': 'PolarisProfilePostsQuery',
            'server_timestamps': 'true',
            'doc_id': '26329469819997866',
        }

        session = _build_retry_session()
        proxies = Setting.get(ConfigKey.PROXIES)

        # 首轮先从主页 HTML 动态提取当前会话匹配的 fb_dtsg / lsd / av
        try:
            page_headers = {
                **headers,
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            }
            page_headers.pop("content-type", None)
            page_headers.pop("x-fb-friendly-name", None)
            html_resp = session.get(
                f"https://www.instagram.com/{username}/",
                headers=page_headers,
                proxies=proxies,
                timeout=15,
            )
            if html_resp.status_code == 200 and html_resp.text:
                dynamic_tokens = extract_ig_page_tokens(html_resp.text, cookie_str)
                if dynamic_tokens.get("fb_dtsg"):
                    data_template["fb_dtsg"] = dynamic_tokens["fb_dtsg"]
                if dynamic_tokens.get("lsd"):
                    data_template["lsd"] = dynamic_tokens["lsd"]
                    headers["x-fb-lsd"] = dynamic_tokens["lsd"]
                if dynamic_tokens.get("av"):
                    data_template["av"] = dynamic_tokens["av"]
                if '"viewerId":null' in html_resp.text or '"viewerId":"0"' in html_resp.text:
                    logger.warning(
                        "Instagram 主页 HTML 显示 viewerId 为空（当前 INSTAGRAM_COOKIE 可能已过期或未登录）"
                    )
        except Exception as token_exc:
            logger.warning(f"动态提取 Instagram 页面令牌失败，回退默认模板: {token_exc}")

        page = 0
        cursor = None
        seen_cursors = set()
        processed_codes = set()
        global_index = 1

        if os.path.exists(cache_file_path):
            try:
                with open(cache_file_path, 'r', encoding='utf-8') as f:
                    cache_data = json.load(f)
                    cursor = cache_data.get('cursor')
                    global_index = cache_data.get('global_index', 1)
                    page = cache_data.get('page', 0)
                logger.success(f"发现历史缓存！从第 {page + 1} 轮恢复抓取，当前游标: {cursor}")
            except Exception as e:
                logger.error(f"读取缓存失败，将重新开始: {e}")

        while True:
            if effective_max_items and saved_this_run >= effective_max_items:
                logger.info(f"🎯 已达到本次采集上限 {effective_max_items} 张，停止翻页。")
                break

            page += 1
            cursor_log = cursor + " " if cursor else "None (首页)"
            logger.info(
                f"正在进行第 {page} 轮请求 | Cursor: {cursor_log} | 当前已存: {global_index - 1}张".center(60, '*')
            )

            variables_dict = {
                "after": cursor,
                "before": None,
                "data": {
                    "count": 12,
                    "include_reel_media_seen_timestamp": True,
                    "include_relationship_info": True,
                    "latest_besties_reel_media": True,
                    "latest_reel_media": True,
                },
                "first": 12,
                "last": None,
                "username": username,
            }

            data = data_template.copy()
            data['variables'] = json.dumps(variables_dict, separators=(',', ':'))

            try:
                response = session.post(
                    'https://www.instagram.com/graphql/query',
                    headers=headers,
                    data=data,
                    proxies=Setting.get(ConfigKey.PROXIES),
                    timeout=15,
                )
                json_data = parse_ig_graphql_json(response.text)

                if json_data.get('error') or json_data.get('errors'):
                    err_code = json_data.get('error')
                    err_summary = json_data.get('errorSummary') or ''
                    err_desc = json_data.get('errorDescription') or ''
                    gql_errors = json_data.get('errors') or ''
                    logger.error(
                        f"Instagram GraphQL 返回错误 (error={err_code}): "
                        f"{err_summary} {err_desc} {gql_errors} — "
                        "请检查 .env 中的 INSTAGRAM_COOKIE 与 INSTAGRAM_CSRF_TOKEN 是否已过期或触发风控"
                    )
                    break

                if 'data' not in json_data:
                    logger.error("响应异常，未获取到 data 字段，请检查 Cookie 或是否被拦截")
                    break

                connection = json_data.get('data', {}).get('xdt_api__v1__feed__user_timeline_graphql_connection', {}) or {}
                edges = connection.get('edges', [])
                page_info = connection.get('page_info', {})

                next_cursor = page_info.get('end_cursor')
                logger.success(f'当前获取到的下一页游标值为：{next_cursor}')
                has_next_page = page_info.get('has_next_page', False)

                seen_cursors.add(cursor)
                if next_cursor and next_cursor in seen_cursors:
                    logger.error(f"游标卡死未变！当前游标: {cursor}")
                    break

                if not edges:
                    logger.warning("本轮未获取到数据，可能已结束。")
                    break

                for item in edges:
                    if effective_max_items and saved_this_run >= effective_max_items:
                        break
                    node = item.get('node', {})
                    code = node.get('shortcode') or node.get('code')

                    if not code or code in processed_codes:
                        continue

                    processed_codes.add(code)

                    if node.get('is_video'):
                        logger.debug(f" 跳过视频帖子: {code}")
                        continue

                    image_urls_data = []
                    logger.info(f" 正在处理帖子: {code}")

                    carousel_media = node.get('carousel_media')
                    if carousel_media:
                        for sub_item in carousel_media:
                            best_url = extract_absolute_best_url(sub_item)
                            if best_url:
                                high_res_url = get_highest_quality_ig_url(best_url)
                                image_urls_data.append({"high_res": high_res_url, "original": best_url})
                    else:
                        best_url = extract_absolute_best_url(node)
                        if best_url:
                            high_res_url = get_highest_quality_ig_url(best_url)
                            image_urls_data.append({"high_res": high_res_url, "original": best_url})

                    if not image_urls_data:
                        logger.warning(f" 帖子 {code} 没找到图片链接！")
                        continue

                    for idx, img_info in enumerate(image_urls_data):
                        if effective_max_items and saved_this_run >= effective_max_items:
                            break
                        target_url = img_info['high_res']
                        fallback_url = img_info['original']

                        try:
                            img_res = session.get(target_url, proxies=Setting.get(ConfigKey.PROXIES), timeout=15)

                            if img_res.status_code != 200:
                                logger.warning(f" 高清链接被拒绝 (状态码: {img_res.status_code})，回退到原解析链接...")
                                img_res = session.get(fallback_url, proxies=Setting.get(ConfigKey.PROXIES), timeout=15)
                                used_url = fallback_url
                            else:
                                used_url = target_url

                            if img_res.status_code == 200:
                                try:
                                    img_obj = Image.open(BytesIO(img_res.content))
                                    width, height = img_obj.size
                                    file_kb = len(img_res.content) / 1024

                                    logger.info(f" 解析成功 (图{idx}) | 尺寸: {width}x{height} | 链接: {used_url}")

                                    if width < 1080 or height < 1080:
                                        logger.warning(f" 丢弃图片 (图{idx}): 尺寸不够 ({width}x{height})")
                                        continue

                                    ext = get_real_extension(img_res.content)
                                    filename = (
                                        f"{global_index}_{code}_{idx}{ext}"
                                        if len(image_urls_data) > 1
                                        else f"{global_index}_{code}{ext}"
                                    )
                                    filepath = os.path.join(save_dir, filename)

                                    save_chunks(filepath, (img_res.content,))

                                    logger.success(f"已保存[{global_index}]: {filename} | 大小: {file_kb:.1f} KB")
                                    global_index += 1
                                    saved_this_run += 1

                                except Exception as parse_e:
                                    logger.error(f" 解析图片失败 {code} (图{idx}): {parse_e}")

                            else:
                                logger.error(f"下载彻底失败！帖子 {code} (图{idx}) 最终状态码: {img_res.status_code}")

                            time.sleep(random.uniform(0.2, 0.5))

                        except Exception as e:
                            logger.error(f"下载图片异常 {code} (图{idx}): {e}")

                if effective_max_items and saved_this_run >= effective_max_items:
                    logger.info(f"🎯 已达到本次采集上限 {effective_max_items} 张，任务结束。")
                    break

                if has_next_page and next_cursor:
                    cursor = next_cursor
                    try:
                        with open(cache_file_path, 'w', encoding='utf-8') as f:
                            json.dump({'cursor': cursor, 'global_index': global_index, 'page': page}, f)
                    except Exception as e:
                        logger.error(f"保存游标缓存失败: {e}")
                else:
                    logger.info("🎉 无下一页，该博主数据抓取完成。")
                    if os.path.exists(cache_file_path):
                        os.remove(cache_file_path)
                        logger.info("♻️ 已清理断点缓存文件。")
                    break

                time.sleep(random.uniform(3, 6))

            except Exception as e:
                logger.error(f"当前轮次请求出现 Error: {e}")
                break

        logger.info(f"========== 🏁 任务结束！共保存图片 {global_index - 1} 张 ==========")
        return saved_this_run

    except Exception as e:
        logger.error(f"任务发生致命异常: {e}")
        return saved_this_run
