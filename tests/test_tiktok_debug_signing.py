import unittest

from social_media.tiktok.signing.debug_signing import (
    _best_video_url,
    _first_url,
    _format_time,
)


class TikTokDebugSigningTests(unittest.TestCase):
    def test_first_url_supports_url_list_and_decodes_separators(self):
        value = {"UrlList": [r"https:\/\/cdn.example/video.mp4?a=1\u0026b=2"]}
        self.assertEqual(_first_url(value), "https://cdn.example/video.mp4?a=1&b=2")

    def test_best_video_url_chooses_highest_resolution_then_bitrate(self):
        item = {
            "video": {
                "bitrateInfo": [
                    {
                        "Bitrate": 900000,
                        "PlayAddr": {
                            "Width": 576,
                            "Height": 1024,
                            "UrlList": ["https://cdn.example/low.mp4"],
                        },
                    },
                    {
                        "Bitrate": 1800000,
                        "PlayAddr": {
                            "Width": 1080,
                            "Height": 1920,
                            "UrlList": ["https://cdn.example/high.mp4"],
                        },
                    },
                ],
                "playAddr": "https://cdn.example/fallback.mp4",
            }
        }
        self.assertEqual(_best_video_url(item), "https://cdn.example/high.mp4")

    def test_best_video_url_falls_back_to_play_address(self):
        item = {"video": {"playAddr": {"urlList": ["https://cdn.example/play.mp4"]}}}
        self.assertEqual(_best_video_url(item), "https://cdn.example/play.mp4")

    def test_invalid_timestamp_is_rendered_as_dash(self):
        self.assertEqual(_format_time("not-a-timestamp"), "-")


if __name__ == "__main__":
    unittest.main()
