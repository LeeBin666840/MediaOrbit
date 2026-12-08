import unittest

from social_media.tiktok.browser_api import (
    TikTokBrowserAPIError,
    get_post_page,
    page_has_signing_runtime,
)


class Page:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def run_js(self, script, *args):
        self.calls.append((script, args))
        if not args:
            return True
        return self.result


class TikTokBrowserAPITests(unittest.TestCase):
    def test_runtime_probe_requires_page_signer_and_patched_fetch(self):
        self.assertTrue(page_has_signing_runtime(Page(True)))

    def test_post_page_returns_current_page_json_without_exposing_signatures(self):
        page = Page({
            "ok": True, "httpStatus": 200,
            "data": {"status_code": 0, "itemList": [{"id": "1"}], "hasMore": True},
        })
        data = get_post_page(page, username="mrbeast", cursor="0", count=99)
        self.assertEqual(data["itemList"][0]["id"], "1")
        _, args = page.calls[-1]
        self.assertEqual(args, ("0", 35, "mrbeast"))

    def test_empty_body_fails_explicitly(self):
        page = Page({"ok": False, "reason": "empty_body", "httpStatus": 200})
        with self.assertRaisesRegex(TikTokBrowserAPIError, "empty_body"):
            get_post_page(page, username="demo")

    def test_nonzero_api_status_fails_explicitly(self):
        page = Page({"ok": True, "data": {"status_code": 10201}})
        with self.assertRaisesRegex(TikTokBrowserAPIError, "10201"):
            get_post_page(page, username="demo")


if __name__ == "__main__":
    unittest.main()
