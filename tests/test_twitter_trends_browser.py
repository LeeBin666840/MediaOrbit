"""Real browser/local mock backend: refresh, filter, exports and error recovery."""
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright

from core.app import STATIC_DIR, page_twitter_trends, app as real_app
from common.paths import OUTPUT_ROOT
from core.twitter_trends import create_router
from social_media.twitter.trends import TrendsService
from tests.test_twitter_trends import payload, row, REGIONS, place_payload
from social_media.twitter.trend_regions import PRIORITY_REGIONS, region_options


class TrendsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.client = Mock()
        cls.client.trends.return_value = payload([row('Ocean', '1'), row('Cinema', '2', count=0), row('Sponsored', '', True)], terminate=True)
        cls.client.available_regions.return_value = REGIONS
        cls.client.place_trends.side_effect = lambda w:place_payload(w, '日本の話題' if w==23424856 else 'US topic')
        cls.service = TrendsService(Path(cls.temp.name), lambda:cls.client)
        app = FastAPI(); router, _ = create_router(cls.service); app.include_router(router)
        app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')
        app.get('/twitter/trends')(page_twitter_trends)
        cls.sock = socket.socket(); cls.sock.bind(('127.0.0.1', 0))
        cls.port = cls.sock.getsockname()[1]
        cls.server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
        cls.thread = threading.Thread(target=lambda:cls.server.run(sockets=[cls.sock]), daemon=True)
        cls.thread.start()
        deadline = time.monotonic() + 5
        while not cls.server.started and time.monotonic() < deadline: time.sleep(.01)
        if not cls.server.started: raise RuntimeError('Local browser test server did not start')
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True, executable_path=cls.playwright.chromium.executable_path)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close(); cls.playwright.stop()
        cls.server.should_exit = True; cls.thread.join(timeout=5)
        cls.sock.close(); cls.temp.cleanup()

    def test_refresh_search_category_exports_and_old_snapshot(self):
        page = self.browser.new_page(viewport={'width':1440, 'height':1000})
        errors = []; page.on('pageerror', lambda error:errors.append(str(error)))
        page.route('**/*', lambda route:route.continue_() if route.request.url.startswith(f'http://127.0.0.1:{self.port}/') else route.abort())
        page.goto(f'http://127.0.0.1:{self.port}/twitter/trends')
        page.locator('#trendsEmpty').wait_for(state='visible')
        self.assertEqual(self.client.trends.call_count, 0)
        priority = page.locator('#trendsRegion optgroup').first
        self.assertEqual(priority.locator('option').count(), 20)
        self.assertEqual(priority.locator('option').first.inner_text().split(' · ')[0], 'IN 印度')
        self.assertIn('优先级 #11', page.locator('#trendsRegion option[value="JP"]').inner_text())
        self.assertIn('中国台湾', page.locator('#trendsRegion option[value="TW"]').inner_text())
        self.assertTrue(page.locator('#trendsRegion option[value="TW"]').evaluate('option => option.disabled'))
        self.assertEqual(page.locator('#trendsRegion').input_value(), 'JP')
        page.locator('#trendsRegion').select_option('')
        page.locator('#trendsRefresh').click()
        page.wait_for_function("document.getElementById('trendsCount').textContent === '2'")
        self.assertEqual(page.locator('#trendsRows tr').count(), 2)
        self.assertEqual(page.locator('#trendsPromotedRows article').count(), 1)
        self.assertIn('未返回', page.locator('#trendsRows tr').first.inner_text())
        self.assertIn('地区未独立核实', page.locator('#trendsRegionDisplay').inner_text())
        page.locator('#trendsSearch').fill('related')
        self.assertEqual(page.locator('#trendsRows tr').count(), 2)
        page.locator('#trendsSearch').fill('Cinema')
        self.assertEqual(page.locator('#trendsRows tr').count(), 1)
        self.assertEqual(page.locator('#trendsRows tr td').first.inner_text(), '2')
        page.locator('#trendsSearch').fill('absent')
        self.assertTrue(page.locator('#trendsNoMatch').is_visible())
        page.locator('#trendsSearch').fill('')
        page.locator('#trendsCategory').select_option('Sports · Trending')
        self.assertEqual(page.locator('#trendsRows tr').count(), 2)
        for fmt in ('Csv', 'Json'):
            with page.expect_download() as downloaded: page.locator('#trends'+fmt).click()
            download = downloaded.value
            self.assertTrue(download.suggested_filename.endswith('.'+fmt.lower()))
            if fmt == 'Json':
                data = json.loads(Path(download.path()).read_text(encoding='utf-8'))
                self.assertNotIn('raw_pages', data)
        qa = OUTPUT_ROOT/'qa'; qa.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(qa/'twitter-trends-desktop.png'), full_page=True)
        page.set_viewport_size({'width':390, 'height':844})
        self.assertFalse(page.evaluate('document.documentElement.scrollWidth > window.innerWidth + 1'))
        page.locator('#trendsPromotedRows').scroll_into_view_if_needed()
        self.assertTrue(page.locator('#trendsPromotedRows').is_visible())
        page.evaluate('window.scrollTo(0, 0)')
        page.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        page.screenshot(path=str(qa/'twitter-trends-mobile.png'), full_page=True)
        self.service._last_request = 0
        self.client.trends.side_effect = RuntimeError('SECRET')
        page.locator('#trendsRefresh').click()
        page.locator('#trendsError').wait_for(state='visible')
        self.assertIn('保留上次快照', page.locator('#trendsStatus').inner_text())
        self.assertNotIn('SECRET', page.locator('#trendsError').inner_text())
        self.assertEqual(page.locator('#trendsRows tr').count(), 2)
        self.assertFalse(page.locator('#trendsRefresh').is_disabled())
        page.reload()
        page.wait_for_function("document.getElementById('trendsStatus').textContent.includes('上次快照')")
        self.assertEqual(self.client.trends.call_count, 2)
        # Switching countries must fetch explicit WOEIDs, never reuse the old
        # account snapshot or change an account setting.
        page.locator('#trendsRegion').select_option('JP')
        page.wait_for_function("!document.getElementById('trendsRefresh').disabled && !document.getElementById('trendsEmpty').hidden")
        self.assertEqual(page.locator('#trendsRows tr:visible').count(), 0)
        page.locator('#trendsRefresh').click()
        page.wait_for_function("document.getElementById('trendsRegionDisplay').textContent.includes('23424856')")
        self.assertIn('日本の話題', page.locator('#trendsRows').inner_text())
        self.assertIn('响应位置已核对', page.locator('#trendsRegionDisplay').inner_text())
        page.locator('#trendsRegion').select_option('US')
        page.wait_for_function("!document.getElementById('trendsRefresh').disabled && !document.getElementById('trendsEmpty').hidden")
        self.assertEqual(page.locator('#trendsRows tr:visible').count(), 0)
        page.locator('#trendsRefresh').click()
        page.wait_for_function("document.getElementById('trendsRegionDisplay').textContent.includes('23424977')")
        self.assertIn('US topic', page.locator('#trendsRows').inner_text())
        self.assertNotIn('日本の話題', page.locator('#trendsRows').inner_text())
        self.assertEqual([call.args[0] for call in self.client.place_trends.call_args_list], [23424856, 23424977])
        page.reload()
        page.wait_for_function("document.getElementById('trendsStatus').textContent.includes('上次快照')")
        self.assertEqual(page.locator('#trendsRegion').input_value(), 'US')
        self.assertEqual(self.client.place_trends.call_count, 2)
        # An unsupported URL preference must not label the fallback as TW.
        page.goto(f'http://127.0.0.1:{self.port}/twitter/trends?country=TW')
        page.locator('#trendsError').wait_for(state='visible')
        self.assertIn('当前不受 X 地区接口支持', page.locator('#trendsError').inner_text())
        self.assertEqual(page.locator('#trendsRegion').input_value(), 'JP')
        self.assertIn('23424856', page.locator('#trendsRegionDisplay').inner_text())
        self.assertEqual(self.client.place_trends.call_count, 2)
        self.assertFalse(errors, errors)
        page.close()

    def test_real_app_navigation_and_private_outputs(self):
        from fastapi.testclient import TestClient
        with TestClient(real_app) as http:
            for url in ['/', '/twitter', '/twitter/trends']:
                response = http.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn('href="/twitter/trends"', response.text)
            self.assertEqual(http.get('/outputs/.browser_data/twitter/trends/cookie.txt').status_code, 404)
            self.assertEqual(http.get('/outputs/state/twitter_trends/test.json').status_code, 404)

    def test_priority_defaults_to_india_with_tw_disabled(self):
        page = self.browser.new_page(viewport={'width':1100, 'height':850})
        available = [{'code':code, 'name':name, 'woeid':100+index} for index,(code,name) in enumerate(PRIORITY_REGIONS) if code!='TW']
        page.route('**/*', lambda route:route.continue_() if route.request.url.startswith(f'http://127.0.0.1:{self.port}/') else route.abort())
        page.route('**/api/twitter/trends/regions', lambda route:route.fulfill(json={'regions':region_options(available)}))
        page.goto(f'http://127.0.0.1:{self.port}/twitter/trends')
        page.wait_for_function("!document.getElementById('trendsRefresh').disabled")
        self.assertEqual(page.locator('#trendsRegion').input_value(), 'IN')
        self.assertIn('20 个业务地区已配置，X 当前提供 19 个', page.locator('#trendsRegionAvailability').inner_text())
        self.assertTrue(page.locator('#trendsRegion option[value="TW"]').evaluate('option => option.disabled'))
        self.assertEqual(page.locator('#trendsRegion optgroup').first.locator('option').all_text_contents(),
                         [f'{code} {name} · 优先级 #{index}'+(' · 暂不支持' if code=='TW' else '') for index,(code,name) in enumerate(PRIORITY_REGIONS,1)])
        qa = OUTPUT_ROOT/'qa'; qa.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(qa/'twitter-priority-regions.png'), full_page=True)
        page.close()


if __name__ == '__main__': unittest.main()
