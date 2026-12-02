"""Wave 1 video-correctness regressions (Agent C).

Rational source clocks, rate-aware splits, content-validated segment cache,
post-shrink overlay windows, VFR honesty, silent-project tolerance.

Unit tests are pure (no ffmpeg). Render tests need a real ffmpeg binary and
use small synthetic lavfi/PNG fixtures generated at test time — no network,
no committed binaries.
"""
from __future__ import annotations

import shutil
import subprocess
from fractions import Fraction

import pytest

from vidcraft.domain.models import Clip, Timebase, Track
from vidcraft.domain.timebase import RationalRate, parse_rate
from vidcraft.render import ffmpeg_backend as _be
from vidcraft.timeline.handlers.context import split_clip

ffmpeg = shutil.which("ffmpeg")
ffprobe = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(
    not ffmpeg or not ffprobe, reason="needs real ffmpeg/ffprobe")


def _clip(**kw):
    base = dict(id="c1", asset_id="a1", track_id="V1",
                src_in=0, src_out=100, src_rate_num=30, src_rate_den=1,
                start_frame=0, duration_frames=100)
    base.update(kw)
    return Clip(**base)


# ------------------------------------------------------- C-parse ---

def test_parse_rate_ntsc_decimals():
    """Broadcast labels map to exact rationals, never int() truncation."""
    assert (parse_rate("23.976").num, parse_rate("23.976").den) == (24000, 1001)
    assert (parse_rate("29.97").num, parse_rate("29.97").den) == (30000, 1001)
    assert (parse_rate("47.952").num, parse_rate("47.952").den) == (48000, 1001)
    assert (parse_rate("59.94").num, parse_rate("59.94").den) == (60000, 1001)
    assert (parse_rate("119.88").num, parse_rate("119.88").den) == (120000, 1001)


def test_parse_rate_no_regressions():
    """Rational, integer, dict and RationalRate inputs keep working; plain
    decimals stay exact instead of truncating (old int(float("25.5")) == 25)."""
    r = parse_rate("30000/1001")
    assert (r.num, r.den) == (30000, 1001)
    assert parse_rate("24") == RationalRate(24, 1)
    assert parse_rate({"fps_num": 30000, "fps_den": 1001}) == RationalRate(30000, 1001)
    assert parse_rate(RationalRate(25, 1)) == RationalRate(25, 1)
    assert parse_rate("25.5") == RationalRate(51, 2)


def test_parse_rate_rejects_garbage():
    with pytest.raises(ValueError):
        parse_rate("bogus")
    with pytest.raises(ValueError):
        parse_rate("")
    with pytest.raises(ValueError):
        parse_rate("0")


# ------------------------------------------------------- C1 seek ---

def test_seek_25fps_src_on_30fps_timeline():
    """ss == src_in * src_den / src_num (exact), not src_in / project_fps."""
    assert _be._stamped_src_rate(
        {"src_rate_num": 25, "src_rate_den": 1}, 30, 1) == (25, 1)
    assert _be._seek_sec(50, 25, 1) == Fraction(2, 1)
    assert f"{float(_be._seek_sec(50, 25, 1)):.3f}" == "2.000"
    # NTSC exactness: 15000 frames @30000/1001 == 1001/2 s (never float).
    assert _be._seek_sec(15000, 30000, 1001) == Fraction(1001, 2)


def test_unstamped_params_fall_back_to_project_rate():
    """Missing/invalid stamps keep the legacy project-fps seek, exactly."""
    assert _be._stamped_src_rate({}, 30, 1) == (30, 1)
    assert _be._stamped_src_rate(
        {"src_rate_num": 0, "src_rate_den": 0}, 30, 1) == (30, 1)
    legacy = f"{7 / 30:.3f}"
    assert f"{float(_be._seek_sec(7, 30, 1)):.3f}" == legacy


def test_overlay_seek_uses_src_rate():
    """Overlay nodes read the same stamped clock (unit); unstamped overlays
    keep the legacy project-fps value (render behavior byte-identical)."""
    assert _be._seek_sec(25, 25, 1) == 1  # 25 src frames @25fps == 1 s
    assert _be._stamped_src_rate(
        {"src_rate_num": 25, "src_rate_den": 1}, 30, 1) == (25, 1)
    assert _be._stamped_src_rate({}, 30, 1) == (30, 1)


# ------------------------------------------------------- C-split ---

def test_split_clip_speed2_mixed_rates():
    """Speed 2 on a 25 fps source over 30 project frames consumes 50 source
    frames — the right half starts at src_in + 50, not + 30."""
    track = Track(id="V1", type="video", clips=[])
    c = _clip(src_in=0, src_rate_num=25, src_rate_den=1,
              duration_frames=60, speed=2.0)
    track.clips.append(c)
    right = split_clip(track, c, 30, Fraction(30, 1))
    assert right.src_in == 50
    assert c.src_out == 50
    assert c.duration_frames == 30 and right.duration_frames == 30


def test_split_clip_matches_legacy_when_rates_equal_and_speed1():
    """Speed 1 with src rate == project rate is exactly the legacy 1:1."""
    for proj, src, speed in ((Fraction(30, 1), (30, 1), 1.0),
                             (Fraction(30000, 1001), (30000, 1001), 1.0)):
        track = Track(id="V1", type="video", clips=[])
        c = _clip(src_in=10, src_rate_num=src[0], src_rate_den=src[1],
                  duration_frames=60, speed=speed)
        track.clips.append(c)
        right = split_clip(track, c, 25, proj)
        assert (right.src_in, c.src_out) == (35, 35)


def test_split_clip_without_proj_rate_keeps_legacy():
    """Old 3-arg callers (handlers) get byte-identical 1:1 behavior."""
    track = Track(id="V1", type="video", clips=[])
    c = _clip(src_in=10, duration_frames=60, speed=2.0)
    track.clips.append(c)
    right = split_clip(track, c, 30)
    assert (right.src_in, c.src_out) == (40, 40)


def test_split_clip_accepts_timebase():
    track = Track(id="V1", type="video", clips=[])
    c = _clip(src_in=0, src_rate_num=25, src_rate_den=1,
              duration_frames=60, speed=2.0)
    track.clips.append(c)
    right = split_clip(track, c, 30, Timebase(fps_num=30, fps_den=1))
    assert right.src_in == 50


# ------------------------------------------------------- C-cache ---

def _extra(**kw):
    params = {"asset_id": "a", "src_in": 0, "effects": [], "motion": {},
              "speed": 1.0, "speed_curve": [], "speed_interp": "linear",
              "masks": []}
    params.update(kw)
    return _be._seg_extra(params, {"transform": {}}, {"edit_stack": []}, 1.0)


def test_seg_extra_restamp_changes_key():
    """Re-stamping src_rate re-keys the segment; unstamped plans omit the
    field and keep their existing cache keys (no mass invalidation)."""
    legacy = _be._canonical(_extra())
    assert "src_rate" not in _extra()
    stamped_25 = _be._canonical(_extra(src_rate_num=25, src_rate_den=1))
    stamped_30 = _be._canonical(_extra(src_rate_num=30, src_rate_den=1))
    assert stamped_25 != stamped_30
    assert stamped_25 != legacy and stamped_30 != legacy


def test_seg_usable_rejects_truncated(tmp_path):
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws")
    assert _be._seg_usable(s, tmp_path / "missing.mp4") is False


def test_seg_usable_rejects_partial_bytes(tmp_path):
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws")
    partial = tmp_path / "seg_partial.mp4"
    partial.write_bytes(b"\x00\x00\x00\x1cftypisom" + b"\x00" * 64)
    assert _be._seg_usable(s, partial) is False
    empty = tmp_path / "seg_empty.mp4"
    empty.write_bytes(b"")
    assert _be._seg_usable(s, empty) is False


def test_atomic_path_publishes_once(tmp_path):
    final = tmp_path / "seg_abc.mp4"
    with _be._atomic_path(final) as tmp:
        assert tmp.parent == tmp_path and tmp != final
        tmp.write_bytes(b"bytes-v1")
        assert not final.exists()  # invisible until replace
    assert final.read_bytes() == b"bytes-v1"
    assert list(tmp_path.glob("*.tmp-*")) == []


@needs_ffmpeg
def test_seg_usable_accepts_decoded_render(tmp_path):
    """A real decodable mp4 probes usable; truncating it flips to miss."""
    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws")
    good = tmp_path / "good.mp4"
    subprocess.run([s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=red:s=64x64:r=30:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(good)],
                   check=True, timeout=60)
    assert _be._seg_usable(s, good) is True
    bad = tmp_path / "trunc.mp4"
    bad.write_bytes(good.read_bytes()[:512])
    assert _be._seg_usable(s, bad) is False


# ------------------------------------------------------- VFR honesty ---

def test_vfr_remap_guard_refuses_rate_remap():
    info = {"vfr_suspect": True}
    # Plain trim at speed 1 still renders (VFR E2E contract).
    _be._vfr_remap_guard(info, where="clip v", src_in=30, speed=1.0)
    _be._vfr_remap_guard({}, where="clip v", src_in=30, speed=2.0)
    for kw in ({"speed": 2.0},
               {"speed": 1.0, "curve": [{"frame": 0, "rate": 2.0}]},
               {"speed": 1.0, "effects": [{"id": "time.reverse", "params": {}}]},
               {"speed": 1.0, "effects": [{"id": "time.freeze",
                                           "params": {"hold_frame": "last"}}]}):
        with pytest.raises(RuntimeError, match="VFR_REMAP_UNSUPPORTED"):
            _be._vfr_remap_guard(info, where="clip v", **kw)


# ------------------------------------------------------- renders ---

def _project_with_images(s, tmp_path, name="wave1", profile="square_social"):
    from PIL import Image

    from vidcraft.app.service import create_project, ingest_local
    from vidcraft.storage.store import load_project

    p = create_project(s, name, profile)
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    Image.new("RGB", (160, 160), (200, 60, 60)).save(src / "a.png")
    Image.new("RGB", (160, 160), (60, 120, 200)).save(src / "b.png")
    aids = [ingest_local(s, p.project_id, f)["asset_id"]
            for f in sorted(src.glob("*.png"))]
    return load_project(s, p.project_id), aids


@needs_ffmpeg
def test_silent_asset_render_has_no_audio_stream(tmp_path):
    """Image-only project: no audio stream in the delivery, and the QA /
    decode path tolerates it (audio_absent is an honest note, not a block)."""
    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.render import ffmpeg_backend, qa as QA
    from vidcraft.settings import Settings
    from vidcraft.storage.store import save_revision
    from vidcraft.timeline.transaction import apply_ops

    s = Settings(data_dir=tmp_path / "ws")
    p, (a, _b) = _project_with_images(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a,
         "duration_frames": 30},
    ])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    out = s.project_dir(p.project_id) / "renders" / "silent.mp4"
    ffmpeg_backend.render_project(
        s, nxt, asset_paths(s, p.project_id), out, crf=30, preset="ultrafast",
        asset_meta=get_assets_manifest(s, p.project_id))
    assert out.exists() and out.stat().st_size > 1000
    probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "csv=p=0", str(out)],
        capture_output=True, text=True, timeout=30, check=True)
    types = {line.strip() for line in probe.stdout.splitlines() if line.strip()}
    assert types == {"video"}
    post = QA.post_export(s, out)
    assert post["ok"], post["blocks"]
    assert any(i.get("kind") == "audio_absent" for i in post["issues"])


@needs_ffmpeg
def test_overlay_window_survives_xfade_shrink(tmp_path):
    """Crossfade shrinks the output; the overlay enable window rides the
    post-shrink clock (no crash, duration accounts the fold exactly)."""
    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.domain.models import Track as _T
    from vidcraft.render import ffmpeg_backend
    from vidcraft.settings import Settings
    from vidcraft.storage.store import save_revision
    from vidcraft.timeline.transaction import apply_ops

    s = Settings(data_dir=tmp_path / "ws")
    p, (a, b) = _project_with_images(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": a,
         "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "asset_id": b,
         "at_frame": 30, "duration_frames": 30},
    ])
    v1 = nxt.track("V1").clips
    nxt2, _ = apply_ops(nxt, [{
        "op": "set_transition", "left_clip_id": v1[0].id,
        "right_clip_id": v1[1].id, "effect_id": "transition.crossfade",
        "duration_frames": 6,
    }])
    nxt2.tracks.append(_T(id="V2", type="overlay"))
    nxt3, _ = apply_ops(nxt2, [{"op": "insert_clip", "track_id": "V2",
                               "asset_id": a, "duration_frames": 60}])
    nxt3.revision = p.revision + 1
    save_revision(s, nxt3)
    out = s.project_dir(p.project_id) / "renders" / "xfade_ov.mp4"
    ffmpeg_backend.render_project(
        s, nxt3, asset_paths(s, p.project_id), out, crf=30, preset="ultrafast",
        asset_meta=get_assets_manifest(s, p.project_id))
    assert out.exists() and out.stat().st_size > 1000
    probe = subprocess.run(
        [s.ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(out)],
        capture_output=True, text=True, timeout=30, check=True)
    # 60 frames @30fps minus the 6-frame fold == 1.8 s.
    assert abs(float(probe.stdout.strip()) - 1.8) < 0.3
