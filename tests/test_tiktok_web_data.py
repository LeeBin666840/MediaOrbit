import json
import shutil
import unittest
from unittest.mock import patch, Mock
from urllib.parse import parse_qs, urlsplit

from social_media.tiktok.js_http import TikTokJSCommentClient
from social_media.tiktok.signing import generate_x_bogus, sign_url
from social_media.tiktok.web_data import (
    collect_video_comments,
    extract_profile_from_html,
    extract_video_id,
    normalize_post,
)


class TikTokWebDataTests(unittest.TestCase):
    def test_access_check_rejects_waf_login_and_challenge(self):
        from social_media.tiktok.browser_api import check_page_access, TikTokBrowserAPIError
        for field in ('wafShell', 'login', 'denied', 'challenge'):
            page = Mock()
            page.run_js.return_value = {field: True}
            with self.subTest(field=field), self.assertRaises(TikTokBrowserAPIError):
                check_page_access(page)
        page.run_js.return_value = {'wafShell': False, 'login': False}
        check_page_access(page)

    def test_comment_waf_does_not_write_fake_content_or_try_http(self):
        from social_media.tiktok.browser_api import TikTokBrowserAPIError
        page, repo = Mock(), Mock()
        page.run_js.return_value = {'wafShell': True}
        with patch('social_media.tiktok.web_data.time.sleep'), patch('social_media.tiktok.js_http.iter_comment_pages') as fallback:
            with self.assertRaisesRegex(TikTokBrowserAPIError, 'WAF'):
                collect_video_comments(page, '7554413908346408200', task_id='test', max_items=5, emit_log=Mock(), repository=repo)
        repo.upsert_content.assert_not_called()
        repo.upsert_comment.assert_not_called()
        fallback.assert_not_called()
        self.assertEqual(page.listen.stop.call_count, 2)

    def test_comment_missing_response_is_failure_but_confirmed_empty_is_valid(self):
        from social_media.tiktok.browser_api import TikTokBrowserAPIError
        for payload in ({}, {'comments': [], 'has_more': 0}, {'status_code': 7}):
            page, repo = Mock(), Mock()
            page.run_js.return_value = {}
            page.listen.wait.return_value.response.body = payload
            with patch('social_media.tiktok.web_data.time.sleep'), patch.dict('os.environ', {'TIKTOK_JS_HTTP_FALLBACK': '0'}):
                if 'comments' in payload:
                    self.assertEqual(collect_video_comments(page, '7554413908346408200', task_id='test', max_items=5, emit_log=Mock(), repository=repo), 0)
                else:
                    with self.assertRaises(TikTokBrowserAPIError):
                        collect_video_comments(page, '7554413908346408200', task_id='test', max_items=5, emit_log=Mock(), repository=repo)
            repo.upsert_content.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "TikTok JS signer requires Node.js")
    def test_external_javascript_signer_is_lazy_and_url_safe(self):
        query = "aid=1988&aweme_id=7680823393192529174&cursor=0&count=20"
        value = generate_x_bogus(query)
        self.assertEqual(len(value), 28)
        signed = sign_url("https://www.tiktok.com/api/comment/list/?" + query)
        values = parse_qs(urlsplit(signed).query)
        self.assertEqual(len(values["X-Bogus"][0]), 28)

    @unittest.skipUnless(shutil.which("node"), "TikTok JS signer requires Node.js")
    def test_js_http_client_uses_current_browser_identity(self):
        class Page:
            def cookies(self):
                return [
                    {"name": "msToken", "value": "token"},
                    {"name": "s_v_web_id", "value": "verify"},
                    {"name": "multi_sids", "value": "1234567890123456789%3Aabc"},
                ]

            def run_js(self, script):
                if "__tea_cache_tokens_" in script:
                    return json.dumps({
                        "web_id": "7777777777777777777",
                        "web_id_created_time": "1700000000",
                    })
                if "navigator.userAgent" in script:
                    return "Test Browser/1.0"
                if "navigator.language" in script:
                    return "en-US"
                if "navigator.platform" in script:
                    return "Win32"
                if "screen.width" in script:
                    return 1920
                if "screen.height" in script:
                    return 1080
                if "history.length" in script:
                    return 4
                return ""

        url = TikTokJSCommentClient(Page()).build_comment_url("7680823393192529174", "0")
        values = parse_qs(urlsplit(url).query)
        self.assertEqual(values["device_id"], ["7777777777777777777"])
        self.assertEqual(values["msToken"], ["token"])
        self.assertEqual(len(values["X-Bogus"][0]), 28)

    def test_extract_video_id_accepts_url_and_rejects_other_hosts_text(self):
        value = "https://www.tiktok.com/@demo/video/7680823393192529174?lang=en"
        self.assertEqual(extract_video_id(value), "7680823393192529174")
        self.assertEqual(extract_video_id("7680823393192529174"), "7680823393192529174")
        with self.assertRaises(ValueError):
            extract_video_id("https://www.tiktok.com/@demo")

    def test_profile_hydration_is_json_only_and_normalized(self):
        payload = {"__DEFAULT_SCOPE__": {"webapp.user-detail": {"userInfo": {
            "user": {"id": "1", "secUid": "sec-1", "uniqueId": "demo", "nickname": "Demo"},
            "stats": {"followerCount": 123, "videoCount": 8},
        }}}}
        source = '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">' + json.dumps(payload) + "</script>"
        user, stats = extract_profile_from_html(source)
        self.assertEqual(user["uniqueId"], "demo")
        self.assertEqual(stats["followerCount"], 123)
        self.assertEqual(extract_profile_from_html('<script id="SIGI_STATE">__import__("os")</script>'), ({}, {}))

    def test_normalize_post_maps_metrics_and_creator(self):
        content, creator = normalize_post({
            "id": "77", "desc": "hello", "createTime": 100,
            "author": {"id": "1", "secUid": "sec", "uniqueId": "demo", "nickname": "Demo"},
            "stats": {"playCount": 200, "diggCount": 20, "commentCount": 3},
            "video": {"cover": "https://cdn/cover.jpg"},
        }, task_id="task", keyword="https://www.tiktok.com/@demo")
        self.assertEqual(content["metrics"]["play_count"], 200)
        self.assertEqual(content["cover_url"], "https://cdn/cover.jpg")
        self.assertEqual(creator["profile_url"], "https://www.tiktok.com/@demo")

    def test_browser_comment_capture_writes_public_records(self):
        class Response:
            body = {"comments": [{
                "cid": "c1", "text": "nice", "diggCount": 4, "createTime": 99,
                "user": {"secUid": "u1", "nickname": "Alice"},
            }], "hasMore": 0}

        class Packet:
            response = Response()

        class Listener:
            def __init__(self): self.started = []
            def stop(self): pass
            def start(self, targets): self.started = targets
            def wait(self, timeout): return Packet()

        class Page:
            def __init__(self): self.listen = Listener(); self.opened = ""
            def get(self, target, **_kwargs): self.opened = target
            def run_js(self, _script): return None

        class Repository:
            def __init__(self): self.content = []; self.comments = []
            def upsert_content(self, row): self.content.append(row); return True
            def upsert_comment(self, row): self.comments.append(row); return True

        page, repo, logs = Page(), Repository(), []
        with patch("social_media.tiktok.web_data.time.sleep", return_value=None):
            count = collect_video_comments(
                page, "7680823393192529174", task_id="task", max_items=5,
                emit_log=lambda level, message: logs.append((level, message)), repository=repo,
            )
        self.assertEqual(count, 1)
        self.assertEqual(repo.comments[0]["creator_name"], "Alice")
        self.assertEqual(repo.comments[0]["content_remote_id"], "7680823393192529174")
        self.assertIn("/api/comment/list/", page.listen.started)


if __name__ == "__main__":
    unittest.main()
