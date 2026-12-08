import os
import time
import random
import re
import requests
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from io import BytesIO
from PIL import Image
from loguru import logger
from DrissionPage import ChromiumPage
from setting import Setting,ConfigKey
from common.paths import OUTPUT_ROOT

# 配置区域
username = os.getenv("INSTAGRAM_TARGET_USERNAME", os.getenv("INSTAGRAM_USERNAME", "instagram")).strip() or "instagram"
save_dir = str(OUTPUT_ROOT / "instagram.com" / username)
if not os.path.exists(save_dir):
    os.makedirs(save_dir)


def get_real_extension(data):
    if not isinstance(data, bytes): return '.jpg'
    if data.startswith(b'\xff\xd8\xff'): return '.jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'): return '.png'
    if data.startswith(b'GIF8'): return '.gif'
    if data.startswith(b'RIFF') and b'WEBP' in data[:16]: return '.webp'
    return '.jpg'


def get_largest_image_from_srcset(srcset):
    """
    解析前端 img 标签的 srcset 属性，提取宽度最大(例如 1440w)的图片链接
    srcset 格式示例: "url1 640w, url2 1080w, url3 1440w"
    """
    if not srcset:
        return None

    # 匹配所有的 URL 和其对应的宽度 (w)
    matches = re.findall(r'(https?://[^\s]+)\s+(\d+)w', srcset)
    if not matches:
        return None
    matches.sort(key=lambda x: int(x[1]), reverse=True)
    # 返回最宽的那个 URL (即 1440w 的链接)
    return matches[0][0]


def main():
    logger.info("启动浏览器...")
    dp = ChromiumPage()

    # 访问目标主页
    target_url = f'https://www.instagram.com/{username}/'
    dp.get(target_url)

    logger.info("等待页面加载，如遇登录框请尽快手动登录...")
    time.sleep(5)

    processed_hrefs = set()
    global_index = 1
    no_new_posts_scrolls = 0

    while True:
        # 1. 获取当前页面可视区域内的所有帖子链接节点 (href 包含 /p/)
        post_links = dp.eles('xpath://a[contains(@href, "/p/")]')

        # 筛选出还没处理过的帖子
        new_posts = [p for p in post_links if p.attr('href') not in processed_hrefs]

        if not new_posts:
            # 当前屏幕没有新帖子了，往下滚一滚
            logger.info("正在向下滚动加载更多帖子...")
            dp.scroll.down(500)
            time.sleep(random.uniform(2, 4))
            no_new_posts_scrolls += 1

            # 连续滚了 4 次都没新帖子，说明到底了
            if no_new_posts_scrolls >= 4:
                logger.info("连续多次滚动未发现新帖子，抓取结束！")
                break
            continue

        # 重置滚动计数器
        no_new_posts_scrolls = 0

        # 2. 遍历处理屏幕上的新帖子
        for post_ele in new_posts:
            post_href = post_ele.attr('href')
            post_code = post_href.split('/p/')[-1].replace('/', '')

            if post_href in processed_hrefs:
                continue

            logger.info(f" 正在点击打开帖子: {post_code}")

            try:
                # 模拟鼠标点击，打开黑色浮层
                post_ele.click()
                time.sleep(random.uniform(1.5, 2.5))

                # 开始在浮层内提取图片
                pic_index = 0
                while True:
                    # 寻找浮层内的图片标签 (排除掉头像等小图，通常大图有 srcset 属性)
                    modal_imgs = dp.eles('xpath://div[@role="dialog"]//img[@srcset]')

                    if not modal_imgs:
                        logger.warning(f" 未在弹窗中找到带 srcset 的图片，可能还在加载或这是个纯视频贴")
                        break

                    # 取最后一张渲染出来的 img
                    current_img_ele = modal_imgs[-1]
                    srcset_str = current_img_ele.attr('srcset')
                    src_str = current_img_ele.attr('src')

                    # 从 srcset 提取最高清链接，如果没有就回退拿 src
                    best_url = get_largest_image_from_srcset(srcset_str) or src_str

                    if best_url:
                        try:
                            res = requests.get(best_url, proxies=Setting.get(ConfigKey.PROXIES), timeout=10)
                            if res.status_code == 200:
                                img_obj = Image.open(BytesIO(res.content))
                                width, height = img_obj.size
                                file_kb = len(res.content) / 1024

                                logger.info(
                                    f"提取到图片 (图{pic_index}) | 尺寸: {width}x{height} | 链接: {best_url}")

                                if width < 1080 or height < 1080:
                                    logger.warning(f"尺寸不达标，丢弃")
                                else:
                                    ext = get_real_extension(res.content)
                                    filename = f"{global_index}_{post_code}_{pic_index}{ext}"
                                    filepath = os.path.join(save_dir, filename)
                                    with open(filepath, 'wb') as f:
                                        f.write(res.content)
                                    logger.success(f" 已保存[{global_index}]: {filename} | 💾 {file_kb:.1f} KB")
                                    global_index += 1
                        except Exception as e:
                            logger.error(f" 下载或解析图片失败: {e}")
                    next_btn = dp.ele('xpath://div[@role="dialog"]//button[@aria-label="Next" or @aria-label="下一张"]')

                    if next_btn:
                        logger.debug(" 发现轮播图，点击下一张...")
                        next_btn.click()
                        pic_index += 1
                        time.sleep(random.uniform(1.0, 1.5))
                    else:
                        break

            except Exception as e:
                logger.error(f" 处理帖子 {post_code} 时发生异常: {e}")

            finally:
                dp.actions.key_down('ESCAPE').key_up('ESCAPE')
                time.sleep(random.uniform(0.5, 1.0))
                processed_hrefs.add(post_href)


if __name__ == '__main__':
    main()
