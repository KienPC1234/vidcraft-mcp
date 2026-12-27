"""Phase P11: cross-platform hardening, failure injection, install smoke, and doc audit."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import wave
from pathlib import Path
from urllib.parse import unquote

import pytest
from click.testing import CliRunner
from PIL import Image

import vidcraft.cli as cli_mod
from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.projects import create_project, open_project
from vidcraft.app.service import (
    import_package,
    ingest_local,
    missing_media_report,
    package_project,
    project_health,
    relink_project,
    validate_package,
    validate_project_portable,
)
from vidcraft.config import diagnostics
from vidcraft.domain.errors import DomainError
from vidcraft.settings import Settings
from vidcraft.storage import jobs as J
from vidcraft.storage.store import load_project, read_manifest, save_revision
from vidcraft.timeline.transaction import apply_ops

REPO_ROOT = Path(__file__).resolve().parents[1]


def _isolated_env(tmp_path: Path, monkeypatch, workspace: Path) -> None:
    cfg = tmp_path / "xdg_cfg"
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("VIDCRAFT_WORKSPACE", str(workspace))
    monkeypatch.delenv("VIDCRAFT_DATA", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")


def test_p11_unicode_and_space_workspace_roundtrip(tmp_path: Path) -> None:
    ws = tmp_path / "Không gian làm việc 2026"
    src_dir = tmp_path / "nguồn cảnh đẹp"
    src_dir.mkdir()
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    project = create_project(s, "Dự án tiếng Việt", profile="square_social", media_mode="copy")
    pid = project.project_id
    image = src_dir / "cảnh đẹp Đà Lạt.png"
    Image.new("RGB", (320, 180), (30, 120, 200)).save(image)
    ingested = ingest_local(s, pid, image)
    loaded = load_project(s, pid)
    nxt, _ = apply_ops(loaded, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": ingested["asset_id"],
         "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "text": "Xin chào Đà Lạt",
         "start_frame": 0, "duration_frames": 20, "lang": "vi"},
    ])
    nxt.revision = loaded.revision + 1
    save_revision(s, nxt)

    package = tmp_path / "gói bàn giao 2026.zip"
    packaged = package_project(s, pid, str(package))
    assert packaged["package_validation"]["valid"] is True
    assert validate_package(package)["valid"] is True

    fresh_ws = tmp_path / "Bàn giao mới"
    s2 = Settings(data_dir=fresh_ws, allowed_roots=(tmp_path.resolve(),))
    imported = import_package(s2, package, project_id=pid)
    assert imported["imported"] is True
    opened = open_project(s2, pid)
    assert opened["missing"] == []
    assert opened["revision"] == nxt.revision
    reopened = load_project(s2, pid)
    text_clips = [c for t in reopened.tracks if t.type == "text" for c in t.clips]
    assert text_clips and text_clips[0].text == "Xin chào Đà Lạt"
    assert validate_project_portable(s2, pid)["valid"] is True


def test_p11_legacy_migration_preserves_unknown_manifest_keys(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    pid = "legacy_migrate"
    root = ws / pid
    (root / ".vidcraft").mkdir(parents=True)
    legacy_manifest = {
        "schema_version": 2,
        "project_id": pid,
        "name": "Legacy Migrate",
        "profile_id": "square_social",
        "legacy_wave13_field": {"keep": "yes"},
    }
    (root / ".vidcraft" / "project.json").write_text(
        json.dumps(legacy_manifest), encoding="utf-8")
    timeline = {
        "schema_version": "3.0",
        "project_id": pid,
        "revision": 2,
        "tracks": [{
            "id": "T1", "type": "text",
            "clips": [{
                "id": "txt_old", "asset_id": "", "track_id": "T1",
                "start_frame": 0, "duration_frames": 30, "text": "old",
            }],
        }],
    }
    (root / ".vidcraft" / "timeline.json").write_text(
        json.dumps(timeline), encoding="utf-8")
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    opened = open_project(s, pid)
    assert opened["revision"] == 2
    loaded = load_project(s, pid)
    nxt, _ = apply_ops(loaded, [{"op": "add_marker", "frame": 3, "label": "migrated"}])
    nxt.revision = loaded.revision + 1
    save_revision(s, nxt)
    manifest = read_manifest(s, pid)
    assert manifest["legacy_wave13_field"] == {"keep": "yes"}
    assert manifest["current_revision"] == 3
    assert "variants" not in manifest and "snapshots" not in manifest
    assert load_project(s, pid).schema_version == "3.1"


def test_p11_failure_injection_missing_media_and_dependencies(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    src = tmp_path / "src"
    src.mkdir()
    image = src / "clip.png"
    Image.new("RGB", (128, 128), (200, 40, 40)).save(image)
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    project = create_project(s, "Missing media", profile="square_social", media_mode="copy")
    pid = project.project_id
    ingested = ingest_local(s, pid, image)
    loaded = load_project(s, pid)
    nxt, _ = apply_ops(loaded, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": ingested["asset_id"],
         "duration_frames": 30},
    ])
    nxt.revision = loaded.revision + 1
    save_revision(s, nxt)
    asset_meta = get_assets_manifest(s, pid)[ingested["asset_id"]]
    copied = s.project_dir(pid) / asset_meta["rel"]
    assert copied.is_file()
    saved_bytes = copied.read_bytes()
    copied.unlink()

    missing = missing_media_report(s, pid)
    assert missing["status"] == "missing_media"
    assert missing["missing"][0]["asset_id"] == ingested["asset_id"]
    assert missing["missing"][0]["media_mode"] == "copy"
    portable = validate_project_portable(s, pid)
    assert portable["valid"] is False
    assert any(err["code"] == "MISSING_COPY_ASSET" for err in portable["errors"])
    health = project_health(s, pid)
    assert health["status"] == "issues"
    assert health["missing_media"][0]["asset_id"] == ingested["asset_id"]

    moved = tmp_path / "moved"
    moved.mkdir()
    (moved / image.name).write_bytes(saved_bytes)
    relinked = relink_project(s, pid, [str(moved)])
    assert relinked["relinked"] == [ingested["asset_id"]]
    assert relinked["still_missing"] == []
    assert validate_project_portable(s, pid)["valid"] is True

    # Dependency failure injection: missing ffmpeg/ffprobe reported cleanly.
    bad = Settings(
        data_dir=ws,
        ffmpeg_bin="definitely_missing_ffmpeg_bin",
        ffprobe_bin="definitely_missing_ffprobe_bin",
        allowed_roots=(tmp_path.resolve(),),
    )
    env = diagnostics.inspect_environment(
        bad, create_workspace_probe=False, include_codevideo=False)
    assert env["ok"] is False
    codes = {issue["code"] for issue in env["issues"]}
    assert "FFMPEG_MISSING" in codes
    assert "FFPROBE_MISSING" in codes
    wav = tmp_path / "tone.wav"
    with wave.open(str(wav), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\x00\x00" * 800)
    with pytest.raises(DomainError) as exc_info:
        ingest_local(bad, pid, wav, strict_probe=True)
    assert exc_info.value.payload["code"] == "MEDIA"
    assert exc_info.value.payload["details"].get("probe_error_code") == "FFPROBE_MISSING"


def test_p11_long_running_job_cancel_and_recovery_semantics(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    pid = "job_semantics"
    manager = J._Manager()
    started = threading.Event()
    aborted: list[str] = []

    def _long_job(ctx: J.JobContext) -> dict:
        ctx.on_abort(lambda: aborted.append("cleaned"))
        started.set()
        while True:
            ctx.check()
            ctx.progress("working", 1, 10)
            time.sleep(0.01)

    submitted = manager.submit(
        s, pid, "render.test", 1, "cancel-key", 5.0, _long_job)
    assert submitted["status"] in ("queued", "running")
    assert started.wait(timeout=5.0)
    cancel = manager.cancel(s, pid, submitted["job_id"])
    assert cancel["cancelled"] is True
    done = manager.wait(s, pid, submitted["job_id"], wait_ms=5000)
    assert done["status"] == "cancelled"
    assert done["recoverable"] is True
    assert done["error"]["code"] == "CANCELLED"
    assert aborted == ["cleaned"]
    assert done["artifacts"] == {}

    # Simulated restart with a persisted running/queued record.
    jobs_path = s.project_dir(pid) / "meta" / "jobs.json"
    jobs_path.parent.mkdir(parents=True, exist_ok=True)
    jobs_path.write_text(json.dumps({
        "job_oldrun": {
            "job_id": "job_oldrun", "type": "render.export", "project_id": pid,
            "revision": 2, "status": "running", "seq": 3, "recoverable": False,
            "progress": {"stage": "segments", "done": 1, "total": 4},
            "estimate_sec": 10.0, "poll_interval_ms": 2000,
            "artifacts": {}, "warnings": [], "error": None,
            "created_at": 1.0, "started_at": 1.0, "finished_at": None,
            "dedupe_key": "old-key",
        },
        "job_oldqueued": {
            "job_id": "job_oldqueued", "type": "render.preview", "project_id": pid,
            "revision": 2, "status": "queued", "seq": 1, "recoverable": False,
            "progress": {"stage": "queued", "done": 0, "total": 1},
            "estimate_sec": 10.0, "poll_interval_ms": 2000,
            "artifacts": {}, "warnings": [], "error": None,
            "created_at": 1.0, "started_at": None, "finished_at": None,
            "dedupe_key": "old-queued-key",
        },
    }), encoding="utf-8")
    fresh = J._Manager()
    for old_id in ("job_oldrun", "job_oldqueued"):
        recovered = fresh.get(s, pid, old_id)
        assert recovered["status"] == "interrupted"
        assert recovered["recoverable"] is True
        assert recovered["error"]["code"] == "INTERRUPTED"
    assert fresh.get(s, pid, "job_oldrun")["seq"] == 4
    # A resubmission with the same key is accepted after restart recovery.
    retry = fresh.submit(s, pid, "render.export", 2, "old-key", 1.0,
                         lambda _ctx: {"recovered": True})
    assert retry["job_id"] != "job_oldrun"
    retried = fresh.wait(s, pid, retry["job_id"], wait_ms=5000)
    assert retried["status"] == "completed"
    assert retried["artifacts"] == {"recovered": True}


def test_p11_cli_setup_doctor_demo_smoke(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "Dự án CLI 2026"
    _isolated_env(tmp_path, monkeypatch, ws)
    runner = CliRunner()
    setup_res = runner.invoke(cli_mod.main, [
        "setup", "--profile", "basic", "--non-interactive", "--dry-run", "--json",
        "--workspace", str(ws),
    ])
    assert setup_res.exit_code == 0, setup_res.output
    payload = json.loads(setup_res.output)
    assert payload["dry_run"] is True
    assert payload["apply"]["workspace_created"] is False
    assert not ws.exists()

    doctor_res = runner.invoke(cli_mod.main, ["doctor", "--json"])
    assert doctor_res.exit_code == 0, doctor_res.output
    doctor_payload = json.loads(doctor_res.output)
    assert doctor_payload["ok"] is True
    assert doctor_payload["overall_status"] in ("GREEN", "DEGRADED")

    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    monkeypatch.setattr(cli_mod, "SETTINGS", s)
    out_mp4 = tmp_path / "cli-smoke.mp4"
    demo_res = runner.invoke(cli_mod.main, ["demo", "--smoke", "--out", str(out_mp4)])
    assert demo_res.exit_code == 0, demo_res.output
    assert out_mp4.is_file() and out_mp4.stat().st_size > 1000


def test_p11_fresh_wheel_build_install_uninstall_smoke(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("uv is not installed; offline fresh-wheel smoke requires uv")
    dist = tmp_path / "dist"
    proc = subprocess.run(
        [uv, "build", "--wheel", "--offline", "--out-dir", str(dist)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=180, shell=False,
    )
    if proc.returncode != 0:
        pytest.skip(
            "offline wheel build unavailable in this environment "
            f"(missing cached build backend): {(proc.stderr or proc.stdout)[-300:]}")
    wheels = sorted(dist.glob("*.whl"))
    assert wheels, "uv build produced no wheel"
    wheel = wheels[0]
    import zipfile

    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        assert "vidcraft/app/variants.py" in names
        assert "vidcraft/resources/formats.yaml" in names
        formats_text = archive.read("vidcraft/resources/formats.yaml").decode("utf-8")
        assert "tiktok_vertical" in formats_text
        assert "youtube_shorts" in formats_text
        assert "instagram_reels" in formats_text
    venv = tmp_path / "fresh venv"
    proc = subprocess.run(
        [uv, "venv", "--offline", str(venv)],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=60, shell=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"uv venv --offline unavailable: {proc.stderr[-300:]}")
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    proc = subprocess.run(
        [uv, "pip", "install", "--offline", "--python", str(py), str(wheel)],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=180, shell=False,
    )
    if proc.returncode != 0:
        pytest.skip(
            "offline wheel install unavailable (dependency cache missing): "
            f"{(proc.stderr or proc.stdout)[-300:]}")
    smoke = subprocess.run(
        [str(py), "-c",
         "import vidcraft; from vidcraft.resources import packaged_yaml; "
         "p = packaged_yaml('formats.yaml'); assert p and 'tiktok_vertical' in p.read_text(encoding='utf-8'); "
         "print(vidcraft.__version__)"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=60, shell=False,
    )
    assert smoke.returncode == 0, smoke.stderr
    env = dict(os.environ)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "wheel_cfg")
    env["HOME"] = str(tmp_path / "wheel_home")
    env["VIDCRAFT_WORKSPACE"] = str(tmp_path / "wheel ws")
    env["NO_COLOR"] = "1"
    vidcraft_bin = venv / ("Scripts/vidcraft.exe" if os.name == "nt" else "bin/vidcraft")
    cli_smoke = subprocess.run(
        [str(vidcraft_bin), "setup", "--profile", "basic", "--non-interactive",
         "--dry-run", "--json", "--workspace", str(tmp_path / "wheel ws")],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60, shell=False,
    )
    assert cli_smoke.returncode == 0, cli_smoke.stderr
    assert json.loads(cli_smoke.stdout)["dry_run"] is True
    uninstall = subprocess.run(
        [uv, "pip", "uninstall", "--python", str(py), "vidcraft-mcp"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=60, shell=False,
    )
    assert uninstall.returncode == 0, uninstall.stderr
    after = subprocess.run(
        [str(py), "-c", "import vidcraft"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30, shell=False,
    )
    assert after.returncode != 0


def test_p11_documentation_links_and_release_docs() -> None:
    targets = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "docs" / "README.md",
        REPO_ROOT / "docs" / "STATUS.md",
        REPO_ROOT / "docs" / "RELEASE_NOTES.md",
        REPO_ROOT / "docs" / "MIGRATION_GUIDE.md",
        REPO_ROOT / "docs" / "ROLLBACK_GUIDE.md",
        REPO_ROOT / "docs" / "VIDCRAFT_PLAN.md",
        REPO_ROOT / "docs" / "VIDCRAFT_PROGRESS.md",
        REPO_ROOT / "docs" / "rfcs" / "README.md",
        REPO_ROOT / "docs" / "rfcs" / "RFC-0000-template.md",
    ]
    for path in targets:
        assert path.is_file(), f"missing required release doc: {path}"
    link_re = re.compile(r"!?\[[^\]]*\]\(([^\s)]+)\)")
    broken: list[str] = []
    for doc in targets:
        text = doc.read_text(encoding="utf-8")
        for match in link_re.finditer(text):
            href = match.group(1).strip()
            if not href or href.startswith(("http://", "https://", "mailto:", "#")):
                continue
            raw_path, _, fragment = href.partition("#")
            rel_path = unquote(raw_path)
            if not rel_path:
                continue
            resolved = (doc.parent / rel_path).resolve()
            if not resolved.exists():
                broken.append(f"{doc.relative_to(REPO_ROOT)} -> {href}")
                continue
            if fragment and resolved.suffix == ".md":
                headings = re.findall(
                    r"^#{1,6} (.+)$", resolved.read_text(encoding="utf-8"), re.M)
                slugs = {
                    re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
                    for title in headings
                }
                if fragment not in slugs:
                    broken.append(f"{doc.relative_to(REPO_ROOT)} -> {href} (anchor)")
    assert broken == [], f"Broken documentation links: {broken}"

    status = (REPO_ROOT / "docs" / "STATUS.md").read_text(encoding="utf-8")
    assert "NOT_VERIFIED" in status
    assert "Windows" in status and "macOS" in status
    release = (REPO_ROOT / "docs" / "RELEASE_NOTES.md").read_text(encoding="utf-8")
    assert "NOT_VERIFIED" in release
    assert "PARTIAL" in release


def test_p12_rfc_gate_docs_exist_and_stay_deferred() -> None:
    rfc_dir = REPO_ROOT / "docs" / "rfcs"
    readme = rfc_dir / "README.md"
    template = rfc_dir / "RFC-0000-template.md"
    assert readme.is_file() and template.is_file()
    readme_text = readme.read_text(encoding="utf-8")
    template_text = template.read_text(encoding="utf-8")
    assert "DEFERRED" in readme_text
    for required in (
        "user need", "evidence", "design", "maintenance cost",
        "performance budget", "acceptance criteria", "rollback",
    ):
        assert required.lower() in readme_text.lower()
    assert "Status**: `DEFERRED`" in template_text
    for heading in (
        "User need", "Evidence and demand", "Proposed design",
        "Maintenance cost", "Performance budget",
        "Acceptance criteria and test plan", "Rollback plan",
    ):
        assert heading in template_text
    # No ecosystem implementation was built in P12.
    assert not (REPO_ROOT / "src" / "vidcraft" / "marketplace").exists()
    assert not (REPO_ROOT / "src" / "vidcraft" / "plugin_sdk").exists()
