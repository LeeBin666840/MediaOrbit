import unittest

from social_media.douyin.crawler import quality_description, select_best_video_source


class DouyinQualitySelectionTests(unittest.TestCase):
    def test_prefers_highest_resolution_variant_then_bitrate(self):
        video = {
            "bit_rate": [
                {"gear_name": "normal_720_0", "bit_rate": 2_800_000,
                 "play_addr": {"width": 1280, "height": 720, "url_list": ["http://cdn/720.mp4"]}},
                {"gear_name": "normal_1080_0", "bit_rate": 2_000_000,
                 "play_addr": {"width": 1920, "height": 1080, "url_list": ["https://cdn/1080-low.mp4"]}},
                {"gear_name": "normal_1080_1", "bit_rate": 3_500_000,
                 "play_addr": {"width": 1920, "height": 1080, "url_list": ["https://cdn/1080-high.mp4"]}},
            ]
        }
        url, quality = select_best_video_source(video)
        self.assertEqual(url, "https://cdn/1080-high.mp4")
        self.assertEqual(quality["height"], 1080)
        self.assertEqual(quality["bitrate"], 3_500_000)
        self.assertIn("1920x1080", quality_description(quality))

    def test_uses_gear_resolution_and_normalizes_https(self):
        url, quality = select_best_video_source({"bit_rate": [
            {"gear_name": "adapt_540p", "bit_rate": "600000", "play_addr": {"url_list": ["http://cdn/540.mp4"]}},
            {"gear_name": "adapt_1080p", "bit_rate": "1800000", "play_addr": {"url_list": ["http://cdn/1080.mp4"]}},
        ]})
        self.assertEqual(url, "https://cdn/1080.mp4")
        self.assertEqual(quality["height"], 1080)

    def test_compares_top_level_fallbacks_and_handles_bad_values(self):
        url, quality = select_best_video_source({
            "width": "bad", "height": None,
            "play_addr_h264": {"width": 1280, "height": 720, "url_list": ["https://cdn/h264.mp4"]},
            "play_addr_265": {"width": 1920, "height": 1080, "url_list": ["https://cdn/h265.mp4"]},
        })
        self.assertEqual(url, "https://cdn/h265.mp4")
        self.assertEqual(quality["codec"], "h265")
        self.assertEqual(select_best_video_source(None), ("", {}))


if __name__ == "__main__":
    unittest.main()
