"""Voice-message preparation for WeChat.

WeChat iOS stores voice messages as SILK v3 with a Tencent-specific prefix::

    0x02  #!SILK_V3  <frame len: uint16 LE><frame> ...

``pysilk`` (package ``silk-python``) writes exactly that container when
``tencent=True``.  We decode any input format with ffmpeg first, because the
encoder only takes raw 16-bit PCM.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
from pathlib import Path
from typing import Tuple

SILK_MAGIC = b"\x02#!SILK_V3"
FRAME_SECONDS = 0.02
SAMPLE_RATE = 24000
BIT_RATE = 24000


class VoiceError(RuntimeError):
    pass


def is_silk(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(len(SILK_MAGIC)) == SILK_MAGIC
    except OSError:
        return False


def silk_duration(path: Path) -> float:
    """Duration in seconds from the 20 ms frame lengths in a SILK file."""
    try:
        data = path.read_bytes()
    except OSError:
        return 0.0
    if not data.startswith(SILK_MAGIC):
        return 0.0
    pos = len(SILK_MAGIC)
    frames = 0
    while pos + 2 <= len(data):
        size = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        if size == 0 or pos + size > len(data):
            break
        pos += size
        frames += 1
    return round(frames * FRAME_SECONDS, 2)


def ensure_silk(src: Path, workdir: Path) -> Tuple[Path, float]:
    """Return ``(silk_path, duration)``; transcode when ``src`` is not SILK."""
    if is_silk(src):
        return src, silk_duration(src)

    try:
        import pysilk  # type: ignore
    except ImportError as exc:
        raise VoiceError(
            "voice transcoding needs `silk-python`; install with "
            "`pip install 'wechat-cli-ios[voice]'` or `pip install silk-python`"
        ) from exc

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise VoiceError("voice transcoding needs ffmpeg on PATH")

    workdir.mkdir(parents=True, exist_ok=True)
    pcm_path = workdir / "voice.pcm"
    silk_path = workdir / "voice.aud"
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-vn",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            str(pcm_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    if proc.returncode != 0 or not pcm_path.is_file():
        detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise VoiceError("ffmpeg could not decode %s: %s" % (src.name, detail[-1] if detail else "unknown error"))

    try:
        with open(pcm_path, "rb") as inp, open(silk_path, "wb") as out:
            pysilk.encode(
                inp,
                out,
                SAMPLE_RATE,
                BIT_RATE,
                tencent=True,
            )
    except Exception as exc:  # noqa: BLE001 - pysilk raises plain Exception
        raise VoiceError("SILK encode failed: %s" % exc) from exc
    finally:
        pcm_path.unlink(missing_ok=True)

    if not is_silk(silk_path):
        raise VoiceError("SILK encoder produced an unexpected container")
    duration = silk_duration(silk_path)
    if duration <= 0:
        raise VoiceError("SILK encoder produced an empty voice message")
    return silk_path, duration
