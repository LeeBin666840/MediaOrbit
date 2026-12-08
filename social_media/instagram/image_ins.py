import json
import os
from pathlib import Path
import random
import re
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger
import requests

from common.paths import OUTPUT_ROOT
from setting import ConfigKey, Setting
from social_media.instagram.crawler import parse_ig_graphql_json


# 工具函数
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


def main():
    username = os.getenv("INSTAGRAM_TARGET_USERNAME", os.getenv("INSTAGRAM_USERNAME", "instagram")).strip() or "instagram"
    save_dir = str(OUTPUT_ROOT / "instagram.com" / username)
    if not os.path.exists(save_dir):
        os.makedirs(save_dir)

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
        'sec-ch-ua-model': '""',
        'sec-ch-ua-platform': '"Windows"',
        'sec-ch-ua-platform-version': '"19.0.0"',
        'sec-fetch-dest': 'empty',
        'sec-fetch-mode': 'cors',
        'sec-fetch-site': 'same-origin',
        'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36',
        'x-asbd-id': '359341',
        'x-bloks-version-id': '29d0fd2d0bf67787771d758433b17814a729d9b4a57b07a39f1cc6507b480e39',
        'x-csrftoken': os.getenv("INSTAGRAM_CSRF_TOKEN", ""),
        'x-fb-friendly-name': 'PolarisProfilePostsQuery',
        'x-fb-lsd': os.getenv("INSTAGRAM_FB_LSD", ""),
        'x-ig-app-id': '936619743392459',
        'x-root-field-name': 'xdt_api__v1__feed__user_timeline_graphql_connection',
        'cookie': os.getenv("INSTAGRAM_COOKIE", ""),
    }

    data_template = {
        'av': os.getenv("INSTAGRAM_AV", ""),
        '__d': 'www',
        '__user': '0',
        '__a': '1',
        '__req': '5',
        '__hs': '20512.HYP:instagram_web_pkg.2.1...0',
        'dpr': '1',
        '__ccg': 'GOOD',
        '__rev': '1034255385',
        '__s': 'ovwvmq:e232qx:v6h0hf',
        '__hsi': '7611827456824215858',
        '__dyn': '7xeUjG1mxu1syUbFp41twpUnwgU7SbzEdF8aUco2qwJxS0DU2wx609vCwjE1EE2Cw8G11wBz81s8hwGxu786a3a1YwBgao6C0Mo2swlo8od8-U2zxe2GewGw9a361qwuEjUlwhEe87q0oa2-azqwt8d-2u2J0bS1LwTwKG1pg2fwxyo6O1FwlA3a3zhAq4rwIxeUnAwCAxW1oxe6U3UyVrx60hK3KawOwi84q2i1cw',
        '__csr': 'gTb19Nsnn3YKOEhbFYYL5kN4z4kDGV5jQiAhOmAmOrtkcGqGyrHBDzZKl12jHHQGAyALhJ2Od7qBUKm-jyUjKamSmuuoHzrjF2Uxf_G9CXFai4OzV4UsGV8gGcCxaQGGX84uXjCy8BuJ1HyQi9LKHy9EkyAjGifXKiVEG6JyacegWbyUR7Dy49CUKp7wMoKaIwggx6zER1GcU15oqw0r0U011387RwhV20bOi0xS0PFi0fC1hKQz0d20q10Nwuogx609Hg0CO06Ai07nye274m3a14wmEngW1kw83wDwzhusm1kw5Qo-1-otw9WbCp4482mw5qwgUmPwkE76hw9qsw985xwrz06vwHw7ww5MwE5h0pDwiV41qxolg0tlw0hyU055y04So6zw',
        '__hsdp': 'l0xjA1ti142Df9PgEyNshf4tYnec5eiKjp28yEgQ5SoyGUQmaGH41B0yoANn1AQaomko2C1PwygfQ9wVwOxCm15UNx7e36U8E-q3icDfg6a4EO7VUbWCwAwwBgaUy2O58uwci264oO1LK2y1Jxa1fwg81WU2nwai0dawea0HU0xi2-7Ud835xd0AwcC0UErwdW1sw9-0dcw8t0e23u1BS585O0G41swuU4S',
        '__hblp': '0dS1xw_y8a8c8aU4i5E721QwXwxU8A1py8mwFxN7zZ2aKdKi6bCxKdWK3icwg8izU-4EOaxiu2OGCAx-dxalxe5Eyl2oG48kxW2WU2fU8ohz86-XG26q3e3a4EfUV0g84K0oW484W18wai0ge0o-0AU8EnwcGbz9BAw8u0_E2ew8dobQ7Ed835Cz4exm3e0xEWUhy8623G1hwd21sw8q68560nW0ja18wqEsgK0yU4ah0Axa1uCSaVUf8vxO2-1rg8UdK1sy8lwjo',
        '__sjsp': 'l0xjA1ti142Df9PgEyNshf4qnd9ec5eiKjp5FKCCQ20yGUR28do949clMl2Qaomko0g50',
        '__comet_req': '7',
        'fb_dtsg': os.getenv("INSTAGRAM_FB_DTSG", ""),
        'jazoest': '26271',
        'lsd': os.getenv("INSTAGRAM_FB_LSD", ""),
        '__spin_r': '1034255385',
        '__spin_b': 'trunk',
        '__spin_t': '1772266686',
        'fb_api_caller_class': 'RelayModern',
        'fb_api_req_friendly_name': 'PolarisProfilePostsQuery',
        'server_timestamps': 'true',
        'variables': '{"data":{"count":12,"include_reel_media_seen_timestamp":true,"include_relationship_info":true,"latest_besties_reel_media":true,"latest_reel_media":true},"username":"aprilia"}',
        'doc_id': '26329469819997866',
    }

    page = 0
    cursor = None
    processed_codes = set()
    global_index = 1

    while True:
        page += 1
        cursor_log = cursor + "..." if cursor else "None (首页)"
        logger.info(f"正在进行第 {page} 轮请求 | Cursor: {cursor_log} | 当前已存: {global_index - 1}张".center(60, '*'))

        variables_dict = {
            "after": cursor,
            "before": None,
            "data": {
                "count": 50,
                "include_reel_media_seen_timestamp": True,
                "include_relationship_info": True,
                "latest_besties_reel_media": True,
                "latest_reel_media": True,
            },
            "first": 50,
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

            connection = json_data.get('data', {}).get('xdt_api__v1__feed__user_timeline_graphql_connection', {})
            edges = connection.get('edges', [])
            page_info = connection.get('page_info', {})

            next_cursor = page_info.get('end_cursor')
            logger.success(f'当前游标值为：{next_cursor}')
            has_next_page = page_info.get('has_next_page', False)

            if cursor and next_cursor == cursor:
                logger.error(f"游标卡死未变！\n当前游标: {cursor}")
                break

            if not edges:
                logger.warning("本轮未获取到数据，可能已结束或 Cookie 失效。")
                break

            for item in edges:
                node = item.get('node', {})
                code = node.get('code')
                if not code or code in processed_codes:
                    continue

                processed_codes.add(code)

                head = headers.copy()
                head.update({'referer': f'https://www.instagram.com/p/{code}/'})
                head['accept'] = 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8'

                try:
                    time.sleep(random.uniform(0.5, 0.8))
                    url = f'https://www.instagram.com/p/{code}/'
                    resp = requests.get(url, headers=head, proxies=Setting.get(ConfigKey.PROXIES))

                    href = None
                    match = re.search(r'"base_url":"(.*?)"', resp.text, re.S)
                    if match:
                        href = match.group(1)
                    else:
                        match = re.search(r'\{"candidates":\[\{"url":"(.*?)","height":', resp.text, re.S)
                        if match:
                            href = match.group(1)

                    if href:
                        href = href.replace("\\/", "/")
                        if ".mp4" in href.lower():
                            continue

                        img_res = requests.get(href, proxies=Setting.get(ConfigKey.PROXIES), timeout=15)
                        if img_res.status_code == 200:
                            ext = get_real_extension(img_res.content)
                            filename = f"{global_index}_{code}{ext}"
                            filepath = os.path.join(save_dir, filename)

                            if not os.path.exists(filepath):
                                with open(filepath, "wb") as f:
                                    f.write(img_res.content)
                                logger.success(f"已保存[{global_index}]: {filename}")
                                global_index += 1
                except Exception as e:
                    logger.error(f"处理异常 {code}: {e}")

            if has_next_page and next_cursor:
                cursor = next_cursor
            else:
                logger.info("无下一页，抓取完成。")
                break

            time.sleep(random.uniform(2, 4))

        except Exception as e:
            logger.error(f"Error: {e}")
            break


if __name__ == "__main__":
    main()
