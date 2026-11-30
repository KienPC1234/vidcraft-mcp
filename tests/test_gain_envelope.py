"""Batch I: motion gain envelopes (per-clip volume automation)."""
import subprocess

import pytest

from vidcraft.app.service import asset_paths, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.media import audio_dsp as _dsp
from vidcraft.render import ffmpeg_backend
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _sine_wav(s, path, dur=2.0):
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i",
                        f"sine=frequency=440:duration={dur}",
                        "-ar", "48000", "-ac", "1", str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return path


def test_gain_envelope_dips_middle(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "env", "square_social")
    aid = ingest_local(s, p.project_id, _sine_wav(s, tmp_path / "s.wav"))["asset_id"]
    from PIL import Image as _Image

    still = tmp_path / "still.png"
    _Image.new("RGB", (320, 240), (10, 20, 30)).save(still)
    img = ingest_local(s, p.project_id, still)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": img, "duration_frames": 60},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid, "duration_frames": 60},
    ])
    aclip = nxt.track("A1").clips[0].id
    nxt2, _ = apply_ops(nxt, [
        {"op": "motion_add", "clip_id": aclip, "property": "gain", "keyframes": [
            {"frame": 0, "value": 0.0}, {"frame": 20, "value": -40.0},
            {"frame": 40, "value": -40.0}, {"frame": 60, "value": 0.0}]},
    ])
    nxt2.revision = p.revision + 1
    save_revision(s, nxt2)
    out = s.project_dir(p.project_id) / "renders" / "env.mp4"
    ffmpeg_backend.render_project(s, nxt2, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast")
    data, sr = _dsp.decode_mono(s, out)
    env = _dsp.peak_envelope(data, sr, window_ms=100.0)
    edge = max(env[:3])
    mid = min(env[len(env) // 2 - 1:len(env) // 2 + 2])
    assert edge > 0.1 and mid < edge * 0.1


def test_gain_gates():
    from vidcraft.domain.models import Clip, Project, Track

    p = Project(project_id="p1", tracks=[
        Track(id="V1", type="video", clips=[
            Clip(id="c1", asset_id="a1", track_id="V1",
                 start_frame=0, duration_frames=60, src_in=0, src_out=60)]),
    ])
    with pytest.raises(Exception):
        apply_ops(p, [{"op": "motion_add", "clip_id": "c1", "property": "gain",
                        "keyframes": [{"frame": 0, "value": 0.0},
                                      {"frame": 60, "value": -6.0}]}])
    with pytest.raises(Exception):
        apply_ops(p, [{"op": "motion_add", "clip_id": "c1", "property": "gain",
                        "keyframes": [{"frame": 0, "value": -99.0},
                                      {"frame": 60, "value": 0.0}]}])
