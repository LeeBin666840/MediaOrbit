"""Offline checks for per-platform personal runners; no real crawls or accounts."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.base import AbstractCrawler, PlatformCapabilities
from social_media import standalone as cli


ROOT = Path(__file__).resolve().parents[1]


class FakeCrawler(AbstractCrawler):
    platform = "twitter"
    display_name = "Fixture"
    capabilities = PlatformCapabilities(modes=("search", "detail", "creator"), supports_comments=True, supports_sub_comments=True)

    def __init__(self):
        self.contexts = []
        self.results = []

    def run(self, ctx):
        self.contexts.append(ctx)
        result = self.results.pop(0) if self.results else 1
        if isinstance(result, BaseException):
            raise result
        return result


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        output = patch.object(cli, "OUTPUT_ROOT", self.root)
        output.start()
        self.addCleanup(output.stop)
        self.crawler = FakeCrawler()
        self.stdout, self.stderr = io.StringIO(), io.StringIO()

    def call(self, argv, defaults=None):
        with patch.object(cli, "load_crawler", return_value=self.crawler), redirect_stdout(self.stdout), redirect_stderr(self.stderr):
            return cli.main("twitter", defaults, argv)

    def report(self):
        files = list(self.root.rglob("cli_*.json")) or list(self.root.rglob("*_cli_*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    def test_empty_configuration_is_noop(self):
        self.assertEqual(self.call([], {"inputs": []}), 0)
        self.assertIn("未执行采集", self.stdout.getvalue())
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(self.crawler.contexts)

    def test_dry_run_has_no_browser_or_files(self):
        self.crawler.needs_browser = True
        with patch("core.indexing.get_browser", side_effect=AssertionError("browser started")):
            self.assertEqual(self.call(["AI", "--dry-run"]), 0)
        self.assertFalse(json.loads(self.stdout.getvalue())["executed"])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(self.crawler.contexts)

    def test_code_defaults_and_cli_override(self):
        defaults = {"inputs": ["old"], "max_items": 5, "include_comments": True, "options": {"max_comments": 9}}
        original = deepcopy(defaults)
        self.assertEqual(self.call(["new", "--max-items", "7", "--no-comments", "--options", "{}"] , defaults), 0)
        ctx = self.crawler.contexts[0]
        self.assertEqual((ctx.keyword, ctx.max_items, ctx.include_comments, ctx.options), ("new", 7, False, {}))
        self.assertEqual(defaults, original)
        self.assertEqual(self.report()["status"], "completed")

    def test_run_from_config(self):
        self.assertEqual(self.call([], {"inputs": ["AI"], "max_items": 3}), 0)
        self.assertEqual(self.crawler.contexts[0].max_items, 3)

    def test_input_file_overrides_defaults_and_deduplicates(self):
        source = self.root / "inputs.txt"
        source.write_text("\ufeffsecond\n\nfirst\nsecond\n", encoding="utf-8")
        self.assertEqual(self.call(["first", "--input-file", str(source)], {"inputs": ["ignored"]}), 0)
        self.assertEqual([ctx.keyword for ctx in self.crawler.contexts], ["first", "second"])

    def test_url_selects_mode_and_keeps_original_url(self):
        value = "https://x.com/example/status/12345678"
        self.assertEqual(self.call([value]), 0)
        self.assertEqual((self.crawler.contexts[0].mode, self.crawler.contexts[0].keyword), ("detail", value))

    def test_invalid_defaults_are_rejected_before_run(self):
        for config in ({"mode": "unknown"}, {"max_items": 0}, {"max_items": True},
                       {"include_comments": "false"}, {"login_type": "unknown"}):
            with self.subTest(config=config):
                self.assertEqual(self.call(["AI"], config), 2)
        self.assertFalse(self.crawler.contexts)

    def test_unknown_sensitive_options_are_rejected_without_value_in_error(self):
        for options in ({"cookies": "private-cookie"}, {"_xhs_private_urls": {}}, {"max_comments": -1}, {"unrecognized": 1}):
            self.assertEqual(self.call(["AI", "--options", json.dumps(options)]), 2)
        self.assertNotIn("private-cookie", self.stderr.getvalue())
        self.assertFalse(self.crawler.contexts)

    def test_subcomments_require_parent_and_support(self):
        self.assertEqual(self.call(["AI", "--sub-comments"]), 2)
        self.crawler.capabilities = PlatformCapabilities()
        self.assertEqual(self.call(["AI", "--comments"]), 2)

    def test_partial_failure_empty_and_failure_exit_codes(self):
        self.crawler.results = [1, RuntimeError("fixture offline"), 0]
        self.assertEqual(self.call(["first", "second", "third"]), 1)
        report = self.report()
        self.assertEqual(report["status"], "partial")
        self.assertEqual([row["status"] for row in report["items"]], ["completed", "failed", "empty"])
        self.assertEqual(len(self.crawler.contexts), 3)

    def test_zero_results_are_not_claimed_success(self):
        self.crawler.results = [0]
        self.assertEqual(self.call(["AI"]), 1)
        self.assertEqual(self.report()["status"], "empty")

    def test_interrupt_writes_cancelled_summary_and_does_not_continue(self):
        self.crawler.results = [KeyboardInterrupt()]
        self.assertEqual(self.call(["first", "second"]), 130)
        self.assertEqual(self.report()["status"], "cancelled")
        self.assertEqual(len(self.crawler.contexts), 1)
        with cli.platform_lock("twitter"):
            pass

    def test_duplicate_cli_is_blocked(self):
        with cli.platform_lock("twitter"):
            self.assertEqual(self.call(["AI"]), 2)
        self.assertFalse(self.crawler.contexts)

    def test_windows_safe_output_paths(self):
        self.assertEqual(self.call(["..", "CON", "../escape"]), 0)
        for ctx in self.crawler.contexts:
            self.assertTrue(Path(ctx.output_dir).resolve().is_relative_to(self.root / "twitter"))
        self.assertTrue(Path(self.crawler.contexts[1].output_dir).name.startswith("_"))

    def test_cookie_profile_browser_selection(self):
        self.crawler.platform = "tiktok"
        self.crawler.needs_browser = True
        self.crawler.capabilities = PlatformCapabilities(modes=("creator",), default_mode="creator", login_methods=("configured_cookie",), default_login_method="configured_cookie")
        browser = object()
        with patch("core.indexing.get_browser", return_value=browser) as get:
            self.assertEqual(self.call(["https://www.tiktok.com/@example"]), 0)
        get.assert_called_once_with("tiktok_cookie")
        self.assertIs(self.crawler.contexts[0].dp, browser)

    def test_xhs_signed_url_not_persisted_but_available_to_adapter(self):
        self.crawler.platform = "xhs"
        private = "https://www.xiaohongshu.com/explore/0123456789abcdef01234567?xsec_token=private-signature&xsec_source=pc"
        self.assertEqual(self.call([private]), 0)
        ctx = self.crawler.contexts[0]
        self.assertNotIn("private-signature", ctx.keyword)
        self.assertEqual(ctx.options["_xhs_private_urls"][ctx.keyword], private)
        for file in self.root.rglob("*"):
            if file.is_file() and file.suffix in {".log", ".json"}:
                self.assertNotIn("private-signature", file.read_text(encoding="utf-8"))

    def test_log_and_error_redaction(self):
        with patch.dict(os.environ, {"CLI_TEST_TOKEN": "secret-test-value"}):
            self.crawler.results = [RuntimeError("secret-test-value xsec_token=private-signature")]
            self.assertEqual(self.call(["AI"]), 1)
        for file in self.root.rglob("*"):
            if file.is_file() and file.suffix in {".log", ".json"}:
                text = file.read_text(encoding="utf-8")
                self.assertNotIn("secret-test-value", text)
                self.assertNotIn("private-signature", text)

    def test_weibo_option_validation(self):
        with self.assertRaises(ValueError):
            cli.validate_options("weibo", {"start_date": "2026-10-23", "end_date": "2026-10-01"})
        with self.assertRaises(ValueError):
            cli.validate_options("weibo", {"download_images": "false"})
        self.assertEqual(cli.validate_options("weibo", {"search_type": "popular"}), {"search_type": "popular"})

    def test_douyin_write_confirmation_cannot_be_set_in_config(self):
        self.crawler = cli.load_crawler("douyin")
        target = "https://www.douyin.com/video/1234567890123456789"
        self.assertEqual(self.call([target, "--mode", "like", "--dry-run"], {"confirm_write": True}), 2)
        self.assertEqual(self.call([target, "--mode", "like", "--confirm-write", "--dry-run"]), 0)
        self.assertEqual(self.call([target, target + "?q=2", "--mode", "like", "--confirm-write", "--dry-run"]), 2)

    def test_account_message_not_in_preview_or_summary(self):
        self.crawler.platform = "douyin"
        self.crawler.capabilities = PlatformCapabilities(modes=("comment",), default_mode="comment", login_methods=("browser_profile",), default_login_method="browser_profile")
        args = ["1234567890123456789", "--confirm-write", "--options", '{"action_text":"private-message"}']
        self.assertEqual(self.call(args), 0)
        self.assertEqual(self.crawler.contexts[0].options["action_text"], "private-message")
        self.assertNotIn("private-message", json.dumps(self.report()))

    def test_detail_modes_require_comments_before_browser(self):
        for folder in ("tiktok", "douyin"):
            self.crawler = cli.load_crawler(folder)
            self.assertEqual(self.call(["1234567890123456789", "--mode", "detail", "--login-type", "browser_profile", "--dry-run"]), 2)
            self.assertEqual(self.call(["1234567890123456789", "--mode", "detail", "--login-type", "browser_profile", "--comments", "--dry-run"]), 0)

    def test_tiktok_defaults_to_api_cookie_without_browser(self):
        self.crawler = cli.load_crawler('tiktok')
        with patch.object(self.crawler, 'run', return_value=4) as run, \
                patch('core.indexing.get_browser', side_effect=AssertionError('browser started')):
            self.assertEqual(self.call(['https://www.tiktok.com/@demo/video/7554413908346408200',
                                       '--mode', 'detail', '--comments']), 0)
        self.assertEqual(run.call_args.args[0].login_type, 'api_cookie')

    def test_tiktok_api_session_runs_without_browser_and_reports_partial(self):
        from social_media.tiktok.read_collector import TikTokPartialError
        self.crawler = cli.load_crawler('tiktok')
        with patch.object(self.crawler, 'run', side_effect=TikTokPartialError(2, '分页中断')):
            with patch('core.indexing.get_browser', side_effect=AssertionError('browser started')):
                self.assertEqual(self.call(['https://www.tiktok.com/@demo/video/7554413908346408200',
                                            '--mode', 'detail', '--comments', '--sub-comments',
                                            '--login-type', 'api_session']), 1)
        report = self.report()
        self.assertEqual(report['status'], 'partial')
        self.assertEqual(report['items'][0]['count'], 2)

    def test_tiktok_api_allows_creator_comments_but_browser_rejects_replies(self):
        self.crawler = cli.load_crawler('tiktok')
        self.assertEqual(self.call(['https://www.tiktok.com/@demo', '--mode', 'creator',
                                   '--comments', '--sub-comments', '--login-type', 'api_session', '--dry-run']), 0)
        self.assertEqual(self.call(['https://www.tiktok.com/@demo/video/7554413908346408200',
                                   '--mode', 'detail', '--comments', '--sub-comments',
                                   '--login-type', 'browser_profile', '--dry-run']), 2)


class EntrypointTests(unittest.TestCase):
    def test_standalone_entrypoints_work_from_their_own_directory(self):
        for folder, platform in cli.PLATFORMS.items():
            if folder == "instagram":
                # 用户已移除 INS run.py，继续直接使用 dp_ins.py。
                continue
            with self.subTest(folder=folder):
                result = subprocess.run([sys.executable, "-B", "run.py", "--list-modes"],
                                        cwd=ROOT / "social_media" / folder, capture_output=True,
                                        encoding="utf-8", timeout=30,
                                        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["platform"], platform)

    def test_module_entrypoint(self):
        result = subprocess.run([sys.executable, "-B", "-m", "social_media.twitter.run", "AI", "--dry-run"],
                                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=30,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)["executed"])

    def test_selected_entry_does_not_import_console_or_other_platforms(self):
        script = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
from social_media.standalone import main
assert main('twitter', argv=['AI', '--dry-run']) == 0
assert 'core.app' not in sys.modules
assert 'core.sources' not in sys.modules
assert 'social_media.tiktok.adapter' not in sys.modules
assert 'social_media.twitter.engine' not in sys.modules
"""
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run([sys.executable, "-B", "-c", script], cwd=folder, capture_output=True,
                                    encoding="utf-8", timeout=30, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
