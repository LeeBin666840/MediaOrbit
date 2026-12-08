"""TikTok 直播间公开事件监听与截图（学习用途）。

本脚本只记录浏览器中公开可见的网络事件和画面，不读取 TikTok Shop
后台订单、付款状态或买家隐私。直播协议会变化，首次使用建议加
``--dump-all`` 保存样本，再根据实际直播间补充解析规则。
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import json
import queue
import re
import time
import zlib
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from DrissionPage import ChromiumPage
from loguru import logger


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output" / "tiktok" / "live"
HTTP_TARGETS = (
    "im/fetch",
    "webcast/im",
    "api/live/cart",
    "api/live/order",
    "live/product",
)
TRIGGER_WORDS = (
    "拍下",
    "成交",
    "竞拍成功",
    "购买成功",
    "下单",
    "won the auction",
    "placed an order",
    "purchased",
    "order placed",
    "auction won",
)

BUYER_PATTERNS = (
    re.compile(
        r"(?:用户|买家|恭喜)?\s*[\[【]?(?P<buyer>[\w.@\-\u3400-\u9fff ]{1,40}?)[\]】]?\s*"
        r"(?:已拍下|拍下|竞拍成功|购买成功|下单)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?P<buyer>[\w.@\- ]{1,40})\s+(?:won the auction|placed an order|purchased)",
        re.IGNORECASE,
    ),
)
LOT_PATTERNS = (
    re.compile(
        r"(?:拍品|商品|编号|货号|lot|item|sku)\s*(?:no\.?|number)?\s*[:：#-]?\s*"
        r"(?P<lot>[A-Za-z0-9_-]{1,40})",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?P<lot>[A-Za-z0-9_-]{1,40})\s*号\s*(?:拍品|商品)",
        re.IGNORECASE,
    ),
)
PRODUCT_PATTERN = re.compile(
    r"(?:拍下|购买成功|purchased|won the auction)\s*[:：-]?\s*"
    r"(?P<product>[^,，。;；\n]{1,80})",
    re.IGNORECASE,
)


@dataclass(slots=True)
class LiveEvent:
    event_id: str
    live_url: str
    source: str
    received_at: str
    action: str
    buyer_display_name: str | None
    product_name: str | None
    lot_number: str | None
    message: str
    screenshot: str | None = None
    before_screenshot: str | None = None
    raw_packet: str | None = None


@dataclass(slots=True)
class CapturedPayload:
    source: str
    payload: Any
    received_monotonic: float


def validate_live_url(value: str) -> str:
    """只接受 TikTok HTTP(S) 直播地址，避免误把任意地址交给浏览器。"""
    parsed = urlparse(value.strip())
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not (
        hostname == "tiktok.com" or hostname.endswith(".tiktok.com")
    ):
        raise argparse.ArgumentTypeError("请输入 tiktok.com 的直播间地址")
    return value.strip()


def json_safe(value: Any) -> Any:
    """把 bytes 等内容转换为可落盘 JSON 的结构。"""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"encoding": "base64", "data": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def iter_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (bytes, bytearray, memoryview)):
        yield bytes(value).decode("utf-8", errors="ignore")
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_strings(item)


def maybe_decompress(data: bytes) -> list[bytes]:
    """返回原始内容以及可能成功的 gzip/zlib 解压结果。"""
    candidates = [data]
    for decoder in (gzip.decompress, zlib.decompress):
        try:
            decoded = decoder(data)
        except (OSError, EOFError, zlib.error):
            continue
        if decoded and decoded not in candidates:
            candidates.append(decoded)
    return candidates


def decode_payload(payload: Any) -> list[Any]:
    """尽量把 HTTP/WebSocket 内容转换为可搜索对象，不假定固定协议。"""
    if isinstance(payload, (dict, list, tuple)):
        return [payload]
    if isinstance(payload, str):
        decoded: list[Any] = [payload]
        try:
            decoded.append(json.loads(payload))
        except (json.JSONDecodeError, TypeError):
            pass
        return decoded
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        return [str(payload)]

    payload = bytes(payload)
    decoded = []
    for raw in maybe_decompress(payload):
        text = raw.decode("utf-8", errors="ignore")
        if text:
            decoded.append(text)
            try:
                decoded.append(json.loads(text))
            except json.JSONDecodeError:
                pass
        try:
            import blackboxprotobuf

            protobuf_json, _ = blackboxprotobuf.protobuf_to_json(raw)
            decoded.append(json.loads(protobuf_json))
        # 该第三方库会针对不同坏包抛出 DecodeError、IndexError 等多种异常；
        # 任意一个候选包盲解失败都不应终止直播监听。
        except Exception as error:
            logger.debug("当前二进制内容不能按 Protobuf 盲解: {}", error)
    return decoded or [payload]


def searchable_text(payload: Any) -> str:
    parts: list[str] = []
    for decoded in decode_payload(payload):
        parts.extend(part.strip() for part in iter_strings(decoded) if part.strip())
    # 限制单条异常数据的日志与正则开销。
    return " | ".join(parts)[:100_000]


def parse_public_event(payload: Any, source: str, live_url: str) -> LiveEvent | None:
    text = searchable_text(payload)
    lowered = text.casefold()
    matched_word = next((word for word in TRIGGER_WORDS if word.casefold() in lowered), None)
    if not matched_word:
        return None

    buyer = next(
        (match.group("buyer").strip() for pattern in BUYER_PATTERNS if (match := pattern.search(text))),
        None,
    )
    if buyer:
        buyer = re.sub(r"^(?:用户|买家|恭喜)\s*", "", buyer, flags=re.IGNORECASE).strip()
    lot_match = next((match for pattern in LOT_PATTERNS if (match := pattern.search(text))), None)
    product_match = PRODUCT_PATTERN.search(text)
    digest = hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return LiveEvent(
        event_id=digest,
        live_url=live_url,
        source=source,
        received_at=datetime.now().astimezone().isoformat(timespec="milliseconds"),
        action=matched_word,
        buyer_display_name=buyer,
        product_name=product_match.group("product").strip() if product_match else None,
        lot_number=lot_match.group("lot") if lot_match else None,
        message=text[:2_000],
    )


class TikTokLiveMonitor:
    def __init__(
        self,
        live_url: str,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        *,
        dump_all: bool = False,
        frame_interval: float = 0.5,
        dedupe_seconds: float = 10.0,
        close_tab: bool = True,
    ) -> None:
        self.live_url = live_url
        self.output_dir = output_dir.resolve()
        self.dump_all = dump_all
        self.frame_interval = max(0.0, frame_interval)
        self.dedupe_seconds = max(0.0, dedupe_seconds)
        self.close_tab = close_tab
        self.payload_queue: queue.Queue[CapturedPayload] = queue.Queue()
        self.recent_frames: deque[tuple[float, bytes]] = deque(maxlen=10)
        self.seen: dict[str, float] = {}
        self.page: ChromiumPage | None = None
        self.session_dir = self.output_dir / datetime.now().strftime("%Y%m%d_%H%M%S")
        self.raw_dir = self.session_dir / "raw"
        self.image_dir = self.session_dir / "screenshots"
        self.events_file = self.session_dir / "events.jsonl"
        self.events_csv = self.session_dir / "events.csv"

    def _prepare_output(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.image_dir.mkdir(parents=True, exist_ok=True)
        self.events_file.touch(exist_ok=True)
        if not self.events_csv.exists():
            with self.events_csv.open("w", encoding="utf-8-sig", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=list(LiveEvent.__dataclass_fields__))
                writer.writeheader()

    def _on_websocket_frame(self, **kwargs: Any) -> None:
        """CDP 回调线程只入队，不在这里截图或写文件，避免阻塞浏览器。"""
        response = kwargs.get("response") or {}
        payload: Any = response.get("payloadData", "")
        opcode = response.get("opcode")
        if opcode == 2 and isinstance(payload, str):
            try:
                payload = base64.b64decode(payload, validate=True)
            except (ValueError, TypeError):
                pass
        request_id = kwargs.get("requestId", "unknown")
        self.payload_queue.put(
            CapturedPayload(
                source=f"websocket:{request_id}",
                payload=payload,
                received_monotonic=time.monotonic(),
            )
        )

    def _poll_http(self) -> None:
        assert self.page is not None
        packet = self.page.listen.wait(timeout=0.1)
        if not packet:
            return
        try:
            body = packet.response.body
            source = f"http:{packet.url}"
        except Exception as error:
            logger.warning("读取 HTTP 监听包失败: {}", error)
            return
        self.payload_queue.put(CapturedPayload(source, body, time.monotonic()))

    def _capture_frame_if_due(self, last_capture: float) -> float:
        if self.frame_interval <= 0 or time.monotonic() - last_capture < self.frame_interval:
            return last_capture
        assert self.page is not None
        try:
            self.recent_frames.append((time.monotonic(), self.page.get_screenshot(as_bytes="png")))
            return time.monotonic()
        except Exception as error:
            logger.debug("画面缓存截图失败: {}", error)
            return last_capture

    def _write_raw(self, item: CapturedPayload, stem: str) -> Path:
        path = self.raw_dir / f"{stem}.json"
        document = {
            "source": item.source,
            "received_monotonic": item.received_monotonic,
            "payload": json_safe(item.payload),
        }
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def _write_debug_raw(self, item: CapturedPayload) -> None:
        self._write_raw(item, f"packet_{time.time_ns()}")

    def _is_duplicate(self, event: LiveEvent, now: float) -> bool:
        expired = [key for key, timestamp in self.seen.items() if now - timestamp > self.dedupe_seconds]
        for key in expired:
            self.seen.pop(key, None)
        if event.event_id in self.seen:
            return True
        self.seen[event.event_id] = now
        return False

    def _save_screenshots(self, event: LiveEvent, received_monotonic: float) -> None:
        assert self.page is not None
        timestamp = datetime.now().strftime("%H%M%S_%f")
        stem = f"{timestamp}_{event.event_id}"
        before_frame = next(
            (image for captured_at, image in reversed(self.recent_frames) if captured_at <= received_monotonic),
            None,
        )
        if before_frame is not None:
            before_path = self.image_dir / f"{stem}_before.png"
            before_path.write_bytes(before_frame)
            event.before_screenshot = str(before_path)
        try:
            image_path = self.image_dir / f"{stem}_event.png"
            image_path.write_bytes(self.page.get_screenshot(as_bytes="png"))
            event.screenshot = str(image_path)
        except Exception as error:
            logger.warning("事件已识别，但截图失败: {}", error)

    def _handle_payload(self, item: CapturedPayload) -> None:
        event = parse_public_event(item.payload, item.source, self.live_url)
        if event is None:
            if self.dump_all:
                self._write_debug_raw(item)
            return
        now = time.monotonic()
        if self._is_duplicate(event, now):
            return

        stem = f"event_{time.time_ns()}_{event.event_id}"
        event.raw_packet = str(self._write_raw(item, stem))
        self._save_screenshots(event, item.received_monotonic)
        with self.events_file.open("a", encoding="utf-8") as file:
            file.write(json.dumps(asdict(event), ensure_ascii=False) + "\n")
        with self.events_csv.open("a", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(LiveEvent.__dataclass_fields__))
            writer.writerow(asdict(event))
        logger.success(
            "捕获公开事件：动作={} 昵称={} 编号={} 商品={} 截图={}",
            event.action,
            event.buyer_display_name or "未识别",
            event.lot_number or "未识别",
            event.product_name or "未识别",
            event.screenshot or "失败",
        )

    def run(self, duration: float = 0.0) -> None:
        self._prepare_output()
        logger.info("打开 TikTok 直播间：{}", self.live_url)
        logger.info("本次输出目录：{}", self.session_dir)
        self.page = ChromiumPage()
        started = time.monotonic()
        last_capture = 0.0
        listener_started = False
        websocket_callback_set = False
        try:
            self.page.listen.start(targets=list(HTTP_TARGETS))
            listener_started = True
            self.page.run_cdp("Network.enable")
            self.page.driver.set_callback("Network.webSocketFrameReceived", self._on_websocket_frame)
            websocket_callback_set = True
            self.page.get(self.live_url)
            logger.info("监听已启动；按 Ctrl+C 停止。首次调试可使用 --dump-all。")

            while duration <= 0 or time.monotonic() - started < duration:
                self._poll_http()
                last_capture = self._capture_frame_if_due(last_capture)
                while True:
                    try:
                        item = self.payload_queue.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        self._handle_payload(item)
                    except Exception:
                        logger.exception("处理直播数据包失败，已跳过该包")
        except KeyboardInterrupt:
            logger.info("收到停止指令。")
        finally:
            if websocket_callback_set:
                try:
                    self.page.driver.set_callback("Network.webSocketFrameReceived", None)
                except Exception:
                    pass
            if listener_started:
                try:
                    self.page.listen.stop()
                except Exception:
                    pass
            if self.close_tab:
                try:
                    self.page.close()
                except Exception:
                    pass
            logger.info("监听结束；事件文件：{}", self.events_file)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="监听 TikTok 直播间公开拍下/成交提示并截图")
    parser.add_argument("live_url", nargs="?", type=validate_live_url, help="TikTok 直播间 URL；省略时交互输入")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="输出根目录")
    parser.add_argument("--duration", type=float, default=0.0, help="监听秒数；0 表示持续监听")
    parser.add_argument("--dump-all", action="store_true", help="保存所有候选网络包，便于学习协议")
    parser.add_argument("--frame-interval", type=float, default=0.5, help="事件前画面缓存间隔；0 关闭")
    parser.add_argument("--dedupe-seconds", type=float, default=10.0, help="相同事件去重时间窗口")
    parser.add_argument("--keep-tab", action="store_true", help="停止监听后保留浏览器标签页")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.live_url:
        try:
            args.live_url = validate_live_url(input("请输入 TikTok 直播间 URL：").strip())
        except (EOFError, argparse.ArgumentTypeError) as error:
            parser.error(str(error))
    monitor = TikTokLiveMonitor(
        args.live_url,
        args.output_dir,
        dump_all=args.dump_all,
        frame_interval=args.frame_interval,
        dedupe_seconds=args.dedupe_seconds,
        close_tab=not args.keep_tab,
    )
    monitor.run(duration=max(0.0, args.duration))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
