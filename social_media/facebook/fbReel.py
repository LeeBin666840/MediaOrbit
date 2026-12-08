"""兼容旧入口。请使用 social_media.facebook.crawler.run_facebook_scraper。"""
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.paths import OUTPUT_ROOT, browser_data_dir
from social_media.facebook.crawler import run_facebook_scraper, extract_facebook_owner

__all__ = ["run_facebook_scraper", "extract_facebook_owner"]

if __name__ == "__main__":
    from DrissionPage import ChromiumPage, ChromiumOptions

    reel_link = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("FACEBOOK_REEL_URL", "")).strip()
    if not reel_link:
        raise SystemExit("请传入 Facebook Reel 链接，或设置环境变量 FACEBOOK_REEL_URL")

    co = ChromiumOptions()
    co.set_user_data_path(str(browser_data_dir("facebook")))
    browser = ChromiumPage(co)
    out_dir = str(OUTPUT_ROOT / "facebook.com" / extract_facebook_owner(reel_link))
    run_facebook_scraper(browser, reel_link, out_dir, max_videos=1)
