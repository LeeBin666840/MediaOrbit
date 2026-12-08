import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.base import CrawlerContext, TaskInfo
from core.indexing import BROWSER_DATA_DIR, BROWSER_DEBUG_PORT
from social_media.tiktok import auth
from social_media.tiktok.adapter import TiktokCrawler
from social_media.tiktok.crawler import visible_video_links


VALID = (
    "sessionid=login-secret; sessionid_ss=login-secret; sid_tt=sid-secret; "
    "multi_sids=uid%3Asid; msToken=old-ms; msToken=new-ms; ttwid=device-secret; "
    "fbm_123=facebook-secret; tiktok_webapp_theme=dark; _waftokenid=stale"
)


class TiktokCookieLoginTests(unittest.TestCase):
    def test_api_preserves_request_context_but_still_filters_foreign_domains(self):
        raw = VALID + '; s_v_web_id=fp; custom_context=keep'
        self.assertNotIn('custom_context', auth.parse_cookie_input(raw))
        self.assertEqual(auth.parse_cookie_input(raw, preserve_all=True)['custom_context'], 'keep')
        entries = [{'name': k.strip(), 'value': v, 'domain': '.tiktok.com'}
                   for k, v in (field.strip().split('=', 1) for field in raw.split(';'))]
        entries.append({'name': 'foreign_session', 'value': 'secret', 'domain': '.other.test'})
        result = auth.parse_cookie_input(json.dumps(entries), preserve_all=True)
        self.assertNotIn('foreign_session', result)
        self.assertEqual(result['s_v_web_id'], 'fp')

    def test_json_map_matches_header_and_filters_unneeded_fields(self):
        data = dict(field.strip().split("=", 1) for field in VALID.split(";"))
        self.assertEqual(
            auth.parse_cookie_input("\ufeff" + json.dumps(data, indent=2)),
            auth.parse_cookie_header(VALID),
        )
        self.assertEqual(auth.parse_cookie_input("Cookie: " + VALID), auth.parse_cookie_header(VALID))

    def test_json_browser_array_filters_other_domains_and_uses_last_value(self):
        entries = [
            {"name": name, "value": value, "domain": ".tiktok.com"}
            for name, value in auth.parse_cookie_header(VALID).items()
        ]
        entries.extend([
            {"name": "msToken", "value": "latest", "domain": "www.tiktok.com"},
            {"name": "sessionid", "value": "foreign", "domain": "eviltiktok.com"},
            {"name": "sessionid", "value": "foreign", "domain": "tiktok.com.evil.test"},
        ])
        cookies = auth.parse_cookie_input(json.dumps(entries))
        self.assertEqual(cookies["msToken"], "latest")
        self.assertEqual(cookies["sessionid"], "login-secret")

    def test_bad_json_does_not_expose_cookie_values(self):
        for raw in (
            '{"sessionid": "private-secret",',
            json.dumps({"sessionid": {"secret": "private-secret"}}),
            json.dumps({"sessionid": "private-secret\nother=x"}),
            json.dumps({"sessionid": "private-secret; other=x"}),
            json.dumps(["private-secret"]),
            json.dumps([{"name": "sessionid", "value": "private-secret", "domain": 5}]),
        ):
            with self.subTest(raw_type=raw[:1]):
                with self.assertRaises(ValueError) as error:
                    auth.parse_cookie_input(raw)
                self.assertNotIn("private-secret", str(error.exception))

    def test_json_still_requires_login_and_device_fields(self):
        with self.assertRaisesRegex(ValueError, "登录态"):
            auth.parse_cookie_input(json.dumps({"msToken": "x", "ttwid": "y"}))
        with self.assertRaisesRegex(ValueError, "ttwid"):
            auth.parse_cookie_input(json.dumps({"sessionid": "x"}))
        with self.assertRaisesRegex(ValueError, "单行"):
            auth.parse_cookie_input("sessionid=x;\nmsToken=y; ttwid=z")

    def test_json_file_load_and_import_preserve_source(self):
        data = dict(field.strip().split("=", 1) for field in VALID.split(";"))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "cookie.json"
            target = Path(directory) / "cookie.txt"
            original = json.dumps(data, indent=2)
            source.write_text(original, encoding="utf-8")
            with patch.dict(os.environ, {"TIKTOK_COOKIE": "", "TIKTOK_COOKIE_FILE": str(source)}):
                cookies, origin = auth.load_configured_cookies()
            self.assertEqual(cookies, auth.parse_cookie_header(VALID))
            self.assertEqual(origin, str(source))
            auth.import_cookie_file(source, target)
            self.assertEqual(source.read_text(encoding="utf-8"), original)
            self.assertEqual(auth.parse_cookie_header(target.read_text(encoding="utf-8")), cookies)

    def test_environment_json_takes_precedence_over_file(self):
        data = {"sessionid": "login", "msToken": "token", "ttwid": "device"}
        with patch.dict(os.environ, {"TIKTOK_COOKIE": json.dumps(data), "TIKTOK_COOKIE_FILE": "missing.json"}):
            cookies, origin = auth.load_configured_cookies()
        self.assertEqual(cookies, data)
        self.assertEqual(origin, "TIKTOK_COOKIE 环境变量")

    def test_homepage_links_are_limited_to_requested_creator(self):
        page = Mock()
        page.run_js.return_value = [
            "https://www.tiktok.com/@other/video/1",
            "https://www.tiktok.com/@mrbeast/video/2",
            "https://www.tiktok.com/@MRBEAST/video/3",
        ]
        self.assertEqual(
            visible_video_links(page, "mrbeast"),
            [
                "https://www.tiktok.com/@mrbeast/video/2",
                "https://www.tiktok.com/@MRBEAST/video/3",
            ],
        )

    def test_cookie_mode_has_separate_browser_profile_and_port(self):
        self.assertNotEqual(BROWSER_DATA_DIR["tiktok"], BROWSER_DATA_DIR["tiktok_cookie"])
        self.assertNotEqual(BROWSER_DEBUG_PORT["tiktok"], BROWSER_DEBUG_PORT["tiktok_cookie"])
        self.assertIn("configured_cookie", TiktokCrawler.capabilities.login_methods)
        self.assertEqual(TiktokCrawler.capabilities.default_login_method, "api_cookie")

    def test_parser_keeps_only_allowlist_and_uses_last_duplicate(self):
        cookies = auth.parse_cookie_header(VALID)
        self.assertEqual(cookies["msToken"], "new-ms")
        self.assertNotIn("fbm_123", cookies)
        self.assertNotIn("tiktok_webapp_theme", cookies)
        self.assertNotIn("_waftokenid", cookies)

    def test_parser_requires_login_and_device_fields(self):
        with self.assertRaisesRegex(ValueError, "登录态"):
            auth.parse_cookie_header("msToken=x; ttwid=y")
        with self.assertRaisesRegex(ValueError, "ttwid"):
            auth.parse_cookie_header("sessionid=x")

    def test_import_writes_only_sanitized_cookie(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.txt"
            target = Path(directory) / "cookie.txt"
            source.write_text(VALID, encoding="utf-8")
            auth.import_cookie_file(source, target)
            saved = target.read_text(encoding="utf-8")
            self.assertIn("sessionid=", saved)
            self.assertNotIn("facebook-secret", saved)
            self.assertNotIn("_waftokenid", saved)

    @patch.object(auth, "load_configured_cookies", return_value=(
        {"sessionid": "secret", "msToken": "ms", "ttwid": "device"}, "测试文件"
    ))
    def test_apply_clears_old_state_and_does_not_log_values(self, _load):
        page = Mock()
        emit_log = Mock()
        auth.apply_configured_cookies(page, emit_log)
        page.browser.set.cookies.clear.assert_called_once_with()
        entries = page.browser.set.cookies.call_args.args[0]
        self.assertEqual({entry["domain"] for entry in entries}, {".tiktok.com"})
        self.assertNotIn("secret", str(emit_log.call_args_list))

    def test_task_dispatch_uses_cookie_browser(self):
        from core import app as app_module

        task = TaskInfo(
            task_id="tiktok-cookie-test", platform="tiktok",
            keywords=["https://www.tiktok.com/@mrbeast"], mode="creator",
            login_type="configured_cookie", max_items=1,
        )
        crawler = Mock()
        crawler.requires_browser.return_value = True
        crawler.run.return_value = 1
        with (
            patch.object(app_module, "_get_task", return_value=task),
            patch.object(app_module, "_set_task"),
            patch.object(app_module, "get_crawler", return_value=crawler),
            patch.object(app_module, "get_browser", return_value=Mock()) as get_browser,
            patch.object(app_module, "emit_status"),
            patch.object(app_module, "emit_log"),
        ):
            app_module.batch_runner(task.task_id)
        get_browser.assert_called_once_with("tiktok_cookie")

    def test_adapter_imports_cookie_before_creator_collection(self):
        ctx = CrawlerContext(
            keyword="https://www.tiktok.com/@mrbeast", output_dir="unused",
            sink=None, emit_log=Mock(), max_items=1, task_id="cookie-test",
            dp=Mock(), mode="creator", login_type="configured_cookie",
        )
        with (
            patch.object(auth, "apply_configured_cookies") as apply,
            patch("social_media.tiktok.crawler.run_tiktok_scraper", return_value=0),
            patch("social_media.tiktok.adapter.index_files"),
        ):
            TiktokCrawler().run(ctx)
        apply.assert_called_once_with(ctx.dp, ctx.emit_log)


if __name__ == "__main__":
    unittest.main()
