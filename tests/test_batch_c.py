"""Batch C goldens: tracked masks, video motion pan/fades, classical tracking."""
import cv2
import numpy as np
import pytest
from PIL import Image

from vidcraft.app.service import (
    asset_paths,
    get_assets_manifest,
    ingest_local,
)
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.media import motion_track as _mt
from vidcraft.render import ffmpeg_backend, qa
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _proj(pid="c"):
    return Project(project_id=pid, timebase=Timebase(fps_num=30, fps_den=1),
                   canvas=Canvas(width=640, height=640), tracks=[])


def _vclip(cid, start, dur, asset="a"):
    return Clip(id=cid, asset_id=asset, track_id="V1",
                src_in=0, src_out=dur, start_frame=start, duration_frames=dur)


def _mk_video(path, frames):
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"),
                          30, (frames[0].shape[1], frames[0].shape[0]))
    for f in frames:
        out.write(f)
    out.release()


def _pan_video(path, n=24, shake_amp=0.0):
    xs = np.arange(400)
    ys = np.arange(240)
    xx, yy = np.meshgrid(xs, ys)
    base = (128 + 80 * np.sin(2 * np.pi * xx / 40)
            + 60 * np.sin(2 * np.pi * yy / 55)).clip(0, 255).astype(np.uint8)
    base = np.dstack([base] * 3)
    cv2.rectangle(base, (300, 150), (360, 210), (20, 20, 20), -1)
    frames = []
    for i in range(n):
        sh = int(round(i * 79.0 / (n - 1) + shake_amp * np.sin(2 * np.pi * 3 * i / n)))
        frames.append(base[:, sh:sh + 320].copy())
    _mk_video(path, frames)


# ---------- mask validation ----------

def _clip_with(track_type="video"):
    return _proj().model_copy(update={"tracks": [Track(
        id="V1", type=track_type, clips=[_vclip("c0", 0, 60)])]})


def _keys(x0=0.05, x1=0.65):
    return [{"frame": 0, "x": x0, "y": 0.0, "w": 0.3, "h": 1.0},
            {"frame": 59, "x": x1, "y": 0.0, "w": 0.3, "h": 1.0}]


def test_mask_track_validation():
    p = _clip_with()
    nxt, impact = apply_ops(p, [{"op": "mask_track_add", "clip_id": "c0",
                                 "shape": "rect", "keyframes": _keys(),
                                 "feather_px": 1, "effect": "darken", "value": 1.0}])
    masks = nxt.find_clip("c0")[1].masks
    assert len(masks) == 1 and masks[0]["shape"] == "rect"
    assert masks[0]["id"] in impact["touched"][0]
    # off-frame exit is legal for tracked boxes (unlike static masked_tone)
    nxt2, _ = apply_ops(nxt, [{"op": "mask_track_add", "clip_id": "c0",
                               "shape": "ellipse", "keyframes": _keys(0.8, 1.0)}])
    assert len(nxt2.find_clip("c0")[1].masks) == 2
    # clear one, then all
    mid = nxt2.find_clip("c0")[1].masks[0]["id"]
    n3, _ = apply_ops(nxt2, [{"op": "mask_track_clear", "clip_id": "c0", "mask_id": mid}])
    assert len(n3.find_clip("c0")[1].masks) == 1
    n4, _ = apply_ops(n3, [{"op": "mask_track_clear", "clip_id": "c0"}])
    assert n4.find_clip("c0")[1].masks == []


def test_mask_track_rejects():
    p = _clip_with()
    bad_keys: list = [[{"frame": 0, "x": 0.1, "y": 0, "w": 0.3, "h": 1.0}]]
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "mask_track_add", "clip_id": "c0",
                       "keyframes": bad_keys[0]}])  # single keyframe
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "mask_track_add", "clip_id": "c0",
                       "keyframes": [{"frame": 0, "x": 0.1, "y": 0, "w": 0.3, "h": 1.0},
                                     {"frame": 0, "x": 0.5, "y": 0, "w": 0.3, "h": 1.0}]}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "mask_track_add", "clip_id": "c0",
                       "keyframes": [{"frame": 0, "x": 1.5, "y": 0, "w": 0.3, "h": 1.0},
                                     {"frame": 5, "x": 0.1, "y": 0, "w": 0.3, "h": 1.0}]}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "mask_track_add", "clip_id": "c0", "effect": "glow",
                       "keyframes": _keys()}])
    a = _proj().model_copy(update={"tracks": [Track(
        id="A1", type="audio", clips=[_vclip("a0", 0, 60)])]})
    with pytest.raises(DomainError):
        apply_ops(a, [{"op": "mask_track_add", "clip_id": "a0",
                       "keyframes": _keys()}])


# ---------- QA ----------

def test_qa_mask_warns():
    p = _clip_with()
    poly = [{"frame": 0, "points": [[0.1, 0.1], [0.5, 0.1], [0.3, 0.6]]},
            {"frame": 10, "points": [[0.2, 0.1], [0.6, 0.1], [0.4, 0.6]]}]
    nxt, _ = apply_ops(p, [{"op": "mask_track_add", "clip_id": "c0",
                            "shape": "polygon", "keyframes": poly}])
    rep = qa.preflight(nxt, {"a": "x.mp4"}, {}, None)
    assert any("POLYGON_VIDEO_SKIPPED" in w for w in rep["warns"])
    p2 = _clip_with()
    n2, _ = apply_ops(p2, [{"op": "mask_track_add", "clip_id": "c0",
                            "shape": "rect", "keyframes": [
                                {"frame": 0, "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.3},
                                {"frame": 10, "x": 0.5, "y": 0.1, "w": 0.6, "h": 0.6}]}])
    rep2 = qa.preflight(n2, {"a": "x.mp4"}, {}, None)
    assert any("SIZE_ANIMATED_STATIC" in w for w in rep2["warns"])
    p3 = _clip_with()
    n3, imp = apply_ops(p3, [{"op": "motion_add", "clip_id": "c0", "property": "x",
                              "keyframes": [{"frame": 0, "value": 0.0},
                                            {"frame": 30, "value": 50.0}]}])
    n3.track("V1").clips[0].transform = {"mode": "fit"}
    rep3 = qa.preflight(n3, {"a": "x.mp4"}, {}, None)
    assert any("FIT_PAN_IGNORED" in w for w in rep3["warns"])


# ---------- render goldens ----------

def _setup(s, tmp_path, name="C"):
    from vidcraft.app.projects import create_project

    p = create_project(s, name, "square_social")
    src = tmp_path / f"src_{name}"
    src.mkdir(exist_ok=True)
    return p, src


def _render(s, p, rev, name, ctx_projects=None):
    p.revision = rev
    save_revision(s, p)
    out = s.project_dir(p.project_id) / "renders" / f"{name}.mp4"
    assets = dict(asset_paths(s, p.project_id))
    meta = dict(get_assets_manifest(s, p.project_id))
    if ctx_projects:
        from vidcraft.app.sequences import build_render_context as _ctx

        ctx = _ctx(s, p)
        assets.update(ctx["assets"])
        meta.update(ctx["meta"])
    ffmpeg_backend.render_project(s, p, assets, out, crf=30, preset="veryfast",
                                  asset_meta=meta,
                                  sequences=ctx_projects or None)
    assert out.exists() and out.stat().st_size > 1000
    return out


def _frame_at(path, sec):
    cap = cv2.VideoCapture(str(path))
    assert cap.isOpened()
    cap.set(cv2.CAP_PROP_POS_MSEC, sec * 1000)
    ok, fr = cap.read()
    cap.release()
    assert ok and fr is not None
    return fr


def _thirds_mean(fr):
    h, w = fr.shape[:2]
    return [fr[:, :w // 3].mean(), fr[:, 2 * w // 3:].mean()]


def test_tracked_mask_render(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, src = _setup(s, tmp_path, "mask")
    Image.new("RGB", (320, 240), (255, 255, 255)).save(src / "w.png")
    aid = ingest_local(s, p.project_id, src / "w.png")["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 60}])
    cid = nxt.track("V1").clips[0].id
    nxt, _ = apply_ops(nxt, [{"op": "mask_track_add", "clip_id": cid,
                              "shape": "rect", "keyframes": _keys(),
                              "feather_px": 1, "effect": "darken", "value": 1.0}])
    out = _render(s, nxt, 2, "tracked")
    early, late = _thirds_mean(_frame_at(out, 0.3)), _thirds_mean(_frame_at(out, 1.7))
    assert early[0] < 200 and early[1] > 240  # box starts left
    assert late[1] < 200 and late[0] > 240  # box ends right


def test_video_motion_pan_and_fade(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, src = _setup(s, tmp_path, "pan")
    grad = np.tile(np.linspace(0, 255, 320).astype(np.uint8), (240, 1))
    Image.fromarray(np.dstack([grad, grad, grad])).save(src / "g.png")
    aid = ingest_local(s, p.project_id, src / "g.png")["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 60}])
    cid = nxt.track("V1").clips[0].id
    nxt, _ = apply_ops(nxt, [{"op": "motion_add", "clip_id": cid, "property": "x",
                              "keyframes": [{"frame": 0, "value": 0.0},
                                            {"frame": 59, "value": 80.0}]}])
    out = _render(s, nxt, 2, "pan")
    left_early = _frame_at(out, 0.2)[:, :40].mean()
    left_late = _frame_at(out, 1.8)[:, :40].mean()
    assert left_late > left_early + 5  # crop panned right into brighter gradient
    # fade in from black
    p2, src2 = _setup(s, tmp_path, "fade")
    Image.new("RGB", (320, 240), (255, 255, 255)).save(src2 / "w.png")
    aid2 = ingest_local(s, p2.project_id, src2 / "w.png")["asset_id"]
    p2 = load_project(s, p2.project_id)
    m, _ = apply_ops(p2, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid2, "duration_frames": 60}])
    cid2 = m.track("V1").clips[0].id
    m, _ = apply_ops(m, [{"op": "motion_add", "clip_id": cid2, "property": "opacity",
                          "keyframes": [{"frame": 0, "value": 0.0},
                                        {"frame": 30, "value": 1.0}]}])
    out2 = _render(s, m, 2, "fadein")
    assert _frame_at(out2, 0.1).mean() < 40
    assert _frame_at(out2, 1.5).mean() > 200


# ---------- classical tracking ----------

def _mk_project_with_video(s, tmp_path, name, mp4path):
    from vidcraft.app.projects import create_project

    p = create_project(s, name, "square_social")
    aid = ingest_local(s, p.project_id, mp4path)["asset_id"]
    return load_project(s, p.project_id), aid


def test_track_camera_pan_and_static(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    pan = tmp_path / "pan.mp4"
    _pan_video(pan, n=16, shake_amp=0.0)
    p, aid = _mk_project_with_video(s, tmp_path, "trk", pan)
    rep = _mt.track(s, p.project_id, aid, "camera", 0, 0, 8, 5, None, "")
    assert rep["quality"] == "ok" and rep["requires_review"] is True
    got = len(rep["stabilize"]["x_keys"])
    assert got >= 6  # severe decoder drops must still leave a usable series
    # pure linear pan: follow rides the full trend (canvas px, negative:
    # content drifts left), stabilize stays ~flat
    assert -320 < rep["follow"]["x_keys"][-1]["value"] < -200
    assert max(abs(k["value"]) for k in rep["stabilize"]["x_keys"]) < 10.0
    # shake: stabilizer must react against the wobble
    shk = tmp_path / "shake.mp4"
    _pan_video(shk, n=16, shake_amp=6.0)
    p2, aid2 = _mk_project_with_video(s, tmp_path, "trk2", shk)
    rep2 = _mt.track(s, p2.project_id, aid2, "camera", 0, 0, 8, 5, None, "")
    stab = [k["value"] for k in rep2["stabilize"]["x_keys"]]
    assert max(abs(v) for v in stab) > 4.0
    # static: no motion anywhere (canvas px, tiny residual only)
    st = tmp_path / "static.mp4"
    rng = np.random.default_rng(3)
    base = (rng.random((240, 320, 3)) * 255).astype(np.uint8)
    _mk_video(st, [base] * 8)
    p3, aid3 = _mk_project_with_video(s, tmp_path, "trk3", st)
    rep3 = _mt.track(s, p3.project_id, aid3, "camera", 0, 0, 8, 5, None, "")
    assert max(abs(k["value"]) for k in rep3["stabilize"]["x_keys"]) < 4.0
    assert max(abs(k["value"]) for k in rep3["follow"]["x_keys"]) < 4.0
    # degenerate 1D texture (pure aperture problem): honest low_texture flag,
    # never a fabricated confident track
    g1 = tmp_path / "grating.mp4"
    xs = np.arange(400)
    xx = np.tile(xs, (240, 1))
    flat = (128 + 80 * np.sin(2 * np.pi * xx / 40)).clip(0, 255).astype(np.uint8)
    flat = np.dstack([flat] * 3)
    _mk_video(g1, [flat[:, :320].copy() for _ in range(8)])
    p4, aid4 = _mk_project_with_video(s, tmp_path, "trk4", g1)
    rep4 = _mt.track(s, p4.project_id, aid4, "camera", 0, 0, 8, 5, None, "")
    assert rep4["quality"] == "low_texture" and rep4["requires_review"] is True


def test_track_box_synthetic(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    frames = []
    for i in range(20):
        fr = np.zeros((240, 320, 3), np.uint8)
        x, y = 10 + i * 5, 10 + i * 4  # (10,10) -> (105,86)
        cv2.rectangle(fr, (x, y), (x + 40, y + 40), (255, 255, 255), -1)
        frames.append(fr)
    vid = tmp_path / "box.mp4"
    _mk_video(vid, frames)
    p, aid = _mk_project_with_video(s, tmp_path, "box", vid)
    rep = _mt.track(s, p.project_id, aid, "box", 0, 0, 10, 5,
                    [10 / 320, 10 / 240, 40 / 320, 40 / 240])
    assert not rep["stopped_early"] and len(rep["mask_keys"]) >= 8
    assert all(v > 0.8 for v in rep["scores"])
    # every returned keyframe must sit on the true square path
    for k in rep["mask_keys"]:
        f = k["frame"]
        assert abs(k["x"] - (10 + 5 * f) / 320) < 0.03
        assert abs(k["y"] - (10 + 4 * f) / 240) < 0.03
    assert rep["mask_keys"][-1]["frame"] > 10  # tracked into the late range
    # clip-local mapping path (project must be saved first: track reads disk)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": aid, "duration_frames": 20}])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    p = load_project(s, p.project_id)
    cid = p.track("V1").clips[0].id
    rep2 = _mt.track(s, p.project_id, aid, "box", 0, 0, 10, 5,
                     [10 / 320, 10 / 240, 40 / 320, 40 / 240], cid)
    assert rep2["mask_keys"][0]["frame"] == 0
    assert rep2["mask_keys"][-1]["frame"] <= 20
