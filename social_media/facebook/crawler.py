"""
social_media.facebook.crawler
基础视频采集: DrissionPage 打开页面(持久登录态) -> 收集 Reel/视频链接
-> 解析 playable_url / 拦截 fbcdn 直链 -> requests 下载
-> 失败时 yt-dlp + 浏览器 Cookie 兜底。

统一入口 run_facebook_scraper(dp, target_url, output_dir, max_videos)
供同目录 adapter.py 调用。
输入语义: Facebook Reel/视频 URL, 或主页/Reels 页 URL。
"""
import os
import re
import time
import random
import tempfile
import sys
from pathlib import Path
from urllib.parse import urlparse, parse_qs, urlunparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import requests
from loguru import logger
from DrissionPage import ChromiumPage, ChromiumOptions
from common.paths import OUTPUT_ROOT, PROJECT_ROOT, browser_data_dir

STANDALONE_BROWSER_DATA = str(browser_data_dir("facebook"))
FFMPEG_BIN = os.path.join(
    str(PROJECT_ROOT), "ffmpeg-master-latest-win64-gpl",
    "ffmpeg-master-latest-win64-gpl", "bin",
)

STEALTH_JS = """
(function() {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    window.navigator.chrome = { runtime: {} };
    Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
    Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
})();
"""

_PLAYABLE_PATTERNS = [
    r'"playable_url_quality_hd"\s*:\s*"([^"]+)"',
    r'"browser_native_hd_url"\s*:\s*"([^"]+)"',
    r'"playable_url"\s*:\s*"([^"]+)"',
    r'"browser_native_sd_url"\s*:\s*"([^"]+)"',
]


def _get_proxies():
    try:
        from setting import Setting, ConfigKey
        proxies = Setting.get(ConfigKey.PROXIES)
        if proxies:
            return proxies
    except Exception:
        pass
    return {
        "http": "http://127.0.0.1:7890",
        "https": "http://127.0.0.1:7890",
    }


def _proxy_url(proxies: dict | None) -> str | None:
    if not proxies:
        return None
    return proxies.get("http") or proxies.get("https")


def sanitize_filename(name: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "", str(name or "")).strip()
    clean = re.sub(r"\s+", "_", clean).strip("._")
    return clean[:80] or f"fb_{int(time.time())}"


def build_video_filename(index, video_id, title=""):
    vid = sanitize_filename(video_id or f"vid{index}")[:48]
    title = sanitize_filename(title)[:40]
    if title and title != vid:
        return f"{int(index):03d}_{vid}_{title}.mp4"
    return f"{int(index):03d}_{vid}.mp4"


def find_existing_video(save_dir, video_id):
    token = sanitize_filename(video_id)[:48]
    if not token or not os.path.isdir(save_dir):
        return None
    for name in os.listdir(save_dir):
        if not name.lower().endswith(".mp4"):
            continue
        if re.match(rf"^\d+_{re.escape(token)}(?:_|$)", name[:-4]):
            return os.path.join(save_dir, name)
    return None


def extract_facebook_owner(url: str) -> str:
    """与前端 ownerOf() 对齐, 用于 output/facebook.com/<owner>/。"""
    parsed = urlparse(url.strip())
    host = (parsed.netloc or "").lower()
    path = parsed.path or "/"
    qs = parse_qs(parsed.query)
    parts = [p for p in path.split("/") if p]

    if "fb.watch" in host:
        slug = parts[0] if parts else "watch"
        return f"fbwatch_{slug[:40]}"

    if parts and parts[0] == "reel" and len(parts) >= 2:
        return f"reel_{parts[1]}"
    if parts and parts[0] == "watch":
        vid = (qs.get("v") or [None])[0] or (parts[1] if len(parts) > 1 else None)
        return f"watch_{vid}" if vid else "watch"
    if parts and parts[0] == "profile.php":
        return f"id_{(qs.get('id') or ['unknown'])[0]}"
    if parts and parts[0] == "share":
        return f"share_{parts[-1][:40]}"
    skip = {"watch", "video.php", "story.php", "permalink.php", "reels", "videos"}
    if parts and parts[0] not in skip:
        return parts[0][:60]
    if parts and parts[0] in ("reels", "reel") and len(parts) >= 2:
        return f"reel_{parts[1]}"
    return "unknown"


def is_single_video_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    path = parsed.path or ""
    qs = parse_qs(parsed.query)
    if "fb.watch" in host:
        return True
    if re.search(r"/reel/\d+", path):
        return True
    if re.search(r"/videos/\d+", path):
        return True
    if re.search(r"/watch/?", path) and qs.get("v"):
        return True
    if re.search(r"/share/(r|v)/", path):
        return True
    return False


def normalize_video_url(href: str) -> str | None:
    if not href:
        return None
    href = href.strip()
    if href.startswith("/"):
        href = "https://www.facebook.com" + href
    parsed = urlparse(href)
    host = (parsed.netloc or "").lower()
    if "facebook.com" not in host and "fb.watch" not in host:
        return None
    qs = parse_qs(parsed.query)
    path = parsed.path or ""
    if "fb.watch" in host:
        slug = path.strip("/")
        return f"https://fb.watch/{slug}" if slug else None
    if qs.get("v"):
        return f"https://www.facebook.com/watch?v={qs['v'][0]}"
    m = re.search(r"/reel/(\d+)", path)
    if m:
        return f"https://www.facebook.com/reel/{m.group(1)}"
    m = re.search(r"/videos/(\d+)", path)
    if m:
        return urlunparse(("https", "www.facebook.com", path.rstrip("/"), "", "", ""))
    m = re.search(r"/share/(r|v)/([^/?#]+)", path)
    if m:
        return f"https://www.facebook.com/share/{m.group(1)}/{m.group(2)}"
    return None


def extract_video_id(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or ""
    qs = parse_qs(parsed.query)
    for pat in (r"/reel/(\d+)", r"/videos/(\d+)", r"/share/(?:r|v)/([^/?#]+)"):
        m = re.search(pat, path)
        if m:
            return m.group(1)
    if qs.get("v"):
        return qs["v"][0]
    if "fb.watch" in (parsed.netloc or ""):
        slug = path.strip("/").split("/")[0]
        if slug:
            return slug
    return sanitize_filename(url.split("/")[-1] or f"fb_{int(time.time())}")


def unescape_fb_url(raw: str) -> str:
    url = raw.replace("\\/", "/")
    url = url.replace("\\u0026", "&").replace("&amp;", "&")
    try:
        url = bytes(url, "utf-8").decode("unicode_escape")
    except Exception:
        pass
    return url


def _is_progressive_mp4(url: str) -> bool:
    u = (url or "").lower()
    if "fbcdn.net" not in u and "facebook.com" not in u:
        return False
    if any(x in u for x in (".m4s", "/dash", "bytestart=", "byteend=", "fragment_audio", ".mpd")):
        return False
    return ".mp4" in u or "video" in u


def inject_stealth(dp):
    try:
        dp.run_js(STEALTH_JS)
    except Exception:
        pass


def _need_login(dp) -> bool:
    url = (dp.url or "").lower()
    if "/login" in url or "checkpoint" in url:
        return True
    try:
        if dp.ele('css:input[name="email"]', timeout=0.5) and dp.ele('css:input[name="pass"]', timeout=0.5):
            return True
    except Exception:
        pass
    return False


def wait_for_login(dp):
    if not _need_login(dp):
        return
    logger.warning("检测到 Facebook 登录墙, 请在弹出的浏览器里完成登录/过验证...")
    while _need_login(dp):
        time.sleep(2)
    logger.info("登录完成, 继续采集")
    time.sleep(2)


def dismiss_cookies(dp):
    for sel in (
        'text:Allow all cookies',
        'text:允许所有 cookie',
        'text:Allow all',
        'css:[data-cookiebanner] button',
        'css:button[title*="cookie" i]',
    ):
        try:
            btn = dp.ele(sel, timeout=1)
            if btn:
                btn.click()
                time.sleep(0.8)
                return
        except Exception:
            continue


def try_play(dp):
    for sel in (
        'css:div[role="button"][aria-label*="Play"]',
        'css:div[aria-label*="播放"]',
        "css:video",
    ):
        try:
            ele = dp.ele(sel, timeout=1)
            if ele:
                ele.click()
                break
        except Exception:
            continue
    try:
        dp.run_js("""
            const v = document.querySelector('video');
            if (v) { v.muted = true; v.play().catch(()=>{}); }
        """)
    except Exception:
        pass


def extract_playable_urls(html: str) -> list[str]:
    urls = []
    seen = set()
    for pat in _PLAYABLE_PATTERNS:
        for raw in re.findall(pat, html):
            url = unescape_fb_url(raw)
            if url.startswith("http") and url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def collect_listen_urls(dp, timeout: float = 8) -> list[str]:
    urls, seen = [], set()
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = dp.listen.wait(timeout=1)
        if not resp:
            continue
        url = getattr(resp, "url", "") or ""
        if _is_progressive_mp4(url) and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def collect_video_links(dp, page_url: str, max_count: int) -> list[str]:
    list_url = page_url
    parsed = urlparse(page_url)
    path = parsed.path or ""
    if not re.search(r"/(reels|videos)(/|$)", path) and "profile.php" not in path:
        if not path.endswith("/"):
            list_url = page_url.split("?")[0].rstrip("/") + "/reels"
        else:
            list_url = page_url + "reels"

    logger.info(f"扫描主页/Reels 列表: {list_url}")
    dp.get(list_url)
    time.sleep(4)
    wait_for_login(dp)
    dismiss_cookies(dp)
    inject_stealth(dp)

    links = []
    seen = set()
    no_new = 0
    while len(links) < max_count and no_new < 8:
        current = len(links)
        elements = (
            dp.eles('css:a[href*="/reel/"]')
            or dp.eles('css:a[href*="/videos/"]')
            or dp.eles('css:a[href*="/watch"]')
            or dp.eles('css:a[href*="/share/r/"]')
        )
        for ele in elements:
            href = ele.attr("href")
            url = normalize_video_url(href)
            if url and url not in seen:
                seen.add(url)
                links.append(url)
                if len(links) >= max_count:
                    break
        if len(links) == current:
            no_new += 1
        else:
            no_new = 0
            logger.info(f"已收集 {len(links)}/{max_count} 个视频链接")
        try:
            if elements:
                elements[-1].scroll.to_see()
                dp.run_js("window.scrollBy(0, 400);")
            else:
                dp.actions.key_down("PAGE_DOWN").key_up("PAGE_DOWN")
        except Exception:
            dp.run_js("window.scrollBy(0, 800);")
        time.sleep(1.6)

    if not links and list_url != page_url:
        logger.warning("Reels 页未扫到链接, 回退原 URL 再扫一次")
        dp.get(page_url)
        time.sleep(4)
        wait_for_login(dp)
        dismiss_cookies(dp)
        no_new = 0
        while len(links) < max_count and no_new < 6:
            current = len(links)
            elements = (
                dp.eles('css:a[href*="/reel/"]')
                or dp.eles('css:a[href*="/videos/"]')
                or dp.eles('css:a[href*="/watch"]')
                or dp.eles('css:a[href*="/share/r/"]')
            )
            for ele in elements:
                url = normalize_video_url(ele.attr("href"))
                if url and url not in seen:
                    seen.add(url)
                    links.append(url)
                    if len(links) >= max_count:
                        break
            if len(links) == current:
                no_new += 1
            else:
                no_new = 0
            try:
                dp.run_js("window.scrollBy(0, 800);")
            except Exception:
                pass
            time.sleep(1.4)

    if not links:
        logger.warning("列表页未扫到视频链接, 请确认已登录且页面可访问")
    return links[:max_count]


def _browser_headers(dp, referer: str) -> tuple[dict, dict]:
    try:
        ua = dp.run_js("return navigator.userAgent")
    except Exception:
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    cookies = {}
    try:
        raw = dp.run_cdp("Network.getAllCookies")
        for c in raw.get("cookies", []):
            domain = (c.get("domain") or "").lower()
            if "facebook.com" in domain or "fbcdn.net" in domain:
                cookies[c["name"]] = c["value"]
    except Exception:
        try:
            cookies = {c["name"]: c["value"] for c in dp.cookies()}
        except Exception:
            try:
                cookies = dp.cookies().as_dict()
            except Exception:
                cookies = {}
    headers = {
        "User-Agent": ua,
        "Referer": "https://www.facebook.com/",
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Origin": "https://www.facebook.com",
    }
    return headers, cookies


def write_netscape_cookies(dp, path: str) -> bool:
    try:
        raw = dp.run_cdp("Network.getAllCookies")
        items = raw.get("cookies", [])
    except Exception:
        return False
    lines = ["# Netscape HTTP Cookie File"]
    for c in items:
        domain = c.get("domain") or ""
        if "facebook.com" not in domain and "fbcdn.net" not in domain:
            continue
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        ck_path = c.get("path") or "/"
        secure = "TRUE" if c.get("secure") else "FALSE"
        expiry = str(int(c.get("expires") or 0))
        name = c.get("name") or ""
        value = c.get("value") or ""
        if name:
            lines.append(f"{domain}\t{flag}\t{ck_path}\t{secure}\t{expiry}\t{name}\t{value}")
    if len(lines) <= 1:
        return False
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return True


def download_direct(url: str, save_path: str, dp, proxies: dict) -> bool:
    headers, cookies = _browser_headers(dp, url)
    try:
        with requests.get(
            url, headers=headers, cookies=cookies, proxies=proxies,
            stream=True, timeout=40,
        ) as r:
            if r.status_code not in (200, 206):
                logger.warning(f"直链拒绝访问 HTTP {r.status_code}")
                return False
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                logger.warning("直链返回的不是视频内容, 跳过")
                return False
            size = int(r.headers.get("content-length") or 0)
            if size and size < 200 * 1024:
                logger.warning(f"直链过小 ({size} bytes), 可能是预览切片")
                return False
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            with open(save_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
        final_size = os.path.getsize(save_path) if os.path.exists(save_path) else 0
        if final_size < 200 * 1024:
            try:
                os.remove(save_path)
            except OSError:
                pass
            logger.warning("下载文件过小, 已丢弃")
            return False
        logger.success(f"直链下载成功: {os.path.basename(save_path)} ({final_size / 1024 / 1024:.2f} MB)")
        return True
    except Exception as e:
        logger.warning(f"直链下载失败: {e}")
        try:
            if os.path.exists(save_path):
                os.remove(save_path)
        except OSError:
            pass
        return False


class _YtLogger:
    def debug(self, msg):
        text = str(msg)
        if text.startswith("[debug] "):
            return
        logger.info(text)

    def info(self, msg):
        logger.info(str(msg))

    def warning(self, msg):
        logger.warning(str(msg))

    def error(self, msg):
        logger.error(str(msg))


def download_with_ytdlp(video_url: str, save_path: str, dp, proxies: dict) -> bool:
    try:
        import yt_dlp
    except ImportError:
        logger.error("未安装 yt-dlp, 无法走兜底下载")
        return False

    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    tmpl = save_path[:-4] if save_path.lower().endswith(".mp4") else save_path
    cookie_path = None
    fd, cookie_path = tempfile.mkstemp(suffix=".txt", prefix="fb_cookies_")
    os.close(fd)
    has_cookies = write_netscape_cookies(dp, cookie_path)
    opts = {
        "outtmpl": tmpl + ".%(ext)s",
        "merge_output_format": "mp4",
        "format": "best[ext=mp4]/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "logger": _YtLogger(),
        "retries": 5,
        "fragment_retries": 5,
    }
    proxy = _proxy_url(proxies)
    if proxy:
        opts["proxy"] = proxy
    if os.path.isdir(FFMPEG_BIN):
        opts["ffmpeg_location"] = FFMPEG_BIN
    if has_cookies:
        opts["cookiefile"] = cookie_path
    else:
        logger.warning("未能导出浏览器 Cookie, yt-dlp 可能无法抓需登录视频")

    try:
        logger.info(f"yt-dlp 兜底下载: {video_url}")
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([video_url])
        produced = None
        base_dir = os.path.dirname(save_path)
        stem = os.path.basename(tmpl)
        for name in os.listdir(base_dir):
            if name.startswith(stem) and name.lower().endswith((".mp4", ".mkv", ".webm", ".mov")):
                produced = os.path.join(base_dir, name)
                break
        if not produced or os.path.getsize(produced) < 200 * 1024:
            logger.error("yt-dlp 未产出有效视频文件")
            return False
        if produced != save_path:
            if os.path.exists(save_path):
                os.remove(save_path)
            os.replace(produced, save_path)
        logger.success(f"yt-dlp 下载成功: {os.path.basename(save_path)}")
        return True
    except Exception as e:
        logger.error(f"yt-dlp 下载失败: {e}")
        return False
    finally:
        if cookie_path and os.path.exists(cookie_path):
            try:
                os.remove(cookie_path)
            except OSError:
                pass


def extract_page_title(dp) -> str:
    try:
        title = dp.run_js("""
            const m = document.querySelector('meta[property="og:title"]');
            if (m && m.content) return m.content;
            return document.title || '';
        """) or ""
    except Exception:
        title = ""
    title = re.sub(r"\s*[|·•\-–]\s*Facebook.*$", "", str(title), flags=re.I)
    return title.strip()


def process_one_video(dp, video_url: str, output_dir: str, index: int, proxies: dict) -> bool:
    vid = extract_video_id(video_url)
    existing = find_existing_video(output_dir, vid)
    if existing:
        logger.info(f"已存在, 跳过: {os.path.basename(existing)}")
        return True

    logger.info(f"打开视频页: {video_url}")
    try:
        dp.listen.stop()
    except Exception:
        pass
    dp.listen.start("fbcdn.net")
    dp.get(video_url)
    time.sleep(3)
    wait_for_login(dp)
    dismiss_cookies(dp)
    inject_stealth(dp)
    try_play(dp)

    html_urls = extract_playable_urls(dp.html or "")
    listen_urls = collect_listen_urls(dp, timeout=8)
    try:
        dp.listen.stop()
    except Exception:
        pass

    candidates = []
    seen = set()
    for url in html_urls + listen_urls:
        if url not in seen:
            seen.add(url)
            candidates.append(url)
    if html_urls:
        logger.info(f"页面解析到 {len(html_urls)} 条 playable 直链")
    if listen_urls:
        logger.info(f"网络拦截到 {len(listen_urls)} 条 fbcdn 直链")

    title = extract_page_title(dp)
    filename = build_video_filename(index, vid, title)
    save_path = os.path.join(output_dir, filename)
    logger.info(f"保存为: {filename}")

    for url in candidates:
        if download_direct(url, save_path, dp, proxies):
            return True

    return download_with_ytdlp(video_url, save_path, dp, proxies)


def run_facebook_scraper(dp, target_url: str, output_dir: str, max_videos: int = 20) -> int:
    """
    Facebook 基础视频抓取统一入口。
    :param dp: ChromiumPage, None 时自建(独立运行)
    :param target_url: Reel/视频 URL, 或主页/Reels 页
    :param output_dir: 落盘目录
    :param max_videos: 最大抓取数量
    """
    own_browser = False
    if dp is None:
        co = ChromiumOptions()
        co.set_user_data_path(STANDALONE_BROWSER_DATA)
        proxy = _proxy_url(_get_proxies())
        if proxy and proxy.lower() != "direct":
            co.set_proxy(proxy)
        dp = ChromiumPage(co)
        own_browser = True

    os.makedirs(output_dir, exist_ok=True)
    proxies = _get_proxies()
    logger.info(f"========== 开始采集 Facebook: {target_url} (上限 {max_videos}) ==========")
    logger.info(f"落盘目录: {output_dir}")

    try:
        if is_single_video_url(target_url):
            video_links = [normalize_video_url(target_url) or target_url]
        else:
            video_links = collect_video_links(dp, target_url, max_videos)
            if not video_links and is_single_video_url(target_url):
                video_links = [target_url]

        if not video_links:
            logger.error("没有可下载的视频链接")
            return 0

        logger.info(f"待下载 {len(video_links)} 个视频")
        count = 0
        for idx, video_url in enumerate(video_links, start=1):
            if count >= max_videos:
                break
            try:
                if process_one_video(dp, video_url, output_dir, idx, proxies):
                    count += 1
                else:
                    logger.error(f"下载失败: {video_url}")
            except Exception as e:
                logger.error(f"处理视频异常 {video_url}: {e}")
            time.sleep(random.uniform(2.0, 4.0))

        logger.success(f"Facebook 采集结束, 成功 {count}/{len(video_links)}")
        return count
    finally:
        if own_browser:
            try:
                dp.quit()
            except Exception:
                pass


if __name__ == "__main__":
    demo = "https://www.facebook.com/reel/1651458202777882"
    owner = extract_facebook_owner(demo)
    out_dir = str(OUTPUT_ROOT / "facebook.com" / owner)
    n = run_facebook_scraper(None, demo, out_dir, max_videos=1)
    logger.info(f"独立运行完成, 共 {n} 个 -> {out_dir}")
