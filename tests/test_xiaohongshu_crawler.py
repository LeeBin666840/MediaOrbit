import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from social_media.xiaohongshu import crawler


class FakePage:
    def __init__(self, packets=(), challenge=False):
        self.challenge = challenge
        self.html = ''
        self.listen = Mock()
        self.listen.wait.side_effect = list(packets)
        self.get = Mock()
        self.run_js = Mock()

    def ele(self, selector, timeout=0):
        return self.challenge if selector in ('text:验证码', 'text:安全验证') else None


class XiaohongshuCrawlerTests(unittest.TestCase):
    @patch.object(crawler.time, 'sleep')
    def test_manual_verification_restarts_listener_before_reload(self, sleep):
        page = FakePage([SimpleNamespace(response=SimpleNamespace(body={'data': {'items': []}}))], challenge=True)
        sleep.side_effect = lambda _: setattr(page, 'challenge', False)
        log = Mock()

        result = crawler.run_xiaohongshu_scraper(page, '风景 壁纸', '.', log)

        self.assertEqual(result, 0)
        self.assertEqual(page.listen.start.call_count, 2)
        self.assertEqual(page.listen.start.call_args.args[0], 'search/notes')
        self.assertEqual(page.get.call_count, 2)
        self.assertIn('keyword=%E9%A3%8E%E6%99%AF+%E5%A3%81%E7%BA%B8', page.get.call_args.args[0])
        self.assertFalse(any('注入' in str(call) for call in log.call_args_list))

    @patch.object(crawler.time, 'sleep')
    def test_verification_timeout_is_not_success(self, _sleep):
        page = FakePage(challenge=True)
        with self.assertRaisesRegex(TimeoutError, '手动验证'):
            crawler._wait_for_manual_verification(page, Mock(), timeout=0)

    @patch.object(crawler.time, 'sleep')
    def test_missing_search_response_fails_explicitly(self, _sleep):
        page = FakePage([False, False])
        with self.assertRaisesRegex(RuntimeError, '没有可用笔记链接'):
            crawler.run_xiaohongshu_scraper(page, '风景壁纸', '.', Mock())

    @patch.object(crawler.time, 'sleep')
    @patch.object(crawler.Setting, 'get', return_value=None)
    @patch.object(crawler.requests, 'get')
    def test_search_uses_rendered_note_links_when_no_api_packet(self, request, _setting, _sleep):
        request.return_value = SimpleNamespace(status_code=200, content=b'\xff\xd8\xffwallpaper')
        page = FakePage([False])
        page.html = (
            '<section><a href="/search_result/66abcdef1234567890abcdef?'
            'xsec_token=token%2Bwith%3D&amp;xsec_source=pc_search">风景壁纸</a></section>'
        )
        tab = Mock()
        tab.ele.return_value = None
        tab.html = '<script>{"traceId":"image123"}</script>'
        page.new_tab = Mock(return_value=tab)

        with tempfile.TemporaryDirectory() as directory:
            result = crawler.run_xiaohongshu_scraper(page, '风景壁纸', directory, Mock(), max_images=1)
            self.assertEqual(len(list(Path(directory).glob('*.jpg'))), 1)

        self.assertEqual(result, 1)
        self.assertIn('xsec_token=token%2Bwith%3D', page.new_tab.call_args.args[0])

    @patch.object(crawler.time, 'sleep')
    def test_search_login_gate_is_not_reported_as_empty_results(self, _sleep):
        page = FakePage([False, False])
        page.html = '<div>登录后查看搜索结果</div>'
        with self.assertRaisesRegex(RuntimeError, '搜索结果要求登录'):
            crawler.run_xiaohongshu_scraper(page, '风景壁纸', '.', Mock())

    @patch.object(crawler.time, 'sleep')
    @patch.object(crawler.Setting, 'get', return_value=None)
    @patch.object(crawler.requests, 'get')
    def test_search_uses_browser_tab_trace_id_and_keeps_smaller_images(self, request, _setting, _sleep):
        request.return_value = SimpleNamespace(status_code=200, content=b'\xff\xd8\xfftiny-image')
        packet = SimpleNamespace(response=SimpleNamespace(body={
            'data': {'items': [{'model_type': 'note', 'id': 'abc123', 'xsec_token': 'token+/='}]},
        }))
        page = FakePage([packet])
        tab = Mock()
        tab.ele.return_value = None
        tab.html = '<meta name="og:title" content="风景壁纸"><script>{"traceId":"image123"}</script>'
        page.new_tab = Mock(return_value=tab)

        with tempfile.TemporaryDirectory() as directory:
            result = crawler.run_xiaohongshu_scraper(page, '风景壁纸', directory, Mock(), max_images=1)
            files = list(Path(directory).glob('*.jpg'))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].read_bytes(), b'\xff\xd8\xfftiny-image')

        self.assertEqual(result, 1)
        self.assertIn('xsec_token=token%2B%2F%3D', page.new_tab.call_args.args[0])
        self.assertEqual(request.call_args.args[0], 'https://ci.xiaohongshu.com/image123')
        tab.close.assert_called_once()

    def test_trace_ids_deduplicate_like_original_homepage_script(self):
        self.assertEqual(crawler.extract_trace_ids('''{"traceId":"abc"}{"fileId":"def"}{"traceId":"abc"}'''), ['abc', 'def'])

    def test_dom_fallback_rejects_redirected_non_search_page(self):
        page = FakePage()
        page.url = 'https://www.xiaohongshu.com/user/profile/66abcdef1234567890abcdef'
        page.html = '<a href="/search_result/66abcdef1234567890abcdef?xsec_token=private">note</a>'
        self.assertEqual(crawler.visible_search_items(page), [])

    @patch.object(crawler.Setting, 'get', return_value=None)
    @patch.object(crawler.requests, 'get')
    def test_ci_image_falls_back_to_og_url(self, request, _setting):
        request.side_effect = [
            SimpleNamespace(status_code=403, content=b''),
            SimpleNamespace(status_code=200, content=b'\x89PNG\r\n\x1a\nsmall-image'),
        ]
        with tempfile.TemporaryDirectory() as directory:
            target = str(Path(directory) / 'wallpaper')
            self.assertTrue(crawler.download_image(
                ['https://ci.xiaohongshu.com/abc', 'https://example.com/og.png'],
                target, Mock(),
            ))
            self.assertTrue(Path(target + '.png').is_file())


if __name__ == '__main__':
    unittest.main()
