import os
import time
import random
import re
import requests
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from DrissionPage import ChromiumPage
from parsel import Selector
from loguru import logger
from setting import Setting,ConfigKey
from common.paths import OUTPUT_ROOT
# 存储路径设置
OUTPUT_DIR = str(OUTPUT_ROOT / "xiaohongshu_image")
if not os.path.exists(OUTPUT_DIR):
    os.makedirs(OUTPUT_DIR)

# 目标用户主页 URL（通过命令行参数或环境变量 XHS_USER_URL 传入）
TARGET_URL = os.getenv("XHS_USER_URL", "").strip()


def get_real_extension(data):
    """
    通过二进制头判断真实格式，不做这个检测上传图库可能无法预览
    """
    if not isinstance(data, bytes):
        return '.jpg'
    if data.startswith(b'\xff\xd8\xff'): return '.jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'): return '.png'
    if data.startswith(b'GIF8'): return '.gif'
    if data.startswith(b'RIFF') and b'WEBP' in data[:16]: return '.webp'
    if b'ftypavif' in data[:20]: return '.avif'
    return '.jpg'


def download_image_with_fallback(trace_id, file_path_base):
    """
    下载图片并自动追加正确后缀
    """
    candidate_urls = [
        f"https://ci.xiaohongshu.com/{trace_id}",  # 原图
    ]

    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    }

    for url in candidate_urls:
        try:
            resp = requests.get(url, headers=headers, timeout=15, proxies=Setting.get(ConfigKey.PROXIES))

            if resp.status_code == 200:
                content = resp.content
                ext = get_real_extension(content)
                final_path = f"{file_path_base}{ext}"

                with open(final_path, 'wb') as f:
                    f.write(content)

                return final_path
            else:
                logger.warning(f"图片请求失败，状态码: {resp.status_code} | URL: {url}")

        except Exception as e:
            logger.error(f"图片下载发生异常: {e}")
            continue

    return None

def extract_trace_ids(html):
    """提取图片 traceId"""
    try:
        ids = re.findall(r'"traceId":"([a-zA-Z0-9]+)"', html)
        if not ids:
            ids = re.findall(r'"fileId":"([a-zA-Z0-9]+)"', html)
        if ids:
            seen = set()
            ids = [x for x in ids if not (x in seen or seen.add(x))]
            return ids
    except Exception:
        pass
    return []


def get_trace_ids_via_tab(dp, note_id, xsec_token):
    """
    【核心修改】使用 DrissionPage 新开标签页获取详情，绕过反爬
    :return: (trace_ids列表, 笔记标题)
    """
    url = f'https://www.xiaohongshu.com/explore/{note_id}?xsec_token={xsec_token}&xsec_source=pc_user'

    # 在后台新建一个标签页
    tab = dp.new_tab(url)
    trace_ids = []
    safe_title = "无标题"

    try:
        # 适当等待页面元素加载，模拟真人打开
        time.sleep(random.uniform(1.5, 2.5))

        # 检查是否触发了滑块或验证码
        if tab.ele('text:验证码') or tab.ele('text:安全验证'):
            logger.warning(f"详情页触发验证码，等待手动处理: {url}")
            # 等待手动通过验证，超时设长一点
            tab.wait.ele_deleted('text:验证码', timeout=60)
            time.sleep(2)

        # 获取渲染后的网页源码
        html = tab.html

        # 1. 解析标题
        sel = Selector(html)
        title = sel.css('meta[name="og:title"]::attr(content)').get() or "无标题"
        safe_title = re.sub(r'[^\w\u4e00-\u9fa5\- ]', '', title).strip()

        # 2. 提取图片 traceId
        trace_ids = extract_trace_ids(html)

        # 3. 降级提取 (防止有些老笔记格式不同)
        if not trace_ids:
            og_urls = sel.css('meta[name="og:image"]::attr(content)').getall()
            for og in og_urls:
                match = re.search(r'/([a-zA-Z0-9]+)(!|$|\?)', og)
                if match: trace_ids.append(match.group(1))

    except Exception as e:
        logger.error(f"解析详情页异常: {e}")

    finally:
        # 无论成功失败，必须关闭这个临时标签页，防止内存泄漏和干扰主页
        tab.close()

    return trace_ids, safe_title


def simulate_mouse_random_move(dp):
    """模拟鼠标随机移动"""
    try:
        width = dp.run_js("return window.innerWidth")
        height = dp.run_js("return window.innerHeight")
        for _ in range(random.randint(2, 4)):
            dp.actions.move_to(random.randint(100, width - 100), random.randint(100, height - 100),
                               duration=random.uniform(0.2, 0.5))
            time.sleep(random.uniform(0.1, 0.3))
    except:
        pass


def advanced_scroll(dp):
    """平滑滚动加载更多"""
    logger.info("模拟滚动加载...")
    current_scroll = dp.run_js("return window.pageYOffset")
    steps = random.randint(15, 30)
    step_size = random.randint(600, 1000) / steps
    for i in range(steps):
        dp.run_js(f"window.scrollTo(0, {current_scroll + (step_size * (i + 1))});")
        time.sleep(random.uniform(0.01, 0.04))
    time.sleep(random.uniform(0.5, 1.5))


def main():
    target_url = (sys.argv[1] if len(sys.argv) > 1 else TARGET_URL).strip()
    if not target_url:
        raise SystemExit("请传入小红书用户主页链接，或设置环境变量 XHS_USER_URL")
    dp = ChromiumPage()
    # 监听用户主页的笔记列表数据接口
    dp.listen.start('user_posted')

    logger.info(f"正在打开用户主页: {target_url}")
    dp.get(target_url)

    # 创建对应用户的文件夹
    try:
        # 等待元素加载
        time.sleep(2)
        if dp.ele('.user-name'):
            user_name = dp.ele('.user-name').text
            user_dir = os.path.join(OUTPUT_DIR, re.sub(r'[\\/*?:"<>|]', "", user_name))
            if not os.path.exists(user_dir): os.makedirs(user_dir)
        else:
            user_dir = OUTPUT_DIR
    except:
        user_dir = OUTPUT_DIR

    page = 1
    global_img_count = 1

    while True:
        logger.info(f"=== 正在扫描第 {page} 批次 ===")

        if dp.ele('text:验证码') or dp.ele('text:安全验证'):
            logger.warning("主页触发验证码，请手动处理...")
            while dp.ele('text:验证码'): time.sleep(2)

        if page > 1:
            if random.random() < 0.3: simulate_mouse_random_move(dp)
            advanced_scroll(dp)
        else:
            time.sleep(3)

        # 检查是否到底部
        try:
            if dp.ele('text:没有更多内容') or dp.ele('text:- THE END -'):
                logger.success("已到达底部，采集结束。")
                break
        except:
            pass

        # 等待数据包
        resp = dp.listen.wait(timeout=8)
        if not resp:
            dp.run_js("window.scrollBy(0, 400)")
            time.sleep(2)
            resp = dp.listen.wait(timeout=5)
            if not resp:
                if dp.ele('text:没有更多内容'): break
                logger.warning("无新数据，停止。")
                break

        try:
            json_data = resp.response.body
            data_root = json_data.get('data', {})
            notes = data_root.get('notes', []) or data_root.get('items', [])

            if not notes: continue

            notes = [n for n in notes if n.get('note_id') or n.get('id')]
            logger.info(f"本页捕获 {len(notes)} 个笔记")

            for note in notes:
                nid = note.get('note_id') or note.get('id')
                token = note.get('xsec_token')
                if not token: continue

                # 【调用新版获取方法】
                trace_ids, safe_title = get_trace_ids_via_tab(dp, nid, token)

                if not trace_ids:
                    logger.warning(f"  [跳过] 无图片: {safe_title}")
                    continue

                logger.info(f"  笔记: {safe_title} | {len(trace_ids)} 张高清图")

                for i, trace_id in enumerate(trace_ids):
                    # 只生成不带后缀的基础路径
                    base_filename = f"{global_img_count}_{safe_title}_{i + 1}"
                    save_path_base = os.path.join(user_dir, base_filename)

                    # 下载图片并追加后缀
                    final_path = download_image_with_fallback(trace_id, save_path_base)

                    if final_path:
                        logger.success(f"    -> 保存: {os.path.basename(final_path)}")
                        global_img_count += 1
                    else:
                        logger.error(f"    -> 下载失败: {base_filename}")

                    time.sleep(0.05)

            page += 1
            time.sleep(random.uniform(2, 4))

        except Exception as e:
            logger.error(f"解析异常: {e}")
            continue

    logger.success(f"采集完成，保存路径: {user_dir}")
    dp.quit()


if __name__ == "__main__":
    main()
