import os
import requests
from common.media_file import save_chunks
import time
import random
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from parsel import Selector
from setting import Setting,ConfigKey

def _verification_visible(dp):
    return bool(dp.ele('text:验证码', timeout=0) or dp.ele('text:安全验证', timeout=0))


def _wait_for_manual_verification(dp, emit_log, timeout=180):
    """只等待用户自行完成验证，不自动处理验证码。"""
    if not _verification_visible(dp):
        return False
    emit_log("WARNING", f"检测到小红书安全验证，请在浏览器中手动完成（最多等待 {timeout} 秒）")
    deadline = time.monotonic() + timeout
    while _verification_visible(dp):
        if time.monotonic() >= deadline:
            raise TimeoutError("小红书安全验证未在等待时间内完成，请在浏览器手动验证后重试")
        time.sleep(2)
    emit_log("INFO", "人工验证已结束，重新加载搜索结果")
    return True


def simulate_mouse_random_move(dp, emit_log):
    """模拟鼠标随机移动"""
    try:
        width = dp.run_js("return window.innerWidth")
        height = dp.run_js("return window.innerHeight")
        for _ in range(random.randint(2, 4)):
            x = random.randint(100, width - 100)
            y = random.randint(100, height - 100)
            dp.actions.move_to(x, y, duration=random.uniform(0.2, 0.5))
            time.sleep(random.uniform(0.1, 0.3))
    except Exception:
        pass


def advanced_scroll(dp, emit_log):
    """包含：JS平滑滚动、随机步长、随机停顿、概率回滚"""
    emit_log("INFO", "开始拟人化滚动...")
    current_scroll = dp.run_js("return window.pageYOffset")
    scroll_distance = random.randint(800, 1500)
    target = current_scroll + scroll_distance
    steps = random.randint(20, 40)
    step_size = scroll_distance / steps

    for i in range(steps):
        next_pos = current_scroll + (step_size * (i + 1)) + random.randint(-10, 10)
        dp.run_js(f"window.scrollTo(0, {next_pos});")
        time.sleep(random.uniform(0.01, 0.05))

    time.sleep(random.uniform(0.8, 2.0))

    if random.random() < 0.3:
        back_dist = random.randint(200, 400)
        dp.run_js(f"window.scrollBy(0, -{back_dist})")
        time.sleep(random.uniform(0.5, 1.0))
        dp.run_js(f"window.scrollBy(0, {back_dist})")


def extract_trace_ids(html):
    """沿用已验证的主页脚本：从详情页提取原图 traceId/fileId。"""
    ids = re.findall(r'"(?:traceId|fileId)":"([a-zA-Z0-9]+)"', html or '')
    return list(dict.fromkeys(ids))


def get_real_extension(data):
    """根据图片实际文件头命名，避免后缀与内容不一致。"""
    if data.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if data.startswith(b'GIF8'):
        return '.gif'
    if data.startswith(b'RIFF') and b'WEBP' in data[:16]:
        return '.webp'
    if b'ftypavif' in data[:20]:
        return '.avif'
    return '.jpg'


def download_image(urls, filename_base, emit_log):
    """优先下载 ci 原图；失败时尝试详情页 og:image，原脚本不设 1080 门槛。"""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    }
    for raw_url in dict.fromkeys(urls):
        url = 'https:' + raw_url if raw_url.startswith('//') else raw_url
        try:
            resp = requests.get(url, headers=headers, proxies=Setting.get(ConfigKey.PROXIES), timeout=15)
            if resp.status_code != 200 or not resp.content:
                continue
            filename = filename_base + get_real_extension(resp.content)
            if resp.content.lstrip().startswith((b'<', b'{', b'[')):
                continue
            save_chunks(filename, (resp.content,))
            emit_log("INFO", f"💾 已保存图片: {os.path.basename(filename)}")
            return True
        except (requests.RequestException, OSError) as error:
            emit_log("WARNING", f"图片下载失败，将尝试备用地址: {type(error).__name__}")
    return False


def get_note_images_via_tab(dp, note_id, xsec_token, emit_log, *, source='pc_search'):
    """和 image_xhs_homepage.py 一样：用同一浏览器的新标签打开详情页。"""
    if not note_id or not xsec_token:
        return [], ""
    url = f'https://www.xiaohongshu.com/explore/{note_id}?{urlencode({"xsec_token": xsec_token, "xsec_source": source})}'
    tab = None
    try:
        tab = dp.new_tab(url)
        time.sleep(random.uniform(1.5, 2.5))
        _wait_for_manual_verification(tab, emit_log)
        html = str(tab.html or '')
        selector = Selector(html)
        title = selector.css('meta[name="og:title"]::attr(content)').get() or note_id
        safe_title = re.sub(r'[\\/*?:"<>|]', '', title).strip()[:40] or note_id
        trace_ids = extract_trace_ids(html)
        og_urls = selector.css('meta[name="og:image"]::attr(content)').getall()
        image_urls = []
        for index, trace_id in enumerate(trace_ids):
            urls = [f'https://ci.xiaohongshu.com/{trace_id}']
            if index < len(og_urls):
                urls.append(og_urls[index])
            image_urls.append(urls)
        if not image_urls:
            image_urls = [[url] for url in dict.fromkeys(og_urls)]
        return image_urls, safe_title
    except TimeoutError:
        raise
    except Exception:
        # 浏览器原始异常可能包含 xsec_token，不写到任务日志。
        emit_log('WARNING', f'笔记详情页无法读取: {note_id}')
        return [], note_id
    finally:
        if tab is not None:
            try:
                tab.close()
            except Exception:
                emit_log('WARNING', f'笔记标签页关闭失败: {note_id}')


def download_note_images(dp, item, output_dir, emit_log, *, max_images, first_number, source):
    """复用主页脚本的 traceId -> ci 下载逻辑，返回实际保存张数。"""
    note = item.get('note_card') or item.get('noteCard') or item
    note_id = item.get('note_id') or item.get('id') or note.get('note_id') or note.get('noteId')
    token = item.get('xsec_token') or note.get('xsec_token')
    if not note_id or not token:
        emit_log('WARNING', f'跳过缺少笔记 ID 或访问参数的结果: {note_id or "未知"}')
        return 0
    image_groups, title = get_note_images_via_tab(
        dp, note_id, token, emit_log, source=item.get('xsec_source') or source,
    )
    if not image_groups:
        emit_log('WARNING', f'笔记无可下载图片: {note_id}')
        return 0
    emit_log('INFO', f'笔记 {title}：发现 {len(image_groups)} 张图片')
    saved = 0
    for index, urls in enumerate(image_groups, start=1):
        if saved >= max_images:
            break
        base = os.path.join(output_dir, f'{first_number + saved}_{title}_{index}')
        if download_image(urls, base, emit_log):
            saved += 1
        time.sleep(0.05)
    return saved


def search_items_from_page(html):
    """搜索接口未被监听到时，从页面实际显示的笔记链接读取 ID 和访问参数。"""
    selector = Selector(str(html or ''))
    found = {}
    for link in selector.css('a[href*="/search_result/"], a[href*="/explore/"]'):
        href = link.attrib.get('href', '')
        parsed = urlsplit(href)
        match = re.search(r'/(?:search_result|explore)/([0-9a-fA-F]{24})(?:/|$)', parsed.path)
        if not match:
            continue
        query = parse_qs(parsed.query)
        token = (query.get('xsec_token') or [''])[0]
        if not token:
            continue
        note_id = match.group(1)
        title = link.xpath('normalize-space(string(.))').get() or ''
        item = {
            'id': note_id, 'model_type': 'note', 'xsec_token': token,
            'xsec_source': (query.get('xsec_source') or ['pc_search'])[0],
            'displayTitle': title[:120],
        }
        if note_id not in found or (title and not found[note_id]['displayTitle']):
            found[note_id] = item
    return list(found.values())


def visible_search_items(dp):
    """只从搜索结果页读取笔记，避免重定向后误抓其他页面。"""
    current_url = getattr(dp, 'url', '')
    if current_url and urlsplit(current_url).path.rstrip('/') != '/search_result':
        return []
    return search_items_from_page(getattr(dp, 'html', ''))


def run_xiaohongshu_scraper(dp, keyword: str, output_dir: str, emit_log,
                            max_images: int = 200, on_note=None):
    """
    单例浏览器抓取主函数
    dp: 外部传入的全局 ChromiumPage 实例
    emit_log: 外部传入的日志推送回调函数
    """
    emit_log("INFO", f"========== 开始采集关键词: {keyword} (上限 {max_images} 张) ==========")

    # 尝试清理上一个任务的监听，如果是首次启动报错则忽略
    try:
        dp.listen.stop()
    except Exception:
        pass

    search_url = 'https://www.xiaohongshu.com/search_result?' + urlencode({
        'keyword': keyword, 'source': 'web_search', 'type': '51',
    })

    def reload_search():
        # 先重新布置监听，再触发请求；验证码页面的旧响应不能再使用。
        dp.listen.stop()
        dp.listen.start('search/notes')
        dp.get(search_url)

    dp.listen.start('search/notes')
    dp.get(search_url)

    page = 1
    global_img_count = 1
    seen_notes = set()
    MAX_PAGES = 30  # 这里可以根据运营需求限制最大翻页数

    while page <= MAX_PAGES:
        emit_log("INFO", f"=== 正在采集第 {page} 页 ===")

        if _wait_for_manual_verification(dp, emit_log):
            reload_search()
            if _wait_for_manual_verification(dp, emit_log):
                raise RuntimeError("搜索页面重复要求安全验证；请确认浏览器登录正常后重试")

        # === 执行高级拟人操作 ===
        if page > 1:
            if random.random() < 0.4:
                simulate_mouse_random_move(dp, emit_log)
            advanced_scroll(dp, emit_log)
        else:
            time.sleep(3)

        # 到底检测
        end_marker = dp.ele('.end-container', timeout=0)
        if end_marker and "- THE END -" in end_marker.text:
            emit_log("INFO", "到达底部，该关键词采集结束。")
            break

        # 监听数据
        resp = dp.listen.wait(timeout=10)

        if not resp:
            if _wait_for_manual_verification(dp, emit_log):
                reload_search()
                if _wait_for_manual_verification(dp, emit_log):
                    raise RuntimeError("搜索页面重复要求安全验证；请确认浏览器登录正常后重试")
                resp = dp.listen.wait(timeout=10)
        visible_items = []
        if not resp:
            visible_items = visible_search_items(dp)
            if visible_items:
                emit_log('INFO', f'未捕获搜索接口，改从页面笔记链接读取 {len(visible_items)} 篇')
        if not resp:
            if not visible_items:
                emit_log("WARNING", "搜索页未出现笔记链接，补救滚动...")
                dp.run_js("window.scrollBy(0, 500)")
                time.sleep(2)
                resp = dp.listen.wait(timeout=5)
                if not resp:
                    visible_items = visible_search_items(dp)
                if not resp and not visible_items:
                    if _wait_for_manual_verification(dp, emit_log):
                        raise RuntimeError("安全验证完成后仍未收到搜索结果，请检查浏览器页面并重新运行")
                    if dp.ele('text:没有更多内容', timeout=0):
                        break
                    page_html = str(getattr(dp, 'html', '') or '')
                    if '登录后查看搜索结果' in page_html or '登录后查看' in page_html:
                        raise RuntimeError('搜索结果要求登录；请在当前小红书浏览器扫码，或选择已配置 Cookie')
                    raise RuntimeError('小红书搜索页未发出搜索请求，也没有可用笔记链接；请确认页面实际显示了搜索结果')

        # 解析与下载
        try:
            json_data = resp.response.body if resp else {'data': {'items': visible_items}}
            if not isinstance(json_data, dict):
                raise ValueError("搜索接口未返回可解析的数据")
            if json_data.get('success') is False or json_data.get('code') not in (None, 0, '0'):
                raise ValueError("搜索接口拒绝请求，请检查登录和验证状态")
            data = json_data.get('data')
            if not isinstance(data, dict) or not isinstance(data.get('items', data.get('notes')), list):
                raise ValueError("搜索接口响应结构不符合预期")
            items = data.get('items', data.get('notes'))
            if not items:
                emit_log("INFO", "搜索接口返回空列表，停止翻页")
                break

            emit_log("INFO", f"本页获取 {len(items)} 个笔记，开始处理...")

            fresh_count = 0
            for item in items:
                if not isinstance(item, dict) or item.get('model_type') not in (None, 'note'):
                    continue
                note_id = item.get('id') or item.get('note_id')
                if note_id and note_id in seen_notes:
                    continue
                if note_id:
                    seen_notes.add(note_id)
                fresh_count += 1

                if on_note is not None:
                    try:
                        on_note(item)
                    except Exception as callback_error:
                        emit_log("WARNING", f"笔记数据入库失败，继续下载媒体: {callback_error}")

                saved = download_note_images(
                    dp, item, output_dir, emit_log,
                    max_images=max_images - (global_img_count - 1),
                    first_number=global_img_count, source='pc_search',
                )
                global_img_count += saved
                if global_img_count - 1 >= max_images:
                    emit_log('INFO', f'抓取数量已达标 ({max_images} 张)，结束本词任务')
                    return global_img_count - 1

            if not fresh_count:
                emit_log('INFO', '当前页面没有新增笔记，停止翻页')
                break

            page += 1
            time.sleep(random.uniform(3, 6))

        except Exception as e:
            raise RuntimeError(f"小红书第 {page} 页处理失败: {e}") from e

    emit_log("INFO", f"🏁 关键词【{keyword}】任务结束！共保存 {global_img_count - 1} 张高清图片。")
    return global_img_count - 1
