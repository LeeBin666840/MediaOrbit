# -*- coding: utf-8 -*-
"""
@date           : 2026/01
@function       : 小红书用户主页帖子抓取
"""

import re
import os
import asyncio
import json
import time
import random
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
from loguru import logger
from playwright.async_api import async_playwright
from common.paths import LOG_ROOT, browser_data_dir

PRIVATE_DATA_DIR = browser_data_dir("xiaohongshu")
ACCOUNTS_FILE = PRIVATE_DATA_DIR / "accounts.xlsx"
REQUESTS_FILE = PRIVATE_DATA_DIR / "reqs.json"


class XhsPageNoteCrawler:
    def __init__(self):
        self.current_account_index = 0
        self.accounts = self.load_accounts()
        self.current_account = self.accounts[self.current_account_index]
        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        logger.add(str(LOG_ROOT / "xiaohongshu_page_notes.log"))

    def load_accounts(self):
        """加载账号信息"""
        df = pd.read_excel(ACCOUNTS_FILE)
        accounts = []
        for index, row in df.iterrows():
            if row['is_valid'] == 1:
                account = {
                    'account': row['account'],
                    'cookie': row['cookie'],
                }
                accounts.append(account)
        if not accounts:
            raise Exception('no valid account!')
        return accounts

    def parse_cookie_string(self, cookie_string):
        cookies = []
        cookie_pairs = cookie_string.split(';')
        for pair in cookie_pairs:
            pair = pair.strip()
            if '=' in pair:
                key, value = pair.split('=', 1)
                cookie = {
                    'name': key.strip(),
                    'value': value.strip(),
                    'domain': '.xiaohongshu.com',
                    'path': '/',
                    'secure': True,
                    'httpOnly': False,
                    'sameSite': 'Lax'
                }
                cookies.append(cookie)
        return cookies

    async def execute_stealth_script(self, page):
        stealth_script = """
        const getWebGLParams = () => {
            const vendors = ['Intel Inc.', 'NVIDIA Corporation', 'ATI Technologies Inc.', 'AMD'];
            const renderers = [
                'Intel(R) HD Graphics 630',
                'NVIDIA GeForce GTX 1080 Ti',
                'AMD Radeon RX 580',
                'Intel(R) UHD Graphics 620'
            ];
            
            return {
                vendor: vendors[Math.floor(Math.random() * vendors.length)],
                renderer: renderers[Math.floor(Math.random() * renderers.length)],
                maxTextureSize: 4096 + Math.floor(Math.random() * 4096),
                maxViewportDims: [16384, 16384]
            };
        };
        
        if (typeof WebGLRenderingContext !== 'undefined') {
            const originalGetParameter = WebGLRenderingContext.prototype.getParameter;
            const webglParams = getWebGLParams();
            
            WebGLRenderingContext.prototype.getParameter = function(parameter) {
                switch(parameter) {
                    case 37445: // UNMASKED_VENDOR_WEBGL
                        return webglParams.vendor;
                    case 37446: // UNMASKED_RENDERER_WEBGL
                        return webglParams.renderer;
                    case 3379: // MAX_TEXTURE_SIZE
                        return webglParams.maxTextureSize;
                    case 3386: // MAX_VIEWPORT_DIMS
                        return webglParams.maxViewportDims;
                    default:
                        return originalGetParameter.call(this, parameter);
                }
            };
        }
        
        // 覆盖WebGL 2参数
        if (typeof WebGL2RenderingContext !== 'undefined') {
            const originalGetParameter = WebGL2RenderingContext.prototype.getParameter;
            const webglParams = getWebGLParams();
            
            WebGL2RenderingContext.prototype.getParameter = function(parameter) {
                switch(parameter) {
                    case 37445: // UNMASKED_VENDOR_WEBGL
                        return webglParams.vendor;
                    case 37446: // UNMASKED_RENDERER_WEBGL
                        return webglParams.renderer;
                    case 3379: // MAX_TEXTURE_SIZE
                        return webglParams.maxTextureSize;
                    case 3386: // MAX_VIEWPORT_DIMS
                        return webglParams.maxViewportDims;
                    default:
                        return originalGetParameter.call(this, parameter);
                }
            };
        }
        
        // Canvas指纹伪装
        const originalToDataURL = HTMLCanvasElement.prototype.toDataURL;
        HTMLCanvasElement.prototype.toDataURL = function(type, quality) {
            const canvas = document.createElement('canvas');
            canvas.width = this.width;
            canvas.height = this.height;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(this, 0, 0);
            
            // 添加随机噪声
            if (Math.random() > 0.5) {
                const imgData = ctx.getImageData(0, 0, canvas.width, canvas.height);
                const data = imgData.data;
                for (let i = 0; i < data.length; i += 4) {
                    if (Math.random() > 0.9) {
                        data[i] += Math.floor(Math.random() * 10) - 5;
                        data[i + 1] += Math.floor(Math.random() * 10) - 5;
                        data[i + 2] += Math.floor(Math.random() * 10) - 5;
                    }
                }
                ctx.putImageData(imgData, 0, 0);
            }
            
            // 随机调整quality参数
            if (quality === undefined) {
                quality = 0.7 + Math.random() * 0.3;
            }
            
            return originalToDataURL.call(canvas, type, quality);
        };
        
        // Navigator属性伪装
        const originalNavigator = window.navigator;
        const platforms = ['Win32', 'Win64', 'MacIntel'];
        const languages = ['zh-CN', 'en-US', 'zh-TW'];
        
        Object.defineProperty(window, 'navigator', {
            value: new Proxy(originalNavigator, {
                get: function(target, property) {
                    switch(property) {
                        case 'platform':
                            return platforms[Math.floor(Math.random() * platforms.length)];
                        case 'language':
                            return languages[Math.floor(Math.random() * languages.length)];
                        case 'languages':
                            return [languages[Math.floor(Math.random() * languages.length)]];
                        case 'deviceMemory':
                            return 4 + Math.floor(Math.random() * 12);
                        case 'hardwareConcurrency':
                            return 4 + Math.floor(Math.random() * 8);
                        default:
                            return target[property];
                    }
                }
            }),
            writable: false,
            configurable: true
        });
        
        // 覆盖webdriver属性
        Object.defineProperty(navigator, 'webdriver', {
            get: () => undefined
        });
        
        // 覆盖plugins和mimeTypes
        Object.defineProperty(navigator, 'plugins', {
            get: () => [1, 2, 3].map(() => ({
                0: {},
                description: '',
                filename: '',
                length: 0,
                name: ''
            }))
        });
        
        Object.defineProperty(navigator, 'mimeTypes', {
            get: () => [1, 2, 3].map(() => ({
                0: {},
                description: '',
                enabledPlugin: {},
                suffixes: '',
                type: ''
            }))
        });
        """

        try:
            await page.evaluate(stealth_script)
            print("浏览器指纹伪装脚本执行成功")
        except Exception as e:
            print(f"执行浏览器指纹伪装脚本失败: {e}")

    async def random_delay(self, min_time=1, max_time=3):
        delay_time = random.uniform(min_time, max_time)
        # print(f"随机延迟 {delay_time:.2f} 秒")
        await asyncio.sleep(delay_time)

    async def simulate_mouse_movement(self, page):
        try:
            viewport = page.viewport_size or {"width": 1920, "height": 1080}
            for _ in range(3):
                x = random.randint(100, viewport["width"] - 100)
                y = random.randint(100, viewport["height"] - 100)

                await page.mouse.move(x, y, steps=random.randint(10, 30))
                await asyncio.sleep(random.uniform(0.1, 0.5))

            print("鼠标移动模拟完成")
        except Exception as e:
            print(f"模拟鼠标移动失败: {e}")

    async def capture_requests(self, page):
        async def handle_request(request):
            if 'https://edith.xiaohongshu.com/api/sns/web/v1/user_posted' in request.url:
                request_info = {
                    'url': request.url,
                    'method': request.method,
                    'headers': dict(request.headers),
                    'post_data': request.post_data if request.post_data else None
                }
                self.captured_requests.append(request_info)
                logger.info(f"捕获到API请求: {request.url}")
        page.on('request', handle_request)

    async def scroll_to_bottom(self, page):
        last_height = await page.evaluate("document.body.scrollHeight")
        scroll_count = 0
        no_new_requests_count = 0

        while True:
            requests_before = len(self.captured_requests)
            current_scroll = await page.evaluate("window.pageYOffset")
            target_scroll = min(current_scroll + random.randint(500, 1500), last_height)

            steps = random.randint(10, 30)
            scroll_step = (target_scroll - current_scroll) / steps

            for i in range(steps):
                await page.evaluate(f"window.scrollTo(0, {current_scroll + scroll_step * (i + 1)})")
                await asyncio.sleep(random.uniform(0.05, 0.2))

            pause_time = random.uniform(1.5, 3.5)
            # print(f"滚动后停顿 {pause_time:.2f} 秒")
            await asyncio.sleep(pause_time)

            if random.random() > 0.7:
                await page.evaluate(f"window.scrollTo(0, {target_scroll - random.randint(100, 300)})")
                await asyncio.sleep(random.uniform(0.5, 1.0))
                await page.evaluate(f"window.scrollTo(0, {target_scroll})")
                await asyncio.sleep(random.uniform(0.5, 1.0))

            new_height = await page.evaluate("document.body.scrollHeight")

            if new_height == last_height:
                scroll_count += 1
                if scroll_count >= 3:
                    break
            else:
                scroll_count = 0
                last_height = new_height

            if len(self.captured_requests) == requests_before:
                no_new_requests_count += 1
                if no_new_requests_count >= 5:
                    print("连续5次下拉无新目标请求，退出滚动")
                    break
            else:
                no_new_requests_count = 0

            await self.random_delay(0.5, 1.5)

    async def crawl_user_notes(self, user_profile_url):
        """抓取用户主页帖子"""
        self.captured_requests = []
        async with async_playwright() as p:
            browser_args = [
                '--no-sandbox',
                '--disable-dev-shm-usage',
                '--disable-blink-features=AutomationControlled',
                '--disable-infobars',
                '--disable-extensions',
                '--start-maximized',
                '--disable-features=IsolateOrigins,site-per-process',
                '--disable-site-isolation-trials',
                '--disable-ipc-flooding-protection',
                '--disable-background-timer-throttling',
                '--disable-backgrounding-occluded-windows',
                '--disable-renderer-backgrounding',
                '--disable-prompt-on-repost',
                '--disable-hang-monitor',
                '--disable-popup-blocking',
                '--disable-predictive-networking',
                '--disable-component-update',
                '--disable-features=TranslateUI',
                '--disable-domain-reliability',
                '--enable-features=NetworkService,NetworkServiceInProcess',
                '--enable-precise-memory-info',
                '--js-flags=--random-seed=12345',
                '--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36'
            ]

            browser = await p.chromium.launch(
                headless=False,
                args=browser_args
            )

            context = await browser.new_context(
                user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36'
            )

            cookie_string = self.current_account['cookie']
            cookies = self.parse_cookie_string(cookie_string)
            await context.add_cookies(cookies)
            page = await context.new_page()

            await page.set_viewport_size({"width": 1920, "height": 1080})
            # print("浏览器窗口已设置为1920x1080")

            await self.execute_stealth_script(page)

            page.set_default_timeout(60000)
            page.set_default_navigation_timeout(60000)

            try:
                await self.capture_requests(page)
                await page.goto(user_profile_url, timeout=60000, wait_until='load')
                # print("页面加载完成，开始等待网络空闲...")
                await page.wait_for_timeout(3000)
                page_source = await page.content()
                init_data = re.search(r'script>window.__INITIAL_STATE__=(.*?)</script>', page_source).group(1).replace('undefined', 'null').replace('\n', ' ')
                # print(init_data)
                init_data = json.loads(init_data)
                # print('init_data:', init_data)
                notes = init_data['user']['notes'][0]

                await self.random_delay(2, 4)
                await self.simulate_mouse_movement(page)
                await self.random_delay(1, 2)
                await self.scroll_to_bottom(page)
                await page.wait_for_timeout(3000)

                REQUESTS_FILE.parent.mkdir(parents=True, exist_ok=True)
                with REQUESTS_FILE.open('w', encoding='utf-8') as f:
                    json.dump(self.captured_requests, f, ensure_ascii=False, indent=2)

                return notes, self.captured_requests

            finally:
                await context.close()
                await browser.close()


if __name__ == '__main__':
    user_url = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("XHS_USER_URL", "")).strip()
    if not user_url:
        raise SystemExit("请传入小红书用户主页链接，或设置环境变量 XHS_USER_URL")
    crawler = XhsPageNoteCrawler()
    requests = asyncio.run(crawler.crawl_user_notes(user_url))
    REQUESTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with REQUESTS_FILE.open('w', encoding='utf-8') as f:
        json.dump(requests, f, ensure_ascii=False, indent=2)
    print(f"结果已保存到 {REQUESTS_FILE}")


