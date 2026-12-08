"""Visual footage intelligence: classical CV only, no learned models."""
import subprocess

import numpy as np
from PIL import Image, ImageFilter

from vidcraft.app.service import create_project, ingest_local
from vidcraft.media import footage as F
from vidcraft.media import vision as V
from vidcraft.settings import Settings


def _vid(s, path, color="red", dur=1.0, size="160x120", rate=10):
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i",
                        f"color=c={color}:s={size}:r={rate}:d={dur}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", str(dur),
                        str(path)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:300]
    return path


def _concat(s, parts, out):
    lst = out.parent / "list.txt"
    lst.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in parts),
                   encoding="utf-8")
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", str(out)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:300]
    return out


def _checker(path, size=160, blurred=False):
    a = (np.indices((size, size)).sum(axis=0) // 20 % 2 * 255).astype(np.uint8)
    img = Image.fromarray(np.stack([a] * 3, axis=-1))
    if blurred:
        img = img.filter(ImageFilter.GaussianBlur(3))
    img.save(path)
    return path


def _proj(s, tmp_path):
    return create_project(s, "Footage", "square_social")


def test_shot_detection_finds_hard_cut(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = _proj(s, tmp_path)
    r = _vid(s, tmp_path / "r.mp4", "red")
    b = _vid(s, tmp_path / "b.mp4", "blue")
    combo = _concat(s, [r, b], tmp_path / "rb.mp4")
    ingest_local(s, p.project_id, combo)
    shots = V.detect_shots(s, combo)
    assert len(shots) >= 2
    assert abs(shots[0]["end"] - 1.0) < 0.3


def test_sharpness_prefers_focused_frame(tmp_path):
    sharp = _checker(tmp_path / "sharp.png")
    soft = _checker(tmp_path / "soft.png", blurred=True)
    import cv2

    a = cv2.imread(str(sharp))
    c = cv2.imread(str(soft))
    assert V.sharpness(a) > V.sharpness(c) > 0
    assert V.hamming(V.dhash(a), V.dhash(a)) == 0


def test_analyze_caches_and_summarizes(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = _proj(s, tmp_path)
    _vid(s, tmp_path / "v.mp4", "green")
    aid = ingest_local(s, p.project_id, tmp_path / "v.mp4")["asset_id"]
    first = F.analyze(s, p.project_id, aid)
    assert first["cached"] is False and first["shots"] >= 1
    assert first["artifact"] and first["artifact"].endswith(".json")
    second = F.analyze(s, p.project_id, aid)
    assert second["cached"] is True
    assert second["shots"] == first["shots"]
    assert "representatives" in first and first["representatives"]


def test_black_image_flagged_not_deleted(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = _proj(s, tmp_path)
    black = tmp_path / "black.png"
    Image.new("RGB", (160, 120), (0, 0, 0)).save(black)
    aid = ingest_local(s, p.project_id, black)["asset_id"]
    rep = F.analyze(s, p.project_id, aid)
    assert any(i["kind"] == "black" for i in rep["issues"])


def test_storyboard_and_inspect_return_viewable_frames(tmp_path):
    import base64

    s = Settings(data_dir=tmp_path / "ws")
    p = _proj(s, tmp_path)
    r = _vid(s, tmp_path / "r.mp4", "red")
    b = _vid(s, tmp_path / "b.mp4", "blue")
    aid = ingest_local(s, p.project_id, _concat(s, [r, b], tmp_path / "rb.mp4"))["asset_id"]
    sb = F.storyboard(s, p.project_id, aid, max_frames=6)
    assert sb["image"].endswith(".png") and len(sb["frames"]) >= 2
    assert sb["sampling"] == "uniform"
    assert all("t" in f and "sharpness" in f for f in sb["frames"])
    F.analyze(s, p.project_id, aid)
    sb2 = F.storyboard(s, p.project_id, aid, max_frames=4, inline=True)
    assert sb2["sampling"] == "shot_representatives"
    assert base64.b64decode(sb2["inline_png_base64"])[:4] == b"\x89PNG"
    strip = F.inspect_range(s, p.project_id, aid, 0.2, 1.8, n=6)
    assert len(strip["frames"]) == 6
    assert all("motion_in" in f for f in strip["frames"][1:])


def test_select_proposes_reviewable_candidates(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = _proj(s, tmp_path)
    parts = [_vid(s, tmp_path / f"c{i}.mp4", c)
             for i, c in enumerate(["red", "blue", "red"])]
    aid = ingest_local(s, p.project_id, _concat(s, parts, tmp_path / "rbr.mp4"))["asset_id"]
    sel = F.select(s, p.project_id, aid, min_len=0.5, max_clips=8)
    assert sel["requires_review"] is True
    assert sel["candidates"], "expected keepable shots"
    c0 = sel["candidates"][0]
    for key in ("start", "end", "motion", "recommended_role", "why", "keep"):
        assert key in c0
    assert all(c["confidence"] is None and c["agent_description"] is None
               for c in sel["candidates"])  # agent fills these, never the tool
    assert any(c.get("shot") is not None for c in sel["candidates"])


def test_motion_static_vs_moving(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    p = _proj(s, tmp_path)
    static = _vid(s, tmp_path / "st.mp4", "red", dur=1.0)
    aid_s = ingest_local(s, p.project_id, static)["asset_id"]
    moving = tmp_path / "mv.mp4"
    r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i", "testsrc2=s=160x120:r=10:d=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(moving)],
                       capture_output=True, text=True, timeout=60, shell=False)
    assert r.returncode == 0, r.stderr[:300]
    aid_m = ingest_local(s, p.project_id, moving)["asset_id"]
    rs = F.analyze(s, p.project_id, aid_s, kinds=["shots", "motion"])
    rm = F.analyze(s, p.project_id, aid_m, kinds=["shots", "motion"])
    ms = (rs["motion_peaks"] or [{"motion": 0}])[0]["motion"]
    mm = (rm["motion_peaks"] or [{"motion": 0}])[0]["motion"]
    assert mm > ms


def test_exposure_flags_bright_and_dark():
    import cv2

    white = np.full((40, 40, 3), 255, dtype=np.uint8)
    black = np.zeros((40, 40, 3), dtype=np.uint8)
    assert V.exposure(white)["bright"] is True
    assert V.exposure(black)["dark"] is True
    gray = np.full((40, 40, 3), 128, dtype=np.uint8)
    ex = V.exposure(gray)
    assert ex["dark"] is False and ex["bright"] is False
    _ = cv2  # silence unused-import lint if helpers change
