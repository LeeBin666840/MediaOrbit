import unittest
from unittest.mock import AsyncMock

from core.app import _validate_weibo_options
from common.input_normalizer import normalize_platform_input
from social_media.weibo.client import WeiboClient
from social_media.weibo.repository import (
    extract_weibo_media,
    normalize_weibo_note,
    parse_weibo_timestamp,
)


class WeiboNormalizationTests(unittest.TestCase):
    def test_mobile_urls_select_detail_and_creator_modes(self):
        self.assertEqual(
            normalize_platform_input("weibo", "search", "https://m.weibo.cn/detail/123456")[:2],
            ("detail", "123456"),
        )
        self.assertEqual(
            normalize_platform_input("weibo", "search", "https://m.weibo.cn/u/987654")[:2],
            ("creator", "987654"),
        )

    def test_timestamp_and_repost_metadata_are_normalized(self):
        payload = {
            "id": "123",
            "bid": "AbCdE",
            "created_at": "Thu Sep 17 12:30:00 +0800 2026",
            "text": '<a href="/n/Test">@Test</a> #发布会# 正文',
            "source": "<a>iPhone客户端</a>",
            "user": {"id": 9, "screen_name": "作者"},
            "retweeted_status": {"id": "88", "text": "源微博", "user": {"id": 7, "screen_name": "源作者"}},
        }
        record = normalize_weibo_note(payload)
        self.assertGreater(parse_weibo_timestamp(payload["created_at"]), 0)
        self.assertEqual(record["content_type"], "repost")
        self.assertEqual(record["retweet_id"], "88")
        self.assertEqual(record["topics"], ["发布会"])
        self.assertEqual(record["mentions"], ["Test"])
        self.assertEqual(record["source_device"], "iPhone客户端")

    def test_images_multiple_videos_and_live_photos_are_extracted(self):
        assets = extract_weibo_media({
            "id": "123",
            "pics": [
                {"type": "image", "large": {"url": "https://img/1.jpg"}},
                {"type": "video", "videoSrc": "https://video/1.mp4"},
                {"type": "livephoto", "large": {"url": "https://img/2.jpg"}, "videoSrc": "https://video/2.mov"},
            ],
        })
        self.assertEqual(
            [asset["media_type"] for asset in assets],
            ["image", "video", "image", "live_photo"],
        )
        self.assertEqual(len({asset["remote_id"] for asset in assets}), 4)

    def test_weibo_task_options_validate_dates_and_types(self):
        normalized = _validate_weibo_options({
            "search_type": "real_time",
            "start_date": "2026-09-01",
            "end_date": "2026-09-18",
            "only_original": True,
            "download_images": False,
            "download_videos": True,
            "include_retweet_media": True,
        })
        self.assertEqual(normalized["search_type"], "real_time")
        with self.assertRaisesRegex(ValueError, "开始日期不能晚于结束日期"):
            _validate_weibo_options({"start_date": "2026-09-18", "end_date": "2026-09-01"})


class WeiboPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_creator_pagination_stops_when_callback_requests_it(self):
        client = WeiboClient(headers={}, playwright_page=None, cookie_dict={})
        client.get_notes_by_creator = AsyncMock(return_value={
            "cards": [{"card_type": 9, "mblog": {"id": "1"}}],
            "cardlistInfo": {"since_id": "next", "total": 100},
        })
        callback = AsyncMock(return_value=False)
        rows = await client.get_all_notes_by_creator_id(
            "42", "container", crawl_interval=0, callback=callback,
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(client.get_notes_by_creator.await_count, 1)
        self.assertEqual(callback.await_count, 1)


if __name__ == "__main__":
    unittest.main()
