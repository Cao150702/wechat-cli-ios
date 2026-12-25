import io
import math
import shutil
import struct
import wave

import pytest

from wxcli.voice import SILK_MAGIC, ensure_silk, is_silk, silk_duration


def test_silk_detection_and_duration(tmp_path):
    frame_a = struct.pack("<H", 3) + b"abc"
    frame_b = struct.pack("<H", 2) + b"de"
    path = tmp_path / "voice.aud"
    path.write_bytes(SILK_MAGIC + frame_a + frame_b)
    assert is_silk(path)
    assert silk_duration(path) == 0.04


def test_mp3_is_not_silk(tmp_path):
    path = tmp_path / "voice.aud"
    path.write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00")
    assert not is_silk(path)
    assert silk_duration(path) == 0.0


def test_existing_silk_is_returned_unchanged(tmp_path):
    path = tmp_path / "voice.aud"
    path.write_bytes(SILK_MAGIC + struct.pack("<H", 1) + b"x")
    out, duration = ensure_silk(path, tmp_path / "work")
    assert out == path
    assert duration == 0.02


def _pcm(duration=0.4, rate=24000):
    frames = int(duration * rate)
    return b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(frames)
    )


def test_encode_roundtrip(tmp_path):
    pysilk = pytest.importorskip("pysilk")
    src = tmp_path / "tone.wav"
    with wave.open(str(src), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(_pcm())
    out, duration = ensure_silk(src, tmp_path / "work")
    assert is_silk(out)
    assert duration > 0.2
    decoded = io.BytesIO()
    with open(out, "rb") as fh:
        pysilk.decode(fh, decoded, 24000)
    assert len(decoded.getvalue()) > 0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_transcode_requires_encoder(tmp_path, monkeypatch):
    # Without silk-python the helper must fail with an actionable message.
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pysilk":
            raise ImportError("not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    src = tmp_path / "x.wav"
    with wave.open(str(src), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(_pcm(0.1))
    with pytest.raises(Exception) as exc:
        ensure_silk(src, tmp_path / "work")
    assert "silk-python" in str(exc.value)
