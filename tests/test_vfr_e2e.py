"""VFR end-to-end on real footage: generate irregular-PTS video, ingest,
probe flags, rate stamping, PTS-table mapping, compile seek, short render.

Needs real ffmpeg/ffprobe; skipped when unavailable. Offline (lavfi only).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

ffmpeg = shutil.which("ffmpeg")
ffprobe = shutil.which("ffprobe")

needs_ffmpeg = pytest.mark.skipif(
    not ffmpeg or not ffprobe, reason="needs real ffmpeg/ffprobe")


def _run(cmd: list[str], timeout: int = 120) -> None:
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        # Surface the real ffmpeg stderr in CI logs: the previous
        # CalledProcessError showed only the exit code, which hid whether
        # the Chocolatey shim, the filter, or the output flag failed.
        tail = (proc.stderr or b"").decode(errors="replace")[-1500:]
        raise RuntimeError(
            f"VFR fixture ffmpeg failed (rc={proc.returncode}): "
            + " ".join(cmd) + f"\nstderr: {tail}")


def _make_vfr(out: Path) -> None:
    """Build an irregular-PTS fixture without filter-expression quoting.

    Three testsrc parts (30fps/1s + 6fps/2s + 30fps/1s) concatenated with
    ``-fps_mode vfr``. No ``select`` expression, so no single quotes and no
    backslash escapes — both spellings failed on the Windows Chocolatey
    shim with the same opaque exit code, while plain concat-list lines
    (the exact format the renderer itself writes) parse everywhere.
    Yields ~71 frames over 4s with sparse-region gaps >> dense gaps.

    Every step is tightly bounded (45s; normal time is ~3s) so a Windows
    regression fails fast instead of burning the 600s ffmpeg timeout.
    """
    parts = []
    for i, (rate, dur) in enumerate(((30, 1.0), (6, 2.0), (30, 1.0))):
        seg = out.parent / f"{out.stem}_p{i}.mp4"
        _run([ffmpeg, "-y", "-v", "error", "-f", "lavfi",
              "-i", f"testsrc=rate={rate}:size=160x120:duration={dur}",
              "-c:v", "libx264", "-preset", "ultrafast",
              "-pix_fmt", "yuv420p", str(seg)], timeout=45)
        parts.append(seg)
    lst = out.parent / f"{out.stem}_list.txt"
    lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts),
                   encoding="utf-8")
    _run([ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0",
          "-i", str(lst), "-fps_mode", "vfr",
          "-c:v", "libx264", "-preset", "ultrafast",
          "-pix_fmt", "yuv420p", str(out)], timeout=45)
    assert out.exists()


@needs_ffmpeg
def test_vfr_probe_flags_and_rate_stamping(tmp_path, monkeypatch):
    import vidcraft.mcp.server as server
    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.settings import Settings
    from vidcraft.storage.store import load_project

    settings = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(server, "SETTINGS", settings)

    src = tmp_path / "vfr_in.mp4"
    _make_vfr(src)

    p = create_project(settings, "vfr", "square_social")
    meta = ingest_local(settings, p.project_id, src, mode="copy")
    assert meta["vfr_suspect"] is True
    assert int(meta["fps_num"]) > 0

    got = server.timeline_patch(server.PatchIn(
        project_id=p.project_id, base_revision=1,
        ops=[{"op": "insert_clip", "track_id": "V1",
              "asset_id": meta["asset_id"], "duration_frames": 60}]))
    assert got["ok"] is True, got
    assert got["data"]["impact"].get("src_rates_stamped") == 1
    cur = load_project(settings, p.project_id)
    clip = cur.track("V1").clips[0]
    assert (clip.src_rate_num, clip.src_rate_den) == (
        int(meta["fps_num"]), int(meta["fps_den"]))


@needs_ffmpeg
def test_vfr_pts_table_round_trip(tmp_path):
    from vidcraft.domain.timemap import vfr_index_at, vfr_pts_at

    src = tmp_path / "vfr_pts.mp4"
    _make_vfr(src)
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "frame=pts_time", "-of", "json", str(src)],
        capture_output=True, text=True, check=True, timeout=60)
    frames = json.loads(out.stdout or "{}").get("frames", [])
    table = [Fraction(str(f["pts_time"])) for f in frames]
    assert len(table) > 10
    # Monotonic with a genuinely irregular gap (sparse region).
    gaps = [table[i + 1] - table[i] for i in range(len(table) - 1)]
    assert all(g > 0 for g in gaps)
    assert max(gaps) >= 2 * min(gaps)
    # Round-trip both directions on real PTS.
    for i in (0, 1, len(table) // 2, len(table) - 1):
        assert vfr_pts_at(table, i) == table[i]
        assert vfr_index_at(table, table[i]) == i


@needs_ffmpeg
def test_vfr_compile_seek_and_short_render(tmp_path, monkeypatch):
    import vidcraft.mcp.server as server
    from vidcraft.app.projects import create_project
    from vidcraft.app.service import asset_paths, get_assets_manifest, ingest_local
    from vidcraft.render import compiler, ffmpeg_backend
    from vidcraft.settings import Settings
    from vidcraft.storage.store import load_project

    settings = Settings(data_dir=tmp_path / "ws")
    monkeypatch.setattr(server, "SETTINGS", settings)

    src = tmp_path / "vfr_cut.mp4"
    _make_vfr(src)
    p = create_project(settings, "vfrcut", "square_social")
    meta = ingest_local(settings, p.project_id, src, mode="copy")
    got = server.timeline_patch(server.PatchIn(
        project_id=p.project_id, base_revision=1,
        ops=[{"op": "insert_clip", "track_id": "V1",
              "asset_id": meta["asset_id"], "duration_frames": 30,
              "src_in": 30}]))
    assert got["ok"] is True, got
    cur = load_project(settings, p.project_id)
    plan = compiler.compile_project(cur)
    vids = [n for n in plan.nodes if n.kind not in ("gap",)]
    assert vids, "expected a source node for the VFR clip"
    seek = vids[0].params.get("src_seek_sec", "")
    assert seek and "/" in seek, f"rational seek missing: {vids[0].params}"
    # Rational seek equals src_in / stamped source rate, exactly.
    num, den = cur.track("V1").clips[0].src_rate_num, cur.track("V1").clips[0].src_rate_den
    assert Fraction(seek) == Fraction(30, 1) / Fraction(num, den)

    out = settings.project_dir(p.project_id) / "renders" / "vfr_cut.mp4"
    import time as _time

    vfr_deadline = _time.monotonic() + 180
    ffmpeg_backend.render_project(
        settings, cur, asset_paths(settings, p.project_id), out,
        crf=30, preset="ultrafast",
        asset_meta=get_assets_manifest(settings, p.project_id),
        cancel=lambda: _time.monotonic() > vfr_deadline)
    assert out.exists()
    probe = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(out)], capture_output=True, text=True,
        check=True, timeout=60)
    dur = float(json.loads(probe.stdout)["format"]["duration"])
    assert abs(dur - 1.0) <= 1 / 15 + 0.05, dur  # 30f @30fps ±1 frame + mux slack
