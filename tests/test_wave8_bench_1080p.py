"""Wave 8 Batch D: the 1080p bench runs a small subset reproducibly."""
import json
import subprocess
import sys
from pathlib import Path


def _run(repo: Path, tmp_path: Path, tag: str) -> dict:
    out = tmp_path / f"bench_{tag}.json"
    proc = subprocess.run(
        [sys.executable, str(repo / "bench" / "bench_1080p.py"),
         "--seconds", "1", "--width", "320", "--height", "180",
         "--fps", "10", "--out", str(out)],
        capture_output=True, text=True, timeout=600, cwd=str(repo))
    assert proc.returncode == 0, proc.stderr[-2000:]
    report = json.loads(out.read_text(encoding="utf-8"))
    assert json.loads(proc.stdout or "{}").get("outputs"), "stdout is JSON"
    return report


def _check_schema(report: dict) -> None:
    assert report["benchmark"] == "bench_1080p"
    assert report["params"] == {
        "seconds": 1.0, "width": 320, "height": 180, "fps": 10,
        "frames": 10, "xfade": 1,
        "preview": {"crf": 30, "preset": "veryfast"},
        "export": {"crf": 18, "preset": "medium"},
        "codec": "libx264 (software)", "pix_fmt": "yuv420p"}
    assert "ffmpeg" in report["hardware"] and "8." in report["hardware"]["ffmpeg"]
    assert len(report["commands"]) == 2
    for step in ("lavfi_generate", "preview", "storyboard", "export"):
        assert 0 < report["steps_s"][step] < 600, step
    for name in ("preview", "export"):
        facts = report["outputs"][name]
        assert facts["width"] == 320 and facts["height"] == 180
        assert facts["decodable"] is True
        assert facts["bytes"] > 1000
        assert facts["decoded_frames"] > 0
        assert facts["video_codec"] == "h264"
        assert facts["pix_fmt"] == "yuv420p"
        assert facts["has_audio"] is False
    # 10 authored frames minus the 1-frame xfade fold, at 10 fps.
    # decoded_frames is exact (no rounding): the native crossfade must fold.
    assert report["outputs"]["export"]["decoded_frames"] == 9
    assert report["outputs"]["preview"]["decoded_frames"] == 9
    assert abs(float(report["outputs"]["export"]["duration_s"]) - 0.9) < 0.15
    assert report["outputs"]["expected_export_s"] == 0.9
    assert 0 < report["peak_rss_mb"] < 8192
    assert report["rss_source"] in (
        "resource", "psapi", "k32", "tasklist-current")


def test_bench_1080p_small_subset_reproducible(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    first = _run(repo, tmp_path, "a")
    _check_schema(first)
    second = _run(repo, tmp_path, "b")
    _check_schema(second)
    for name in ("preview", "export"):
        assert (second["outputs"][name]["decoded_frames"]
                == first["outputs"][name]["decoded_frames"])
        assert (second["outputs"][name]["width"]
                == first["outputs"][name]["width"]
                == 320)
        assert abs(float(second["outputs"][name]["duration_s"])
                   - float(first["outputs"][name]["duration_s"])) < 0.05
