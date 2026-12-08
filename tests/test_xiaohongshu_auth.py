import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.base import CrawlerContext
from core.base import TaskInfo
from core.indexing import BROWSER_DATA_DIR, BROWSER_DEBUG_PORT
from social_media.xiaohongshu import auth
from social_media.xiaohongshu.adapter import XhsCrawler


class XiaohongshuCookieLoginTests(unittest.TestCase):
    def test_cookie_mode_has_separate_browser_profile_and_port(self):
        self.assertNotEqual(BROWSER_DATA_DIR['xhs'], BROWSER_DATA_DIR['xhs_cookie'])
        self.assertNotEqual(BROWSER_DEBUG_PORT['xhs'], BROWSER_DEBUG_PORT['xhs_cookie'])
        self.assertIn('configured_cookie', XhsCrawler.capabilities.login_methods)

    def test_task_dispatch_uses_selected_browser_profile(self):
        from core import app as app_module

        for login_type, browser_key in (
            ('browser_profile', 'xhs'), ('configured_cookie', 'xhs_cookie'),
        ):
            with self.subTest(login_type=login_type):
                task = TaskInfo(
                    task_id='xhs-login-test', platform='xhs', keywords=['风景'],
                    mode='search', login_type=login_type, max_items=1,
                )
                crawler = Mock()
                crawler.requires_browser.return_value = True
                crawler.run.return_value = 1
                with (
                    patch.object(app_module, '_get_task', return_value=task),
                    patch.object(app_module, '_set_task'),
                    patch.object(app_module, 'get_crawler', return_value=crawler),
                    patch.object(app_module, 'get_browser', return_value=Mock()) as get_browser,
                    patch.object(app_module, 'emit_status'),
                    patch.object(app_module, 'emit_log'),
                ):
                    app_module.batch_runner(task.task_id)
                get_browser.assert_called_once_with(browser_key)

    def test_header_parses_equals_and_requires_session(self):
        self.assertEqual(
            auth.parse_cookie_header('Cookie: web_session=a=b; a1=123'),
            {'web_session': 'a=b', 'a1': '123'},
        )
        with self.assertRaisesRegex(ValueError, 'web_session'):
            auth.parse_cookie_header('a1=123')

    def test_environment_precedes_file_and_private_file_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cookie.txt'
            path.write_text('web_session=from-file; a1=1', encoding='utf-8')
            with patch.dict(os.environ, {'XHS_COOKIE': 'web_session=from-env', 'XHS_COOKIE_FILE': str(path)}):
                self.assertEqual(auth.load_configured_cookies()[0]['web_session'], 'from-env')
            with patch.dict(os.environ, {'XHS_COOKIE': '', 'XHS_COOKIE_FILE': str(path)}):
                self.assertEqual(auth.load_configured_cookies()[0]['web_session'], 'from-file')

    def test_missing_cookie_does_not_silently_use_browser_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.dict(os.environ, {'XHS_COOKIE': '', 'XHS_COOKIE_FILE': ''}),
                patch.object(auth, 'DEFAULT_COOKIE_FILE', Path(directory) / 'missing.txt'),
            ):
                with self.assertRaisesRegex(FileNotFoundError, 'XHS_COOKIE'):
                    auth.load_configured_cookies()

    @patch.object(auth, 'load_configured_cookies', return_value=({'web_session': 'secret', 'a1': 'a1-value'}, '测试文件'))
    def test_imports_cookies_for_xhs_only_without_logging_values(self, _load):
        page = Mock()
        emit_log = Mock()
        auth.apply_configured_cookies(page, emit_log)
        entries = page.browser.set.cookies.call_args.args[0]
        self.assertEqual(entries[0]['domain'], '.xiaohongshu.com')
        self.assertEqual(entries[0]['name'], 'web_session')
        self.assertNotIn('secret', str(emit_log.call_args_list))

    @patch.object(auth, 'load_configured_cookies', return_value=({'web_session': 'secret'}, '测试文件'))
    def test_browser_error_does_not_expose_cookie(self, _load):
        page = Mock()
        page.browser.set.cookies.side_effect = ValueError('failed: secret')
        with self.assertRaisesRegex(RuntimeError, '导入小红书 Cookie 失败') as caught:
            auth.apply_configured_cookies(page, Mock())
        self.assertNotIn('secret', str(caught.exception))

    def test_adapter_uses_selected_login_before_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            ctx = CrawlerContext(
                keyword='66abcdef1234567890abcdef', output_dir=directory,
                sink=None, emit_log=Mock(), max_items=1, task_id='cookie-test',
                dp=Mock(), mode='detail', login_type='configured_cookie',
            )
            with (
                patch.object(auth, 'apply_configured_cookies') as apply,
                patch('social_media.xiaohongshu.collector.XhsBrowserCollector') as collector,
            ):
                collector.return_value.collect_detail.return_value = 1
                self.assertEqual(XhsCrawler().run(ctx), 1)
                apply.assert_called_once_with(ctx.dp, ctx.emit_log)

    def test_creator_mode_downloads_wallpapers_not_only_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            original_url = 'https://www.xiaohongshu.com/user/profile/5df457650000000001004396?xsec_token=private'
            public_url = original_url.split('?')[0]
            ctx = CrawlerContext(
                keyword=public_url,
                output_dir=directory, sink=None, emit_log=Mock(), max_items=3,
                task_id='creator-image-test', dp=Mock(), mode='creator',
                login_type='browser_profile',
                options={'_xhs_private_urls': {public_url: original_url}},
            )

            def collect_creator(_url, *, max_items, on_note):
                self.assertEqual(_url, original_url)
                on_note({'note_id': 'note-1', 'xsec_token': 'private'})
                return 1

            with (
                patch('social_media.xiaohongshu.collector.XhsBrowserCollector') as collector,
                patch('social_media.xiaohongshu.crawler.download_note_images', return_value=2) as download,
                patch('social_media.xiaohongshu.adapter.index_files') as index,
            ):
                collector.return_value.collect_creator.side_effect = collect_creator
                self.assertEqual(XhsCrawler().run(ctx), 2)
                self.assertEqual(download.call_args.kwargs['source'], 'pc_user')
                index.assert_called_once()


class XiaohongshuLinkPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_creator_token_is_kept_only_for_running_task(self):
        import core.app as app_module

        url = 'https://www.xiaohongshu.com/user/profile/5df457650000000001004396?xsec_token=private&xsec_source=pc_search'
        request = app_module.ScrapeRequest(
            platform='xhs', mode='creator', login_type='browser_profile', inputs=[url],
        )
        with (
            patch.object(app_module, '_set_task') as save,
            patch.object(app_module.PLATFORM_EXECUTOR, 'submit'),
        ):
            result = await app_module.start_task(request)
        task = save.call_args.args[0]
        try:
            self.assertNotIn('private', str(task.to_dict()))
            self.assertEqual(
                app_module.EPHEMERAL_TASK_OPTIONS[result['task_id']]['_xhs_private_urls'][task.keywords[0]],
                url,
            )
        finally:
            app_module._drop_ephemeral_options(result['task_id'])


if __name__ == '__main__':
    unittest.main()
