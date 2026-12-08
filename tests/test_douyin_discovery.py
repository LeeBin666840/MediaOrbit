import json
import unittest

from common.input_normalizer import normalize_platform_input
from social_media.douyin.discovery import (
    extract_live_id,
    normalize_aweme,
    normalize_live,
    normalize_live_event,
    parse_live_page,
)
from social_media.douyin.protobuf_wire import decode_live_response


def _varint(value: int) -> bytes:
    encoded = bytearray()
    while value > 0x7F:
        encoded.append((value & 0x7F) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _field(number: int, value) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    raw = value.encode() if isinstance(value, str) else value
    return _varint((number << 3) | 2) + _varint(len(raw)) + raw


class DouyinDiscoveryTests(unittest.TestCase):
    def test_input_normalizer_detects_live_and_modal_links(self):
        self.assertEqual(
            normalize_platform_input(
                "douyin", "search", "https://live.douyin.com/123456789"
            )[:2],
            ("live", "123456789"),
        )
        self.assertEqual(
            normalize_platform_input(
                "douyin", "search",
                "https://www.douyin.com/jingxuan?modal_id=7673047948929912064",
            )[:2],
            ("detail", "7673047948929912064"),
        )
        self.assertEqual(
            normalize_platform_input("douyin", "user_search", "摄影师")[:2],
            ("user_search", "摄影师"),
        )

    def test_extract_and_parse_live_room(self):
        self.assertEqual(extract_live_id("https://live.douyin.com/432433667143"), "432433667143")
        page = json.dumps({
            "roomInfo": {
                "room": {
                    "roomId": "7674681830785321762",
                    "status": 2,
                    "title": "古董拍卖专场",
                    "anchor": {
                        "id_str": "3998258005032616",
                        "sec_uid": "MS4w.TEST",
                        "nickname": "测试主播",
                    },
                }
            },
            "user_unique_id": "7614497065755166254",
        }, ensure_ascii=False, separators=(",", ":"))
        room = parse_live_page(page, "432433667143")
        self.assertEqual(room["room_id"], "7674681830785321762")
        self.assertEqual(room["anchor_id"], "3998258005032616")
        self.assertEqual(room["title"], "古董拍卖专场")
        self.assertEqual(room["nickname"], "测试主播")

    def test_search_results_are_normalized(self):
        content, creator = normalize_aweme({
            "aweme_info": {
                "aweme_id": "7680000000000000001",
                "desc": "测试作品",
                "create_time": 1_700_000_000,
                "author": {"sec_uid": "MS4w.creator", "nickname": "作者"},
                "statistics": {"play_count": 10, "digg_count": 3},
                "video": {"cover": {"url_list": ["https://example.com/cover.jpg"]}},
            }
        }, task_id="task-1", keyword="测试")
        self.assertEqual(content["remote_id"], "7680000000000000001")
        self.assertEqual(content["metrics"]["play_count"], 10)
        self.assertEqual(creator["remote_id"], "MS4w.creator")

        raw_live = json.dumps({
            "room": {
                "id_str": "7001", "title": "直播标题", "status": 2,
                "owner": {"sec_uid": "MS4w.live", "nickname": "主播", "web_rid": "9001"},
                "room_view_stats": {"display_value": "88"},
            }
        })
        live, owner = normalize_live(
            {"lives": {"rawdata": raw_live}}, task_id="task-2", keyword="拍卖"
        )
        self.assertEqual(live["remote_id"], "7001")
        self.assertEqual(live["source_url"], "https://live.douyin.com/9001")
        self.assertEqual(live["metrics"]["viewer_count"], 88)
        self.assertEqual(owner["remote_id"], "MS4w.live")

    def test_live_protobuf_chat_event(self):
        user = _field(1, 42) + _field(3, "竞拍者") + _field(46, "MS4w.bidder")
        chat = _field(2, user) + _field(3, "编号 18，我出 500")
        message = (
            _field(1, "WebcastChatMessage") + _field(2, chat) + _field(3, 9988)
        )
        response = (
            _field(1, message) + _field(2, "cursor-next")
            + _field(3, 1000) + _field(5, "internal-next")
        )
        envelope = decode_live_response(response)
        self.assertEqual(envelope.cursor, "cursor-next")
        self.assertEqual(envelope.fetch_interval_ms, 1000)
        self.assertEqual(envelope.events[0]["type"], "chat")
        self.assertEqual(envelope.events[0]["user"]["nickname"], "竞拍者")
        self.assertEqual(envelope.events[0]["text"], "编号 18，我出 500")

        record = normalize_live_event(
            envelope.events[0], room_id="7001", task_id="task-live"
        )
        self.assertEqual(record["content_remote_id"], "7001")
        self.assertEqual(record["creator_remote_id"], "MS4w.bidder")
        self.assertEqual(record["text"], "编号 18，我出 500")


if __name__ == "__main__":
    unittest.main()
