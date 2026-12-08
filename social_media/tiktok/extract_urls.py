# 轻量版：只收集 TikTok 视频直链 + 标题，不下载视频本体
# 基于 social_media/tiktok/crawler.py 的解析逻辑改造
import os
import re
import json
import time
import random
import hashlib
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger
from DrissionPage import ChromiumPage, ChromiumOptions
from common.paths import METADATA_ROOT, browser_data_dir

STANDALONE_BROWSER_DATA = str(browser_data_dir("tiktok"))

OUT_FILE = METADATA_ROOT / "tiktok_videos.json"
TARGET_ACCOUNT = "https://www.tiktok.com/@jacksonwang"
MAX_VIDEOS = 15

STEALTH_JS = """
(function() {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    window.navigator.chrome = { runtime: {} };
    Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
    Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
})();
"""


def extract_tiktok_id(play_addr, item=None):
    if item:
        vid = str(item.get("id") or item.get("video", {}).get("id") or "")
        if vid:
            return vid
    url = (play_addr or "").encode("utf-8").decode("unicode_escape").replace("\\", "")
    m = re.search(r"(?:item_ids?|video_id)=(\d+)", url)
    if m:
        return m.group(1)
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:12]


def advanced_scroll(dp):
    current_scroll = dp.run_js("return window.pageYOffset")
    scroll_distance = random.randint(600, 1000)
    steps = random.randint(15, 30)
    step_size = scroll_distance / steps
    for i in range(steps):
        dp.run_js(f"window.scrollTo(0, {current_scroll + step_size * (i + 1)});")
        time.sleep(random.uniform(0.02, 0.05))
    time.sleep(random.uniform(1.0, 2.0))


def main():
    match = re.search(r"@([\w.-]+)", TARGET_ACCOUNT)
    username = match.group(1) if match else "unknown"

    co = ChromiumOptions()
    co.set_user_data_path(STANDALONE_BROWSER_DATA)
    dp = ChromiumPage(co)

    try:
        dp.listen.stop()
    except Exception:
        pass
    dp.listen.start(["/api/post/item_list/", "/api/related/item_list/"])

    dp.get(TARGET_ACCOUNT)
    try:
        dp.run_js(STEALTH_JS)
    except Exception:
        pass
    time.sleep(4)

    if dp.ele("text:Verify to continue") or dp.ele(".captcha_verify_container"):
        logger.warning("检测到滑块验证！请在浏览器里手动完成...")
        while dp.ele("text:Verify to continue") or dp.ele(".captcha_verify_container"):
            time.sleep(2)
        logger.info("验证已通过，继续")

    collected = {}

    # 1. SSR 首批
    raw_addrs = re.findall(r'"playAddr":"([^"]+)"', dp.html)
    for raw in set(raw_addrs):
        vid = extract_tiktok_id(raw)
        if vid not in collected:
            collected[vid] = {
                "aweme_id": vid,
                "title": "",
                "author": username,
                "video_url": raw.encode("utf-8").decode("unicode_escape").replace("\\", ""),
                "cover": "",
                "source_url": f"https://www.tiktok.com/@{username}/video/{vid}",
            }
    logger.info(f"SSR 首批解析到 {len(collected)} 个")

    # 2. 滚动翻页补全
    page = 1
    while len(collected) < MAX_VIDEOS:
        advanced_scroll(dp)
        resp = dp.listen.wait(timeout=8)
        if not resp:
            if dp.ele("text:No more content") or dp.ele("text:No more videos"):
                break
            page += 1
            if page > 5:
                break
            continue
        try:
            data = resp.response.body
            if isinstance(data, str):
                data = json.loads(data)
            for item in data.get("itemList", []):
                vd = item.get("video", {})
                play_addr = vd.get("playAddr") or vd.get("downloadAddr")
                if not play_addr:
                    continue
                vid = extract_tiktok_id(play_addr, item)
                if vid in collected:
                    continue
                cover = vd.get("cover") or vd.get("dynamicCover") or ""
                collected[vid] = {
                    "aweme_id": vid,
                    "title": (item.get("desc") or "").strip(),
                    "author": username,
                    "video_url": play_addr.encode("utf-8").decode("unicode_escape").replace("\\", ""),
                    "cover": cover,
                    "source_url": f"https://www.tiktok.com/@{username}/video/{vid}",
                }
                logger.info(f"✅ [{len(collected)}/{MAX_VIDEOS}] {(item.get('desc') or vid)[:40]}")
                if len(collected) >= MAX_VIDEOS:
                    break
            page += 1
            time.sleep(random.uniform(3, 6))
        except Exception as e:
            logger.error(f"解析异常: {e}")
            break

    dp.listen.stop()
    try:
        dp.quit()
    except Exception:
        pass

    videos = list(collected.values())[:MAX_VIDEOS]
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(videos, f, ensure_ascii=False, indent=2)
    logger.success(f"共收集 {len(videos)} 条，已写入 {OUT_FILE}")


if __name__ == "__main__":
    main()
