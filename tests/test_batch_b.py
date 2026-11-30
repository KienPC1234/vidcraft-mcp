"""Batch B goldens: nested sequences (inline compile) + manual multicam."""
import subprocess

import cv2
import pytest
from PIL import Image

from vidcraft.app.service import (
    asset_paths,
    get_assets_manifest,
    ingest_local,
)
from vidcraft.app.sequences import check_project
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.domain.sequences import validate_closure
from vidcraft.render import compiler, ffmpeg_backend, qa
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _tb(n=30, d=1):
    return Timebase(fps_num=n, fps_den=d)


def _proj(pid="p", tb=None, tracks=None):
    return Project(project_id=pid, timebase=tb or _tb(),
                   canvas=Canvas(width=640, height=640), tracks=tracks or [])


def _vclip(cid, start, dur, asset="a", seq=""):
    return Clip(id=cid, asset_id=asset, sequence_id=seq, track_id="V1",
                src_in=0, src_out=dur, start_frame=start, duration_frames=dur)


def _img(path, color, size=(320, 240)):
    Image.new("RGB", size, color).save(path)


def _dur(s, path):
    r = subprocess.run([s.ffprobe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                       capture_output=True, text=True, timeout=30, shell=False)
    assert r.returncode == 0
    return float(r.stdout.strip())


# ---------- mount validation (transaction, no I/O) ----------

def test_mount_rejects_self_overlay_and_zero():
    p = _proj("p1", tracks=[Track(id="V1", type="video"),
                            Track(id="V2", type="overlay")])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "mount_sequence", "track_id": "V1",
                       "project_id": "p1", "duration_frames": 30}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "mount_sequence", "track_id": "V2",
                       "project_id": "other", "duration_frames": 30}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "mount_sequence", "track_id": "V1",
                       "project_id": "other", "duration_frames": 0}])


def test_mount_ok_and_invariant():
    p = _proj("p1", tracks=[Track(id="V1", type="video")])
    nxt, _ = apply_ops(p, [{"op": "mount_sequence", "track_id": "V1",
                            "project_id": "nested", "duration_frames": 30,
                            "src_in": 5}])
    c = nxt.track("V1").clips[0]
    assert c.sequence_id == "nested" and c.asset_id == "" and c.src_in == 5
    # video clip with neither source trips the end invariant on any later op
    bad = _proj("p1", tracks=[Track(id="V1", type="video",
                                    clips=[Clip(id="x", asset_id="", track_id="V1",
                                                start_frame=0, duration_frames=10)])])
    with pytest.raises(DomainError):
        apply_ops(bad, [{"op": "add_marker", "frame": 1}])


# ---------- closure validation (pure domain) ----------

def _chain(ids):
    projs = {}
    for i, pid in enumerate(ids):
        nxt_id = ids[i + 1] if i + 1 < len(ids) else ""
        tracks = [Track(id="V1", type="video",
                        clips=[_vclip(f"c{pid}", 0, 10, asset="", seq=nxt_id)] if nxt_id
                        else [_vclip(f"c{pid}", 0, 10)])]
        projs[pid] = _proj(pid, tracks=tracks)
    return projs


def test_closure_depth_ok_and_over():
    validate_closure("a", _chain(["a", "b", "c", "d", "e"]))  # depth 4 ok
    with pytest.raises(DomainError):
        validate_closure("a", _chain(["a", "b", "c", "d", "e", "f"]))  # depth 5


def test_closure_cycle_and_missing():
    a = _proj("a", tracks=[Track(id="V1", type="video", clips=[_vclip("ca", 0, 10, "", "b")])])
    b = _proj("b", tracks=[Track(id="V1", type="video", clips=[_vclip("cb", 0, 10, "", "a")])])
    with pytest.raises(DomainError) as e:
        validate_closure("a", {"a": a, "b": b})
    assert "cycle" in str(e.value).lower()
    solo = _proj("a", tracks=[Track(id="V1", type="video", clips=[_vclip("ca", 0, 10, "", "ghost")])])
    with pytest.raises(DomainError):
        validate_closure("a", {"a": solo})


# ---------- compiler inlining math ----------

def _nested_two_clips(pid="n", tb=None):
    return _proj(pid, tb=tb, tracks=[Track(id="V1", type="video", clips=[
        _vclip("n0", 0, 30), _vclip("n1", 30, 30)])])


def test_inline_same_fps_exact():
    nested = _nested_two_clips()
    parent = _proj("p", tracks=[Track(id="V1", type="video", clips=[
        Clip(id="m", asset_id="", sequence_id="n", track_id="V1",
             src_in=10, src_out=30, start_frame=50, duration_frames=20)])])
    plan = compiler.compile_project(parent, {"n": nested})
    segs = [n for n in compiler.video_segments(plan) if n.start_frame >= 50]
    # window [10,30) hits n0[10,30) -> [50,70) only (n1 starts at 30, exclusive)
    assert len(segs) == 1 and segs[0].start_frame == 50 and segs[0].duration_frames == 20
    assert segs[0].params["src_in"] == 10 and segs[0].id == "m~n0"


def test_inline_timebase_conversion_contiguous():
    nested = _nested_two_clips("n", _tb(60))
    parent = _proj("p", tracks=[Track(id="V1", type="video", clips=[
        Clip(id="m", asset_id="", sequence_id="n", track_id="V1",
             src_in=0, src_out=60, start_frame=0, duration_frames=30)])])
    plan = compiler.compile_project(parent, {"n": nested})
    segs = compiler.video_segments(plan)
    for a, b in zip(segs, segs[1:]):
        assert a.start_frame + a.duration_frames == b.start_frame  # contiguous
    assert segs[-1].start_frame + segs[-1].duration_frames == 30  # full cover, no drift
    assert all(n.duration_frames > 0 for n in segs)


def test_inline_gap_when_nested_short():
    nested = _proj("n", tracks=[Track(id="V1", type="video",
                                      clips=[_vclip("n0", 0, 10)])])
    parent = _proj("p", tracks=[Track(id="V1", type="video", clips=[
        Clip(id="m", asset_id="", sequence_id="n", track_id="V1",
             src_in=0, src_out=30, start_frame=0, duration_frames=30)])])
    plan = compiler.compile_project(parent, {"n": nested})
    segs = compiler.video_segments(plan)
    assert segs[0].kind == "video" and segs[0].duration_frames == 10
    assert segs[1].kind == "gap" and segs[1].start_frame + segs[1].duration_frames == 30


def test_inline_dangling_and_depth_backstop():
    parent = _proj("p", tracks=[Track(id="V1", type="video", clips=[
        Clip(id="m", asset_id="", sequence_id="ghost", track_id="V1",
             src_in=0, src_out=10, start_frame=0, duration_frames=10)])])
    with pytest.raises(RuntimeError):
        compiler.compile_project(parent, {})
    projs = _chain(["p", "a", "b", "c", "d", "e", "f"])
    top = projs["p"]
    with pytest.raises(RuntimeError):
        compiler.compile_project(top, projs)


def test_inline_audio_fades_scale_with_timebase():
    nested = _proj("n", _tb(60), tracks=[
        Track(id="V1", type="video", clips=[_vclip("n0", 0, 60)]),
        Track(id="A1", type="audio", clips=[
            Clip(id="na", asset_id="s", track_id="A1", start_frame=0,
                 duration_frames=60, fade_in_frames=6, fade_out_frames=12)])])
    parent = _proj("p", tracks=[Track(id="V1", type="video", clips=[
        Clip(id="m", asset_id="", sequence_id="n", track_id="V1",
             src_in=0, src_out=60, start_frame=0, duration_frames=30)])])
    plan = compiler.compile_project(parent, {"n": nested})
    assert len(plan.audio_nodes) == 1
    au = plan.audio_nodes[0]
    assert (au.start_frame, au.duration_frames) == (0, 30)
    assert au.params["fade_in_frames"] == 3 and au.params["fade_out_frames"] == 6


# ---------- QA gates ----------

def test_qa_flatten_warns_and_range_blocks():
    nested = _proj("n", tracks=[
        Track(id="V1", type="video", clips=[_vclip("n0", 0, 30)]),
        Track(id="T1", type="text", clips=[
            Clip(id="t", asset_id="", track_id="T1", start_frame=0,
                 duration_frames=30, text="hello")])])
    nested.transitions.append({"left_clip_id": "n0", "right_clip_id": "n0",
                               "id": "transition.crossfade", "duration_frames": 6})
    parent = _proj("p", tracks=[Track(id="V1", type="video", clips=[
        Clip(id="m", asset_id="", sequence_id="n", track_id="V1",
             src_in=0, src_out=30, start_frame=0, duration_frames=30)])])
    seq = {"projects": {"n": nested}, "assets": {}, "meta": {}}
    rep = qa.preflight(parent, {}, {}, None, seq=seq)
    assert rep["ok"] is True
    assert any("TEXT_FLATTENED" in w for w in rep["warns"])
    assert any("TRANSITIONS_FLATTENED" in w for w in rep["warns"])
    short = _proj("p2", tracks=[Track(id="V1", type="video", clips=[
        Clip(id="m", asset_id="", sequence_id="n", track_id="V1",
             src_in=100, src_out=130, start_frame=0, duration_frames=30)])])
    rep2 = qa.preflight(short, {}, {}, None, seq=seq)
    assert any("RANGE_SHORT" in b for b in rep2["blocks"])
    rep3 = qa.preflight(parent, {}, {}, None, seq=None)
    assert any("UNVERIFIED" in w for w in rep3["warns"])


def test_qa_multicam_gates():
    p = _proj("p", tracks=[Track(id="V1", type="video", clips=[
        _vclip("a", 0, 60), _vclip("b", 0, 60)])])
    p.track("V1").clips[1].enabled = False
    nxt, _ = apply_ops(p, [{"op": "multicam_group", "clip_ids": ["a", "b"]}])
    rep = qa.preflight(nxt, {"a": "x", "b": "y"}, {}, None)
    assert rep["ok"] is True and not any("MULTICAM" in w for w in rep["warns"])
    # stale group ref blocks
    nxt.multicam_groups.append({"id": "stale", "clip_ids": ["a", "ghost"]})
    rep2 = qa.preflight(nxt, {"a": "x", "b": "y"}, {}, None)
    assert any("DANGLING" in b for b in rep2["blocks"])


# ---------- multicam transactions ----------

def _angles():
    return _proj("p", tracks=[Track(id="V1", type="video", clips=[
        _vclip("a", 0, 60), _vclip("b", 0, 60, asset="b")])])


def test_insert_disabled_stages_overlap():
    p = _proj("p", tracks=[Track(id="V1", type="video")])
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": "a", "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V1", "asset_id": "b", "at_frame": 0,
         "duration_frames": 60, "enabled": False}])
    assert len(nxt.track("V1").clips) == 2  # overlap allowed: second is disabled


def test_multicam_group_and_cut():
    p = _angles()
    p.track("V1").clips[1].enabled = False
    nxt, impact = apply_ops(p, [{"op": "multicam_group", "clip_ids": ["a", "b"]}])
    assert len(nxt.multicam_groups) == 1
    gid = nxt.multicam_groups[0]["id"]
    assert gid in impact["touched"]
    by_id = {c.id: c for c in nxt.track("V1").clips}
    assert by_id["a"].enabled and not by_id["b"].enabled
    nxt2, impact2 = apply_ops(nxt, [{"op": "multicam_cut", "group_id": gid,
                                    "at_frame": 30, "angle_clip_id": "b"}])
    assert len(nxt2.multicam_groups) == 2  # left + right ranges
    left_ids = set(nxt2.multicam_groups[0]["clip_ids"])
    right_ids = set(nxt2.multicam_groups[1]["clip_ids"])
    assert left_ids == {"a", "b"} and len(right_ids) == 2 and not (right_ids & {"a", "b"})
    rmap = {c.id: c for c in nxt2.track("V1").clips if c.id in right_ids}
    assert len(rmap) == 2
    chosen = [c for c in rmap.values() if c.enabled]
    assert len(chosen) == 1 and chosen[0].start_frame == 30
    # the enabled right half descends from b (asset continuity, src shifted)
    assert chosen[0].asset_id == "b" and chosen[0].src_in == 30
    assert any("multicam_cut" in t for t in impact2["touched"])
    with pytest.raises(DomainError):
        apply_ops(nxt, [{"op": "multicam_cut", "group_id": gid,
                         "at_frame": 0, "angle_clip_id": "b"}])
    with pytest.raises(DomainError):
        apply_ops(nxt, [{"op": "multicam_cut", "group_id": "nope",
                         "at_frame": 30, "angle_clip_id": "b"}])


def test_multicam_group_needs_overlap_same_track():
    p = _proj("p", tracks=[
        Track(id="V1", type="video", clips=[_vclip("a", 0, 30)]),
        Track(id="V2", type="video", clips=[_vclip("b", 0, 30, asset="b")])])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "multicam_group", "clip_ids": ["a", "b"]}])


def test_multicam_remove_purges_and_exemption_boundary():
    p = _angles()
    p.track("V1").clips[1].enabled = False
    nxt, _ = apply_ops(p, [{"op": "multicam_group", "clip_ids": ["a", "b"]}])
    gid = nxt.multicam_groups[0]["id"]
    nxt2, _ = apply_ops(nxt, [{"op": "remove_clip", "clip_id": "b"}])
    assert nxt2.multicam_groups == []  # dissolved below 2 angles
    # exemption boundary: halves of DIFFERENT groups still block on overlap
    m, _ = apply_ops(nxt, [{"op": "multicam_cut", "group_id": gid,
                            "at_frame": 30, "angle_clip_id": "a"}])
    aright = next(c.id for c in m.track("V1").clips
                  if c.start_frame == 30 and c.enabled)
    with pytest.raises(DomainError):
        apply_ops(m, [{"op": "move", "clip_id": aright, "to_frame": 10}])
    # AMBIGUOUS warns (constructed state; no set_enabled op exists yet in Batch B)
    amb = _proj("p", tracks=[Track(id="V1", type="video",
                                   clips=[_vclip("a", 0, 60), _vclip("b", 0, 60, asset="b")])])
    amb.multicam_groups.append({"id": "g", "clip_ids": ["a", "b"]})
    rep = qa.preflight(amb, {"a": "x", "b": "y"}, {}, None)
    assert any("AMBIGUOUS" in w for w in rep["warns"])


# ---------- strict closure via store (I/O) ----------

def test_check_project_store_paths(tmp_path):
    from vidcraft.app.projects import create_project as _mk

    s = Settings(data_dir=tmp_path / "ws")
    a = _mk(s, "nested a", "square_social")
    b = _mk(s, "nested b", "square_social")
    top = _mk(s, "top", "square_social")
    pa = load_project(s, a.project_id)
    pb = load_project(s, b.project_id)
    pt = load_project(s, top.project_id)
    na, _ = apply_ops(pa, [{"op": "mount_sequence", "track_id": "V1",
                            "project_id": b.project_id, "duration_frames": 30}])
    na.revision = pa.revision + 1
    save_revision(s, na)
    nb, _ = apply_ops(pb, [{"op": "mount_sequence", "track_id": "V1",
                            "project_id": a.project_id, "duration_frames": 30}])
    nb.revision = pb.revision + 1
    save_revision(s, nb)
    nt, _ = apply_ops(pt, [{"op": "mount_sequence", "track_id": "V1",
                            "project_id": a.project_id, "duration_frames": 30}])
    with pytest.raises(DomainError):  # cycle a<->b surfaces through the mount
        check_project(s, nt)
    ghost, _ = apply_ops(pt, [{"op": "mount_sequence", "track_id": "V1",
                               "project_id": "nope", "duration_frames": 30}])
    with pytest.raises(DomainError):
        check_project(s, ghost)


# ---------- golden renders ----------

def _setup_img_project(s, tmp_path, name, colors):
    from vidcraft.app.projects import create_project as _mk

    p = _mk(s, name, "square_social")
    src = tmp_path / f"src_{name.replace(' ', '_')}"
    src.mkdir(exist_ok=True)
    aids = {}
    for i, col in enumerate(colors):
        f = src / f"c{i}.png"
        _img(f, col)
        aids[f"img{i}"] = ingest_local(s, p.project_id, f)["asset_id"]
    return load_project(s, p.project_id), aids


def _render_with_ctx(s, p, rev, name):
    from vidcraft.app.sequences import build_render_context as _ctx

    p.revision = rev
    save_revision(s, p)
    ctx = _ctx(s, p)
    assets = dict(asset_paths(s, p.project_id))
    assets.update(ctx["assets"])
    meta = dict(get_assets_manifest(s, p.project_id))
    meta.update(ctx["meta"])
    out = s.project_dir(p.project_id) / "renders" / f"{name}.mp4"
    ffmpeg_backend.render_project(s, p, assets, out, crf=30, preset="veryfast",
                                  asset_meta=meta,
                                  sequences=ctx["projects"] or None)
    assert out.exists() and out.stat().st_size > 1000
    return out


def _mean_bgr(path, at_sec):
    cap = cv2.VideoCapture(str(path))
    assert cap.isOpened()
    cap.set(cv2.CAP_PROP_POS_MSEC, at_sec * 1000)
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None
    h, w = frame.shape[:2]
    crop = frame[h // 4:3 * h // 4, w // 4:3 * w // 4]
    return crop.mean(axis=(0, 1))  # BGR


def test_nested_render_golden(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    nested, naids = _setup_img_project(s, tmp_path, "nested", [(200, 60, 60), (60, 120, 200)])
    nn, _ = apply_ops(nested, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": naids["img0"], "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "asset_id": naids["img1"], "duration_frames": 30}])
    nn.revision = nested.revision + 1
    save_revision(s, nn)
    parent, _ = _setup_img_project(s, tmp_path, "parent", [(10, 10, 10)])
    pn, _ = apply_ops(parent, [{"op": "mount_sequence", "track_id": "V1",
                                "project_id": nested.project_id, "duration_frames": 60}])
    out = _render_with_ctx(s, pn, parent.revision + 1, "nested")
    assert abs(_dur(s, out) - 2.0) < 0.4
    early = _mean_bgr(out, 0.5)
    late = _mean_bgr(out, 1.5)
    assert early[2] > early[0] + 30  # red-dominant first half
    assert late[0] > late[2] + 30  # blue-dominant second half


def test_multicam_render_golden(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p, aids = _setup_img_project(s, tmp_path, "mcam", [(200, 60, 60), (60, 120, 200)])
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["img0"], "duration_frames": 60},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aids["img1"], "at_frame": 0,
         "duration_frames": 60, "enabled": False}])
    ids = [c.id for c in nxt.track("V1").clips]
    nxt2, _ = apply_ops(nxt, [{"op": "multicam_group", "clip_ids": ids}])
    gid = nxt2.multicam_groups[0]["id"]
    by_asset = {c.asset_id: c.id for c in nxt2.track("V1").clips}
    nxt3, _ = apply_ops(nxt2, [{"op": "multicam_cut", "group_id": gid,
                               "at_frame": 30, "angle_clip_id": by_asset[aids["img1"]]}])
    out = _render_with_ctx(s, nxt3, p.revision + 1, "mcam")
    assert abs(_dur(s, out) - 2.0) < 0.4
    assert _mean_bgr(out, 0.5)[2] > _mean_bgr(out, 0.5)[0] + 30
    assert _mean_bgr(out, 1.5)[0] > _mean_bgr(out, 1.5)[2] + 30
