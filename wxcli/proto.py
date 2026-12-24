"""A tiny protobuf wire-format reader.

WeChat stores contact metadata (and many other blobs) as protobuf messages
without a schema.  We only need length-delimited fields, which is all this
module implements.
"""

from __future__ import annotations

from typing import Iterator, Tuple


class ProtoError(ValueError):
    pass


def fields(buf: bytes) -> Iterator[Tuple[int, int, object]]:
    """Yield ``(field_number, wire_type, value)`` triples."""
    if not buf:
        return
    i = 0
    n = len(buf)
    while i < n:
        key = 0
        shift = 0
        while True:
            if i >= n:
                raise ProtoError("truncated key")
            b = buf[i]
            i += 1
            key |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
            if shift > 63:
                raise ProtoError("varint key too long")
        field = key >> 3
        wire = key & 7
        if wire == 0:
            val = 0
            shift = 0
            while True:
                if i >= n:
                    raise ProtoError("truncated varint")
                b = buf[i]
                i += 1
                val |= (b & 0x7F) << shift
                shift += 7
                if not b & 0x80:
                    break
                if shift > 63:
                    raise ProtoError("varint too long")
            yield field, wire, val
        elif wire == 1:
            if i + 8 > n:
                raise ProtoError("truncated fixed64")
            yield field, wire, buf[i : i + 8]
            i += 8
        elif wire == 2:
            length = 0
            shift = 0
            while True:
                if i >= n:
                    raise ProtoError("truncated length")
                b = buf[i]
                i += 1
                length |= (b & 0x7F) << shift
                shift += 7
                if not b & 0x80:
                    break
                if shift > 63:
                    raise ProtoError("length too long")
            if i + length > n:
                raise ProtoError("truncated value")
            yield field, wire, buf[i : i + length]
            i += length
        elif wire == 5:
            if i + 4 > n:
                raise ProtoError("truncated fixed32")
            yield field, wire, buf[i : i + 4]
            i += 4
        else:
            raise ProtoError("unsupported wire type %d" % wire)


def string_fields(buf: bytes) -> dict:
    """Return the first UTF-8 value for each length-delimited field."""
    out = {}
    try:
        for field, wire, value in fields(buf):
            if wire != 2:
                continue
            if field in out:
                continue
            try:
                text = value.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if text:
                out[field] = text
    except ProtoError:
        pass
    return out
