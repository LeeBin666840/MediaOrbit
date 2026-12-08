# -*- coding: utf-8 -*-

# =============================== 爬虫程序免责声明 ======================================================================
# 1. 本爬虫仅用于合法的学习、研究、数据分析等非商业用途，使用前需遵守《网络安全法》《著作权法》等相关法律法规；
# 2. 使用前需获得目标网站书面授权，遵守其robots.txt协议及用户协议，控制请求频率，不得干扰网站正常运营；
# 3. 因违规使用本爬虫导致的一切法律责任、经济损失，均由使用者自行承担，与开发者无关。
# ====================================================================================================================


"""===================================================================================================================
@date           : 2026/01
@function       : xhs pic download 提供用户list,下载用户所有图片
==================================================================================================================="""


import os
import json
import re
import time
import random
import string
import uuid
import asyncio
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import requests
import pandas as pd
from loguru import logger
from bs4 import BeautifulSoup
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor

from common.paths import LOG_ROOT, OUTPUT_ROOT, browser_data_dir
from social_media.xiaohongshu.page_notes import XhsPageNoteCrawler

PRIVATE_DATA_DIR = browser_data_dir("xiaohongshu")
ACCOUNTS_FILE = PRIVATE_DATA_DIR / "accounts.xlsx"
ACCOUNT_LIST_FILE = PRIVATE_DATA_DIR / "账号list.xlsx"
REQUESTS_FILE = PRIVATE_DATA_DIR / "reqs.json"


class XhsPicDownloader:
    def __init__(self, ):
        self.save_dir = str(OUTPUT_ROOT / "xiaohongshu_accounts")
        self.cookies_list = self.load_cookie()
        self.cookie = self.cookies_list[0]
        if not os.path.exists(self.save_dir):
            os.makedirs(self.save_dir)

        # 设置代理
        self.proxies = {
            'http': '127.0.0.1:7890',
            'https': '127.0.0.1:7890',
        }
        self.crawler = XhsPageNoteCrawler()
        self.init_headers()

        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        logger.add(str(LOG_ROOT / "xiaohongshu_accounts.log"))

    def load_cookie(self):
        df = pd.read_excel(ACCOUNTS_FILE)
        valid_cookies = []
        for index, row in df.iterrows():
            if row['is_valid'] == 1:
                valid_cookies.append(row['cookie'])
        return valid_cookies

    def init_headers(self):
        self.headers = {
            'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
            'accept-encoding': 'gzip, deflate, br, zstd',
            'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'cache-control': 'no-cache',
            'cookie': self.cookie,
            'pragma': 'no-cache',
            'priority': 'u=0, i',
            'referer': 'https://www.xiaohongshu.com/',
            'sec-ch-ua': '"Google Chrome";v="143", "Chromium";v="143", "Not A(Brand";v="24"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"Windows"',
            'sec-fetch-dest': 'document',
            'sec-fetch-mode': 'navigate',
            'sec-fetch-site': 'same-origin',
            'sec-fetch-user': '?1',
            'upgrade-insecure-requests': '1',
            'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36',
        }

    def _request(self, url, headers, data=None, type='GET', use_proxy=True):
        i = 0
        while i < 5:
            try:
                if type == 'GET':
                    if use_proxy:
                        response = requests.get(url, headers=headers, proxies=self.proxies, timeout=60,
                                                allow_redirects=False, verify=False)
                    else:
                        response = requests.get(url, headers=headers, timeout=60, allow_redirects=False, verify=False)
                else:
                    if use_proxy:
                        response = requests.post(url, data=data, headers=headers, proxies=self.proxies, timeout=60,
                                                 allow_redirects=False, verify=False)
                    else:
                        response = requests.post(url, data=data, headers=headers, timeout=60, allow_redirects=False,
                                                 verify=False)

                if response.status_code in [403, 302]:
                    i += 1
                    time.sleep(3)
                    logger.info(f'try {i} times: {response.status_code}')
                    continue
                return response
            except Exception as e:
                i += 1
                logger.info(f'try {i} times: {e.args}')
                time.sleep(5)
        raise Exception(url)

    def generate_random_cookie_string(self):
        cookie_keys = [
            "sessionid", "token", "uid", "gid", "a1", "webId", "web_session",
            "customerClientId", "abRequestId", "xsecappid", "webBuild", "acw_tc"
        ]

        def generate_value(key):
            if key in ["sessionid", "web_session"]:
                return ''.join(random.choices(string.hexdigits.lower(), k=32))
            elif key in ["uid", "customerClientId"]:
                return ''.join(random.choices(string.digits, k=random.randint(10, 15)))
            elif key in ["gid", "abRequestId"]:
                chars = string.ascii_letters + string.digits + "=-_./"
                return ''.join(random.choices(chars, k=random.randint(20, 50)))
            elif key in ["a1", "webId"]:
                return ''.join(random.choices(string.hexdigits.lower(), k=32))
            elif key in ["xsecappid", "webBuild"]:
                return f"xhs-pc-web" if key == "xsecappid" else f"5.{random.randint(1, 9)}.{random.randint(1, 9)}"
            elif key == "acw_tc":
                timestamp = str(random.randint(1700000000, 1800000000))
                random_str = ''.join(random.choices(string.hexdigits.lower(), k=32))
                return f"{timestamp}{random_str}"
            else:
                return str(uuid.uuid4()).replace("-", "")

        selected_keys = random.sample(cookie_keys, random.randint(5, 8))
        cookie_pairs = [f"{key}={generate_value(key)}" for key in selected_keys]
        cookie_string = "; ".join(cookie_pairs)
        return cookie_string

    # 新增: 通过二进制头获取真实图片后缀
    @staticmethod
    def get_real_extension(data):
        if not isinstance(data, bytes):
            return '.jpg'

        # JPEG (Magic Number: FF D8 FF)
        if data.startswith(b'\xff\xd8\xff'):
            return '.jpg'
        # PNG (Magic Number: 89 PNG)
        if data.startswith(b'\x89PNG\r\n\x1a\n'):
            return '.png'
        # WebP (Magic Number: RIFF ... WEBP)
        if data.startswith(b'RIFF') and b'WEBP' in data[:16]:
            return '.webp'
        # AVIF (ftypavif)
        if b'ftypavif' in data[:20]:
            return '.avif'
        # GIF (GIF8)
        if data.startswith(b'GIF8'):
            return '.gif'

        return '.jpg'

    # 修改: 下载图片方法, 增加格式校验逻辑
    def download_image(self, note_id, index, img_url, user_dir):
        if isinstance(img_url, str) and img_url.startswith('//'):
            img_url = 'https:' + img_url
        # 暂时不生成完整文件名, 待获取真实后缀

        headers = {
            'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
            'accept-encoding': 'gzip, deflate',
            'accept-language': 'zh-CN,zh;q=0.9',
            'cache-control': 'no-cache',
            'connection': 'keep-alive',
            'host': 'sns-webpic-qc.xhscdn.com',
            'pragma': 'no-cache',
            'upgrade-insecure-requests': '1',
            'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36',
        }

        try:
            content = None
            xx = 0
            while xx < 5:
                try:
                    # 修改: 移除 stream=True, 直接下载内容以便校验格式
                    response = requests.get(img_url, proxies=self.proxies, headers=headers, timeout=60)
                    if response.status_code in [302, 304]:
                        xx += 1
                        logger.info(f'download img try {xx} times,{response.status_code}')
                        continue

                    if response.status_code == 200:
                        content = response.content
                        break
                    else:
                        xx += 1
                        continue

                except Exception as e:
                    xx += 1
                    logger.info(f'download img try {xx} times,{e.args}')

            if not content:
                logger.info(f'下载失败, 重试次数超限: {img_url}')
                return

            # 新增: 获取真实后缀
            real_ext = self.get_real_extension(content)

            # 新增: 拼接正确的文件名
            img_name = f'{note_id}_{index + 1}{real_ext}'
            save_path = os.path.join(user_dir, img_name)

            # 恢复: 检查文件是否存在
            if img_name in self.exist_imgs or os.path.exists(save_path):
                logger.info(f'exist:{img_name}')
                return

            with open(save_path, 'wb') as f:
                f.write(content)

            logger.info(f'下载成功: {save_path}')

        except requests.exceptions.RequestException as e:
            logger.info(f'下载图片失败 {img_url}: {e}')

    def note_detail(self, user_name, url, i, l):
        logger.info(f'{i}/{l} user_name:{user_name} post_url: {url}')
        note_id = re.search(r'explore/(.*?)\?', url).group(1)
        # 游客
        xx = 0
        while xx < 2:
            cookie = self.generate_random_cookie_string()
            headers = {
                'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
                'accept-encoding': 'gzip, deflate, br, zstd',
                'accept-language': 'zh-CN,zh;q=0.9',
                'cookie': cookie,
                'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36',
            }
            # response = requests.get(url, headers=headers, proxies=self.proxies, timeout=60, verify=False, allow_redirects=False)
            response = self._request(url, headers)
            soup = BeautifulSoup(response.text, 'lxml')
            imgs = soup.select('meta[name="og:image"]')
            if len(imgs) == 0:
                xx += 1
                logger.info('img 为 0, try again')
                continue
            else:
                break
        else:
            logger.info(f'请求失败：{url}')
            return
        # img_url = img_url.replace('!webp', '').replace('w600', 'w1080')
        imgs = [i.attrs['content'] for i in imgs]
        imgs = list(dict.fromkeys(imgs))
        logger.info(f'imgs:, {len(imgs)}, {imgs}')
        user_dir = os.path.join(self.save_dir, user_name)
        exector = ThreadPoolExecutor(max_workers=20)
        for j, img_url in enumerate(imgs):
            exector.submit(self.download_image, note_id, j, img_url, user_dir).add_done_callback(self.parse_exception)
            # self.download_image(note_id, j, img_url, user_dir)
            # break
        exector.shutdown(wait=True)

    def load_accounts_from_excel(self):
        """从Excel文件加载账号列表"""
        df = pd.read_excel(ACCOUNT_LIST_FILE, usecols=[0, 1], keep_default_na=False)
        datas = df.values.tolist()
        time.sleep(0.5)
        return datas

    def parse_exception(self, obj):
        result = obj.result()
        if result:
            logger.info(str(result))

    def treat_posts(self, user_name, post_urls):
        exector = ThreadPoolExecutor(max_workers=2)
        for index, post_url in enumerate(post_urls):
            exector.submit(self.note_detail, user_name, post_url, index, len(post_urls)).add_done_callback(
                self.parse_exception)
            # self.note_detail(user_name, post_url, index, len(post_urls))
            if index % 3 == 0:
                logger.info('wait for a while')
                time.sleep(random.randint(30, 60))
            time.sleep(random.randint(5, 30))
            # break
        exector.shutdown(wait=True)

    def get_user_notes(self, account):
        """获取用户所有笔记"""
        user_name, homepage_url = account[0], account[1].strip()
        notes, reqs = asyncio.run(self.crawler.crawl_user_notes(homepage_url))
        post_urls = []
        for note in notes:
            logger.info(str(note))
            post_url = f'https://www.xiaohongshu.com/explore/{note["noteCard"]["noteId"]}?xsec_token={note["noteCard"]["xsecToken"]}&xsec_source=pc_user'
            post_urls.append(post_url)
        logger.info(f'post_urls:, {len(post_urls)}, {post_urls}')
        self.treat_posts(user_name, post_urls)
        with REQUESTS_FILE.open("r", encoding="utf-8") as f:
            # 加载JSON文件内容为Python字典/列表
            reqs = json.load(f)
        logger.info(f'reqs:, {reqs}')
        for index, req in enumerate(reqs):
            if index < 0:
                continue
            logger.info(f'req: {index}/{len(reqs)}')
            url = req['url']
            headers = req['headers']
            head = self.headers.copy()
            for k, v in headers.items():
                head[k] = v
            xx = 0
            last_err = None
            while xx < 5:
                try:
                    response = requests.get(url, headers=head, timeout=60)
                    break
                except Exception as e:
                    last_err = e
                    xx += 1
                    logger.info(f'req try {xx} times,{e.args}')
            else:
                raise RuntimeError(f'请求失败（已重试 {xx} 次）: {url}') from last_err
            res = response.json()
            if res['msg'] == '成功':
                notes = res['data'].get('notes')
                logger.info(f'notes:, {notes}')
                post_urls = []
                for note in notes:
                    post_url = f'https://www.xiaohongshu.com/explore/{note["note_id"]}?xsec_token={note["xsec_token"]}&xsec_source=pc_user'
                    post_urls.append(post_url)
                logger.info(f'post_urls:, {len(post_urls)}, {post_urls}')
                self.treat_posts(user_name, post_urls)
                # break
                logger.info('wait for a while')
                time.sleep(random.randint(10, 60))
            else:
                raise Exception(str(res))

    def download_all_images(self, account):
        """下载用户所有笔记中的图片"""
        user_dir = os.path.join(self.save_dir, account[0])
        if not os.path.exists(user_dir):
            os.makedirs(user_dir)
        self.exist_imgs = os.listdir(user_dir)
        logger.info(f'user_dir:, {user_dir}, exist imgs:, {self.exist_imgs}')
        self.get_user_notes(account)
        l = len(os.listdir(user_dir))
        logger.info(f'下载完成！共下载{l}张图片')

    def main(self):
        accounts = self.load_accounts_from_excel()
        for index, account in enumerate(accounts):
            # if index < 11:
            #     continue
            logger.info(f'{index}/{len(accounts)} account: {account}')
            # try:
            self.download_all_images(account)
            break
            # 账号之间添加更长的延迟，避免被封
            logger.info('--- 切换账号，休息一段时间 ---')
            time.sleep(random.uniform(10, 50))
        logger.info('完成')


if __name__ == '__main__':
    xhs = XhsPicDownloader()
    xhs.main()


