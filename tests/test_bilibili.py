import unittest

from common.input_normalizer import normalize_platform_input
from common.platform_repository import normalize_public_url
from social_media.bilibili.engine import normalize_video
from social_media.bilibili.public_client import _cookie_dict


class BilibiliIntegrationTests(unittest.TestCase):
    def test_input_urls_select_the_expected_mode(self):
        cases = (
            ("search", "https://www.bilibili.com/video/BV1xx411c7mD", "detail", "BV1xx411c7mD"),
            ("search", "https://space.bilibili.com/2", "creator", "2"),
            ("search", "https://live.bilibili.com/1", "live", "1"),
            ("search", "分享链接 https://b23.tv/AbCd12", "detail", "https://b23.tv/AbCd12"),
            ("popular", "热门", "popular", "热门"),
        )
        for initial_mode, value, expected_mode, expected_value in cases:
            with self.subTest(value=value):
                mode, normalized, _ = normalize_platform_input(
                    "bilibili", initial_mode, value
                )
                self.assertEqual((mode, normalized), (expected_mode, expected_value))

    def test_search_record_is_normalized_for_the_repository(self):
        normalized = normalize_video({
            "aid": 123,
            "bvid": "BV1TEST",
            "title": '<em class="keyword">Python</em> 教程',
            "description": "公开简介",
            "author": "Example UP",
            "mid": 456,
            "play": 1000,
            "video_review": 20,
        })
        view = normalized["View"]
        self.assertEqual(view["title"], "Python 教程")
        self.assertEqual(view["bvid"], "BV1TEST")
        self.assertEqual(view["owner"]["mid"], "456")
        self.assertEqual(view["stat"]["view"], 1000)

    def test_cookie_header_parser_does_not_store_attributes(self):
        cookies = _cookie_dict("SESSDATA=abc123; bili_jct=csrf456; Path=/")
        self.assertEqual(cookies["SESSDATA"], "abc123")
        self.assertEqual(cookies["bili_jct"], "csrf456")
        self.assertNotIn("Path", cookies)

    def test_bilibili_media_urls_are_safe_for_web_preview(self):
        self.assertEqual(
            normalize_public_url("http://i1.hdslb.com/bfs/archive/demo.jpg", "bilibili"),
            "https://i1.hdslb.com/bfs/archive/demo.jpg",
        )
        self.assertEqual(
            normalize_public_url("//i0.hdslb.com/bfs/face/demo.jpg", "bilibili"),
            "https://i0.hdslb.com/bfs/face/demo.jpg",
        )


if __name__ == "__main__":
    unittest.main()
