"""Check real V1 reference previews against production VCM hybrid delivery."""
from __future__ import annotations

import json
import subprocess
import time
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
import pytest

from vidcraft.app.assets import ingest_local, register_font_family
from vidcraft.app.projects import create_project
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.runtime import probe_render
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import PatchIn, PreviewIn
from vidcraft.mcp.tools import preview, render, timeline
from vidcraft.settings import Settings
from vidcraft.storage.store import save_revision

WIDTH, HEIGHT = 320, 180
MODULE = "org.vidcraft.tests.hybrid_transition"
OVERLAP = 8
SHOT = 24
FRAMES = SHOT * 2 - OVERLAP


def _command(argv: list[str]) -> bytes:
    result = subprocess.run(argv, capture_output=True, timeout=40, shell=False)
    assert result.returncode == 0, result.stderr.decode(errors="replace")[-600:]
    return result.stdout


def _footage(s: Settings, path: Path, color: str, hz: int, fps: Fraction) -> Path:
    _command([
        s.ffmpeg_bin, "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color={color}:s={WIDTH}x{HEIGHT}:r={fps}:d=2",
        "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration=2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path),
    ])
    return path


def _overlay(s: Settings, project_id: str, work: Path, fps: Fraction) -> tuple[str, TrustStore]:
    source = work / "overlay-src"
    source.mkdir()
    (source / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE,
        "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "index.html",
                    "seek_api": "window.VidCraft.seek", "deterministic": True, "offline": True},
        "canvas": {"width": WIDTH, "height": HEIGHT, "fps": {"num": 2 * fps.numerator, "den": fps.denominator},
                   "duration_frames": 40, "alpha_mode": "straight", "background": "transparent"},
        "entrypoints": [{"id": "overlay", "role": "overlay", "entry": "index.html",
                         "input_ports": [], "output_ports": [{"name": "rgba", "type": "video_frame"}]}],
        "license": "Apache-2.0",
    }), encoding="utf-8")
    # Module rate is twice the project rate. Every third project frame shows
    # the box at the alternate position. The non-opaque fill exposes alpha.
    (source / "index.html").write_text("""<!doctype html>
<style>
#signal { position:absolute; top:28px; width:40px; height:32px; background:#00ff0080 }
</style>
<div id="signal"></div>
<script>
window.VidCraft = {seek: (n) => {
  document.getElementById("signal").style.left = (n % 6 === 0 ? 28 : 128) + "px";
}};
</script>""", encoding="utf-8")
    modules = s.project_dir(project_id) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    package = modules / "overlay.vcm"
    build_package(source, package)
    digest = inspect_package(package)["sha256"]
    trust = TrustStore(work / "trust.json")
    trust.approve(digest, level="local", package_id=MODULE)
    return f"sha256:{digest}", trust


def _decode(path: Path) -> list[np.ndarray]:
    capture = cv2.VideoCapture(str(path))
    pictures = []
    try:
        while True:
            ok, image = capture.read()
            if not ok:
                return pictures
            pictures.append(image)
    finally:
        capture.release()


@pytest.mark.skipif(not probe_render()["configured"], reason="Managed Chromium is unavailable")
@pytest.mark.parametrize("fps", [Fraction(30, 1), Fraction(30000, 1001)], ids=["30", "ntsc"])
def test_reference_parity_vcm_over_native_crossfade_with_captions_and_audio(
    tmp_path, record_property, fps, staged_caption_font,
):
    font, family = staged_caption_font
    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),),
                        caption_fonts=(family,))
    project = create_project(settings, "hybrid-transition", "youtube_landscape")
    project.canvas.width, project.canvas.height = WIDTH, HEIGHT
    project.timebase.fps_num, project.timebase.fps_den = fps.numerator, fps.denominator
    save_revision(settings, project)
    pid = project.project_id
    font_asset = ingest_local(settings, pid, font)["asset_id"]
    register_font_family(settings, pid, [font_asset], family)
    red = ingest_local(settings, pid, _footage(settings, tmp_path / "red.mp4", "red", 440, fps))["asset_id"]
    blue = ingest_local(settings, pid, _footage(settings, tmp_path / "blue.mp4", "blue", 880, fps))["asset_id"]
    digest, trust = _overlay(settings, pid, tmp_path, fps)
    patch = PatchIn(project_id=pid, request_id="assemble-hybrid", base_revision=project.revision,
                    dry_run=True, ops=[
        {"op": "insert_clip", "track_id": "V1", "asset_id": red, "clip_id": "red",
         "at_frame": 0, "src_in": 5, "duration_frames": SHOT},
        {"op": "insert_clip", "track_id": "V1", "asset_id": blue, "clip_id": "blue",
         "at_frame": SHOT, "src_in": 7, "duration_frames": SHOT},
        {"op": "set_transition", "left_clip_id": "red", "right_clip_id": "blue",
         "effect_id": "transition.crossfade", "duration_frames": OVERLAP},
        {"op": "insert_clip", "track_id": "A1", "asset_id": red, "at_frame": 0,
         "src_in": 5, "duration_frames": SHOT},
        {"op": "insert_clip", "track_id": "A1", "asset_id": blue, "at_frame": SHOT,
         "src_in": 7, "duration_frames": SHOT},
        {"op": "add_text", "text": "HYBRID", "start_frame": 0,
         "duration_frames": SHOT * 2, "style_id": "caption.punchy_vi"},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE,
         "module_hash": digest, "entrypoint": "overlay", "at_frame": 12, "duration_frames": 12},
        {"op": "add_vcm_clip", "track_id": "O1", "module_id": MODULE,
         "module_hash": digest, "entrypoint": "overlay", "at_frame": 34, "duration_frames": 8, "src_in": 1},
    ])
    dry = timeline.timeline_patch_impl(settings, trust, patch)
    assert dry["ok"], dry
    applied = timeline.timeline_patch_impl(settings, trust, patch.model_copy(update={"dry_run": False}))
    assert applied["ok"], applied
    revision = applied["revision"]

    first_preview = PreviewIn(project_id=pid, revision=revision, frame=18,
                              quality="full", inline=False, allow_v1_fallback=False)
    refused = preview.preview_impl(settings, trust, first_preview)
    assert not refused["ok"] and refused["error"]["code"] == "UNSUPPORTED", refused

    export = render.render_export_impl(settings, trust, pid, strict=True, crf=18,
                                       preset="veryfast", resolution=f"{WIDTH}x{HEIGHT}")
    assert export["ok"], export
    data = export["data"]
    deadline = time.monotonic() + 100
    while True:
        job = timeline.job_get_impl(settings, pid, data["job_id"])["data"]["job"]
        if job["status"] == "completed":
            delivery = Path(job["artifacts"]["export"])
            break
        assert job["status"] in {"queued", "running"} and time.monotonic() < deadline, job
        time.sleep(data["poll_interval_ms"] / 1000)
    pictures = _decode(delivery)
    assert len(pictures) == FRAMES

    clock = json.loads(_command([
        settings.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate,time_base:frame=pts",
        "-of", "json", str(delivery),
    ]))
    stream = clock["streams"][0]
    assert Fraction(stream["avg_frame_rate"]) == fps
    timebase = Fraction(stream["time_base"])
    assert [int(item["pts"]) * timebase for item in clock["frames"]] == [
        frame / fps for frame in range(FRAMES)
    ]

    evidence = []
    for frame in (18, 39, 12, 15, 19, 0, 20, 17, 23, 24, 21, 22, 25, 26, 28, 33, 34, 18):
        args = first_preview.model_copy(update={"frame": frame, "allow_v1_fallback": True})
        result = preview.preview_impl(settings, trust, args)
        assert result["ok"], result
        item = result["data"]
        assert item["render_backend"] == "v1-preview", item
        assert Fraction(item["timestamp_num"], item["timestamp_den"]) == frame / fps
        actual = cv2.imread(item["path"])
        wanted = pictures[frame]
        # Solid cells minimize codec error. The screenshot fallback encodes at
        # a different CRF so the full image also allows caption edge ringing.
        abs_error = np.abs(actual.astype(np.int16) - wanted.astype(np.int16))
        error = float(abs_error.mean())
        assert error < 5, (frame, error)
        for picture in (actual, wanted):
            assert int((picture[95:, :, :].min(axis=2) > 190).sum()) > 20, frame
            base = picture[4:24, 225:250].mean(axis=(0, 1))
            if frame < 16:
                assert base[2] > 240 and base[0] < 12, (frame, base)
            elif 17 <= frame <= 21:
                assert base[0] > 15 and base[2] > 15, (frame, base)
            elif frame >= 24:
                assert base[0] > 240 and base[2] < 12, (frame, base)
            # The outgoing clip ends exactly at the authored fold boundary
            # and stays visible on frames 22 and 23. The incoming-side
            # 34..42 clip shifts to 26..34 and starts at source frame 1.
            # Check the expected local animation sample and 50% alpha at
            # both brush locations, including the first excluded frame.
            local = (frame - 12 if 12 <= frame < 24 else
                     1 + frame - 26 if 26 <= frame < 34 else None)
            active_x = None if local is None else (32 if local % 3 == 0 else 132)
            for x in (32, 132):
                cell = picture[32:56, x:x + 28].mean(axis=(0, 1))
                expected = (base + np.array([0, 255, 0])) / 2 if x == active_x else base
                assert np.allclose(cell, expected, atol=12), (frame, x, cell, expected)
        (tmp_path / f"preview-{frame:02}.png").write_bytes(Path(item["path"]).read_bytes())
        assert cv2.imwrite(str(tmp_path / f"delivery-{frame:02}.png"), wanted)
        evidence.append({"frame": frame, "render_ms": item["render_ms"],
                         "cache_hit": item["cache_hit"], "diff": round(error, 3)})
    assert evidence[-1]["cache_hit"]
    record_property("frame_comparisons", json.dumps(evidence))

    beyond = preview.preview_impl(settings, trust, first_preview.model_copy(update={
        "frame": FRAMES, "allow_v1_fallback": True,
    }))
    assert not beyond["ok"] and beyond["error"]["code"] == "SCHEMA", beyond
    collapsed = PatchIn(project_id=pid, request_id="ambiguous-overlay", base_revision=revision,
                        dry_run=True, ops=[
        {"op": "add_track", "track_id": "O2", "type": "overlay"},
        {"op": "add_vcm_clip", "clip_id": "collapsed", "track_id": "O2", "module_id": MODULE,
         "module_hash": digest, "entrypoint": "overlay", "at_frame": 20, "duration_frames": 7},
    ])
    dry = timeline.timeline_patch_impl(settings, trust, collapsed)
    assert dry["ok"], dry
    applied = timeline.timeline_patch_impl(settings, trust, collapsed.model_copy(update={"dry_run": False}))
    assert applied["ok"], applied
    refused = preview.preview_impl(settings, trust, first_preview.model_copy(update={
        "frame": 20, "revision": applied["revision"], "allow_v1_fallback": True,
    }))
    assert not refused["ok"] and refused["error"]["code"] == "UNSUPPORTED", refused
    assert refused["error"]["location"]["clip_id"] == "collapsed", refused

    assert trust.revoke(digest)
    revoked = preview.preview_impl(settings, trust, first_preview.model_copy(update={
        "revision": applied["revision"], "allow_v1_fallback": True,
    }))
    assert not revoked["ok"] and revoked["error"]["code"] == "VCM_UNTRUSTED", revoked

    pcm = _command([settings.ffmpeg_bin, "-v", "error", "-i", str(delivery),
                    "-vn", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"])
    audio = np.frombuffer(pcm, dtype="<f4")
    # AAC decode can include up to one padded packet. Check duration at that
    # granularity and inspect the actual tones on both sides of the fold.
    assert abs(len(audio) - round(FRAMES / fps * 48000)) <= 1024
    for start, red_expected, blue_expected in ((0.30, True, False), (0.59, True, True),
                                               (1.02, False, True)):
        samples = audio[round(start * 48000):round((start + 0.10) * 48000)]
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        assert (spectrum[44] > 25) == red_expected, (start, spectrum[44], spectrum[88])
        assert (spectrum[88] > 25) == blue_expected, (start, spectrum[44], spectrum[88])
