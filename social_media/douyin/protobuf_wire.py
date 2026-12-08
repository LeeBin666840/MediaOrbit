"""Small protobuf wire decoder for Douyin live read-only events.

Only the public wire format and the fields needed by the live collector are
implemented.  Keeping this decoder local avoids importing generated files or
runtime code from a third-party crawler.
"""

from __future__ import annotations

import gzip
from dataclasses import dataclass
from typing import Any


class ProtobufDecodeError(ValueError):
    pass


def _varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while offset < len(data) and shift < 70:
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
        shift += 7
    raise ProtobufDecodeError("invalid protobuf varint")


def decode_fields(data: bytes) -> dict[int, list[Any]]:
    """Decode a protobuf message into ``field_number -> values``.

    Length-delimited values remain bytes; callers decide whether a field is a
    string or a nested message.
    """
    fields: dict[int, list[Any]] = {}
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        number, wire_type = tag >> 3, tag & 7
        if number <= 0:
            raise ProtobufDecodeError("invalid protobuf field number")
        if wire_type == 0:
            value, offset = _varint(data, offset)
        elif wire_type == 1:
            end = offset + 8
            if end > len(data):
                raise ProtobufDecodeError("truncated fixed64 field")
            value = int.from_bytes(data[offset:end], "little")
            offset = end
        elif wire_type == 2:
            size, offset = _varint(data, offset)
            end = offset + size
            if end > len(data):
                raise ProtobufDecodeError("truncated length-delimited field")
            value = data[offset:end]
            offset = end
        elif wire_type == 5:
            end = offset + 4
            if end > len(data):
                raise ProtobufDecodeError("truncated fixed32 field")
            value = int.from_bytes(data[offset:end], "little")
            offset = end
        else:
            raise ProtobufDecodeError(f"unsupported protobuf wire type: {wire_type}")
        fields.setdefault(number, []).append(value)
    return fields


def first_bytes(fields: dict[int, list[Any]], number: int) -> bytes:
    value = (fields.get(number) or [b""])[0]
    return value if isinstance(value, bytes) else b""


def first_int(fields: dict[int, list[Any]], number: int) -> int:
    value = (fields.get(number) or [0])[0]
    return int(value) if isinstance(value, int) else 0


def first_text(fields: dict[int, list[Any]], number: int) -> str:
    try:
        return first_bytes(fields, number).decode("utf-8", errors="replace")
    except (AttributeError, UnicodeDecodeError):
        return ""


def _user(payload: bytes) -> dict[str, Any]:
    fields = decode_fields(payload) if payload else {}
    return {
        "id": str(first_int(fields, 1) or first_text(fields, 1028)),
        "nickname": first_text(fields, 3),
        "sec_uid": first_text(fields, 46),
        "webcast_uid": first_text(fields, 73),
    }


@dataclass(frozen=True)
class LiveEnvelope:
    events: list[dict[str, Any]]
    cursor: str = ""
    internal_ext: str = ""
    fetch_interval_ms: int = 0


def _event(method: str, payload: bytes, message_id: int) -> dict[str, Any] | None:
    fields = decode_fields(payload)
    event: dict[str, Any] = {"method": method, "message_id": str(message_id)}
    if method == "WebcastChatMessage":
        event.update(type="chat", user=_user(first_bytes(fields, 2)),
                     text=first_text(fields, 3))
    elif method == "WebcastGiftMessage":
        gift_fields = decode_fields(first_bytes(fields, 15)) if first_bytes(fields, 15) else {}
        event.update(
            type="gift", user=_user(first_bytes(fields, 7)),
            to_user=_user(first_bytes(fields, 8)),
            gift_id=first_text(fields, 2) or str(first_int(gift_fields, 5)),
            gift_name=first_text(gift_fields, 16),
            count=first_int(fields, 6),
        )
    elif method == "WebcastMemberMessage":
        event.update(type="member", user=_user(first_bytes(fields, 2)),
                     member_count=first_int(fields, 3))
    elif method == "WebcastLikeMessage":
        event.update(type="like", user=_user(first_bytes(fields, 5)),
                     count=first_int(fields, 2), total=first_int(fields, 3))
    elif method == "WebcastSocialMessage":
        event.update(type="social", user=_user(first_bytes(fields, 2)),
                     action=first_int(fields, 4), target=first_text(fields, 5),
                     follow_count=first_int(fields, 6))
    elif method == "WebcastRoomStatsMessage":
        event.update(type="room_stats", text=first_text(fields, 4),
                     total=first_int(fields, 9))
    else:
        return None
    return event


def decode_live_response(payload: bytes) -> LiveEnvelope:
    if payload.startswith(b"\x1f\x8b"):
        payload = gzip.decompress(payload)
    fields = decode_fields(payload)

    # A websocket frame wraps the compressed LiveResponse in field 8.  The
    # HTTP fetch endpoint normally returns LiveResponse directly, but handling
    # both shapes makes captured frames reusable in tests and diagnostics.
    if not fields.get(1) and fields.get(8):
        wrapped = first_bytes(fields, 8)
        if wrapped.startswith(b"\x1f\x8b"):
            return decode_live_response(gzip.decompress(wrapped))

    events: list[dict[str, Any]] = []
    for raw_message in fields.get(1, []):
        if not isinstance(raw_message, bytes):
            continue
        message = decode_fields(raw_message)
        method = first_text(message, 1)
        parsed = _event(method, first_bytes(message, 2), first_int(message, 3))
        if parsed:
            events.append(parsed)
    return LiveEnvelope(
        events=events,
        cursor=first_text(fields, 2),
        internal_ext=first_text(fields, 5),
        fetch_interval_ms=first_int(fields, 3),
    )
