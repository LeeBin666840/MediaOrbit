import os
import time
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import requests
from loguru import logger
from DrissionPage import ChromiumPage, ChromiumOptions
from common.paths import OUTPUT_ROOT, browser_data_dir

# ================= 路径与存储配置 =================
BASE_OUTPUT_DIR = str(OUTPUT_ROOT / "douyin.com")

# 独立运行(__main__)时的浏览器登录态目录，与 core.indexing.get_browser("douyin") 保持一致
STANDALONE_BROWSER_DATA = str(browser_data_dir("douyin"))

if not os.path.exists(BASE_OUTPUT_DIR):
    os.makedirs(BASE_OUTPUT_DIR)
    logger.info(f"📁 已自动创建基础存储目录: {BASE_OUTPUT_DIR}")


# ================= 辅助模块 =================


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


def sanitize_filename(name):
    """清洗文件名/文件夹名，防止 Windows 路径和换行符报错"""
    clean_name = re.sub(r'[\\/:*?<>|\n "]', '', str(name))
    return clean_name.strip() or f"unknown_{int(time.time())}"


def _first_video_url(address):
    """Return one usable CDN mirror from a Douyin play-address object."""
    if not isinstance(address, dict):
        return ""
    urls = address.get("url_list")
    if not isinstance(urls, list):
        return ""
    for value in urls:
        if isinstance(value, str) and value.startswith(("https://", "http://")):
            return value.replace("http://", "https://", 1)
    return ""


def _resolution_from_gear(value):
    match = re.search(r"(?:^|[_-])(2160|1440|1080|720|540|480|360)(?:p|[_-]|$)", str(value or ""), re.I)
    return int(match.group(1)) if match else 0


def _safe_int(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def select_best_video_source(video):
    """Select the highest-resolution muxed source advertised by Douyin.

    ``bit_rate`` contains real quality variants. Its URL list contains CDN
    mirrors of the same variant, so mirrors are not treated as different
    qualities. Top-level play addresses are used only when variants are absent.
    """
    if not isinstance(video, dict):
        return "", {}
    variants = []
    for order, variant in enumerate(video.get("bit_rate") or []):
        if not isinstance(variant, dict):
            continue
        address = variant.get("play_addr") or variant.get("play_addr_h264") or variant.get("play_addr_265")
        url = _first_video_url(address)
        if not url:
            continue
        address = address if isinstance(address, dict) else {}
        width = _safe_int(address.get("width") or variant.get("width"))
        height = _safe_int(address.get("height") or variant.get("height"))
        inferred_height = _resolution_from_gear(variant.get("gear_name"))
        if not height and inferred_height:
            height = inferred_height
        bitrate = _safe_int(variant.get("bit_rate") or variant.get("bitrate"))
        size = _safe_int(address.get("data_size") or variant.get("data_size"))
        pixels = width * height if width and height else height * height
        variants.append(((pixels, height, bitrate, size, -order), url, {
            "width": width, "height": height, "bitrate": bitrate,
            "size": size, "gear": str(variant.get("gear_name") or ""),
            "codec": "h265" if variant.get("is_h265") else "h264",
        }))
    if variants:
        _, url, quality = max(variants, key=lambda row: row[0])
        return url, quality

    width = _safe_int(video.get("width"))
    height = _safe_int(video.get("height"))
    fallbacks = (
        ("play_addr_h264", "h264"), ("play_addr_265", "h265"),
        ("play_addr", "default"), ("download_addr", "download"),
    )
    candidates = []
    for tie_breaker, (field, codec) in enumerate(fallbacks):
        address = video.get(field)
        url = _first_video_url(address)
        if url:
            address = address if isinstance(address, dict) else {}
            candidate = {
                "width": _safe_int(address.get("width") or width),
                "height": _safe_int(address.get("height") or height),
                "bitrate": _safe_int(address.get("bit_rate")),
                "size": _safe_int(address.get("data_size")),
                "gear": field, "codec": codec,
            }
            pixels = candidate["width"] * candidate["height"]
            candidates.append(((pixels, candidate["height"], candidate["bitrate"], candidate["size"], -tie_breaker), url, candidate))
    if candidates:
        _, url, quality = max(candidates, key=lambda row: row[0])
        return url, quality
    return "", {}


def quality_description(quality):
    width, height = quality.get("width", 0), quality.get("height", 0)
    resolution = f"{width}x{height}" if width and height else (f"{height}p" if height else "分辨率未知")
    bitrate = quality.get("bitrate", 0)
    rate = f" · {bitrate / 1_000_000:.2f} Mbps" if bitrate else ""
    gear = f" · {quality['gear']}" if quality.get("gear") else ""
    return f"{resolution}{rate} · {quality.get('codec', 'unknown')}{gear}"


def element_internal_scroll(dp):
    """元素内滚逻辑"""
    try:
        video_cards = dp.eles('css:a[href*="/video/"]')
        if video_cards:
            video_cards[-1].scroll.to_see()
            time.sleep(0.5)
            parent_container = video_cards[0].parent(2)
            if parent_container:
                parent_container.scroll.to_bottom()
        else:
            dp.actions.key_down('PAGE_DOWN').key_up('PAGE_DOWN')
    except Exception as e:
        dp.run_js('const box = document.querySelector("[class*=\'scroll\'], main"); if(box){box.scrollTop += 3000;}')


def download_video(filename, url, save_dir):
    """
    独立下载器：接收指定的 save_dir 作为保存路径。
    返回 True 表示本次真正写入新文件；False 表示跳过(音频/已存在/失败)，供调用方计数。
    """
    if "mp3" in url.lower():
        logger.warning(f"🎵 [跳过音频] 发现 MP3 链接，文件: {filename}\n🔗 完整URL: {url}")
        return False

    # 确保博主的专属文件夹存在
    os.makedirs(save_dir, exist_ok=True)

    file_path = os.path.join(save_dir, filename)

    if os.path.exists(file_path) and os.path.getsize(file_path) > 200 * 1024:
        logger.debug(f"文件已存在，跳过下载: {filename}")
        return False

    logger.info(f"开始下载: {filename}")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }

    try:
        response = requests.get(url, headers=headers, stream=True, timeout=15)
        response.raise_for_status()

        with open(file_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
        logger.success(f"✅ 下载保存成功: {file_path}")
        return True
    except Exception as e:
        logger.error(f"❌ 下载失败 {filename}: {e}")
        return False


# ================= 核心抓取模块 =================

def run_douyin_scraper(dp, keyword, output_dir, max_videos=50):
    """
    抖音博主主页视频抓取统一入口（对齐项目爬虫契约，供同目录 adapter.py 调用）。

    :param dp: DrissionPage 实例（由控制台 get_browser("douyin") 传入，持久化登录态）；
               为 None 时由 __main__ 自建（带 STANDALONE_BROWSER_DATA 登录态）。
    :param keyword: 抖音博主主页 URL（如 https://www.douyin.com/user/MS4w...）
    :param output_dir: 视频落盘目录（绝对路径，由 adapter 按 sec_user_id 算好）
    :param max_videos: 最大抓取数量
    :return: 实际成功下载的视频数
    """
    logger.info("启动全局网络监听...")

    # __main__ 独立运行时自建浏览器(带持久化登录态)；控制台路径 dp 由外部传入
    own_browser = False
    if dp is None:
        co = ChromiumOptions()
        co.set_user_data_path(STANDALONE_BROWSER_DATA)
        dp = ChromiumPage(co)
        own_browser = True

    target_api = 'aweme/v1/web/aweme/post/'
    try:
        dp.listen.stop()
    except Exception:
        pass
    dp.listen.start(target_api)

    dp.get(keyword)
    time.sleep(4)

    collected_urls = set()
    total_downloaded = 0
    no_new_data_count = 0

    logger.info(f"落盘目录: {output_dir}")

    while total_downloaded < max_videos:
        current_before_scroll = total_downloaded

        element_internal_scroll(dp)
        time.sleep(2.0)

        try:
            packet = dp.listen.wait(timeout=3)

            if packet and packet.response.body:
                data = packet.response.body

                if 'aweme_list' in data and data['aweme_list']:
                    page_video_count = 0

                    for aweme in data['aweme_list']:
                        if aweme.get('aweme_type') == 68:
                            continue

                        aweme_id = str(aweme.get('aweme_id') or aweme.get('id') or '')
                        title = aweme.get('desc', '') or ''

                        author_name = aweme.get('author', {}).get('nickname', '未知博主')
                        logger.info(f"🎯 命中博主【{author_name}】作品: {title or aweme_id or '(无标题)'}")

                        video_url, quality = select_best_video_source(aweme.get('video'))
                        if not video_url:
                            logger.warning(f"未找到可下载的视频源，跳过作品: {aweme_id}")
                            continue
                        logger.info(f"已选择最高可用清晰度: {quality_description(quality)}")

                        if not aweme_id:
                            aweme_id = f'dy{int(time.time())}{page_video_count}'

                        if aweme_id in collected_urls or video_url in collected_urls:
                            continue

                        existing = find_existing_video(output_dir, aweme_id)
                        if existing:
                            logger.info(f"已存在, 跳过: {os.path.basename(existing)}")
                            collected_urls.add(aweme_id)
                            collected_urls.add(video_url)
                            page_video_count += 1
                            total_downloaded += 1
                            if total_downloaded >= max_videos:
                                break
                            continue

                        filename = build_video_filename(total_downloaded + 1, aweme_id, title)
                        collected_urls.add(aweme_id)
                        collected_urls.add(video_url)
                        if download_video(filename, video_url, output_dir):
                            page_video_count += 1
                            total_downloaded += 1

                            if total_downloaded >= max_videos:
                                break

                    logger.success(
                        f"【翻页结算】本页处理完毕！新增 {page_video_count} 个，总进度: ({total_downloaded}/{max_videos})")

                    if data.get('has_more') in [0, False, '0']:
                        logger.warning("接口返回 has_more=0，该博主的所有作品已全部加载完毕！提前收工！")
                        break

        except Exception as e:
            logger.warning(f"⏳ 等待翻页数据包超时，正在继续尝试内滚...")

        if total_downloaded == current_before_scroll:
            no_new_data_count += 1
            if no_new_data_count >= 4:
                logger.warning("🛑 连续多次内滚未产生新数据，已到底部或遭遇限制。")
                break
        else:
            no_new_data_count = 0

    dp.listen.stop()
    if own_browser:
        try:
            dp.quit()
        except Exception:
            pass
    logger.info(f"采集结束！本次共成功下载 {total_downloaded} 个视频。")
    return total_downloaded


if __name__ == "__main__":
    target_profile = 'https://www.douyin.com/user/MS4wLjABAAAA3-xAf-kE7JBbQmGH_LtMgF72xBVNkoT9Og9R6bnWDD0'
    # 独立运行：落盘到 output/douyin.com/standalone/
    run_douyin_scraper(None, target_profile,
                       os.path.join(BASE_OUTPUT_DIR, "standalone"), max_videos=10)
