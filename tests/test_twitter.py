import unittest

from common.input_normalizer import normalize_platform_input
from social_media.twitter.engine import parse_screen_name, parse_tweet_id
from social_media.twitter.parser import (
    extract_cursor,
    extract_tweets,
    normalize_comment,
    normalize_tweet,
)
from social_media.twitter.x_client import ClientTransaction, XReadClient, _float_hex, parse_cookies
from social_media.twitter.x_transaction_profile import PROFILE


def tweet_fixture(tweet_id="123", reply_to=""):
    return {
        "rest_id": tweet_id,
        "legacy": {
            "id_str": tweet_id,
            "full_text": "hello X",
            "created_at": "Sat Sep 27 10:00:00 +0000 2026",
            "favorite_count": 8,
            "reply_count": 2,
            "retweet_count": 3,
            "conversation_id_str": "123",
            "in_reply_to_status_id_str": reply_to,
            "extended_entities": {
                "media": [{
                    "id_str": "m1",
                    "type": "video",
                    "media_url_https": "https://img.example/cover.jpg",
                    "video_info": {"variants": [
                        {"content_type": "video/mp4", "bitrate": 256000, "url": "https://video.example/low.mp4"},
                        {"content_type": "video/mp4", "bitrate": 2176000, "url": "https://video.example/high.mp4"},
                    ]},
                }]
            },
        },
        "views": {"count": "99"},
        "core": {"user_results": {"result": {
            "rest_id": "42",
            "legacy": {"screen_name": "demo", "name": "Demo User"},
        }}},
    }


class TwitterParserTests(unittest.TestCase):
    def test_extract_and_normalize_tweet_with_best_video_url(self):
        raw = tweet_fixture()
        payload = {"data": {"entry": {"tweet_results": {"result": raw}}}}
        tweets = extract_tweets(payload)
        self.assertEqual(len(tweets), 1)
        item = normalize_tweet(tweets[0])
        self.assertEqual(item["url"], "https://x.com/demo/status/123")
        self.assertEqual(item["viewd_count"], 99)
        self.assertEqual(item["media"][0]["url"], "https://video.example/high.mp4")
        self.assertEqual(item["media"][0]["video_url"], "https://video.example/high.mp4")
        self.assertEqual(item["media"][0]["cover_url"], "https://img.example/cover.jpg")

    def test_video_cover_is_not_reported_as_a_video_link(self):
        raw = tweet_fixture()
        media = raw["legacy"]["extended_entities"]["media"][0]
        media["video_info"]["variants"] = [{"content_type": "video/mp4", "bitrate": 9999999, "url": ""}]
        item = normalize_tweet(raw)["media"][0]
        self.assertEqual(item["video_url"], "")
        self.assertEqual(item["cover_url"], "https://img.example/cover.jpg")

    def test_visibility_wrapper_and_bottom_cursor(self):
        payload = {
            "tweet_results": {"result": {"__typename": "TweetWithVisibilityResults", "tweet": tweet_fixture()}},
            "cursorType": "Bottom",
            "value": "next-page",
        }
        self.assertEqual(extract_tweets(payload)[0]["rest_id"], "123")
        self.assertEqual(extract_cursor(payload), "next-page")

    def test_comment_parent_is_empty_for_direct_reply(self):
        comment = normalize_comment(tweet_fixture("456", "123"), "123")
        self.assertEqual(comment["comment_id"], "456")
        self.assertEqual(comment["parent_comment_id"], "")

    def test_input_parser_corrects_status_and_profile_urls(self):
        self.assertEqual(
            normalize_platform_input("twitter", "search", "https://x.com/demo/status/123")[:2],
            ("detail", "123"),
        )
        self.assertEqual(
            normalize_platform_input("twitter", "search", "https://x.com/demo")[:2],
            ("creator", "demo"),
        )
        self.assertEqual(parse_tweet_id("https://twitter.com/demo/status/123"), "123")
        self.assertEqual(parse_screen_name("@Demo"), "demo")

    def test_cookie_parser_preserves_values_containing_equals(self):
        self.assertEqual(parse_cookies("a=1; token=a=b=c"), {"a": "1", "token": "a=b=c"})

    def test_frontend_compatible_float_hex(self):
        self.assertEqual(_float_hex(0.83), ".D47AE147AE1478")

    def test_cached_xctid_profile_matches_reference_animation_key(self):
        transaction = ClientTransaction(PROFILE["key"], PROFILE["frames"], PROFILE["indices"])
        self.assertEqual(
            transaction.animation_key,
            "890680733333333333340e3d70a3d70a3d80e3d70a3d70a3d807333333333333400",
        )

    def test_refreshed_operation_overrides_bundled_query_id(self):
        client = XReadClient("", "")
        try:
            client._registry = {
                "operations": {
                    "TweetDetail": {"queryId": "new-query-id", "featureSwitches": ["custom"]}
                },
                "featureDefaults": {"custom": True},
            }
            self.assertEqual(client._operation("TweetDetail"), ("new-query-id", {"custom": True}))
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
