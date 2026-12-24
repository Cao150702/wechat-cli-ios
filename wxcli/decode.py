"""Decode WeChat message rows.

WeChat stores the message body in a single column.  Plain text is stored as
UTF-8; some messages (and every media message) are compressed with a private
WCDB zstd dictionary.  Without the dictionary we can still label media
messages and extract app-message XML when it happens to be stored plainly.
"""

from __future__ import annotations

import datetime as _dt
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, Optional

# Message types used by iOS WeChat.
TYPE_LABELS = {
    1: "文本",
    3: "图片",
    34: "语音",
    42: "名片",
    43: "视频",
    47: "表情",
    48: "位置",
    49: "应用消息",
    50: "音视频通话",
    62: "短视频",
    64: "语音聊天",
    66: "其他",
    67: "其他",
    10000: "系统提示",
    10002: "系统消息",
    436207665: "其他",
}

KIND_BY_TYPE = {
    1: "text",
    3: "image",
    34: "voice",
    42: "card",
    43: "video",
    47: "sticker",
    48: "location",
    49: "app",
    50: "call",
    10000: "system",
    10002: "system",
}

SPECIAL_USERNAMES = {
    "filehelper": "文件传输助手",
    "fmessage": "新的朋友",
    "weixin": "微信团队",
    "newsapp": "腾讯新闻",
    "floatbottle": "漂流瓶",
    "qqmail": "QQ邮箱",
    "medianote": "语音记事本",
}


def to_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if not isinstance(value, (bytes, bytearray)):
        return str(value)
    try:
        text = bytes(value).decode("utf-8")
    except UnicodeDecodeError:
        return None
    # Private-dictionary compressed messages occasionally decode into a mix of
    # replacement characters and control bytes.  Treat those as opaque.
    if not text:
        return ""
    bad = sum(1 for ch in text if ch == "�" or (ord(ch) < 9 and ch not in "\n\r\t"))
    if bad > max(2, len(text) // 20):
        return None
    return text


def looks_compressed(value: Any) -> bool:
    if not isinstance(value, (bytes, bytearray)):
        return False
    data = bytes(value)
    # WCDB compressed payloads start with 0x28 0xB5 / 0x0B framing; a plain
    # UTF-8 text message almost never contains NUL in the first bytes.
    if len(data) >= 2 and data[0] == 0x28 and data[1] == 0xB5:
        return True
    return b"\x00" in data[:24]


def iso_time(ts: Optional[int]) -> str:
    if not ts:
        return ""
    try:
        return _dt.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return str(ts)


def _split_group_sender(text: str) -> tuple:
    """Split ``wxid_xxx:\\ntext`` prefixes used by group messages."""
    if ":\n" not in text[:90]:
        return None, text
    head, rest = text.split(":\n", 1)
    head = head.strip()
    if re.match(r"^(wxid_[0-9A-Za-z]+|gh_[0-9A-Za-z]+|\d+@chatroom|[0-9A-Za-z_.-]{4,64})$", head):
        return head, rest
    return None, text


def _app_message(text: str) -> Dict[str, Any]:
    """Extract a few useful fields from a type-49 app message XML."""
    info: Dict[str, Any] = {}
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return info
    appmsg = root.find(".//appmsg")
    if appmsg is None:
        return info
    for key in ("title", "des", "url", "type", "appid", "sourcedisplayname"):
        node = appmsg.find(key)
        if node is not None and node.text:
            info[key] = node.text.strip()
    if "type" in info:
        info["appmsg_type"] = info["type"]
    return info


def decode_message(
    row: Any,
    *,
    chat_kind: str = "single",
    chat_name: str = "",
    contacts: Optional[Dict[str, dict]] = None,
    room_members: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Turn a ``(MesLocalID, CreateTime, Type, Des, Message, Status)`` row into a dict."""
    local_id, create_time, mtype, des, message, status = row
    try:
        mtype = int(mtype or 0)
    except (TypeError, ValueError):
        mtype = 0
    try:
        des = int(des or 0)
    except (TypeError, ValueError):
        des = 0
    try:
        local_id = int(local_id or 0)
        create_time = int(create_time or 0)
    except (TypeError, ValueError):
        pass

    text = to_text(message)
    compressed = text is None and looks_compressed(message)
    sender = None
    if chat_kind == "group" and text:
        sender, body = _split_group_sender(text)
        if sender:
            text = body

    kind = KIND_BY_TYPE.get(mtype, "other")
    label = TYPE_LABELS.get(mtype, "类型%s" % mtype)
    extra: Dict[str, Any] = {}

    if kind == "text":
        if text is None:
            label = "文本(压缩)"
    elif kind == "app":
        if text:
            info = _app_message(text)
            extra.update(info)
            title = info.get("title") or ""
            desc = info.get("des") or ""
            if title:
                label = "链接/文件: " + title
                text = title + (("\n" + desc) if desc else "")
            elif desc:
                text = desc
            else:
                text = text if len(text) < 400 else text[:400]
        else:
            label = "应用消息(压缩)"
    elif kind in ("image", "voice", "video", "sticker", "location", "card", "call"):
        if text:
            # Sometimes small XML metadata is stored plainly; keep a hint.
            if label == "图片":
                text = None
        else:
            text = None
    elif kind == "system":
        if text is None:
            label = "系统提示(压缩)"

    if kind != "text" and text is None:
        text = None

    sender_name = None
    if sender:
        if room_members and sender in room_members:
            sender_name = room_members[sender]
        elif contacts and sender in contacts:
            sender_name = contacts[sender].get("name") or sender
        else:
            sender_name = sender

    result = {
        "id": local_id,
        "time": create_time,
        "iso": iso_time(create_time),
        "type": mtype,
        "kind": kind,
        "label": label,
        "out": des == 0,
        "sender": sender,
        "sender_name": sender_name,
        "text": text,
        "compressed": bool(compressed or (text is None and kind in ("text",))),
        "status": status,
        "extra": extra,
    }
    return result


def preview(msg: Dict[str, Any], limit: int = 60) -> str:
    if msg.get("kind") == "text" and msg.get("text"):
        text = msg["text"].replace("\n", " ").strip()
        return text[:limit]
    if msg.get("kind") == "app" and msg.get("text"):
        text = msg["text"].replace("\n", " ").strip()
        return text[:limit]
    label = msg.get("label") or ""
    return "[" + label + "]" if label else ""
