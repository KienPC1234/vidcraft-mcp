"""Phase 5A image-sequence validation and lossless handoff."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.media.sequence import parse_fps, scan_image_sequence
from vidcraft.settings import Settings
from vidcraft.storage.jobs import Cancelled

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _frames(root: Path, count: int = 4, *, size=(160, 90), mode="RGBA", start=1,
            pattern="frame_{:04d}.png") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for n in range(start, start + count):
        color = (20 * (n % 7), 80, 120, 120 + (n % 3) * 40) if mode == "RGBA" else (
            20 * (n % 7), 80, 120)
        Image.new(mode, size, color).save(root / pattern.format(n))
    return root


def _expect_error(fn, code: str, reason: str | None = None) -> DomainError:
    with pytest.raises(DomainError) as exc:
        fn()
    assert exc.value.payload["code"] == code, exc.value.payload
    if reason:
        assert exc.value.payload["details"].get("reason") == reason
    return exc.value


def test_scan_png_sequence_alpha_and_deterministic_order(tmp_path):
    s = _settings(tmp_path)
    directory = _frames(tmp_path / "seq", 5)
    info = scan_image_sequence(s, directory, fps="24/1", start_frame=1)
    assert info["frame_count"] == 5
    assert info["start_frame"] == 1 and info["end_frame"] == 5
    assert info["width"] == 160 and info["height"] == 90
    assert info["has_alpha"] is True and info["mixed_alpha"] is False
    assert info["pattern"] == "frame_%04d.png"
    assert (info["fps_num"], info["fps_den"]) == (24, 1)


def test_parse_fps_accepts_rational_and_decimal_and_rejects_bad_values():
    assert parse_fps("30000/1001") == (30000, 1001)
    assert parse_fps("24") == (24, 1)
    assert parse_fps("23.976")[0] / parse_fps("23.976")[1] == pytest.approx(23.976)
    for bad in ("", "0", "-24", "abc", "1/0", "1000"):
        _expect_error(lambda b=bad: parse_fps(b), "SCHEMA")


def test_missing_frame_is_reported_never_padded(tmp_path):
    s = _settings(tmp_path)
    directory = _frames(tmp_path / "seq", 4)
    (directory / "frame_0002.png").unlink()
    err = _expect_error(
        lambda: scan_image_sequence(s, directory, fps="24", start_frame=1),
        "MEDIA", "SEQUENCE_MISSING_FRAMES")
    assert err.payload["details"]["missing_frames"] == [2]
    assert err.payload["details"]["missing_count"] == 1


def test_missing_leading_frames_vs_start_frame(tmp_path):
    s = _settings(tmp_path)
    directory = _frames(tmp_path / "seq", 3, start=5)
    err = _expect_error(
        lambda: scan_image_sequence(s, directory, fps="24", start_frame=2),
        "MEDIA", "SEQUENCE_MISSING_FRAMES")
    assert err.payload["details"]["missing_frames"] == [2, 3, 4]
    _expect_error(
        lambda: scan_image_sequence(s, directory, fps="24", start_frame=6),
        "MEDIA", "SEQUENCE_START_FRAME_MISMATCH")


def test_duplicate_frame_number_is_rejected(tmp_path):
    s = _settings(tmp_path)
    directory = _frames(tmp_path / "seq", 2)
    shutil.copyfile(directory / "frame_0001.png", directory / "frame_1.png")
    err = _expect_error(
        lambda: scan_image_sequence(s, directory, fps="24", start_frame=1),
        "MEDIA", "SEQUENCE_DUPLICATE_FRAMES")
    dup = err.payload["details"]["duplicates"][0]
    assert dup["frame"] == 1 and set(dup["files"]) == {"frame_0001.png", "frame_1.png"}


def test_inconsistent_dimensions_are_rejected(tmp_path):
    s = _settings(tmp_path)
    directory = _frames(tmp_path / "seq", 3)
    Image.new("RGBA", (161, 90), (1, 2, 3, 4)).save(directory / "frame_0003.png")
    err = _expect_error(
        lambda: scan_image_sequence(s, directory, fps="24", start_frame=1),
        "MEDIA", "SEQUENCE_INCONSISTENT_DIMENSIONS")
    assert err.payload["details"]["expected"] == [160, 90]
    assert err.payload["details"]["actual"] == [161, 90]


def test_padding_mismatch_prefix_mismatch_and_mixed_extensions(tmp_path):
    s = _settings(tmp_path)
    pad = _frames(tmp_path / "pad", 2, pattern="frame_{:03d}.png")
    Image.new("RGBA", (160, 90), (1, 1, 1, 1)).save(pad / "frame_02.png")
    (pad / "frame_002.png").unlink()
    _expect_error(lambda: scan_image_sequence(s, pad, fps="24", start_frame=1),
                  "MEDIA", "SEQUENCE_PADDING_MISMATCH")
    pref = tmp_path / "pref"
    pref.mkdir()
    Image.new("RGB", (160, 90), (1, 2, 3)).save(pref / "a_0001.png")
    Image.new("RGB", (160, 90), (1, 2, 3)).save(pref / "b_0002.png")
    _expect_error(lambda: scan_image_sequence(s, pref, fps="24", start_frame=1),
                  "MEDIA", "SEQUENCE_PREFIX_MISMATCH")
    mixed = _frames(tmp_path / "mixed", 2)
    Image.new("RGB", (160, 90), (1, 2, 3)).save(mixed / "frame_0003.jpg")
    _expect_error(lambda: scan_image_sequence(s, mixed, fps="24", start_frame=1),
                  "MEDIA", "SEQUENCE_MIXED_EXTENSIONS")


def test_unnumbered_frame_and_exr_are_rejected(tmp_path):
    s = _settings(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    Image.new("RGB", (160, 90)).save(plain / "cover.png")
    _expect_error(lambda: scan_image_sequence(s, plain, fps="24", start_frame=1),
                  "MEDIA", "SEQUENCE_FRAME_NAME")
    exr = tmp_path / "exr"
    exr.mkdir()
    (exr / "frame_0001.exr").write_bytes(b"not decoded")
    _expect_error(lambda: scan_image_sequence(s, exr, fps="24", start_frame=1),
                  "UNSUPPORTED")


def test_sequence_path_security_symlink_and_outside_roots(tmp_path):
    s = _settings(tmp_path)
    outside = tmp_path.parent / f"outside-seq-{tmp_path.name}"
    outside.mkdir(exist_ok=True)
    try:
        target = _frames(outside / "seq", 2)
        _expect_error(
            lambda: scan_image_sequence(s, target, fps="24", start_frame=1),
            "POLICY")
        inside = _frames(tmp_path / "seq", 2)
        (inside / "frame_0003.png").symlink_to(inside / "frame_0001.png")
        _expect_error(
            lambda: scan_image_sequence(s, inside, fps="24", start_frame=1),
            "POLICY")
    finally:
        shutil.rmtree(outside, ignore_errors=True)


def test_sequence_max_frames_and_start_param_validation(tmp_path):
    s = _settings(tmp_path)
    directory = _frames(tmp_path / "seq", 3)
    _expect_error(lambda: scan_image_sequence(s, directory, fps="24", start_frame=None),
                  "SCHEMA")
    _expect_error(
        lambda: scan_image_sequence(s, directory, fps="24", start_frame=1, max_frames=2),
        "POLICY")


def test_sparse_frame_span_is_bounded_without_materializing_ranges(tmp_path):
    s = _settings(tmp_path)
    directory = tmp_path / "sparse"
    directory.mkdir()
    Image.new("RGBA", (160, 90), (1, 2, 3, 4)).save(directory / "frame_0000.png")
    Image.new("RGBA", (160, 90), (5, 6, 7, 8)).save(directory / "frame_9999999999.png")
    err = _expect_error(
        lambda: scan_image_sequence(s, directory, fps="24", start_frame=0),
        "POLICY", "SEQUENCE_FRAME_SPAN_TOO_LARGE")
    assert err.payload["details"]["span"] == 10_000_000_000


def test_percent_prefix_rejected_and_mixed_alpha_order_independent(tmp_path):
    s = _settings(tmp_path)
    pct = tmp_path / "pct"
    pct.mkdir()
    for i in (1, 2):
        Image.new("RGB", (64, 64), (1, 2, 3)).save(pct / f"shot%20_{i:04d}.png")
    _expect_error(lambda: scan_image_sequence(s, pct, fps="24", start_frame=1),
                  "MEDIA", "SEQUENCE_PREFIX_INVALID")
    mixed = tmp_path / "mixed_alpha"
    mixed.mkdir()
    Image.new("RGB", (64, 64), (1, 2, 3)).save(mixed / "f_0001.png")
    Image.new("RGBA", (64, 64), (1, 2, 3, 100)).save(mixed / "f_0002.png")
    info = scan_image_sequence(s, mixed, fps="24", start_frame=1)
    assert info["has_alpha"] is True and info["mixed_alpha"] is True


def test_non_regular_frame_is_rejected(tmp_path):
    import os

    s = _settings(tmp_path)
    directory = _frames(tmp_path / "fifo_seq", 2)
    fifo = directory / "frame_0003.png"
    try:
        os.mkfifo(fifo)
    except (AttributeError, OSError):
        pytest.skip("FIFO creation unavailable")
    _expect_error(lambda: scan_image_sequence(s, directory, fps="24", start_frame=1),
                  "MEDIA", "SEQUENCE_FRAME_NOT_REGULAR")


def test_scan_cancellation_is_observable(tmp_path):
    s = _settings(tmp_path)
    directory = _frames(tmp_path / "seq", 6)
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] >= 2

    with pytest.raises(Cancelled):
        scan_image_sequence(s, directory, fps="24", start_frame=1, is_cancelled=cancel)


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for sequence encode")
def test_ingest_png_sequence_lossless_mov_and_project_metadata(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "seq", profile="youtube_landscape", media_mode="link")
    pid = project.project_id
    directory = _frames(tmp_path / "seq", 4)
    meta = ingest_local(s, pid, directory, mode="project",
                        sequence_fps="24/1", sequence_start_frame=1)
    assert meta["kind"] == "video"
    assert meta["origin"] == "local_sequence"
    assert meta["media_mode"] == "copy"
    assert meta["rel"] == f"source/{meta['asset_id']}"
    assert meta["width"] == 160 and meta["height"] == 90
    assert meta["has_alpha"] is True
    assert meta["nb_frames_int"] == 4
    assert meta["source_sequence"]["frame_count"] == 4
    assert meta["source_sequence"]["fps_num"] == 24
    assert (s.project_dir(pid) / meta["rel"]).is_file()
    manifest = get_assets_manifest(s, pid)
    assert manifest[meta["asset_id"]]["sha256"] == meta["sha256"]
    assert not (s.project_dir(pid) / "source" / "frame_0001.png").exists()


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for sequence encode")
def test_ingest_sequence_cancellation_cleans_partial_output(tmp_path):
    s = _settings(tmp_path)
    pid = create_project(s, "seqcancel", profile="youtube_landscape").project_id
    directory = _frames(tmp_path / "seq", 3)
    calls = {"n": 0}

    def cancel():
        # Allow the per-frame scan checks, cancel as soon as FFmpeg starts.
        calls["n"] += 1
        return calls["n"] > 3

    with pytest.raises(Cancelled):
        ingest_local(s, pid, directory, sequence_fps="24/1",
                     sequence_start_frame=1, is_cancelled=cancel)
    assert get_assets_manifest(s, pid) == {}
    assert list((s.project_dir(pid) / "source").glob("*")) == []


def test_ingest_sequence_requires_explicit_fps_and_start(tmp_path):
    s = _settings(tmp_path)
    pid = create_project(s, "seqreq").project_id
    directory = _frames(tmp_path / "seq", 2)
    _expect_error(lambda: ingest_local(s, pid, directory, sequence_start_frame=1),
                  "SCHEMA")
    _expect_error(lambda: ingest_local(s, pid, directory, sequence_fps="24"),
                  "SCHEMA")
    single = tmp_path / "single.png"
    Image.new("RGB", (64, 64)).save(single)
    _expect_error(
        lambda: ingest_local(s, pid, single, mode="copy",
                             sequence_fps="24", sequence_start_frame=1),
        "SCHEMA")


@pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg required for sequence encode")
def test_ingest_opaque_jpeg_sequence_reports_no_alpha(tmp_path):
    s = _settings(tmp_path)
    pid = create_project(s, "seqjpg", profile="square_social").project_id
    directory = _frames(tmp_path / "seqjpg", 3, mode="RGB", pattern="shot_{:03d}.jpg")
    meta = ingest_local(s, pid, directory, sequence_fps="30000/1001",
                        sequence_start_frame=1)
    assert meta["kind"] == "video"
    assert meta["has_alpha"] is False
    assert meta["source_sequence"]["fps_num"] == 30000
    assert meta["source_sequence"]["fps_den"] == 1001
    assert meta["source_sequence"]["frame_count"] == 3
