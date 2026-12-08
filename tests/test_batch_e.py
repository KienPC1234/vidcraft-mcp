"""Batch E goldens: per-project fonts + LUT assets, kind gates, agent aids."""
import shutil
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app import assets as ASSETS
from vidcraft.app.projects import create_project
from vidcraft.app.service import (
    asset_paths,
    get_assets_manifest,
    ingest_local,
)
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.media import stt as STT
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _img(path, color=(200, 100, 50)):
    Image.new("RGB", (320, 240), color).save(path)


def _proj_with(clip_asset="a", track="V1", ttype="video", text=""):
    c = Clip(id="c0", asset_id=clip_asset, track_id=track,
             start_frame=0, duration_frames=30, text=text)
    return Project(project_id="e", timebase=Timebase(fps_num=30, fps_den=1),
                   canvas=Canvas(width=640, height=640),
                   tracks=[Track(id=track, type=ttype, clips=[c])])


def test_font_ingest_and_register(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "fonts", "square_social")
    fake = tmp_path / "fake.ttf"
    fake.write_bytes(b"\x00\x01\x00\x00" + b"\x00" * 64)  # not a real font
    m = ingest_local(s, p.project_id, fake)
    assert m["kind"] == "font" and m["asset_id"].startswith("fnt_")
    with pytest.raises(DomainError):
        ASSETS.register_font_family(s, p.project_id, [m["asset_id"]], "")
    r = ASSETS.register_font_family(s, p.project_id, [m["asset_id"]], "Fake Face")
    assert r["registered"] == [m["asset_id"]] and r["family"] == "Fake Face"
    # non-font asset refused
    src = tmp_path / "i.png"
    _img(src)
    im = ingest_local(s, p.project_id, src)
    with pytest.raises(DomainError):
        ASSETS.register_font_family(s, p.project_id, [im["asset_id"]], "X")
    # real system font end-to-end when available
    arial = Path("C:/Windows/Fonts/arial.ttf")
    if arial.exists() and shutil.which("fc-scan"):
        got = ASSETS.register_font_family(s, p.project_id, [m["asset_id"]], "Arial")
        assert got["registered"] == [m["asset_id"]]
        # fc-scan on fake bytes parses nothing -> honest UNVERIFIED, not a pass
        assert any("MISMATCH" in w or "UNVERIFIED" in w for w in got.get("warnings", []))


def test_set_caption_font_op():
    p = _proj_with(clip_asset="", track="T1", ttype="text", text="Hi")
    # fix: text clips carry no asset
    p.track("T1").clips[0].asset_id = ""
    nxt, impact = apply_ops(p, [{"op": "set_caption_font", "clip_id": "c0",
                                 "family": "Be Vietnam Pro"}])
    assert nxt.find_clip("c0")[1].font_family == "Be Vietnam Pro"
    assert impact["touched"] == ["c0"]
    nxt2, _ = apply_ops(nxt, [{"op": "set_caption_font", "clip_id": "c0", "family": ""}])
    assert nxt2.find_clip("c0")[1].font_family == ""
    v = _proj_with()
    with pytest.raises(DomainError):
        apply_ops(v, [{"op": "set_caption_font", "clip_id": "c0", "family": "X"}])
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_caption_font", "clip_id": "c0",
                       "family": "X" * 65}])


def test_lut_ingest_and_asset_ref(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "luts", "square_social")
    bad = tmp_path / "bad.cube"
    bad.write_text("not a lut at all\n", encoding="utf-8")
    with pytest.raises(DomainError):
        ingest_local(s, p.project_id, bad)
    good = tmp_path / "id.cube"
    rows = ["TITLE \"id\"", "LUT_3D_SIZE 2"] + ["%.1f %.1f %.1f" % (i / 7, i / 7, i / 7)
                                                for i in range(8)]
    good.write_text("\n".join(rows) + "\n", encoding="utf-8")
    m = ingest_local(s, p.project_id, good)
    assert m["kind"] == "lut" and m["lut_size"] == 2
    src = tmp_path / "i.png"
    _img(src)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30}])
    cid = nxt.track("V1").clips[0].id
    from vidcraft.effects.registry import require_tested

    require_tested("look.lut")  # LUT path is a tested backend
    nxt, _ = apply_ops(nxt, [{"op": "set_effect", "clip_id": cid,
                              "effect_id": "look.lut",
                              "params": {"path": f"asset:{m['asset_id']}"}}])
    rep = QA.preflight(nxt, {k: str(v) for k, v in asset_paths(s, p.project_id).items()},
                       get_assets_manifest(s, p.project_id), s)
    assert rep["ok"], rep["blocks"]
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    out = s.project_dir(p.project_id) / "renders" / "lut_asset.mp4"
    from vidcraft.render import ffmpeg_backend as FB

    FB.render_project(s, nxt, asset_paths(s, p.project_id), out,
                      crf=30, preset="veryfast",
                      asset_meta=get_assets_manifest(s, p.project_id))
    assert out.exists() and out.stat().st_size > 1000


def test_kind_gates():
    # font on a video track blocks
    p = _proj_with(clip_asset="fnt_x")
    meta = {"fnt_x": {"kind": "font"}}
    rep = QA.preflight(p, {"fnt_x": "x.ttf"}, meta, None)
    assert any("KIND_MISMATCH" in b for b in rep["blocks"])
    # image on an audio track blocks; video on audio is fine (audio extracted)
    a = Project(project_id="e", timebase=Timebase(fps_num=30, fps_den=1),
                canvas=Canvas(width=640, height=640),
                tracks=[Track(id="A1", type="audio", clips=[
                    Clip(id="a0", asset_id="im", track_id="A1",
                         start_frame=0, duration_frames=30)])])
    rep2 = QA.preflight(a, {"im": "x.png"}, {"im": {"kind": "image"}}, None)
    assert any("KIND_MISMATCH" in b for b in rep2["blocks"])
    # V1 clip with embedded audio warns (picture-only render)
    v = _proj_with()
    rep3 = QA.preflight(v, {"a": "x.mp4"},
                        {"a": {"kind": "video", "has_audio": True}}, None)
    assert any("AUDIO_OF_VIDEO_IGNORED" in w for w in rep3["warns"])
    # video asset on overlay renders (Batch G); its audio is ignored with
    # a warn (same rule as V1), font on overlay blocks
    o = Project(project_id="e", timebase=Timebase(fps_num=30, fps_den=1),
                canvas=Canvas(width=640, height=640),
                tracks=[Track(id="V2", type="overlay", clips=[
                    Clip(id="o0", asset_id="v", track_id="V2", enabled=True,
                         start_frame=0, duration_frames=30)])])
    rep4 = QA.preflight(o, {"v": "x.mp4"}, {"v": {"kind": "video"}}, None)
    assert rep4["ok"] and not any("OVERLAY_VIDEO" in w for w in rep4["warns"])
    rep5 = QA.preflight(o, {"v": "x.mp4"},
                        {"v": {"kind": "video", "has_audio": True}}, None)
    assert rep5["ok"] and not any("OVERLAY_VIDEO" in w for w in rep5["warns"])


def test_op_index_on_error():
    p = _proj_with()
    try:
        apply_ops(p, [{"op": "add_marker", "frame": 1},
                      {"op": "split_at", "clip_id": "ghost", "at_frame": 5}])
        raise SystemExit("should have raised")
    except DomainError as e:
        assert e.payload["location"]["op_index"] == 1
        assert e.payload["location"]["op"] == "split_at"


def test_summary_transitions_markers_and_inspect_filter(monkeypatch, tmp_path):
    import vidcraft.mcp.server as m

    s = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(m, "SETTINGS", s)
    p = create_project(s, "sum", "square_social")
    src = tmp_path / "i.png"
    _img(src)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30},
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30},
        {"op": "add_marker", "frame": 5, "label": "beat"}])
    clips = [c.id for c in nxt.track("V1").clips]
    nxt, _ = apply_ops(nxt, [{"op": "set_transition", "left_clip_id": clips[0],
                              "right_clip_id": clips[1],
                              "effect_id": "transition.crossfade",
                              "duration_frames": 6}])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    got = m.timeline_get(p.project_id)
    assert got["data"]["transitions"] == [{"id": "transition.crossfade",
                                           "left": clips[0], "right": clips[1],
                                           "dur": 6}]
    assert got["data"]["markers"] == [
        {"frame": 5, "label": "beat", "color": "blue", "lang": "en"}]
    all_assets = m.asset_inspect(p.project_id)
    assert any(a["kind"] == "image" for a in all_assets["data"]["assets"])
    fonts_only = m.asset_inspect(p.project_id, kind="font")
    assert fonts_only["data"]["assets"] == []
    imgs_only = m.asset_inspect(p.project_id, kind="image")
    assert len(imgs_only["data"]["assets"]) == 1


def test_stt_device_and_capabilities():
    dev, compute = STT._pick_device()
    assert (dev, compute) in (("cuda", "float16"), ("cpu", "int8"))
    from vidcraft.config import diagnostics as D
    from vidcraft.render import frei0r as FR

    settings = Settings(data_dir=Path("."))
    caps = D.ffmpeg_caps(settings)
    assert caps["tonemap"] is True
    # build-dependent: the adapter and the capability probe must never disagree
    assert caps["frei0r"] is FR.is_available(settings)
    assert caps["ocio"] is False
    ai = D.ai_backends()
    assert set(ai) >= {"faster_whisper", "torch", "onnxruntime", "cuda"}
    assert ai["cuda"] in ("yes", "no", "unknown")


def test_project_font_end_to_end(tmp_path):
    """Ingested font + declared family renders captions with fontsdir."""
    from vidcraft.render import subtitle_ass as SA

    arial = Path("C:/Windows/Fonts/arial.ttf")
    if not (arial.exists()):
        pytest.skip("needs a system TTF to prove fontconfig resolution")
    import shutil

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "pf", "square_social")
    local = tmp_path / "arial.ttf"
    shutil.copyfile(arial, local)
    m = ingest_local(s, p.project_id, local)
    assert m["kind"] == "font"
    ASSETS.register_font_family(s, p.project_id, [m["asset_id"]], "Arial")
    t = Track(id="T1", type="text", clips=[
        Clip(id="c0", asset_id="", track_id="T1", start_frame=0,
             duration_frames=30, text="Hello", font_family="Arial")])
    proj = Project(project_id=p.project_id, timebase=Timebase(fps_num=30, fps_den=1),
                   canvas=Canvas(width=640, height=640),
                   tracks=[Track(id="V1", type="video"), t])
    out = SA.write_ass(proj, tmp_path / "f.ass", fonts=s.caption_fonts)
    body = out.read_text(encoding="utf-8")
    assert "Style: Punchy_Arial,Arial," in body
    ap = {k: str(v) for k, v in asset_paths(s, p.project_id).items()}
    rep = QA.preflight(proj, ap, get_assets_manifest(s, p.project_id), s)
    assert not any("FONT_CLIP_UNRESOLVED" in w for w in rep["warns"])
    assert not any("FONT_MISSING" in w for w in rep["warns"])
    from vidcraft.render import ffmpeg_backend as _FB

    staged = _FB._stage_project_fonts(s, asset_paths(s, p.project_id),
                                      get_assets_manifest(s, p.project_id),
                                      tmp_path / "rendertmp")
    assert staged == "fonts"
    assert list((tmp_path / "rendertmp" / "fonts").glob("*.ttf")) != []
