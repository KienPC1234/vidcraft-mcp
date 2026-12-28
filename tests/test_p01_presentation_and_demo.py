"""Phase P01 tests: flagship offline demo, legacy smoke demo, showcases, and doc links."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote

import numpy as np
from click.testing import CliRunner

from vidcraft import cli
from vidcraft.app.demo import generate_ambient_bed, run_flagship_demo, run_smoke_demo
from vidcraft.app.projects import open_project
from vidcraft.app.showcase import SHOWCASE_NAMES, run_showcase
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools import timeline as t_timeline
from vidcraft.media.audio_dsp import decode_mono
from vidcraft.render import qa
from vidcraft.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]


def _ffprobe_info(settings: Settings, path: Path) -> dict:
    proc = subprocess.run(
        [
            settings.ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,channels",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_p01_legacy_smoke_demo_cli_and_output(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    s = Settings(data_dir=ws)
    monkeypatch.setattr(cli, "SETTINGS", s)

    out_mp4 = tmp_path / "smoke.mp4"
    runner = CliRunner()
    res = runner.invoke(cli.main, ["demo", "--smoke", "--out", str(out_mp4)])
    assert res.exit_code == 0, res.output
    assert "project:" in res.output
    assert out_mp4.is_file() and out_mp4.stat().st_size > 1000

    info = _ffprobe_info(s, out_mp4)
    assert abs(float(info["format"]["duration"]) - 3.0) < 0.25
    v_streams = [st for st in info["streams"] if st.get("codec_type") == "video"]
    assert len(v_streams) == 1
    assert v_streams[0]["width"] == 1080 and v_streams[0]["height"] == 1920


def test_p01_flagship_demo_offline_reopen_and_edit(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    s = Settings(data_dir=ws)
    monkeypatch.setattr(cli, "SETTINGS", s)

    out_mp4 = tmp_path / "flagship.mp4"
    runner = CliRunner()
    res = runner.invoke(cli.main, ["demo", "--out", str(out_mp4)])
    assert res.exit_code == 0, res.output
    assert "project_id:" in res.output
    assert "contact_sheet:" in res.output
    assert "example_prompt:" in res.output
    assert out_mp4.is_file() and out_mp4.stat().st_size > 50_000

    sheet = out_mp4.with_name("flagship_contact_sheet.jpg")
    assert sheet.is_file() and sheet.stat().st_size > 5_000

    # Extract project_id from CLI output
    pid_line = next(line for line in res.output.splitlines() if line.startswith("project_id:"))
    project_id = pid_line.split(":", 1)[1].strip()

    # Validate ffprobe metadata, audio stream, non-clipping, and post-export QA
    info = _ffprobe_info(s, out_mp4)
    dur = float(info["format"]["duration"])
    assert 15.0 <= dur <= 20.0
    v_streams = [st for st in info["streams"] if st.get("codec_type") == "video"]
    a_streams = [st for st in info["streams"] if st.get("codec_type") == "audio"]
    assert len(v_streams) == 1 and v_streams[0]["width"] == 1080 and v_streams[0]["height"] == 1920
    assert len(a_streams) == 1 and int(a_streams[0]["channels"]) == 2

    samples, _sr = decode_mono(s, out_mp4, sr=16000)
    assert len(samples) > 0
    assert float(np.max(np.abs(samples))) < 0.98

    post = qa.post_export(s, out_mp4)
    assert post["ok"] is True, post

    # Reopen project, confirm all assets available, and edit title caption
    opened = open_project(s, project_id)
    assert opened["missing"] == []
    rev = int(opened["revision"])

    store = TrustStore(tmp_path / "trust.json")
    edit_ops = [
        {"op": "remove_clip", "clip_id": "cap_title"},
        {
            "op": "add_text",
            "track_id": "T1",
            "clip_id": "cap_title",
            "text": "My First VidCraft Video",
            "start_frame": 6,
            "duration_frames": 78,
            "style_id": "caption.lower_third",
            "lang": "en",
        },
    ]
    dry = t_timeline.timeline_patch_impl(
        s, store, PatchIn(project_id=project_id, base_revision=rev, ops=edit_ops, request_id="p01-edit", dry_run=True),
    )
    assert dry["ok"] is True and dry["revision"] == rev
    committed = t_timeline.timeline_patch_impl(
        s, store, PatchIn(project_id=project_id, base_revision=rev, ops=edit_ops, request_id="p01-edit", dry_run=False),
    )
    assert committed["ok"] is True and int(committed["revision"]) == rev + 1

    tl = t_timeline.timeline_get_impl(s, project_id, summary=False)
    t1 = next(t for t in tl["data"]["tracks"] if t["id"] == "T1")
    cap = next(c for c in t1["clips"] if c["id"] == "cap_title")
    assert cap["text"] == "My First VidCraft Video"


def test_p01_demo_audio_bed_no_clipping(tmp_path: Path) -> None:
    import soundfile as sf

    wav = generate_ambient_bed(tmp_path / "bed.wav", duration_sec=6.0, scene_cuts_sec=(0.0, 3.0))
    data, sr = sf.read(wav)
    assert sr == 48000
    assert data.shape[1] == 2
    assert float(np.max(np.abs(data))) < 0.9


def test_p01_showcases_reproducible_offline(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    out = tmp_path / "out"
    s = Settings(data_dir=ws)
    for name in SHOWCASE_NAMES:
        res = run_showcase(s, name, out_dir=out / name)
        mp4 = Path(res["output"])
        assert mp4.is_file() and mp4.stat().st_size > 10_000
        assert Path(res["contact_sheet"]).is_file()
        assert Path(res["preview_frame"]).is_file()
        info = _ffprobe_info(s, mp4)
        assert float(info["format"]["duration"]) >= 4.0
        if name == "audio_mixing_delivery":
            assert Path(res["handoff_zip"]).is_file()


def test_p01_documentation_internal_links_valid() -> None:
    targets = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "docs" / "README.md",
        REPO_ROOT / "docs" / "CREATOR_GUIDE.md",
        REPO_ROOT / "docs" / "DEVELOPER_GUIDE.md",
        REPO_ROOT / "docs" / "PROMPTS.md",
        REPO_ROOT / "docs" / "SHOWCASE.md",
        REPO_ROOT / "docs" / "TROUBLESHOOTING.md",
        REPO_ROOT / "docs" / "CAPABILITIES.md",
        REPO_ROOT / "docs" / "VIDCRAFT_PLAN.md",
        REPO_ROOT / "docs" / "VIDCRAFT_PROGRESS.md",
    ]
    link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
    broken: list[str] = []
    for doc in targets:
        assert doc.is_file(), f"missing doc: {doc}"
        text = doc.read_text(encoding="utf-8")
        for match in link_re.finditer(text):
            raw_target = match.group(1).strip()
            if (
                not raw_target
                or raw_target.startswith(("http://", "https://", "mailto:", "#"))
            ):
                continue
            rel_path = unquote(raw_target.split("#", 1)[0])
            if not rel_path:
                continue
            resolved = (doc.parent / rel_path).resolve()
            if not resolved.exists():
                broken.append(f"{doc.relative_to(REPO_ROOT)} -> {raw_target}")
    assert broken == [], f"Broken relative links found: {broken}"


def test_p01_smoke_function_directly(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path / "ws")
    smoke = run_smoke_demo(s, out=tmp_path / "s.mp4")
    assert Path(smoke["output"]).is_file()
    # The flagship render is exercised end-to-end (with reopen/edit/QA) by
    # test_p01_flagship_demo_offline_reopen_and_edit above; avoid encoding an
    # identical flagship MP4 a second time in the same test module.
    assert callable(run_flagship_demo)
