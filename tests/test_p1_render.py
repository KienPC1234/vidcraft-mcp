"""P1 render goldens: curves, masks, EQ/duck/loudness, keyframed motion."""
import subprocess

import numpy as np
import soundfile as sf
from PIL import Image

from vidcraft.app.service import (
    asset_paths,
    create_project,
    get_assets_manifest,
    ingest_local,
)
from vidcraft.render import ffmpeg_backend
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _img(path, color=(200, 60, 60), size=(320, 240)):
    Image.new("RGB", size, color).save(path)


def _tone(path, freq=440.0, dur=4.0, sr=16000):
    t = np.arange(int(sr * dur)) / sr
    sf.write(str(path), (0.4 * np.sin(2 * np.pi * freq * t)).astype(np.float32), sr)


def _setup(s, tmp_path, name="P1"):
    p = create_project(s, name, "square_social")
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    _img(src / "a.png", (200, 60, 60))
    _img(src / "b.png", (60, 120, 200))
    _img(src / "logo.png", (60, 200, 120), (100, 100))
    _tone(src / "v.wav", 440.0)
    _tone(src / "m.wav", 220.0)
    aids = {}
    for f in sorted(src.glob("*")):
        m = ingest_local(s, p.project_id, f)
        aids[f.stem] = m["asset_id"]
    return load_project(s, p.project_id), aids


def _render(s, p, rev, name):
    p.revision = rev
    save_revision(s, p)
    out = s.project_dir(p.project_id) / "renders" / f"{name}.mp4"
    ffmpeg_backend.render_project(s, p, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast",
                                  asset_meta=get_assets_manifest(s, p.project_id))
    assert out.exists() and out.stat().st_size > 1000
    return out


def _dur(s, path):
    r = subprocess.run([s.ffprobe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                       capture_output=True, text=True, timeout=30, shell=False)
    assert r.returncode == 0
    return float(r.stdout.strip())


def test_curves_and_masked_tone_render(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup(s, tmp_path)
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["a"], "duration_frames": 45},
        {"op": "image_adjust", "asset_id": aids["a"], "apply_mode": "append", "operations": [
            {"op": "curves", "params": {"channel": "rgb",
                                        "points": [[0, 0], [0.5, 0.6], [1, 1]]}},
            {"op": "masked_tone", "params": {"shape": "rect",
                                             "rect_norm": [0.3, 0.3, 0.4, 0.4],
                                             "feather_px": 8, "invert": False,
                                             "effect": "darken", "value": 1.0}},
            {"op": "masked_tone", "params": {"shape": "linear", "angle_deg": 90,
                                             "feather_px": 0, "invert": False,
                                             "effect": "brighten", "value": 0.3}},
        ]},
    ]
    nxt, impact = apply_ops(p, ops)
    assert len(impact["asset_edits"][0]["stack"]) == 3
    from vidcraft.app.service import apply_asset_edits

    apply_asset_edits(s, p.project_id, impact["asset_edits"])
    out = _render(s, nxt, 2, "curves_mask")
    assert abs(_dur(s, out) - 1.5) < 0.3


def test_eq_duck_loudness_render(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "add_track", "track_id": "A2", "type": "audio"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["a"], "duration_frames": 90},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aids["v"], "duration_frames": 90},
        {"op": "insert_clip", "track_id": "A2", "asset_id": aids["m"], "duration_frames": 90},
    ])
    a1 = next(c.id for c in nxt.track("A1").clips)
    a2 = next(c.id for c in nxt.track("A2").clips)
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_eq", "clip_id": a1, "low_db": 3.0, "hp_hz": 80},
        {"op": "set_eq", "clip_id": a2, "high_db": -2.0, "lp_hz": 12000},
        {"op": "set_ducking", "voice_track": "A1", "music_tracks": ["A2"],
         "threshold_db": -25, "ratio": 6.0, "attack_ms": 20, "release_ms": 400},
        {"op": "set_loudness", "target_lufs": -16.0, "true_peak": -1.5},
    ])
    out = _render(s, nxt2, 2, "duck")
    assert abs(_dur(s, out) - 3.0) < 0.4
    from vidcraft.render import qa as _qa
    from vidcraft.app.service import asset_paths as _ap, get_assets_manifest as _gm

    pre = _qa.preflight(nxt2, {k: str(v) for k, v in _ap(s, p.project_id).items()},
                        _gm(s, p.project_id), s)
    assert pre["ok"] and any("LOUDNESS_SINGLE_PASS" in w for w in pre["warns"])


def test_kenburns_and_overlay_motion_and_title_move(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "add_track", "track_id": "V2", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["a"], "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V2", "asset_id": aids["logo"], "duration_frames": 60},
        {"op": "add_text", "track_id": "T1", "text": "Sale",
         "start_frame": 0, "duration_frames": 60},
    ])
    v1 = nxt.track("V1").clips[0].id
    ov = nxt.track("V2").clips[0].id
    tx = nxt.track("T1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "motion_add", "clip_id": v1, "property": "scale", "keyframes": [
            {"frame": 0, "value": 1.0}, {"frame": 60, "value": 1.3}]},
        {"op": "motion_add", "clip_id": ov, "property": "x", "keyframes": [
            {"frame": 0, "value": 100.0}, {"frame": 60, "value": 400.0, "interp": "smooth"}]},
        {"op": "motion_add", "clip_id": ov, "property": "opacity", "keyframes": [
            {"frame": 0, "value": 0.0}, {"frame": 15, "value": 1.0}]},
        {"op": "motion_add", "clip_id": tx, "property": "x", "keyframes": [
            {"frame": 0, "value": 200.0}, {"frame": 60, "value": 800.0}]},
        {"op": "motion_add", "clip_id": tx, "property": "y", "keyframes": [
            {"frame": 0, "value": 900.0}, {"frame": 60, "value": 900.0}]},
    ])
    out = _render(s, nxt2, 2, "motion")
    assert abs(_dur(s, out) - 2.0) < 0.3


def test_scan_loudness_measurement(tmp_path):
    from vidcraft.render import scan as _scan

    s = Settings(data_dir=tmp_path / "ws")
    wav = tmp_path / "m.wav"
    _tone(wav)
    rep = _scan.scan_media(s, wav, ["loudness"])
    loud = rep["findings"]["loudness"]
    assert -60.0 < loud["integrated_lufs"] < 0.0
    assert loud["true_peak_dbtp"] <= 0.5
