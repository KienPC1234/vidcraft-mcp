"""N4: HDR passthrough delivery (uniform 10-bit, source tags preserved)."""
import json
import subprocess

from vidcraft.app.service import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.render import ffmpeg_backend
from vidcraft.render import qa as QA
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _hdr_source(s, path, dur=2.0):
    # 10-bit synthetic source with real HDR VUI (stock ffmpeg drops the plain
    # -color_trc/-color_primaries output flags, so x264-params carry them).
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i",
                        f"color=c=red:s=160x120:r=30:d={dur}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p10le",
                        "-x264-params",
                        "transfer=smpte2084:colorprim=bt2020:colormatrix=bt2020nc",
                        str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return path


def _streams(s, path):
    r = subprocess.run([s.ffprobe_bin, "-hide_banner", "-v", "error",
                        "-show_streams", "-print_format", "json", str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return json.loads(r.stdout)["streams"][0]


def test_hdr_passthrough_golden(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "hdr", "square_social")
    vid = ingest_local(s, p.project_id, _hdr_source(s, tmp_path / "h.mp4"))["asset_id"]
    meta = get_assets_manifest(s, p.project_id)
    assert meta[vid].get("color_transfer") == "smpte2084", meta[vid]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid, "duration_frames": 60},
    ])
    cid = nxt.track("V1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "set_transform", "clip_id": cid,
         "transform": {"hdr": "passthrough"}},
    ])
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    pre = QA.preflight(nxt2, {k: str(v) for k, v in asset_paths(s, p.project_id).items()},
                       get_assets_manifest(s, p.project_id), s)
    assert pre["ok"], pre["blocks"]
    assert any("HDR_PASSTHROUGH_DELIVERY" in w for w in pre["warns"])
    out = s.project_dir(p.project_id) / "renders" / "hdr.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast",
                                  asset_meta=get_assets_manifest(s, p.project_id))
    st = _streams(s, out)
    assert st["pix_fmt"] == "yuv420p10le", st
    assert st.get("color_transfer") == "smpte2084", st
    assert st.get("color_primaries") == "bt2020", st


def test_hdr_gates():
    from vidcraft.domain.models import Clip, Project, Track

    import pytest

    def _mk(clips):
        return Project(project_id="p1", tracks=[
            Track(id="V1", type="video", clips=clips)])

    c1 = Clip(id="c1", asset_id="h", track_id="V1", start_frame=0,
              duration_frames=60, src_in=0, src_out=60,
              transform={"hdr": "passthrough"})
    c2 = Clip(id="c2", asset_id="s", track_id="V1", start_frame=60,
              duration_frames=60, src_in=0, src_out=60)
    hdr_meta = {"color_transfer": "smpte2084", "color_primaries": "bt2020",
                "color_space": "bt2020nc", "duration": 10.0}
    sdr_meta = {"color_transfer": "bt709", "color_primaries": "bt709",
                "color_space": "bt709", "duration": 10.0}
    # mixed flagged/unflagged blocks
    rep = QA.preflight(_mk([c1, c2]), {"h": "h.mp4", "s": "s.mp4"},
                       {"h": hdr_meta, "s": sdr_meta}, None)
    assert any("HDR_PASSTHROUGH_MIXED" in b for b in rep["blocks"])
    # flag on SDR source blocks
    rep2 = QA.preflight(_mk([c2]), {"s": "s.mp4"}, {"s": sdr_meta}, None)
    # c2 has no flag; add flag via patch-like copy
    import copy as _copy

    c2f = _copy.deepcopy(c2)
    c2f.transform = {"hdr": "passthrough"}
    rep2 = QA.preflight(_mk([c2f]), {"s": "s.mp4"}, {"s": sdr_meta}, None)
    assert any("HDR_PASSTHROUGH_ON_SDR" in b for b in rep2["blocks"])
    # tonemap + hdr conflict at patch time
    with pytest.raises(Exception):
        apply_ops(_mk([c1]), [{"op": "set_transform", "clip_id": "c1",
                               "transform": {"hdr": "passthrough",
                                             "tonemap": "hable"}}])
    # bad hdr value rejected
    with pytest.raises(Exception):
        apply_ops(_mk([c1]), [{"op": "set_transform", "clip_id": "c1",
                               "transform": {"hdr": "pq10"}}])
