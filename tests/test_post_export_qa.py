"""Post-export delivery verification. No render: ffprobe output is mocked."""

from __future__ import annotations

import numpy as np
import pytest

from vidcraft.render import qa
from vidcraft.settings import Settings

# What a correct 10-bit 29.97 delivery probes as.
PROBED = {
    "vcodec": "h264",
    "width": 1080,
    "height": 1920,
    "fps": "30000/1001",
    "pix_fmt": "yuv420p10le",
    "bit_depth": 10,
    "acodec": "aac",
    "channels": 2,
    "sample_rate": 48000,
    "audio_bitrate": 128.0,
    "duration": 12.0,
}

EXPECTED = {
    "vcodec": "h264",
    "width": 1080,
    "height": 1920,
    "fps": "30000/1001",
    "pix_fmt": "yuv420p10le",
    "bit_depth": 10,
    "audio_codec": "aac",
    "channels": 2,
    "sample_rate": 48000,
    "audio_bitrate": 128,
    "duration_sec": 12.0,
}


@pytest.fixture
def artifact(tmp_path, monkeypatch):
    """A stand-in delivery plus isolated signal checks (no ffmpeg/cv2)."""
    path = tmp_path / "delivery.mp4"
    path.write_bytes(b"placeholder")
    monkeypatch.setattr("vidcraft.render.frames.duration_sec", lambda _p: 12.0)
    monkeypatch.setattr("vidcraft.render.scan.scan_black", lambda s, p, **kw: [])
    monkeypatch.setattr("vidcraft.render.scan.scan_freeze", lambda s, p, **kw: [])
    monkeypatch.setattr(
        "vidcraft.media.audio_dsp.decode_mono",
        lambda s, p, **kw: (np.zeros(480, dtype=np.float32), 48000),
    )
    return path


def _probe(monkeypatch, **overrides):
    data = {**PROBED, **overrides}

    def fake_probe(_s, _path, timeout=30):
        return dict(data)

    monkeypatch.setattr(qa, "_probe_delivery", fake_probe)


def _names(report):
    return {c["name"] for c in report["checks"]}


def test_expected_match_passes(artifact, monkeypatch):
    _probe(monkeypatch)
    rep = qa.post_export(Settings(), artifact, expected=EXPECTED)
    assert rep["ok"] is True
    assert rep["blocks"] == [] and rep["warns"] == []
    assert all(c["ok"] for c in rep["checks"])
    assert _names(rep) == {
        "vcodec", "width", "height", "fps", "pix_fmt", "bit_depth",
        "audio_codec", "channels", "sample_rate", "audio_bitrate", "duration_sec",
    }
    assert rep["duration_sec"] == 12.0


def test_codec_alias_is_normalized(artifact, monkeypatch):
    _probe(monkeypatch)
    rep = qa.post_export(Settings(), artifact,
                         expected={"vcodec": "libx264", "fps": 29.97})
    assert rep["ok"] is True
    assert [c["name"] for c in rep["checks"]] == ["vcodec", "fps"]


def test_wrong_fps_blocks(artifact, monkeypatch):
    _probe(monkeypatch, fps="30/1")
    rep = qa.post_export(Settings(), artifact, expected=EXPECTED)
    assert rep["ok"] is False
    assert any("fps" in b for b in rep["blocks"])
    assert not next(c for c in rep["checks"] if c["name"] == "fps")["ok"]


def test_bit_depth_is_per_component():
    # planar formats carry per-component depth; packed RGB carries the total
    assert qa._bit_depth("yuv420p10le") == 10
    assert qa._bit_depth("yuv420p") == 8
    assert qa._bit_depth("rgb48le") == 16
    assert qa._bit_depth("rgba64le") == 16
    assert qa._bit_depth("bgra") == 8
    assert qa._bit_depth("gbrp16le") == 16


def test_wrong_bit_depth_blocks(artifact, monkeypatch):
    _probe(monkeypatch, pix_fmt="yuv420p", bit_depth=8)
    rep = qa.post_export(Settings(), artifact, expected=EXPECTED)
    assert rep["ok"] is False
    failed = {c["name"] for c in rep["checks"] if not c["ok"]}
    assert {"pix_fmt", "bit_depth"} <= failed
    assert any("bit_depth" in b for b in rep["blocks"])


def test_wrong_audio_channels_blocks(artifact, monkeypatch):
    _probe(monkeypatch, channels=1)
    rep = qa.post_export(Settings(), artifact, expected=EXPECTED)
    assert rep["ok"] is False
    failed = [c for c in rep["checks"] if not c["ok"]]
    assert [c["name"] for c in failed] == ["channels"]
    assert failed[0]["expected"] == 2 and failed[0]["actual"] == 1
    assert any("channels" in b for b in rep["blocks"])


def test_missing_file_is_a_clear_block(tmp_path):
    missing = tmp_path / "nope.mp4"
    rep = qa.post_export(Settings(), missing, expected=EXPECTED)
    assert rep["ok"] is False
    assert rep["checks"] == []
    assert len(rep["blocks"]) == 1 and rep["blocks"][0].startswith("DELIVERY_MISSING")
    assert rep["issues"][0]["kind"] == "UNREADABLE"
    assert rep["duration_sec"] == 0.0


def test_backward_compatible_without_expected(artifact, monkeypatch):
    def boom(_s, _path, timeout=30):
        raise AssertionError("probe must not run when expected is None")

    monkeypatch.setattr(qa, "_probe_delivery", boom)
    rep = qa.post_export(Settings(), artifact)
    assert rep["ok"] is True
    assert rep["checks"] == [] and rep["blocks"] == [] and rep["warns"] == []
    assert rep["duration_sec"] == 12.0


def test_unprobeable_file_blocks_not_raises(artifact, monkeypatch):
    def broken(_s, _path, timeout=30):
        raise RuntimeError("ffprobe failed: invalid data")

    monkeypatch.setattr(qa, "_probe_delivery", broken)
    rep = qa.post_export(Settings(), artifact, expected=EXPECTED)
    assert rep["ok"] is False
    assert any(b.startswith("DELIVERY_UNPROBED") for b in rep["blocks"])
