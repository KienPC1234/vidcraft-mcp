"""P1 render goldens: curves, masks, EQ/duck/loudness, keyframed motion."""
import subprocess
from pathlib import Path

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


def _half_video(s, path, color_a="red", color_b="blue", half_dur=1.0):
    import subprocess

    a = path.parent / f"_{path.stem}_a.mp4"
    b = path.parent / f"_{path.stem}_b.mp4"
    for color, dest in ((color_a, a), (color_b, b)):
        r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                            "-f", "lavfi", "-i",
                            f"color=c={color}:s=160x120:r=30:d={half_dur}",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest)],
                           capture_output=True, text=True, timeout=60, shell=False)
        assert r.returncode == 0, r.stderr[:200]
    lst = path.parent / f"_{path.stem}.txt"
    lst.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in (a, b)),
                   encoding="utf-8")
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return path


def _first_frame_mean(path):
    import cv2

    cap = cv2.VideoCapture(str(path))
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None
    return tuple(round(float(v), 1) for v in frame.mean(axis=(0, 1)))


def test_freeze_holds_first_frame(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, _aids = _setup(s, tmp_path)
    vpath = _half_video(s, tmp_path / "rb.mp4")
    vid = ingest_local(s, p.project_id, vpath)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [{"op": "set_effect", "clip_id": cid, "effect_id": "time.freeze"}])
    out = _render(s, nxt2, 2, "freeze")
    assert abs(_dur(s, out) - 2.0) < 0.3
    b, g, r = _first_frame_mean(out)
    assert r > 100 > b  # first half was red, frozen frame stays red


def test_reverse_flips_time(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, _aids = _setup(s, tmp_path)
    vpath = _half_video(s, tmp_path / "rb2.mp4")
    vid = ingest_local(s, p.project_id, vpath)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [{"op": "set_effect", "clip_id": cid, "effect_id": "time.reverse"}])
    out = _render(s, nxt2, 2, "reverse")
    b, g, r = _first_frame_mean(out)
    assert b > 100 > r  # reversed: blue half comes first


def test_chroma_and_wipe_and_blend(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "add_track", "track_id": "V2", "type": "overlay"},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["a"], "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["b"], "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V2", "asset_id": aids["logo"], "duration_frames": 120},
    ])
    v1, v2 = (c.id for c in nxt.track("V1").clips)
    ov = nxt.track("V2").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_transition", "left_clip_id": v1, "right_clip_id": v2,
         "effect_id": "transition.wipe_left", "duration_frames": 12},
        {"op": "set_effect", "clip_id": ov, "effect_id": "key.chroma",
         "params": {"color": "green", "similarity": 0.3, "blend": 0.1}},
        {"op": "set_transform", "clip_id": ov,
         "transform": {"mode": "fill", "blend": "screen"}},
    ])
    out = _render(s, nxt2, 2, "wipechroma")
    assert abs(_dur(s, out) - (120 - 12) / 30) < 0.3


def test_post_export_qa_and_collage(tmp_path):
    from vidcraft.app.service import collage_grids
    from vidcraft.render import qa as _qa

    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup(s, tmp_path)
    pngs = sorted((tmp_path / "src").glob("*.png"))
    for i, f in enumerate(pngs):
        ingest_local(s, p.project_id, f)
    p = load_project(s, p.project_id)
    col = collage_grids(s, p.project_id, [a for a in
                                           __import__("vidcraft.app.service", fromlist=["get_assets_manifest"]).get_assets_manifest(s, p.project_id)
                                           if a.startswith("img_")][:4], cols=2)
    assert col["images"] == 4 and Path(col["collage"]).exists()
    rep = _qa.post_export(s, Path(col["collage"]))
    assert rep["ok"] is True and rep["duration_sec"] >= 0


def test_loudness_two_pass_measures_first(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["a"], "duration_frames": 60},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aids["v"], "duration_frames": 60},
        {"op": "set_loudness", "target_lufs": -20.0, "true_peak": -1.5, "mode": "two_pass"},
    ])
    out = _render(s, nxt, 2, "loud2")
    assert abs(_dur(s, out) - 2.0) < 0.3


def test_eq_new_fields_and_motion_warn_and_unknown_transition(tmp_path):
    from vidcraft.render import qa as _qa

    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup(s, tmp_path)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["a"], "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["b"], "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_eq", "clip_id": cid, "denoise": 0.5, "comp_ratio": 4.0},
        {"op": "motion_add", "clip_id": cid, "property": "scale", "keyframes": [
            {"frame": 0, "value": 1.0}, {"frame": 30, "value": 1.2}]},
        {"op": "set_transition", "left_clip_id": nxt.track("V1").clips[0].id,
         "right_clip_id": nxt.track("V1").clips[1].id,
         "effect_id": "transition.mystery", "duration_frames": 6},
    ])
    assert nxt2.track("V1").clips[0].eq["denoise"] == 0.5
    from vidcraft.app.service import asset_paths as _ap, get_assets_manifest as _gm

    pre = _qa.preflight(nxt2, {k: str(v) for k, v in _ap(s, p.project_id).items()},
                        _gm(s, p.project_id), s)
    assert any("TRANSITION_NOT_RENDERED_AS_NAMED" in w for w in pre["warns"])
    out = _render(s, nxt2, 2, "eqnew")
    assert abs(_dur(s, out) - 4.0) < 0.4  # hard cut: 60+60 frames, no overlap


def test_scan_loudness_measurement(tmp_path):
    from vidcraft.render import scan as _scan

    s = Settings(data_dir=tmp_path / "ws")
    wav = tmp_path / "m.wav"
    _tone(wav)
    rep = _scan.scan_media(s, wav, ["loudness"])
    loud = rep["findings"]["loudness"]
    assert -60.0 < loud["integrated_lufs"] < 0.0
    assert loud["true_peak_dbtp"] <= 0.5
