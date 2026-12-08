from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from io import BytesIO
import json
import os
import random
import re
import time

from loguru import logger
from PIL import Image
import requests

from common.paths import OUTPUT_ROOT
from setting import ConfigKey, Setting
from social_media.instagram.crawler import parse_ig_graphql_json


# 工具函数：通过二进制头判断真实图片格式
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


# 洗图函数，绕过前端强制缩放
def get_highest_quality_ig_url(url):
    if not url:
        return url
    clean_url = re.sub(r'/[sp]\d+x\d+/', '/', url)
    clean_url = re.sub(r'/c\d+(?:\.\d+)+/', '/', clean_url)
    clean_url = re.sub(r'/sh\d+\.\d+/', '/', clean_url)
    return clean_url


def main():
    username = os.getenv("INSTAGRAM_TARGET_USERNAME", os.getenv("INSTAGRAM_USERNAME", "instagram")).strip() or "instagram"
    save_dir = OUTPUT_ROOT / "instagram.com" / username
    save_dir.mkdir(parents=True, exist_ok=True)

    # 定义断点续传的缓存文件路径
    cache_file_path = os.path.join(save_dir, f"{username}_resume_state.json")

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
        'x-csrftoken': os.getenv("INSTAGRAM_CSRF_TOKEN", ""),
        'x-fb-friendly-name': 'PolarisProfilePostsQuery',
        'x-ig-app-id': '936619743392459',
        'cookie': os.getenv("INSTAGRAM_COOKIE", ""),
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

    page = 0
    cursor = None
    processed_codes = set()
    global_index = 1

    if os.path.exists(cache_file_path):
        try:
            with open(cache_file_path, 'r', encoding='utf-8') as f:
                cache_data = json.load(f)
                cursor = cache_data.get('cursor')
                global_index = cache_data.get('global_index', 1)
                page = cache_data.get('page', 0)
            logger.success(f"发现历史缓存！从第 {page + 1} 轮恢复抓取，当前游标: {cursor}，图片序号: {global_index}")
        except Exception as e:
            logger.error(f"读取缓存失败，将重新开始: {e}")

    while True:
        page += 1
        cursor_log = cursor + " " if cursor else "None (首页)"
        logger.info(f"正在进行第 {page} 轮请求 | Cursor: {cursor_log} | 当前已存: {global_index - 1}张".center(60, '*'))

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
            response = requests.post(
                'https://www.instagram.com/graphql/query',
                headers=headers,
                data=data,
                proxies=Setting.get(ConfigKey.PROXIES),
            )
            json_data = parse_ig_graphql_json(response.text)

            if 'data' not in json_data:
                logger.error(f"响应异常，未获取到 data 字段，请检查 Cookie 或是否被拦截: {json_data}")
                break

            connection = json_data.get('data', {}).get('xdt_api__v1__feed__user_timeline_graphql_connection', {})
            edges = connection.get('edges', [])
            page_info = connection.get('page_info', {})

            next_cursor = page_info.get('end_cursor')
            logger.success(f'当前获取到的下一页游标值为：{next_cursor}')
            has_next_page = page_info.get('has_next_page', False)

            if cursor and next_cursor == cursor:
                logger.error(f"游标卡死未变！\n当前游标: {cursor}")
                break

            if not edges:
                logger.warning("本轮未获取到数据，可能已结束。")
                break

            # 遍历帖子列表
            for item in edges:
                node = item.get('node', {})
                code = node.get('shortcode') or node.get('code')

                if not code or code in processed_codes:
                    continue

                processed_codes.add(code)
                logger.info(f" 正在处理帖子: {code}")

                if node.get('is_video'):
                    logger.debug(f" 跳过视频帖子: {code}")
                    continue

                image_urls_data = []

                carousel_media = node.get('carousel_media')
                if carousel_media:
                    for sub_item in carousel_media:
                        candidates = sub_item.get('image_versions2', {}).get('candidates', [])
                        if candidates:
                            best_img = max(candidates, key=lambda x: x.get('width', 0) * x.get('height', 0))
                            if best_img.get('url'):
                                original_url = best_img['url']
                                high_res_url = get_highest_quality_ig_url(original_url)
                                image_urls_data.append({"high_res": high_res_url, "original": original_url})
                else:
                    candidates = node.get('image_versions2', {}).get('candidates', [])
                    if candidates:
                        best_img = max(candidates, key=lambda x: x.get('width', 0) * x.get('height', 0))
                        if best_img.get('url'):
                            original_url = best_img['url']
                            high_res_url = get_highest_quality_ig_url(original_url)
                            image_urls_data.append({"high_res": high_res_url, "original": original_url})

                if not image_urls_data:
                    logger.warning(f" 帖子 {code} 没找到图片链接！")
                    continue

                # 下载图片
                for idx, img_info in enumerate(image_urls_data):
                    target_url = img_info['high_res']
                    fallback_url = img_info['original']

                    try:
                        img_res = requests.get(target_url, proxies=Setting.get(ConfigKey.PROXIES), timeout=15)

                        if img_res.status_code != 200:
                            logger.warning(f" 高清链接被拒绝 (状态码: {img_res.status_code})，回退到原解析链接...")
                            img_res = requests.get(fallback_url, proxies=Setting.get(ConfigKey.PROXIES), timeout=15)
                            used_url = fallback_url
                        else:
                            used_url = target_url

                        if img_res.status_code == 200:
                            try:
                                img_obj = Image.open(BytesIO(img_res.content))
                                width, height = img_obj.size
                                file_kb = len(img_res.content) / 1024

                                if width < 1080 or height < 1080:
                                    logger.warning(f" 丢弃图片 (图{idx}): 尺寸不够 ({width}x{height}) | 链接: {used_url}")
                                    continue

                                # 通过验证，执行保存逻辑
                                ext = get_real_extension(img_res.content)
                                filename = (
                                    f"{global_index}_{code}_{idx}{ext}"
                                    if len(image_urls_data) > 1
                                    else f"{global_index}_{code}{ext}"
                                )
                                filepath = os.path.join(save_dir, filename)

                                with open(filepath, "wb") as f:
                                    f.write(img_res.content)

                                logger.success(
                                    f"已保存[{global_index}]: {filename} | 尺寸: {width}x{height} | 大小: {file_kb:.1f} KB | 链接: {used_url}"
                                )
                                global_index += 1

                            except Exception as parse_e:
                                logger.error(f" 解析图片失败 {code} (图{idx}): {parse_e}")

                        else:
                            logger.error(f"下载彻底失败！帖子 {code} (图{idx}) 最终状态码: {img_res.status_code}")

                        # 防止下图片太快被 CDN 墙掉
                        time.sleep(random.uniform(0.2, 0.5))

                    except Exception as e:
                        logger.error(f"下载图片异常 {code} (图{idx}): {e}")

            if has_next_page and next_cursor:
                cursor = next_cursor
                try:
                    with open(cache_file_path, 'w', encoding='utf-8') as f:
                        json.dump({'cursor': cursor, 'global_index': global_index, 'page': page}, f)
                except Exception as e:
                    logger.error(f"保存游标缓存失败: {e}")
            else:
                logger.info("无下一页，该博主数据抓取完成。")
                # 抓取彻底完成，清理掉缓存文件
                if os.path.exists(cache_file_path):
                    os.remove(cache_file_path)
                    logger.info("已清理断点缓存文件。")
                break

            # 翻页休眠
            time.sleep(random.uniform(3, 6))

        except Exception as e:
            logger.error(f"全局执行 Error: {e}")
            break


if __name__ == "__main__":
    main()
