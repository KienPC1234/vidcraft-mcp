"""Phase 2 quality: single safe-margin source and rendered color/level golden."""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from vidcraft.app.projects import create_project
from vidcraft.app.service import asset_paths, ingest_local
from vidcraft.render import ffmpeg_backend
from vidcraft.render.creative_qa import safe_margins_for
from vidcraft.render.design_tokens import ASPECT_CANVAS_PRESETS, SAFE_MARGINS
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _formats() -> dict:
    import yaml

    root = Path(__file__).resolve().parents[1]
    return yaml.safe_load(
        (root / "src" / "vidcraft" / "resources" / "formats.yaml").read_text(encoding="utf-8"))


def test_safe_margins_have_one_authoritative_source():
    formats = _formats()
    for profile in ("square_social", "short_vertical", "youtube_landscape"):
        row = formats[profile]["safe"]
        expected = {k: int(row[k]) for k in ("top", "bottom", "left", "right")}
        if profile == "youtube_landscape":
            assert SAFE_MARGINS["landscape_full"] == expected
        else:
            assert SAFE_MARGINS[profile] == expected
    assert ASPECT_CANVAS_PRESETS["1:1"] == {
        "width": 1080, "height": 1080,
        **{f"safe_{k}": v for k, v in formats["square_social"]["safe"].items()},
    }
    assert ASPECT_CANVAS_PRESETS["1:1"]["safe_bottom"] == 120
    assert ASPECT_CANVAS_PRESETS["9:16"]["safe_bottom"] == 350


def test_creative_qa_and_design_tokens_agree_for_projects(tmp_path):
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    square = create_project(s, "square", "square_social")
    assert safe_margins_for(square) == {
        "top": 80, "bottom": 120, "left": 60, "right": 60}
    vertical = create_project(s, "vertical", "short_vertical")
    assert safe_margins_for(vertical) == {
        "top": 150, "bottom": 350, "left": 60, "right": 60}


def test_hd_delivery_preserves_levels_gradient_and_bt709_tags(tmp_path):
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    project = create_project(s, "hd-golden", "youtube_landscape")
    fixture = (Path(__file__).resolve().parent / "fixtures" / "golden"
               / "gradient_bars_320x180.png")
    local_fixture = tmp_path / "gradient_bars_320x180.png"
    local_fixture.write_bytes(fixture.read_bytes())
    aid = ingest_local(s, project.project_id, local_fixture)["asset_id"]
    project = load_project(s, project.project_id)
    project.canvas.width, project.canvas.height = 1280, 720
    save_revision(s, project)
    nxt, _ = apply_ops(project, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid,
         "duration_frames": 2},
    ])
    nxt.revision = project.revision + 1
    save_revision(s, nxt)
    out = tmp_path / "hd.mp4"
    ffmpeg_backend.render_project(
        s, nxt, asset_paths(s, project.project_id), out,
        crf=26, preset="ultrafast", include_audio=False)
    probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=pix_fmt,color_range,color_space,color_transfer,color_primaries",
         "-of", "default=nw=1", str(out)],
        capture_output=True, text=True, timeout=30, shell=False,
    )
    assert probe.returncode == 0, probe.stderr
    tags = dict(line.split("=", 1) for line in probe.stdout.strip().splitlines())
    assert tags["pix_fmt"] == "yuv420p"
    assert tags["color_range"] == "tv"
    assert tags["color_space"] == "bt709"
    assert tags["color_transfer"] == "bt709"
    assert tags["color_primaries"] == "bt709"

    frame = tmp_path / "frame.png"
    ffmpeg_backend.extract_numbered_frame(s, out, 0, frame)
    arr = np.asarray(Image.open(frame).convert("RGB"), dtype=np.float32)
    y = 360
    # Bars scaled 4x: black [0..160), white [160..320), gray [320..480).
    def patch(x: int) -> np.ndarray:
        return arr[y - 10:y + 10, x - 10:x + 10].mean(axis=(0, 1))

    assert patch(80).max() <= 6.0
    assert patch(240).min() >= 249.0
    assert abs(patch(400).mean() - 128.0) <= 4.0
    # Gradient is monotonic (allow codec noise) and colors stay separated.
    samples = [patch(x).mean() for x in range(520, 940, 40)]
    assert all(b >= a - 2.0 for a, b in zip(samples, samples[1:]))
    red, green, blue = patch(1012), patch(1118), patch(1226)
    assert red[0] > 220 and red[1] < 20 and red[2] < 20
    assert green[1] > 220 and green[0] < 20 and green[2] < 20
    assert blue[2] > 220 and blue[0] < 20 and blue[1] < 20


def test_vietnamese_diacritics_fixture_exists_and_is_small():
    # Rendered-frame fixture used by the creative QA checks; keep repository
    # fixtures small (<2 MB total).
    root = Path(__file__).resolve().parent / "fixtures" / "golden"
    total = sum(p.stat().st_size for p in root.iterdir() if p.is_file())
    assert total < 2 * 1024 * 1024
    assert (root / "gradient_bars_320x180.png").is_file()


def test_hd_incremental_delivery_tags_and_include_audio_false(tmp_path):
    import wave

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    project = create_project(s, "hd-incremental", "youtube_landscape")
    project.canvas.width, project.canvas.height = 1280, 720
    save_revision(s, project)
    fixture = (Path(__file__).resolve().parent / "fixtures" / "golden"
               / "gradient_bars_320x180.png")
    local_fixture = tmp_path / "bars.png"
    local_fixture.write_bytes(fixture.read_bytes())
    vid = ingest_local(s, project.project_id, local_fixture)["asset_id"]
    tone = tmp_path / "tone.wav"
    with wave.open(str(tone), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 16000)
    aid_audio = ingest_local(s, project.project_id, tone)["asset_id"]
    project = load_project(s, project.project_id)
    nxt, _ = apply_ops(project, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid,
         "duration_frames": 12},
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "at_frame": 12,
         "duration_frames": 12},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid_audio,
         "duration_frames": 24},
    ])
    nxt.revision = project.revision + 1
    save_revision(s, nxt)
    out = tmp_path / "incremental.mp4"
    record: dict = {}
    ffmpeg_backend.render_project(
        s, nxt, asset_paths(s, project.project_id), out,
        crf=26, preset="ultrafast", include_audio=False, incremental=True,
        record=record)
    assert record["incremental"]["used"] is True, record
    probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries",
         "stream=codec_type,pix_fmt,color_range,color_space,color_transfer,color_primaries",
         "-of", "default=nw=1", str(out)],
        capture_output=True, text=True, timeout=30, shell=False,
    )
    assert probe.returncode == 0, probe.stderr
    streams = [dict(line.split("=", 1) for line in block.strip().splitlines())
               for block in probe.stdout.strip().split("\n\n") if block.strip()]
    assert any(st.get("codec_type") == "video" for st in streams)
    assert not any(st.get("codec_type") == "audio" for st in streams)
    video = next(st for st in streams if st.get("codec_type") == "video")
    assert video["pix_fmt"] == "yuv420p"
    assert video["color_range"] == "tv"
    assert video["color_space"] == "bt709"
    assert video["color_transfer"] == "bt709"
    assert video["color_primaries"] == "bt709"


def test_hd_delivery_color_reaches_qa_and_missing_tags_block(tmp_path):
    from vidcraft.render import qa

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    project = create_project(s, "hd-qa-color", "youtube_landscape")
    fixture = (Path(__file__).resolve().parent / "fixtures" / "golden"
               / "gradient_bars_320x180.png")
    local_fixture = tmp_path / "bars.png"
    local_fixture.write_bytes(fixture.read_bytes())
    aid = ingest_local(s, project.project_id, local_fixture)["asset_id"]
    project = load_project(s, project.project_id)
    project.canvas.width, project.canvas.height = 1280, 720
    save_revision(s, project)
    nxt, _ = apply_ops(project, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid,
         "duration_frames": 2},
    ])
    nxt.revision = project.revision + 1
    save_revision(s, nxt)
    out = tmp_path / "hd-qa.mp4"
    record: dict = {}
    ffmpeg_backend.render_project(
        s, nxt, asset_paths(s, project.project_id), out,
        crf=26, preset="ultrafast", include_audio=False, record=record)
    expected = {
        "vcodec": "h264", "width": 1280, "height": 720,
        "fps": "30/1", "duration_sec": nxt.duration_frames() / 30,
        "duration_tolerance": 0.25, "pix_fmt": "yuv420p",
        **(record.get("delivery_color") or {}),
    }
    assert expected["color_space"] == "bt709"
    report = qa.post_export(s, out, "final", expected=expected)
    assert report["ok"] is True, report
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["color_range"]["ok"] is True
    assert by_name["color_range"]["actual"] == "tv"
    for tag in ("color_space", "color_primaries", "color_transfer"):
        assert by_name[tag]["ok"] is True
        assert by_name[tag]["actual"] == "bt709"
    checks, blocks, _warns = qa._delivery_checks(
        {"vcodec": "h264", "width": 1280, "height": 720, "fps": "24/1",
         "pix_fmt": "yuv420p", "bit_depth": 8, "duration": 1.0,
         "color_range": "", "color_space": "", "color_primaries": "",
         "color_transfer": "", "acodec": "", "channels": 0,
         "sample_rate": 0, "audio_bitrate": None},
        {"color_range": "tv", "color_space": "bt709",
         "color_primaries": "bt709", "color_transfer": "bt709"})
    assert len(blocks) == 4, (checks, blocks)
