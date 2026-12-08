"""Wave 2 backend completion (Agent R2): adjustment-layer xfade shift,
audio-bed post-shrink timing, VFR-guard coverage, zero-transition parity.

Graph-string tests compile the filter graphs with a stubbed runner (no
ffmpeg binary needed); render tests need a real ffmpeg and use small
synthetic fixtures generated at test time — no network, no binaries.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from vidcraft.domain.models import (
    Canvas,
    Clip,
    EffectInstance,
    Project,
    Timebase,
    Track,
    Transition,
)
from vidcraft.render import compiler
from vidcraft.render import ffmpeg_backend as _be

ffmpeg = shutil.which("ffmpeg")
ffprobe = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(
    not ffmpeg or not ffprobe, reason="needs real ffmpeg/ffprobe"
)


def test_runner_handles_large_stderr_and_reaps_the_child():
    child = []
    with pytest.raises(RuntimeError, match="render failure marker") as caught:
        _be._run(
            [sys.executable, "-c",
             "import sys; sys.stderr.write('x' * 1048576 + 'render failure marker'); sys.exit(1)"],
            timeout=5, on_proc=child.append,
        )
    assert len(str(caught.value)) < 2100
    assert child[0].poll() == 1
    assert child[-1] is None


# ------------------------------------------------------------- builders ---


def _clip(
    cid: str,
    tid: str,
    *,
    start: int = 0,
    duration: int = 60,
    asset: str = "img_a",
    **kw,
) -> Clip:
    return Clip(
        id=cid,
        asset_id=asset,
        track_id=tid,
        start_frame=start,
        duration_frames=duration,
        src_in=0,
        src_out=duration,
        **kw,
    )


def _project(tracks: list[Track], transitions=None) -> Project:
    return Project(
        project_id="wave2",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=640, height=360),
        tracks=tracks,
        transitions=list(transitions or []),
    )


def _png(path, color=(200, 60, 60)):
    from PIL import Image

    Image.new("RGB", (160, 160), color).save(path)
    return path


def _sine_wav(s, path, dur: float = 1.0):
    r = subprocess.run(
        [
            s.ffmpeg_bin,
            "-hide_banner",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={dur}",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        shell=False,
    )
    assert r.returncode == 0, r.stderr[:200]
    return path


def _settings(tmp_path):
    from vidcraft.settings import Settings

    return Settings(data_dir=tmp_path / "ws")


def _capture(monkeypatch):
    """Stub the ffmpeg runner; record compiled argv (pure, no binary).

    The stub touches every .mp4 target so ``_atomic_path`` can publish it;
    zero-byte files still read as cache misses (``_seg_usable`` requires
    non-empty + decodable), so no false hits, and no probe ever runs.
    """
    from pathlib import Path

    cmds: list[str] = []

    def _fake(stream, s, **kw):
        argv = stream.compile()
        cmds.append(" ".join(argv))
        for tok in argv:
            if tok.endswith(".mp4"):
                p = Path(tok)
                if p.parent.exists():
                    p.touch()

    monkeypatch.setattr(_be, "_run_graph", _fake)
    return cmds


def _render_capture(monkeypatch, tmp_path, project, assets, meta=None) -> str:
    s = _settings(tmp_path)
    cmds = _capture(monkeypatch)
    out = s.project_dir(project.project_id) / "renders" / "cap.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    got = _be.render_project(
        s, project, assets, out, crf=30, preset="ultrafast", asset_meta=meta or {}
    )
    assert got == out
    # Filter escaping (commas/colons/pipes) varies; strip it for assertions.
    return " \n".join(cmds).replace("\\", "")


def _two_clip_project(
    *,
    xfade_frames: int = 0,
    with_audio: bool = False,
    audio_start: int = 30,
    audio_asset: str = "aud",
):
    tracks = [
        Track(
            id="V1",
            type="video",
            clips=[
                _clip("c1", "V1", start=0, duration=30),
                _clip("c2", "V1", start=30, duration=30, asset="img_b"),
            ],
        ),
        Track(
            id="V2",
            type="overlay",
            clips=[
                _clip("ov1", "V2", start=0, duration=60, asset="img_a"),
            ],
        ),
        Track(
            id="G1",
            type="adjustment",
            clips=[
                Clip(
                    id="g1",
                    asset_id="",
                    track_id="G1",
                    start_frame=15,
                    duration_frames=30,
                    effects=[
                        EffectInstance(
                            id="look.brightness_contrast",
                            params={"brightness": -0.5, "contrast": 1.0},
                        )
                    ],
                ),
            ],
        ),
    ]
    if with_audio:
        tracks.append(
            Track(
                id="A1",
                type="audio",
                clips=[
                    _clip(
                        "a1", "A1", start=audio_start, duration=30, asset=audio_asset
                    ),
                ],
            )
        )
    transitions = []
    if xfade_frames:
        transitions.append(
            Transition(
                id="transition.crossfade",
                left_clip_id="c1",
                right_clip_id="c2",
                duration_frames=xfade_frames,
            )
        )
    return _project(tracks, transitions)


# ------------------------------------------------------- pure shift math ---


def test_xfade_shift_zero_spans_is_exact_zero():
    ends = {"c1": 30, "c2": 60}
    for spans in ([], None):
        for f in (0, 15, 30, 45, 60):
            assert _be._xfade_shift(f, ends, spans) == 0
    # Authored-clock formatting is untouched (byte-identical graphs).
    assert f"{15 / 30 - _be._xfade_shift(15, ends, []):.3f}" == "0.500"
    assert f"{45 / 30 - _be._xfade_shift(45, ends, []):.3f}" == "1.500"


def test_xfade_shift_applies_folded_spans():
    ends = {"c1": 30, "c2": 60}
    spans = [("c1", "c2", 6 / 30)]
    assert _be._xfade_shift(0, ends, spans) == 0
    assert _be._xfade_shift(15, ends, spans) == 0  # before the fold
    assert _be._xfade_shift(30, ends, spans) == pytest.approx(0.2)
    assert _be._xfade_shift(45, ends, spans) == pytest.approx(0.2)
    # Unknown left ids never shift (gap/ref fallback, same as overlays).
    assert _be._xfade_shift(45, {}, spans) == 0
    # Later folds accumulate.
    ends2 = {"c1": 30, "c2": 60, "c3": 90}
    spans2 = [("c1", "c2", 0.2), ("c2", "c3", 0.1)]
    assert _be._xfade_shift(75, ends2, spans2) == pytest.approx(0.3)


# ------------------------------------------------------------- VFR guard ---


def test_vfr_guard_silent_on_plain_trim():
    # Plain VFR playback at speed 1 (any src_in) renders via the rational
    # average seek — the test_vfr_e2e contract. Silent on every bed path.
    for where in ("clip v1", "overlay ov1", "audio a1"):
        _be._vfr_remap_guard({"vfr_suspect": True}, where=where, src_in=30, speed=1.0)
    _be._vfr_remap_guard({}, where="clip v", src_in=30, speed=2.0)


def test_vfr_guard_fires_on_every_remap_path():
    info = {"vfr_suspect": True}
    # V1 ramp, overlay ramp, audio-bed ramp: same vocabulary, same code.
    for where, kw in (
        ("clip v1", {"speed": 2.0}),
        ("clip v1", {"speed": 1.0, "curve": [{"frame": 0, "rate": 2.0}]}),
        ("overlay ov1", {"speed": 2.0}),
        ("overlay ov1", {"speed": 1.0, "curve": [{"frame": 0, "rate": 1.5}]}),
        ("audio a1", {"speed": 0.5}),
        (
            "audio a1",
            {
                "speed": 1.0,
                "curve": [{"frame": 0, "rate": 1.0}, {"frame": 30, "rate": 2.0}],
            },
        ),
        ("clip v1", {"speed": 1.0, "effects": [{"id": "time.reverse", "params": {}}]}),
        (
            "clip v1",
            {
                "speed": 1.0,
                "effects": [{"id": "time.freeze", "params": {"hold_frame": "last"}}],
            },
        ),
    ):
        with pytest.raises(RuntimeError, match="VFR_REMAP_UNSUPPORTED"):
            _be._vfr_remap_guard(info, where=where, **kw)


def test_adjustment_carries_no_remap_surface():
    """Adjustment layers grade the composited CFR timeline: the compiler
    stamps no source clock and no rate on them, so there is no seek-or-remap
    site for the VFR guard to cover (nothing decodes sources here)."""
    project = _two_clip_project()
    for gr in compiler.adjustment_nodes(compiler.compile_project(project)):
        assert set(gr.params) == {"effects", "transform"}
        assert "speed_curve" not in gr.params
        assert "src_in" not in gr.params


# ------------------------------------------------- graph-string capture ---


def test_zero_transition_graphs_keep_authored_windows(monkeypatch, tmp_path):
    """No transitions: overlay/adjustment enables and audio delays format
    exactly on the authored clock (byte-identical to pre-Wave-2 graphs)."""
    _png(tmp_path / "a.png")
    _png(tmp_path / "b.png", color=(60, 120, 200))
    (tmp_path / "a.wav").write_bytes(b"RIFF" + b"\x00" * 64)  # exists: bed builds
    assets = {
        "img_a": tmp_path / "a.png",
        "img_b": tmp_path / "b.png",
        "aud": tmp_path / "a.wav",
    }
    g = _render_capture(
        monkeypatch, tmp_path, _two_clip_project(with_audio=True), assets
    )
    assert "between(t,0.000,2.000)" in g  # overlay: full 60f @30fps
    assert "between(t,0.500,1.500)" in g  # adjustment: 15f..45f
    assert "adelay=1000|1000" in g  # audio at frame 30 -> 1000 ms


def test_xfade_shifts_adjustment_window(monkeypatch, tmp_path):
    """6-frame fold: the grade window rides the post-shrink clock
    (end 45f -> 1.5 s - 0.2 s = 1.3 s); the authored end must be gone."""
    _png(tmp_path / "a.png")
    _png(tmp_path / "b.png", color=(60, 120, 200))
    assets = {"img_a": tmp_path / "a.png", "img_b": tmp_path / "b.png"}
    g = _render_capture(
        monkeypatch, tmp_path, _two_clip_project(xfade_frames=6), assets
    )
    assert "between(t,0.500,1.300)" in g
    assert "between(t,0.500,1.500)" not in g
    assert "between(t,0.000,1.800)" in g  # overlay spans the shrunk output


def test_xfade_shifts_audio_delay_and_gain_base(monkeypatch, tmp_path):
    """Audio at frame 30 sits 0.2 s earlier after the fold; the gain
    envelope's absolute base shifts with it. Fades are clip-local
    (pre-delay stream) and need no shift."""
    import ffmpeg as _ff

    s = _settings(tmp_path)
    (tmp_path / "a.wav").write_bytes(b"RIFF" + b"\x00" * 64)
    tracks = [
        Track(
            id="V1",
            type="video",
            clips=[
                _clip("c1", "V1", start=0, duration=30),
                _clip("c2", "V1", start=30, duration=30),
            ],
        ),
        Track(
            id="A1",
            type="audio",
            clips=[
                _clip(
                    "a1",
                    "A1",
                    start=30,
                    duration=30,
                    asset="aud",
                    motion={
                        "gain": [
                            {"frame": 0, "value": 0.0},
                            {"frame": 30, "value": -6.0},
                        ]
                    },
                    fade_in_frames=3,
                    fade_out_frames=3,
                ),
            ],
        ),
    ]
    plan = compiler.compile_project(_project(tracks))
    assets = {"aud": tmp_path / "a.wav"}
    spans = [("c1", "c2", 6 / 30)]

    def _graph(**kw) -> str:
        mixed = _be._mix_audio_bed(s, plan, assets, 30.0, 1.8, asset_meta={}, **kw)
        assert mixed is not None
        return " ".join(_ff.output(mixed, str(tmp_path / "m.m4a")).compile()).replace(
            "\\", ""
        )

    shifted = _graph(xfade_spans=spans)
    assert "adelay=800|800" in shifted
    # Gain base: clip start 1.0 s - 0.2 s shift; keyframe times ride along.
    assert "lt(t,0.8" in shifted
    unshifted = _graph()
    assert "adelay=1000|1000" in unshifted
    assert "lt(t,1.0" in unshifted
    # Fades stay clip-local in both clocks.
    assert "afade" in shifted and "afade" in unshifted


def test_vfr_ramp_refused_on_each_bed_path(monkeypatch, tmp_path):
    """The guard fires before any ffmpeg execution (stubbed runner never
    even runs): V1 ramp, overlay ramp, audio-bed ramp."""
    _png(tmp_path / "a.png")
    _png(tmp_path / "b.png", color=(60, 120, 200))
    (tmp_path / "a.wav").write_bytes(b"RIFF" + b"\x00" * 64)
    assets = {
        "img_a": tmp_path / "a.png",
        "img_b": tmp_path / "b.png",
        "aud": tmp_path / "a.wav",
    }
    vfr = {
        "img_a": {"vfr_suspect": True},
        "img_b": {"vfr_suspect": True},
        "aud": {"vfr_suspect": True},
    }
    ramp = [{"frame": 0, "rate": 1.0}, {"frame": 30, "rate": 2.0}]

    v1_ramp = _two_clip_project(with_audio=True)
    v1_ramp.tracks[0].clips[0].speed_curve = [dict(k) for k in ramp]
    with pytest.raises(RuntimeError, match="VFR_REMAP_UNSUPPORTED"):
        _render_capture(monkeypatch, tmp_path, v1_ramp, assets, vfr)

    ov_ramp = _two_clip_project(with_audio=True)
    ov_ramp.tracks[1].clips[0].speed_curve = [dict(k) for k in ramp]
    with pytest.raises(RuntimeError, match="VFR_REMAP_UNSUPPORTED"):
        _render_capture(monkeypatch, tmp_path, ov_ramp, assets, vfr)

    au_ramp = _two_clip_project(with_audio=True)
    au_ramp.tracks[3].clips[0].speed_curve = [dict(k) for k in ramp]
    with pytest.raises(RuntimeError, match="VFR_REMAP_UNSUPPORTED"):
        _render_capture(monkeypatch, tmp_path, au_ramp, assets, vfr)


def test_vfr_plain_trim_silent_on_all_paths(monkeypatch, tmp_path):
    """Speed 1 everywhere, no curves: VFR-suspect sources on V1, overlay,
    adjustment-adjacent grade and the audio bed all render silently."""
    _png(tmp_path / "a.png")
    _png(tmp_path / "b.png", color=(60, 120, 200))
    (tmp_path / "a.wav").write_bytes(b"RIFF" + b"\x00" * 64)
    assets = {
        "img_a": tmp_path / "a.png",
        "img_b": tmp_path / "b.png",
        "aud": tmp_path / "a.wav",
    }
    vfr = {
        "img_a": {"vfr_suspect": True},
        "img_b": {"vfr_suspect": True},
        "aud": {"vfr_suspect": True},
    }
    g = _render_capture(
        monkeypatch, tmp_path, _two_clip_project(with_audio=True), assets, vfr
    )
    assert "between(t,0.500,1.500)" in g
    assert "adelay=1000|1000" in g


# ---------------------------------------------------------------- renders ---


def _probe_duration(s, path) -> float:
    import json as _json

    probe = subprocess.run(
        [
            s.ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return float(_json.loads(probe.stdout)["format"]["duration"])


def _probe_streams(s, path) -> set[str]:
    probe = subprocess.run(
        [
            s.ffprobe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return {line.strip() for line in probe.stdout.splitlines() if line.strip()}


def _frame_mean(path, at_sec: float) -> float:
    import cv2

    cap = cv2.VideoCapture(str(path))
    assert cap.isOpened()
    cap.set(cv2.CAP_PROP_POS_MSEC, at_sec * 1000)
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None
    return float(frame.mean())


@needs_ffmpeg
def test_xfade_adjustment_render_duration_and_window(tmp_path):
    """Grade 15f..45f over a 6f fold: output 1.8 s, grade visible mid-shrunk
    output but gone by 1.4 s (where the authored clock would still grade)."""
    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.timeline.transaction import apply_ops

    s = _settings(tmp_path)
    p = create_project(s, "w2adj", "square_social")
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    _png(src / "a.png", color=(200, 60, 60))
    _png(src / "b.png", color=(60, 120, 200))
    aids = [
        ingest_local(s, p.project_id, f)["asset_id"] for f in sorted(src.glob("*.png"))
    ]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(
        p,
        [
            {
                "op": "insert_clip",
                "track_id": "V1",
                "asset_id": aids[0],
                "duration_frames": 30,
            },
            {
                "op": "insert_clip",
                "track_id": "V1",
                "asset_id": aids[1],
                "at_frame": 30,
                "duration_frames": 30,
            },
        ],
    )
    v1 = nxt.track("V1").clips
    nxt2, _ = apply_ops(
        nxt,
        [
            {
                "op": "set_transition",
                "left_clip_id": v1[0].id,
                "right_clip_id": v1[1].id,
                "effect_id": "transition.crossfade",
                "duration_frames": 6,
            }
        ],
    )
    nxt3, _ = apply_ops(
        nxt2,
        [
            {"op": "add_track", "track_id": "G1", "type": "adjustment"},
            {
                "op": "insert_clip",
                "track_id": "G1",
                "asset_id": "",
                "at_frame": 15,
                "duration_frames": 30,
            },
        ],
    )
    gid = nxt3.track("G1").clips[0].id
    nxt4, _ = apply_ops(
        nxt3,
        [
            {
                "op": "set_effect",
                "clip_id": gid,
                "effect_id": "look.brightness_contrast",
                "params": {"brightness": -0.5, "contrast": 1.0},
            },
        ],
    )
    nxt4.revision = p.revision + 1
    save_revision(s, nxt4)
    out = s.project_dir(p.project_id) / "renders" / "w2adj.mp4"
    _be.render_project(
        s,
        nxt4,
        asset_paths(s, p.project_id),
        out,
        crf=30,
        preset="ultrafast",
        asset_meta=get_assets_manifest(s, p.project_id),
    )
    assert out.exists() and out.stat().st_size > 1000
    assert abs(_probe_duration(s, out) - 1.8) < 0.3
    mid, late = _frame_mean(out, 1.0), _frame_mean(out, 1.4)
    assert mid < late - 15  # graded middle is darker than the shifted-away tail


@needs_ffmpeg
def test_xfade_audio_bed_starts_on_shrunk_clock(tmp_path):
    """Sine bed authored at frame 30 starts ~0.8 s (not 1.0 s) after the
    6-frame fold; fades + gain envelope ride along without breaking."""
    from vidcraft.media import audio_dsp as _dsp

    s = _settings(tmp_path)
    _png(tmp_path / "a.png", color=(200, 60, 60))
    _png(tmp_path / "b.png", color=(60, 120, 200))
    wav = _sine_wav(s, tmp_path / "s.wav", dur=1.0)
    assets = {"img_a": tmp_path / "a.png", "img_b": tmp_path / "b.png", "aud": wav}
    tracks = [
        Track(
            id="V1",
            type="video",
            clips=[
                _clip("c1", "V1", start=0, duration=30),
                _clip("c2", "V1", start=30, duration=30, asset="img_b"),
            ],
        ),
        Track(
            id="A1",
            type="audio",
            clips=[
                _clip(
                    "a1",
                    "A1",
                    start=30,
                    duration=30,
                    asset="aud",
                    motion={
                        "gain": [
                            {"frame": 0, "value": 0.0},
                            {"frame": 29, "value": 0.0},
                        ]
                    },
                    fade_in_frames=3,
                    fade_out_frames=3,
                ),
            ],
        ),
    ]
    project = _project(
        tracks,
        [
            Transition(
                id="transition.crossfade",
                left_clip_id="c1",
                right_clip_id="c2",
                duration_frames=6,
            )
        ],
    )
    out = tmp_path / "w2aud.mp4"
    (tmp_path / "renders").mkdir(exist_ok=True)
    _be.render_project(
        s, project, assets, out, crf=30, preset="ultrafast", asset_meta={}
    )
    assert out.exists() and out.stat().st_size > 1000
    assert abs(_probe_duration(s, out) - 1.8) < 0.3
    assert _probe_streams(s, out) >= {"video", "audio"}
    data, sr = _dsp.decode_mono(s, out)
    assert sr > 0 and len(data) > sr
    hot = [i for i, v in enumerate(data) if abs(float(v)) > 0.05]
    assert hot, "bed must be audible"
    t0 = hot[0] / float(sr)
    assert 0.55 < t0 < 0.95, f"bed starts at {t0:.3f}s, want ~0.8s (not 1.0s)"


@needs_ffmpeg
@pytest.mark.parametrize(("fps_num", "fps_den"), [(30, 1), (30000, 1001)])
def test_fractional_millisecond_gap_keeps_exact_frame_count(tmp_path, fps_num, fps_den):
    import cv2

    s = _settings(tmp_path)
    red = _png(tmp_path / "red.png", color=(255, 0, 0))
    blue = _png(tmp_path / "blue.png", color=(0, 0, 255))
    project = _project([Track(id="V1", type="video", clips=[
        _clip("left", "V1", start=0, duration=8, asset="red"),
        _clip("right", "V1", start=16, duration=8, asset="blue"),
    ])])
    project.timebase = Timebase(fps_num=fps_num, fps_den=fps_den)
    output = tmp_path / "exact-gap.mp4"
    _be.render_project(s, project, {"red": red, "blue": blue}, output, preset="ultrafast")
    video = cv2.VideoCapture(str(output))
    frames = []
    try:
        while True:
            present, frame = video.read()
            if not present:
                break
            frames.append(tuple(int(channel) for channel in frame[32, 32]))
    finally:
        video.release()
    assert len(frames) == 24
    assert all(r > 200 and b < 20 and g < 20 for b, g, r in frames[:8])
    assert all(max(pixel) < 20 for pixel in frames[8:16])
    assert all(b > 200 and g < 20 and r < 20 for b, g, r in frames[16:])


@needs_ffmpeg
@pytest.mark.parametrize("source_kind", ["video", "audio", "audio-only-mp4"])
def test_reused_audio_asset_keeps_independent_source_windows(tmp_path, source_kind):
    import wave

    import ffmpeg as graph
    import numpy as np

    from vidcraft.media import audio_dsp

    s = _settings(tmp_path)
    image = _png(tmp_path / "background.png")
    source = tmp_path / "two-tones.wav"
    clock = np.arange(48000) / 48000
    samples = np.concatenate([np.sin(2 * np.pi * hz * clock) for hz in (440, 880)])
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes((samples * 8000).astype("<i2").tobytes())

    meta = {"kind": "audio", "fps_num": 30, "fps_den": 1}
    project_rate, clip_rate = 24, 30
    if source_kind == "video":
        video = tmp_path / "two-tones.mp4"
        picture = graph.input(str(image), loop=1, framerate=24).video
        sound = graph.input(str(source)).audio
        _be._run_graph(graph.output(picture, sound, str(video), t=2, vcodec="libx264",
                                    pix_fmt="yuv420p", acodec="aac"), s)
        source = video
        meta = {"kind": "video", "fps_num": 24, "fps_den": 1, "has_audio": True}
        project_rate, clip_rate = 30, 24
    elif source_kind == "audio-only-mp4":
        container = tmp_path / "audio-only.mp4"
        _be._run_graph(graph.output(graph.input(str(source)).audio, str(container), acodec="aac"), s)
        source = container
        meta = {"kind": "video", "fps_num": 30, "fps_den": 1, "has_video": False}
    clips = [
        Clip(id=f"audio{index}", track_id="A1", asset_id="aud", start_frame=index * project_rate,
             duration_frames=project_rate, src_in=start, src_out=start + 24,
             src_rate_num=clip_rate, src_rate_den=1)
        for index, start in enumerate((0, 24, 0))
    ]
    project = _project([
        Track(id="V1", type="video", clips=[_clip("base", "V1", duration=3 * project_rate)]),
        Track(id="A1", type="audio", clips=clips),
    ])
    project.timebase.fps_num = project_rate
    project = Project.model_validate_json(project.model_dump_json())
    out = tmp_path / "reuse.mp4"
    _be.render_project(s, project, {"img_a": image, "aud": source}, out,
                       preset="ultrafast", asset_meta={"aud": meta})
    decoded, rate = audio_dsp.decode_mono(s, out)
    assert abs(len(decoded) - 3 * rate) < rate / 20
    for index, frequency in enumerate((440, 880, 440)):
        segment = decoded[index * rate + rate // 12:index * rate + rate // 6]
        peak = np.fft.rfftfreq(len(segment), d=1 / rate)[np.argmax(np.abs(np.fft.rfft(segment)))]
        assert peak == pytest.approx(frequency, abs=10)


@needs_ffmpeg
def test_bed_combinations_render_bounded(tmp_path):
    """Bisect guard for the Windows joint-render hang: every bed combination
    (V1 / +overlay / +adjustment / +audio / full joint) must finish inside a
    60s cancel bound (normal render takes seconds). A hanging combination is
    reported by name instead of burning the whole ffmpeg timeout, so the CI
    log pinpoints the deadlocking filtergraph (see VIDCRAFT_DUMP_ARGV)."""
    import time as _time

    from vidcraft.storage.jobs import Cancelled as _Cancelled

    s = _settings(tmp_path)
    _png(tmp_path / "a.png", color=(200, 60, 60))
    _png(tmp_path / "b.png", color=(60, 120, 200))
    wav = _sine_wav(s, tmp_path / "s.wav", dur=1.0)
    assets = {"img_a": tmp_path / "a.png", "img_b": tmp_path / "b.png", "aud": wav}

    base_v1 = [
        Track(id="V1", type="video", clips=[
            _clip("c1", "V1", start=0, duration=30),
            _clip("c2", "V1", start=30, duration=30, asset="img_b"),
        ]),
    ]
    overlay = [Track(id="V2", type="overlay", clips=[
        _clip("ov1", "V2", start=0, duration=60, asset="img_a")])]
    adjust = [Track(id="G1", type="adjustment", clips=[
        Clip(id="g1", asset_id="", track_id="G1", start_frame=15,
             duration_frames=30, effects=[EffectInstance(
                 id="look.brightness_contrast",
                 params={"brightness": -0.5, "contrast": 1.0})])])]
    audio = [Track(id="A1", type="audio", clips=[
        _clip("a1", "A1", start=30, duration=30, asset="aud")])]

    variants = {
        "v1-only": _project(base_v1),
        "v1+overlay": _project(base_v1 + overlay),
        "v1+overlay+adjust": _project(base_v1 + overlay + adjust),
        "v1+audio": _project(base_v1 + audio),
        "full-joint": _two_clip_project(with_audio=True),
    }
    problems: list[str] = []
    for name, project in variants.items():
        out = tmp_path / f"bisect_{name.replace('+', '_')}.mp4"
        deadline = _time.monotonic() + 60
        try:
            _be.render_project(
                s, project, assets, out, crf=30, preset="ultrafast",
                asset_meta={}, cancel=lambda: _time.monotonic() > deadline)
        except _Cancelled:
            problems.append(f"{name}: HANG (>60s, cancelled)")
            continue
        except Exception as exc:  # noqa: BLE001 — report, keep bisecting
            problems.append(f"{name}: ERROR {exc!r}"[:300])
            continue
        try:
            dur = _probe_duration(s, out)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{name}: UNPROBABLE {exc!r}"[:200])
            continue
        if abs(dur - 2.0) > 0.3:
            problems.append(f"{name}: BAD DURATION {dur:.2f}s")
    assert problems == [], problems


def test_edge_fade_for_limiter_only_on_ff9_without_fades():
    from vidcraft.render.ffmpeg_backend import _edge_fade_for_limiter as _edge

    # Older ffmpeg: never touch the graph (byte-identical legacy output).
    assert _edge(0.0, 0.0, 2.0, 8) is None
    assert _edge(0.0, 0.0, 2.0, 0) is None
    assert _edge(0.0, 0.0, 2.0, 7) is None
    # User fades present: production fades already rescue 9.1, don't stack.
    assert _edge(0.1, 0.0, 2.0, 9) is None
    assert _edge(0.0, 0.1, 2.0, 9) is None
    # Tiny clip: a 50 ms fade would eat the whole clip; skip (no hang
    # observed on sub-20 ms beds; assembly -t still bounds the render).
    assert _edge(0.0, 0.0, 0.01, 9) is None
    # Plain delayed bed on ffmpeg 9: 50 ms edges, out starts at dur - d.
    d, out_st = _edge(0.0, 0.0, 2.0, 9)
    assert abs(d - 0.05) < 1e-9 and abs(out_st - 1.95) < 1e-9
    d2, out2 = _edge(0.0, 0.0, 9.1, 10)  # future majors keep the workaround
    assert abs(d2 - 0.05) < 1e-9
    _ = out2


@needs_ffmpeg
def test_zero_transition_joint_render_duration(tmp_path):
    """Overlay + adjustment + audio bed, no transitions: exact 2.0 s joint
    output (locks the byte-identical fallback against regressions).

    Bounded by a 240s cancel watchdog (normal render takes <60s): on the
    Windows hang this fails fast with Cancelled instead of burning the full
    600s ffmpeg timeout, and VIDCRAFT_DUMP_ARGV=1 in CI leaves the hanging
    filtergraph as the last dumped argv in the log.
    """
    import time as _time

    s = _settings(tmp_path)
    _png(tmp_path / "a.png", color=(200, 60, 60))
    _png(tmp_path / "b.png", color=(60, 120, 200))
    wav = _sine_wav(s, tmp_path / "s.wav", dur=1.0)
    assets = {"img_a": tmp_path / "a.png", "img_b": tmp_path / "b.png", "aud": wav}
    project = _two_clip_project(with_audio=True)
    out = tmp_path / "w2zero.mp4"
    deadline = _time.monotonic() + 240
    _be.render_project(
        s, project, assets, out, crf=30, preset="ultrafast", asset_meta={},
        cancel=lambda: _time.monotonic() > deadline,
    )
    assert out.exists() and out.stat().st_size > 1000
    assert abs(_probe_duration(s, out) - 2.0) < 0.2
    assert _probe_streams(s, out) >= {"video", "audio"}


@needs_ffmpeg
def test_vfr_plain_trim_renders_all_paths(tmp_path):
    """VFR-suspect flags on V1/overlay/audio at speed 1: the full joint
    render (overlay + grade + bed) completes — silence, not refusal."""
    s = _settings(tmp_path)
    _png(tmp_path / "a.png", color=(200, 60, 60))
    _png(tmp_path / "b.png", color=(60, 120, 200))
    wav = _sine_wav(s, tmp_path / "s.wav", dur=2.0)
    assets = {"img_a": tmp_path / "a.png", "img_b": tmp_path / "b.png", "aud": wav}
    vfr = {
        "img_a": {"vfr_suspect": True},
        "img_b": {"vfr_suspect": True},
        "aud": {"vfr_suspect": True},
    }
    tracks = [
        Track(
            id="V1",
            type="video",
            clips=[
                _clip("c1", "V1", start=0, duration=60),
            ],
        ),
        Track(
            id="V2",
            type="overlay",
            clips=[
                _clip("ov1", "V2", start=0, duration=60, asset="img_b"),
            ],
        ),
        Track(
            id="G1",
            type="adjustment",
            clips=[
                Clip(
                    id="g1",
                    asset_id="",
                    track_id="G1",
                    start_frame=0,
                    duration_frames=60,
                    effects=[EffectInstance(id="look.saturation")],
                ),
            ],
        ),
        Track(
            id="A1",
            type="audio",
            clips=[
                _clip("a1", "A1", start=0, duration=60, asset="aud"),
            ],
        ),
    ]
    out = tmp_path / "w2vfr.mp4"
    _be.render_project(
        s, _project(tracks), assets, out, crf=30, preset="ultrafast", asset_meta=vfr
    )
    assert out.exists() and out.stat().st_size > 1000
    assert abs(_probe_duration(s, out) - 2.0) < 0.2
