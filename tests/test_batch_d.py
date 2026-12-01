"""Batch D goldens: fonts stack, agent summary, ops cap, HDR, frei0r gate, extras gating."""
import importlib.util

import pytest
from PIL import Image

from vidcraft.app.projects import create_project
from vidcraft.app.service import (
    asset_paths,
    get_assets_manifest,
    ingest_local,
)
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.render import frei0r as FR
from vidcraft.render import qa as QA
from vidcraft.render import subtitle_ass as SA
from vidcraft.render import ffmpeg_backend as FB
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _img(path, color=(200, 100, 50)):
    Image.new("RGB", (320, 240), color).save(path)


# ---------- caption font stack (no hardcoded foundry) ----------

def _text_proj():
    t = Track(id="T1", type="text", clips=[
        Clip(id="c0", asset_id="", track_id="T1",
             start_frame=0, duration_frames=30, text="Xin chào")])
    return Project(project_id="f", timebase=Timebase(fps_num=30, fps_den=1),
                   canvas=Canvas(width=640, height=640),
                   tracks=[Track(id="V1", type="video"), t])


def test_font_stack_flows_to_ass(tmp_path):
    out = SA.write_ass(_text_proj(), tmp_path / "a.ass")
    body = out.read_text(encoding="utf-8")
    assert "Fontname" in body and "DejaVu Sans" in body  # default stack head
    out2 = SA.write_ass(_text_proj(), tmp_path / "b.ass", fonts=["Noto Sans", "Arial"])
    body2 = out2.read_text(encoding="utf-8")
    assert "Noto Sans" in body2 and "DejaVu" not in body2
    s = Settings(data_dir=tmp_path / "ws", caption_fonts=("Noto Sans",))
    assert s.caption_fonts == ("Noto Sans",)
    warns = QA.preflight(_text_proj(), {}, {}, s)
    assert isinstance(warns["warns"], list)
    # unknown stack is reported honestly (or unverified when fc-list is absent)
    s2 = Settings(data_dir=tmp_path / "ws", caption_fonts=("ZZZ-NoSuchFont-XYZ",))
    warns2 = QA.preflight(_text_proj(), {}, {}, s2)
    assert any("ZZZ-NoSuchFont-XYZ" in w or "UNVERIFIED" in w for w in warns2["warns"])


# ---------- agent summary: ids without the full dump ----------

def test_summary_has_clip_list(monkeypatch, tmp_path):
    import vidcraft.mcp.server as m

    s = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(m, "SETTINGS", s)
    p = create_project(s, "sum", "square_social")
    src = tmp_path / "i.png"
    _img(src)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30}])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    got = m.timeline_get(p.project_id)
    assert got["ok"]
    v1 = next(t for t in got["data"]["tracks"] if t["id"] == "V1")
    assert v1["clips"] == 1 and v1["truncated"] is False
    assert v1["clip_list"][0]["id"] == nxt.track("V1").clips[0].id
    assert v1["clip_list"][0]["dur"] == 30


def test_ops_cap(monkeypatch, tmp_path):
    import vidcraft.mcp.server as m

    s = Settings(data_dir=tmp_path / "ws2")
    monkeypatch.setattr(m, "SETTINGS", s)
    p = create_project(s, "cap", "square_social")
    rev = p.revision
    ops = [{"op": "add_marker", "frame": i} for i in range(201)]
    got = m.timeline_patch(m.PatchIn(project_id=p.project_id, base_revision=rev,
                                     ops=ops))
    assert not got["ok"] and got["error"]["code"] == "SCHEMA"
    assert "200" in got["error"]["message"]


# ---------- QA strings reflect shipped behavior ----------

def test_qa_loudness_and_mix_strings():
    p = _text_proj()
    p.audio_loudness = {"target_lufs": -14.0, "true_peak": -1.5, "mode": "single"}
    rep = QA.preflight(p, {}, {}, None)
    assert any("SINGLE_PASS" in w for w in rep["warns"])
    p.audio_loudness = {"target_lufs": -14.0, "true_peak": -1.5, "mode": "two_pass"}
    rep2 = QA.preflight(p, {}, {}, None)
    assert any("TWO_PASS" in w for w in rep2["warns"])
    assert not any("SINGLE_PASS" in w for w in rep2["warns"])
    a = Track(id="A1", type="audio", clips=[
        Clip(id="a0", asset_id="s", track_id="A1", start_frame=0, duration_frames=60),
        Clip(id="a1", asset_id="s", track_id="A1", start_frame=0, duration_frames=60)])
    p.tracks.append(a)
    rep3 = QA.preflight(p, {"s": "x.wav"}, {}, None)
    assert any("AUDIO_MIX_MULTI" in w for w in rep3["warns"])
    assert not any("P1" in w for w in rep3["warns"])


# ---------- HDR: validation, QA, graph, render ----------

def test_tonemap_validation():
    p = Project(project_id="h", timebase=Timebase(fps_num=30, fps_den=1),
                canvas=Canvas(width=640, height=640),
                tracks=[Track(id="V1", type="video", clips=[
                    Clip(id="c0", asset_id="a", track_id="V1",
                         start_frame=0, duration_frames=30)])])
    nxt, _ = apply_ops(p, [{"op": "set_transform", "clip_id": "c0",
                            "transform": {"tonemap": True}}])
    assert nxt.find_clip("c0")[1].transform["tonemap"] == "hable"
    nxt2, _ = apply_ops(p, [{"op": "set_transform", "clip_id": "c0",
                             "transform": {"tonemap": "mobius"}}])
    assert nxt2.find_clip("c0")[1].transform["tonemap"] == "mobius"
    nxt3, _ = apply_ops(nxt2, [{"op": "set_transform", "clip_id": "c0",
                                "transform": {"tonemap": False}}])
    assert "tonemap" not in nxt3.find_clip("c0")[1].transform
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_transform", "clip_id": "c0",
                       "transform": {"tonemap": "vibrant"}}])


def test_hdr_qa_tags():
    p = Project(project_id="h", timebase=Timebase(fps_num=30, fps_den=1),
                canvas=Canvas(width=640, height=640),
                tracks=[Track(id="V1", type="video", clips=[
                    Clip(id="c0", asset_id="a", track_id="V1",
                         start_frame=0, duration_frames=30)])])
    hdr = {"a": {"color_transfer": "smpte2084", "color_primaries": "bt2020"}}
    rep = QA.preflight(p, {"a": "x.mp4"}, hdr, None)
    assert any("HDR_TAG_PRESENT" in w for w in rep["warns"])
    nxt, _ = apply_ops(p, [{"op": "set_transform", "clip_id": "c0",
                            "transform": {"tonemap": True}}])
    rep2 = QA.preflight(nxt, {"a": "x.mp4"}, hdr, None)
    assert any("TONEMAPPED_SDR" in w for w in rep2["warns"])
    rep3 = QA.preflight(p, {"a": "x.mp4"}, {"a": {"color_transfer": "bt709"}}, None)
    assert not any("HDR_" in w for w in rep3["warns"])


def test_tonemap_graph_and_render(tmp_path):
    import ffmpeg

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "hdr", "square_social")
    src = tmp_path / "i.png"
    _img(src)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": aid, "duration_frames": 30}])
    cid = nxt.track("V1").clips[0].id
    nxt, _ = apply_ops(nxt, [{"op": "set_transform", "clip_id": cid,
                              "transform": {"tonemap": "hable"}}])
    # graph-level proof (no ffmpeg run): full chain with known tags,
    # tonemap-only fallback without
    v = ffmpeg.input(str(src)).video
    v = FB._picture(v, 640, 640, "30/1", [], {"tonemap": "hable"}, [], 320, 240,
                    tonemap_linearize=True)
    args = " ".join(ffmpeg.output(v, "out.mp4").compile())
    assert "tonemap" in args and "zscale" in args
    v2 = FB._picture(ffmpeg.input(str(src)).video, 640, 640, "30/1", [],
                     {"tonemap": "hable"}, [], 320, 240)
    args2 = " ".join(ffmpeg.output(v2, "out.mp4").compile())
    assert "tonemap" in args2 and "zscale" not in args2
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    out = s.project_dir(p.project_id) / "renders" / "hdr.mp4"
    FB.render_project(s, nxt, asset_paths(s, p.project_id), out,
                      crf=30, preset="veryfast",
                      asset_meta=get_assets_manifest(s, p.project_id))
    assert out.exists() and out.stat().st_size > 1000


# ---------- frei0r: gated, honest, no fake effects ----------

def test_frei0r_gate_and_args():
    from vidcraft.config import diagnostics as D
    from vidcraft.settings import SETTINGS

    # Whether the wrapper is linked depends on the build, so assert the
    # contract instead of one machine: the adapter and diagnostics must agree.
    # Either way the effects stay experimental until a golden render passes
    # on this platform (the assertions below), so nothing is advertised falsely.
    assert D.ffmpeg_caps(SETTINGS)["frei0r"] is FR.is_available(SETTINGS)
    args = FR.build_args("brightness", {"Brightness": 0.5})
    assert args == {"filter_name": "brightness", "filter_params": "0.5000"}
    with pytest.raises(DomainError):
        FR.build_args("nope", {})
    with pytest.raises(DomainError):
        FR.build_args("brightness", {"Brightness": 9.0})
    with pytest.raises(DomainError):
        FR.build_args("brightness", {})
    from vidcraft.effects.registry import catalog_list, inspect_effect, require_tested

    assert "frei0r.brightness" not in {d.id for d in catalog_list()}
    assert inspect_effect("frei0r.brightness").implementations[0].status == "experimental"
    with pytest.raises(DomainError):
        require_tested("frei0r.brightness")


# ---------- optional extras: gating, never downloads ----------

def _skip_if_present(mod):
    return pytest.mark.skipif(importlib.util.find_spec(mod) is not None,
                              reason=f"optional extra {mod} installed here")


@_skip_if_present("faster_whisper")
def test_stt_missing_extra_gates_cleanly(tmp_path):
    from vidcraft.media import stt as _stt

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "stt", "square_social")
    src = tmp_path / "a.wav"
    import numpy as np
    import soundfile as sf

    sf.write(str(src), (0.2 * np.ones(16000, dtype=np.float32)), 16000)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    with pytest.raises(DomainError) as e:
        _stt.transcribe(s, p.project_id, aid)
    assert e.value.payload["code"] == "NEEDS_EXTRA"


@_skip_if_present("torch")
def test_semantic_missing_extra_gates_cleanly(tmp_path):
    from vidcraft.media import semantic as _sem

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "sem", "square_social")
    with pytest.raises(DomainError) as e:
        _sem.search(s, p.project_id, "beach")
    assert e.value.payload["code"] == "NEEDS_EXTRA"
    # pure math needs no weights
    import numpy as np

    assert abs(_sem.cosine(np.array([1.0, 0.0]), np.array([1.0, 0.0])) - 1.0) < 1e-9
    assert _sem.cosine(np.array([1.0, 0.0]), np.array([0.0, 1.0])) == 0.0
    assert _sem.cosine(np.zeros(3), np.zeros(3)) == 0.0


def test_transcript_cues_attach_and_search(tmp_path):
    from vidcraft.media import transcripts as TR

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "cue", "square_social")
    src = tmp_path / "i.png"
    _img(src)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    cues = [{"start_ms": 0, "end_ms": 500, "text": "hello world"},
            {"start_ms": 600, "end_ms": 1200, "text": "Da Nang beach"}]
    r = TR.attach_transcript(s, p.project_id, aid, lang="en", cues=cues)
    assert r["cues"] == 2
    out = TR.search(s, p.project_id, "beach")
    assert any(h["asset_id"] == aid and h["cue_hits"] for h in out["hits"])
    with pytest.raises(DomainError):
        TR.attach_transcript(s, p.project_id, aid, cues=[{"start_ms": 5, "end_ms": 1}])
