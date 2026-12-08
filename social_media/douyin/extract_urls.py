# 轻量版：只收集抖音视频 URL + 标题 + 封面，不下载视频本体
# 基于 social_media/douyin/crawler.py 的监听逻辑改造
import os
import sys
import time
import json
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger
from DrissionPage import ChromiumPage, ChromiumOptions
from common.paths import METADATA_ROOT, browser_data_dir
from social_media.douyin.crawler import quality_description, select_best_video_source

STANDALONE_BROWSER_DATA = str(browser_data_dir("douyin"))

OUT_FILE = METADATA_ROOT / "douyin_videos.json"

TARGET_PROFILE = (
    "https://www.douyin.com/user/MS4wLjABAAAA3-xAf-kE7JBbQmGH_LtMgF72xBVNkoT9Og9R6bnWDD0"
)
MAX_VIDEOS = 15


def element_internal_scroll(dp):
    try:
        video_cards = dp.eles('css:a[href*="/video/"]')
        if video_cards:
            video_cards[-1].scroll.to_see()
            time.sleep(0.5)
            parent_container = video_cards[0].parent(2)
            if parent_container:
                parent_container.scroll.to_bottom()
        else:
            dp.actions.key_down("PAGE_DOWN").key_up("PAGE_DOWN")
    except Exception:
        dp.run_js(
            "const box = document.querySelector(\"[class*='scroll'], main\");"
            "if(box){box.scrollTop += 3000;}"
        )


def main():
    co = ChromiumOptions()
    co.set_user_data_path(STANDALONE_BROWSER_DATA)
    dp = ChromiumPage(co)

    target_api = "aweme/v1/web/aweme/post/"
    dp.listen.start(target_api)
    dp.get(TARGET_PROFILE)
    time.sleep(4)

    collected = {}
    no_new = 0

    while len(collected) < MAX_VIDEOS:
        before = len(collected)
        element_internal_scroll(dp)
        time.sleep(2.0)

        try:
            packet = dp.listen.wait(timeout=3)
            if packet and packet.response.body:
                data = packet.response.body
                if "aweme_list" in data and data["aweme_list"]:
                    for aweme in data["aweme_list"]:
                        if aweme.get("aweme_type") == 68:
                            continue
                        aweme_id = str(aweme.get("aweme_id") or aweme.get("id") or "")
                        if not aweme_id or aweme_id in collected:
                            continue
                        video_url, quality = select_best_video_source(aweme.get("video"))
                        if not video_url:
                            continue
                        cover = ""
                        try:
                            cover = aweme["video"]["cover"]["url_list"][0]
                        except (KeyError, IndexError):
                            pass
                        collected[aweme_id] = {
                            "aweme_id": aweme_id,
                            "title": (aweme.get("desc") or "").strip(),
                            "author": aweme.get("author", {}).get("nickname", ""),
                            "video_url": video_url.replace("http://", "https://"),
                            "video_quality": quality,
                            "cover": cover.replace("http://", "https://"),
                            "source_url": f"https://www.douyin.com/video/{aweme_id}",
                        }
                        logger.info(
                            f"✅ [{len(collected)}/{MAX_VIDEOS}] {collected[aweme_id]['title'][:30] or aweme_id}"
                            f" · {quality_description(quality)}"
                        )
                        if len(collected) >= MAX_VIDEOS:
                            break
                    if data.get("has_more") in [0, False, "0"]:
                        logger.warning("has_more=0，博主作品已加载完毕")
                        break
        except Exception as e:
            logger.warning(f"等待数据包超时: {e}")

        if len(collected) == before:
            no_new += 1
            if no_new >= 4:
                logger.warning("连续多次无新数据，停止")
                break
        else:
            no_new = 0

    dp.listen.stop()
    try:
        dp.quit()
    except Exception:
        pass

    videos = list(collected.values())
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(videos, f, ensure_ascii=False, indent=2)
    logger.success(f"共收集 {len(videos)} 条，已写入 {OUT_FILE}")


if __name__ == "__main__":
    main()
