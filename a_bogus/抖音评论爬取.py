# -*- coding: utf-8 -*-
"""
抖音视频评论 + 二级回复爬取（a_bogus 纯算签名版，js 1.0.1.19-fix.01）

使用方法：
  1. 浏览器登录 www.douyin.com，F12 复制完整 cookie 保存到本目录的 cookie.txt
  2. 运行本脚本，输入视频的 modal_id（或粘贴视频链接）
  3. 结果保存为 抖音评论_{modal_id}.xlsx
"""
import os
import re
import time
import random
from datetime import datetime
from urllib.parse import urlencode, quote_plus
from loguru import logger
import requests
import pandas as pd

from 纯算 import get_ab

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
COOKIE_FILE = os.path.join(BASE_DIR, 'cookie.txt')

# 必须与签名时使用的 UA 保持一致
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0"

# 浏览器指纹 webid（抓包请求里可见，一般用默认值即可）
WEBID = "7614497065755166254"

# 公共请求参数（与当前网页版请求保持一致）
COMMON_PARAMS = {
    'device_platform': 'webapp',
    'aid': '6383',
    'channel': 'channel_pc_web',
}

ENV_PARAMS = {
    'pc_client_type': '1',
    'version_code': '170400',
    'version_name': '17.4.0',
    'cookie_enabled': 'true',
    'screen_width': '2134',
    'screen_height': '1200',
    'browser_language': 'zh-CN',
    'browser_platform': 'Win32',
    'browser_name': 'Edge',
    'browser_version': '142.0.0.0',
    'browser_online': 'true',
    'engine_name': 'Blink',
    'engine_version': '142.0.0.0',
    'os_name': 'Windows',
    'os_version': '10',
    'cpu_core_num': '20',
    'device_memory': '8',
    'platform': 'PC',
    'downlink': '10',
    'effective_type': '4g',
    'round_trip_time': '0',
    'webid': WEBID,
}


def load_cookies():
    """从 cookie.txt 读取原始 cookie 字符串并解析为 dict"""
    if not os.path.exists(COOKIE_FILE):
        raise FileNotFoundError(
            f'未找到 {COOKIE_FILE}\n请先登录 www.douyin.com，F12 复制完整 cookie 保存到该文件')
    with open(COOKIE_FILE, 'r', encoding='utf-8') as f:
        cookie_str = f.read().strip()
    cookies = {}
    for item in cookie_str.split(';'):
        item = item.strip()
        if '=' in item:
            k, v = item.split('=', 1)
            cookies[k.strip()] = v.strip()
    if not cookies:
        raise ValueError('cookie.txt 内容为空或格式不正确')
    return cookies


def build_signed_url(path, biz_params, cookies):
    """构造请求参数 -> get_ab 签名 -> 拼接完整 url"""
    params = dict(COMMON_PARAMS)
    params.update(biz_params)
    params.update(ENV_PARAMS)
    # fp / verifyFp 与 cookie 中的 s_v_web_id 保持一致
    fp = cookies.get('s_v_web_id', '')
    params['verifyFp'] = fp
    params['fp'] = fp
    params['msToken'] = ''
    query = urlencode(params)
    a_bogus = get_ab(query, UA)
    return f'https://www.douyin.com{path}?{query}&a_bogus={quote_plus(a_bogus)}'


def request_json(url, referer, cookies, retries=3):
    """发送签名请求，失败自动重试，返回 dict 或 None"""
    headers = {
        'accept': 'application/json, text/plain, */*',
        'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6',
        'referer': referer,
        'user-agent': UA,
    }
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=headers, cookies=cookies, timeout=15)
            if resp.status_code == 200:
                data = resp.json()
                # status_code != 0 说明被风控或参数有误
                if data.get('status_code') == 0:
                    return data
                logger.error(f'  [警告] status_code={data.get("status_code")} status_msg={data.get("status_msg")}')
                return data
            logger.error(f'  [警告] HTTP {resp.status_code}，第 {attempt}/{retries} 次重试')
        except Exception as e:
            logger.error(f'  [警告] 请求异常：{e}，第 {attempt}/{retries} 次重试')
        time.sleep(random.uniform(2, 4))
    return None


def fmt_time(ts):
    """unix 秒 -> 'YYYY-MM-DD HH:MM:SS'，异常返回空串"""
    try:
        return datetime.fromtimestamp(int(ts)).strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError, OSError):
        return ''


def safe_name(s, limit=30):
    """清洗成可用于文件名的字符串：去掉非法字符、话题 #、换行，截断长度"""
    s = re.sub(r'#\S+', '', str(s))              # 去掉 #话题
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', ' ', s)    # 文件名非法字符
    s = re.sub(r'\s+', ' ', s).strip(' ._')
    return s[:limit].rstrip(' ._')


def fetch_video_title(modal_id, cookies):
    """获取视频标题：优先 detail 接口，失败则解析网页 <title>；都失败返回空串"""
    try:
        url = build_signed_url('/aweme/v1/web/aweme/detail/', {'aweme_id': modal_id}, cookies)
        data = request_json(url, f'https://www.douyin.com/video/{modal_id}', cookies, retries=1)
        desc = ((data or {}).get('aweme_detail') or {}).get('desc')
        if desc:
            return desc.strip()
    except Exception as e:
        logger.debug(f'detail 接口获取标题失败：{e}')
    try:
        resp = requests.get(f'https://www.douyin.com/video/{modal_id}',
                            headers={'user-agent': UA}, cookies=cookies, timeout=15)
        m = re.search(r'<title[^>]*>(.*?)</title>', resp.text, re.S)
        if m:
            title = re.sub(r'\s*-\s*抖音.*$', '', m.group(1).strip())
            return title
    except Exception as e:
        logger.debug(f'网页获取标题失败：{e}')
    return ''


def fetch_comment_page(modal_id, cursor, cookies):
    """抓取一页一级评论"""
    url = build_signed_url('/aweme/v1/web/comment/list/', {
        'aweme_id': modal_id,
        'cursor': str(cursor),
        'count': '20',
        'item_type': '0',
        'insert_ids': '',
        'whale_cut_token': '',
        'cut_version': '1',
        'rcFT': '',
    }, cookies)
    return request_json(url, f'https://www.douyin.com/video/{modal_id}', cookies)


def fetch_reply_page(modal_id, comment_id, cursor, cookies):
    """抓取一页二级回复"""
    url = build_signed_url('/aweme/v1/web/comment/list/reply/', {
        'item_id': modal_id,
        'comment_id': comment_id,
        'cut_version': '1',
        'cursor': str(cursor),
        'count': '20',
        'item_type': '0',
    }, cookies)
    return request_json(url, f'https://www.douyin.com/video/{modal_id}', cookies)


def main():
    raw = input('请输入你要爬取的抖音视频id\n可以直接复制视频导航栏中的modal_id或粘贴视频链接\n（例：7330235099302333706）：').strip()
    m = re.search(r'(\d{15,25})', raw)
    if not m:
        logger.error('未能从输入中解析出视频id')
        return
    modal_id = m.group(1)

    cookies = load_cookies()
    if 'sessionid' not in cookies and 'ttwid' not in cookies:
        logger.debug('[警告] cookie 中缺少 sessionid/ttwid，可能无法拉取评论')

    title = fetch_video_title(modal_id, cookies)
    folder_name = f'{modal_id}_{safe_name(title)}' if safe_name(title) else modal_id
    out_dir = os.path.join(BASE_DIR, '评论数据', folder_name)
    os.makedirs(out_dir, exist_ok=True)
    logger.info(f'视频标题：{title or "（未获取到）"}\n输出目录：{out_dir}')

    comment_list = []
    cursor = 0
    seen_cursors = set()
    seen_comments = set()
    page = 0
    while str(cursor) not in seen_cursors:
        seen_cursors.add(str(cursor))
        page += 1
        data = fetch_comment_page(modal_id, cursor, cookies)
        if data is None:
            logger.error('请求失败，终止爬取')
            break
        comments = data.get('comments')
        if not comments:
            logger.info(f'第 {page} 页无评论，爬取结束')
            break
        logger.debug(f'--- 第 {page} 页，本页 {len(comments)} 条评论 ---')
        for comment in comments:
            comment_id = comment.get('cid')
            if comment_id and str(comment_id) in seen_comments:
                continue
            if comment_id:
                seen_comments.add(str(comment_id))
            try:
                nickname = comment['user']['nickname']
                ip_label = comment.get('ip_label', '未知')
                text = comment['text']
            except (KeyError, TypeError):
                continue
            ctime = fmt_time(comment.get('create_time'))
            digg = comment.get('digg_count', 0) or 0
            comment_list.append(['评论内容', nickname, ip_label, text, ctime, digg])
            logger.info(f'家住{ip_label}的{nickname}说：{text}')

            reply_total = comment.get('reply_comment_total', 0)
            if not comment_id or not reply_total:
                continue
            # 抓该评论的二级回复
            com_cursor = 0
            reply_cursors = set()
            while str(com_cursor) not in reply_cursors:
                reply_cursors.add(str(com_cursor))
                rdata = fetch_reply_page(modal_id, comment_id, com_cursor, cookies)
                if rdata is None:
                    break
                replies = rdata.get('comments')
                if not replies:
                    break
                for com in replies:
                    reply_id = com.get('cid') or com.get('comment_id')
                    if reply_id and str(reply_id) in seen_comments:
                        continue
                    if reply_id:
                        seen_comments.add(str(reply_id))
                    try:
                        com_text = com['text']
                        com_name = com['user']['nickname']
                        com_label = com.get('ip_label', '未知')
                    except (KeyError, TypeError):
                        continue
                    com_time = fmt_time(com.get('create_time'))
                    com_digg = com.get('digg_count', 0) or 0
                    comment_list.append(['   回复内容', com_name, com_label, com_text, com_time, com_digg])
                    logger.success(f'  来自{com_label}的{com_name}回复：{com_text}')
                if not rdata.get('has_more'):
                    break
                com_cursor = rdata.get('cursor') or 0
                time.sleep(random.uniform(1, 2))

        if not data.get('has_more'):
            logger.info('已没有更多评论，爬取结束')
            break
        cursor = data.get('cursor') or 0
        time.sleep(random.uniform(1, 2))

    if comment_list:
        data = pd.DataFrame(comment_list, columns=['类型', '昵称', 'ip属地', '评论', '评论时间', '点赞数'])
        data['视频id'] = modal_id
        data['视频标题'] = title
        out_file = os.path.join(out_dir, f'抖音评论_{modal_id}.xlsx')
        data.to_excel(out_file, index=False)
        logger.success(f'\n共 {len(comment_list)} 条，已保存到 {out_file}')
    else:
        logger.error('\n未获取到任何评论（请检查 cookie 是否过期、视频是否有评论）')


if __name__ == '__main__':
    main()
