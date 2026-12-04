"""W8-02: reusable source decoder — capture reuse, seek, cache, errors.

The pre-Wave-8 ``decode_video_frame`` opened and closed a ``cv2.VideoCapture``
per frame. These tests pin the pooled decoder contract: one capture per source,
sequential reads without seeks, correct random/reverse seeks, a bounded LRU
frame cache with explicit eviction, and unchanged error semantics.
"""

from __future__ import annotations

import random
import shutil
import subprocess
from pathlib import Path

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.render import executor_v2_video as v2v
from vidcraft.settings import Settings

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe")

W, H = 160, 90


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _video(tmp_path: Path, s: Settings, frames: int = 90) -> Path:
    out = tmp_path / "clip.mp4"
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
         f"testsrc2=size={W}x{H}:rate=30:duration={frames / 30:.3f}",
         "-g", "15", "-pix_fmt", "yuv420p", "-c:v", "libx264",
         "-preset", "ultrafast", str(out)],
        check=True, capture_output=True, shell=False, timeout=120)
    return out


def _sequential_rgb(video: Path, capture_cls=None) -> list:
    import cv2
    import numpy as np

    cap = (capture_cls or cv2.VideoCapture)(str(video))
    frames = []
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            frames.append(np.array(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
    finally:
        cap.release()
    return frames


class _CountingCapture:
    """Proxy around cv2.VideoCapture that counts opens and seeks."""

    opens = 0
    seeks = 0
    reads = 0
    grabs = 0
    _real = None

    def __init__(self, *args, **kwargs):
        type(self).opens += 1
        self._cap = type(self)._real(*args, **kwargs)

    def set(self, *args, **kwargs):
        type(self).seeks += 1
        return self._cap.set(*args, **kwargs)

    def read(self, *args, **kwargs):
        type(self).reads += 1
        return self._cap.read(*args, **kwargs)

    def grab(self, *args, **kwargs):
        type(self).grabs += 1
        return self._cap.grab(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._cap, name)


@pytest.fixture()
def counting_capture(monkeypatch: pytest.MonkeyPatch):
    import cv2

    _CountingCapture._real = cv2.VideoCapture
    for name in ("opens", "seeks", "reads", "grabs"):
        setattr(_CountingCapture, name, 0)
    monkeypatch.setattr(cv2, "VideoCapture", _CountingCapture)
    v2v.clear_decoder_cache()
    yield _CountingCapture
    v2v.clear_decoder_cache()


@needs_ffmpeg
def test_pool_reuses_one_capture_for_repeated_calls(
        tmp_path: Path, counting_capture) -> None:
    s = _settings(tmp_path)
    video = _video(tmp_path, s)
    for index in (0, 1, 2, 30, 31):
        v2v.decode_video_frame(video, index, W, H)
    assert counting_capture.opens == 1
    # Sequential 0,1,2 then a forward jump 30,31: at most one seek.
    assert counting_capture.seeks == 1


@needs_ffmpeg
def test_sequential_reads_do_not_seek(tmp_path: Path,
                                      counting_capture) -> None:
    s = _settings(tmp_path)
    video = _video(tmp_path, s)
    decoder = v2v.SourceDecoder(video, cache_size=0)
    try:
        for index in range(20):
            decoder.read(index)
    finally:
        decoder.close()
    assert counting_capture.opens == 1
    assert counting_capture.seeks == 0
    assert counting_capture.reads == 20


@needs_ffmpeg
def test_random_and_reverse_reads_match_sequential_decode(
        tmp_path: Path, counting_capture) -> None:
    import numpy as np

    s = _settings(tmp_path)
    video = _video(tmp_path, s)
    reference = _sequential_rgb(video, counting_capture._real)
    decoder = v2v.SourceDecoder(video, cache_size=0)
    try:
        order = list(range(40))
        random.Random(7).shuffle(order)
        order += list(range(39, -1, -1))  # reverse pass
        for index in order:
            assert np.array_equal(decoder.read(index), reference[index]), index
    finally:
        decoder.close()
    # Reverse/random access needs seeks, but must stay correct and bounded.
    assert counting_capture.seeks > 0
    assert counting_capture.opens == 1


@needs_ffmpeg
def test_frame_cache_returns_identical_pixels_without_redecode(
        tmp_path: Path, counting_capture) -> None:
    import numpy as np

    s = _settings(tmp_path)
    video = _video(tmp_path, s)
    decoder = v2v.SourceDecoder(video, cache_size=2)
    try:
        first = decoder.read(10)
        before = counting_capture.reads
        again = decoder.read(10)
        assert counting_capture.reads == before  # served from cache
        assert np.array_equal(first, again)
    finally:
        decoder.close()


@needs_ffmpeg
def test_explicit_eviction_forces_redecode(tmp_path: Path,
                                           counting_capture) -> None:
    s = _settings(tmp_path)
    video = _video(tmp_path, s)
    decoder = v2v.SourceDecoder(video, cache_size=2)
    try:
        decoder.read(5)
        before = counting_capture.reads
        decoder.clear_cache()
        decoder.read(5)
        assert counting_capture.reads > before
    finally:
        decoder.close()


@needs_ffmpeg
def test_lru_eviction_bounds_cached_frames(tmp_path: Path,
                                           counting_capture) -> None:
    s = _settings(tmp_path)
    video = _video(tmp_path, s)
    decoder = v2v.SourceDecoder(video, cache_size=2)
    try:
        for index in range(6):
            decoder.read(index)
        assert len(decoder._cache) == 2  # noqa: SLF001 - bounded cache check
        before = counting_capture.reads
        decoder.read(0)  # evicted by the LRU bound -> decoded again
        assert counting_capture.reads > before
    finally:
        decoder.close()


@needs_ffmpeg
def test_error_semantics_are_preserved(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    video = _video(tmp_path, s, frames=10)
    with pytest.raises(DomainError) as excinfo:
        v2v.decode_video_frame(video, 10_000, W, H)
    assert excinfo.value.payload["code"] == "MEDIA"
    with pytest.raises(DomainError) as excinfo:
        v2v.decode_video_frame(video, -1, W, H)
    assert excinfo.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError) as excinfo:
        v2v.decode_video_frame(tmp_path / "missing.mp4", 0, W, H)
    assert excinfo.value.payload["code"] == "NOT_FOUND"


@needs_ffmpeg
def test_file_change_invalidates_the_pooled_decoder(tmp_path: Path,
                                                    counting_capture) -> None:
    s = _settings(tmp_path)
    video = _video(tmp_path, s, frames=10)
    v2v.decode_video_frame(video, 0, W, H)
    assert counting_capture.opens == 1
    # Re-encode a longer clip at the same path: new mtime/size -> new capture.
    _video(tmp_path, s, frames=20)
    v2v.decode_video_frame(video, 0, W, H)
    assert counting_capture.opens == 2
