"""Audio bed correctness: clip windowing (src_in/duration honored) + overlay audio."""
import subprocess

import numpy as np

from vidcraft.app.service import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.media import audio_dsp as _dsp
from vidcraft.render import ffmpeg_backend
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops


def _two_tone(s, path):
    a = path.parent / "_a.wav"
    b = path.parent / "_b.wav"
    for f, tone in ((a, 440), (b, 880)):
        r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                            "-f", "lavfi", "-i",
                            f"sine=frequency={tone}:duration=2",
                            "-ar", "48000", "-ac", "1", str(f)],
                           capture_output=True, text=True, timeout=60, shell=False)
        assert r.returncode == 0, r.stderr[:200]
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-i", str(a), "-i", str(b),
                        "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1",
                        str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:200]
    return path


def _dom_freq(seg, sr):
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    freqs = np.fft.rfftfreq(len(seg), 1.0 / sr)
    return float(freqs[int(np.argmax(spec))])


def test_audio_clip_windowing(tmp_path):
    # src_in picks the 880Hz half; duration caps the clip (no tail leak).
    from PIL import Image as _Image

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "win", "square_social")
    aid = ingest_local(s, p.project_id, _two_tone(s, tmp_path / "tt.wav"))["asset_id"]
    still = tmp_path / "bg.png"
    _Image.new("RGB", (320, 240), (5, 5, 5)).save(still)
    img = ingest_local(s, p.project_id, still)["asset_id"]
    p = load_project(s, p.project_id)
    from pydantic import TypeAdapter as _TA

    from vidcraft.domain.operations import Op as _Op

    raw = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": img, "duration_frames": 120},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aid,
         "duration_frames": 60, "src_in": 60},
    ]
    nxt, _ = apply_ops(p, _TA(list[_Op]).validate_python(raw))
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    out = s.project_dir(p.project_id) / "renders" / "win.mp4"
    ffmpeg_backend.render_project(s, nxt, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast",
                                  asset_meta=get_assets_manifest(s, p.project_id))
    # Diagnose duration first: a short decode is a renderer bug, not a test
    # slicing bug. Probe the container, then the decoded samples.
    import json as _json
    import subprocess as _sp

    probe = _sp.run([s.ffprobe, "-v", "error", "-show_entries",
                     "format=duration", "-of", "json", str(out)],
                    capture_output=True, text=True, timeout=30, check=True)
    dur = float(_json.loads(probe.stdout)["format"]["duration"])
    assert abs(dur - 4.0) < 0.5, f"joint output must be ~4s (V1 120f), got {dur}"
    data, sr = _dsp.decode_mono(s, out)
    assert len(data) > 3 * sr, f"decoded audio {len(data)/sr:.2f}s < 3s (dur {dur})"
    first = data[:2 * sr]
    assert abs(_dom_freq(first, sr) - 880.0) < 30.0  # src_in honored (was 440 before)
    tail = data[2 * sr:4 * sr]
    assert len(tail) > sr, f"tail too short: {len(tail)} samples"
    assert float(np.sqrt(np.mean(tail.astype(np.float64) ** 2))) < 0.05  # trimmed, no leak


def test_overlay_audio_mixed(tmp_path):
    # Sounding overlay video joins the bed when the manifest proves audio.
    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "ova", "square_social")

    def _av(path, color):
        r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                            "-f", "lavfi", "-i",
                            f"color=c={color}:s=160x120:r=30:d=2",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-shortest", str(path)],
                           capture_output=True, text=True, timeout=60, shell=False)
        assert r.returncode == 0, r.stderr[:200]
        return path

    base = ingest_local(s, p.project_id, _av(tmp_path / "base.mp4", "blue"))["asset_id"]
    pip = ingest_local(s, p.project_id, _av(tmp_path / "pip.mp4", "red"))["asset_id"]
    assert get_assets_manifest(s, p.project_id)[pip].get("has_audio") is True
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": base, "duration_frames": 60},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "insert_clip", "track_id": "O1", "asset_id": pip, "duration_frames": 60},
    ])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    meta = get_assets_manifest(s, p.project_id)
    out = s.project_dir(p.project_id) / "renders" / "ova.mp4"
    ffmpeg_backend.render_project(s, nxt, asset_paths(s, p.project_id), out,
                                  crf=30, preset="veryfast", asset_meta=meta)
    data, sr = _dsp.decode_mono(s, out)
    rms = float(np.sqrt(np.mean(data.astype(np.float64) ** 2)))
    assert rms > 0.05, rms  # overlay 440Hz tone audible in the mix
