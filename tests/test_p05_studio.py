"""Phase P05 tests: loopback Studio API, security, streaming, comments, approval/export."""
from __future__ import annotations

import ast
import contextlib
import http.client
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlencode

import numpy as np
import pytest
from click.testing import CliRunner
from PIL import Image

import vidcraft
from vidcraft.app.assets import ingest_local
from vidcraft.app.director_revision import CreativeReviewIn, load_creative_reviews
from vidcraft.app.projects import create_project
from vidcraft.cli import main as cli_main
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Clip
from vidcraft.mcp.contracts import DirectorIn
from vidcraft.mcp.tools.director import director_impl
from vidcraft.settings import Settings
from vidcraft.storage import jobs as jobs_mod
from vidcraft.storage.store import load_project, save_revision
from vidcraft.studio.server import StudioServer

REPO_ROOT = Path(__file__).resolve().parents[1]
TOKEN = "studio-test-token"


def _settings(tmp_path: Path) -> Settings:
    ws = (tmp_path / "ws").resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _png(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _wav(path: Path, *, seconds: float = 0.6, sr: int = 8000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(seconds * sr)
    t = np.arange(n, dtype=np.float64) / sr
    tone = 0.3 * np.sin(2 * np.pi * 440.0 * t)
    pcm = np.clip(np.round(tone * 32767), -32768, 32767).astype(np.int16)
    stereo = np.column_stack([pcm, pcm]).reshape(-1)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return path


@contextlib.contextmanager
def _studio(settings: Settings, *, token: str = TOKEN) -> Iterator[StudioServer]:
    server = StudioServer(settings, token=token).start()
    try:
        yield server
    finally:
        server.stop()


def _request(
    server: StudioServer,
    method: str,
    path: str,
    *,
    token: str | None = TOKEN,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | bytes | None = None,
    query_token: bool = False,
) -> tuple[int, dict[str, str], bytes]:
    hdrs = dict(headers or {})
    if token is not None:
        hdrs["X-VidCraft-Token"] = token
    payload: bytes | None = None
    if isinstance(body, dict):
        payload = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    elif isinstance(body, bytes):
        payload = body
    if query_token:
        sep = "&" if "?" in path else "?"
        path = f"{path}{sep}{urlencode({'token': token or ''})}"
    conn = http.client.HTTPConnection("127.0.0.1", server.bound_port, timeout=30)
    try:
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        headers_out = {key: value for key, value in resp.getheaders()}
        return resp.status, headers_out, data
    finally:
        conn.close()


def _json(data: bytes) -> dict[str, Any]:
    return json.loads(data.decode("utf-8"))


def _small_project(
    s: Settings,
    tmp_path: Path,
    *,
    name: str = "Studio",
    add_audio: bool = False,
    duration_frames: int = 30,
) -> tuple[str, dict[str, str], TrustStore]:
    p = create_project(s, name, "short_vertical")
    p.canvas.width, p.canvas.height = 180, 320
    p.revision += 1
    save_revision(s, p)
    pid = p.project_id
    img = ingest_local(s, pid, _png(tmp_path / "src" / "clip.png", (180, 320), (40, 110, 200)))
    ids = {"image": img["asset_id"]}
    p = load_project(s, pid)
    p.tracks[0].clips.append(Clip(
        id="base_clip", asset_id=img["asset_id"], track_id="V1",
        start_frame=0, duration_frames=duration_frames, src_out=duration_frames,
    ))
    if add_audio:
        aud = ingest_local(s, pid, _wav(tmp_path / "src" / "tone.wav"))
        ids["audio"] = aud["asset_id"]
        p.tracks[1].clips.append(Clip(
            id="audio_clip", asset_id=aud["asset_id"], track_id="A1",
            start_frame=0, duration_frames=duration_frames, src_out=duration_frames,
        ))
    p.revision += 1
    save_revision(s, p)
    return pid, ids, TrustStore(tmp_path / "trust.json")


# ---------------- security / auth ----------------


def test_p05_loopback_only_auth_rejection_and_path_traversal(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with pytest.raises(ValueError):
        StudioServer(s, host="0.0.0.0")

    pid, _ids, _trust = _small_project(s, tmp_path)
    with _studio(s) as server:
        # /health is public; static shell is public but data routes need token.
        status, _headers, body = _request(server, "GET", "/health", token=None)
        assert status == 200 and _json(body)["service"] == "vidcraft-studio"
        status, _headers, body = _request(server, "GET", "/")
        assert status == 200 and b"VidCraft Studio" in body
        assert b"<video" in body

        for path in ("/api/projects", f"/api/project?project_id={pid}",
                     f"/api/timeline?project_id={pid}"):
            status, _headers, body = _request(server, "GET", path, token=None)
            assert status == 401, path
            assert _json(body)["error"]["code"] == "UNAUTHORIZED"
            status, _headers, body = _request(server, "GET", path, token="wrong-token")
            assert status == 401, path

        # Query token works for media-style routes; header token works generally.
        status, _headers, body = _request(server, "GET", "/api/projects",
                                          token=TOKEN, query_token=True)
        assert status == 200 and _json(body)["projects"]
        status, _headers, _body = _request(
            server, "GET", "/api/projects", token=None,
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert status == 200

        # Static traversal and unknown asset attempts are denied.
        for bad in ("/assets/../server.py", "/assets/%2e%2e/server.py",
                    "/assets/..%2Fserver.py", "/../../etc/passwd"):
            status, _headers, body = _request(server, "GET", bad)
            assert status in (403, 404), (bad, status, body[:120])
            assert b"StudioServer" not in body
        status, _headers, _body = _request(
            server, "GET", "/api/project?project_id=../../etc/passwd",
        )
        assert status in (400, 403)
        status, _headers, _body = _request(
            server, "GET",
            f"/api/media/stream?project_id={pid}&kind=source&asset_id=../../etc/passwd",
        )
        assert status in (400, 403, 404)
        status, _headers, _body = _request(
            server, "GET",
            f"/api/media/stream?project_id={pid}&kind=../etc&asset_id=x",
        )
        assert status in (400, 403)
        # Unknown query parameter is rejected (strict parser).
        status, _headers, _body = _request(
            server, "GET", f"/api/timeline?project_id={pid}&evil=1",
        )
        assert status == 400
        # POST requires auth too.
        status, _headers, _body = _request(
            server, "POST", "/api/approval", token=None,
            body={"project_id": pid, "decision": "approved"},
        )
        assert status == 401


# ---------------- projects, timeline, preview frames, range, waveform ----------------


def test_p05_projects_timeline_frame_stream_range_and_waveform(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    pid, ids, _trust = _small_project(s, tmp_path, add_audio=True)
    p = load_project(s, pid)
    rev = p.revision
    # Fake preview artifact (range semantics operate on bytes; codec not needed).
    artifact = s.project_dir(pid) / "renders" / f"preview_r{rev}.mp4"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    data_bytes = bytes(range(256)) * 16  # 4096 bytes
    artifact.write_bytes(data_bytes)

    with _studio(s) as server:
        status, _headers, body = _request(server, "GET", "/api/projects")
        assert status == 200
        projects = _json(body)["projects"]
        assert any(row["project_id"] == pid for row in projects)

        status, _headers, body = _request(server, "GET", f"/api/project?project_id={pid}")
        assert status == 200
        overview = _json(body)
        assert overview["project"]["revision"] == rev
        assert {a["asset_id"] for a in overview["assets"]} >= {ids["image"], ids["audio"]}
        assert overview["project"]["duration_frames"] == 30

        status, _headers, body = _request(server, "GET", f"/api/timeline?project_id={pid}")
        assert status == 200
        timeline = _json(body)
        assert timeline["revision"] == rev
        assert timeline["duration_frames"] == 30
        track_ids = {t["id"] for t in timeline["tracks"]}
        assert {"V1", "A1", "T1"} <= track_ids
        assert any(c["clip_id"] == "base_clip" for c in timeline["clips"])
        assert any(c["track_type"] == "audio" for c in timeline["clips"])

        # Bounded PNG frame render.
        status, headers, body = _request(
            server, "GET",
            f"/api/frame?project_id={pid}&revision={rev}&frame=5&quality=draft",
            query_token=True,
        )
        assert status == 200
        assert body.startswith(b"\x89PNG\r\n\x1a\n")
        assert headers.get("Content-Type") == "image/png"
        assert headers.get("X-VidCraft-Frame") == "5"
        assert len(body) < 32 * 1024 * 1024

        # Full stream.
        base = f"/api/media/stream?project_id={pid}&revision={rev}&kind=preview"
        status, headers, body = _request(server, "GET", base)
        assert status == 200
        assert headers.get("Accept-Ranges") == "bytes"
        assert headers.get("Content-Type") == "video/mp4"
        assert headers.get("Content-Length") == "4096"
        assert body == data_bytes

        # Byte range request -> 206 with exact slice + Content-Range.
        status, headers, body = _request(
            server, "GET", base, headers={"Range": "bytes=10-19"},
        )
        assert status == 206
        assert headers.get("Content-Range") == "bytes 10-19/4096"
        assert headers.get("Content-Length") == "10"
        assert body == data_bytes[10:20]

        # Open-ended and suffix ranges.
        status, headers, body = _request(
            server, "GET", base, headers={"Range": "bytes=4090-"},
        )
        assert status == 206 and body == data_bytes[4090:]
        status, headers, body = _request(
            server, "GET", base, headers={"Range": "bytes=-8"},
        )
        assert status == 206 and body == data_bytes[-8:]
        assert headers.get("Content-Range") == "bytes 4088-4095/4096"

        # Invalid/unsatisfiable range -> 416 with Content-Range.
        status, headers, body = _request(
            server, "GET", base, headers={"Range": "bytes=9999-"},
        )
        assert status == 416
        assert headers.get("Content-Range") == "bytes */4096"
        assert _json(body)["ok"] is False

        # Waveform peaks from the ingested WAV source.
        status, _headers, body = _request(
            server, "GET",
            f"/api/waveform?project_id={pid}&kind=source&asset_id={ids['audio']}",
        )
        assert status == 200
        wave_data = _json(body)
        assert wave_data["available"] is True
        assert wave_data["peaks"] and max(wave_data["peaks"]) <= 1.0
        assert wave_data["duration_sec"] > 0.2

        # Missing export artifact returns empty waveform state, not an error.
        status, _headers, body = _request(
            server, "GET", f"/api/waveform?project_id={pid}&kind=export",
        )
        assert status == 200 and _json(body)["available"] is False


# ---------------- jobs progress + cancel ----------------


def test_p05_job_progress_and_cancel(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    pid, _ids, _trust = _small_project(s, tmp_path)
    p = load_project(s, pid)
    started = threading.Event()

    def _work(ctx: Any) -> dict[str, Any]:
        started.set()
        for i in range(200):
            ctx.check()
            ctx.progress("encoding", i, 200)
            time.sleep(0.02)
        return {"artifact": "never"}

    rec = jobs_mod.submit(
        s, pid, "render.test", p.revision, "studio-job-key", 5.0, _work,
    )
    job_id = str(rec["job_id"])
    assert started.wait(timeout=5.0)
    try:
        with _studio(s) as server:
            status, _headers, body = _request(server, "GET", f"/api/jobs?project_id={pid}")
            assert status == 200
            listed = _json(body)["jobs"]
            row = next(item for item in listed if item["job_id"] == job_id)
            assert row["status"] in ("queued", "running")
            assert row["progress"]["total"] == 200

            status, _headers, body = _request(
                server, "GET", f"/api/jobs/{job_id}?project_id={pid}",
            )
            assert status == 200 and _json(body)["job"]["job_id"] == job_id

            status, _headers, body = _request(
                server, "POST", f"/api/jobs/{job_id}/cancel?project_id={pid}",
                body={},
            )
            assert status == 200
            cancel_payload = _json(body)
            assert cancel_payload["cancelled"] is True
            assert cancel_payload["status"] in ("cancelling", "cancelled")

            final = jobs_mod.wait_job(s, pid, job_id, wait_ms=5000)
            assert final["status"] == "cancelled"
            status, _headers, body = _request(
                server, "GET", f"/api/jobs/{job_id}?project_id={pid}",
            )
            assert status == 200
            assert _json(body)["job"]["status"] == "cancelled"
    finally:
        # Ensure no dangling worker if an assertion failed early.
        jobs_mod.cancel_job(s, pid, job_id)
        jobs_mod.wait_job(s, pid, job_id, wait_ms=3000)


# ---------------- comments round-trip to review storage/MCP ----------------


def test_p05_frame_comments_roundtrip_to_review_storage_and_mcp(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    pid, _ids, trust = _small_project(s, tmp_path)
    p = load_project(s, pid)
    rev = p.revision
    with _studio(s) as server:
        status, _headers, body = _request(
            server, "POST", "/api/comments",
            body={
                "project_id": pid, "revision": rev, "frame": 7,
                "timestamp_ms": 233, "text": "Sửa tiêu đề tại khung này",
                "author": "Creator", "verdict": "revise",
            },
        )
        assert status == 200, body
        comment = _json(body)["comment"]
        assert comment["frame"] == 7 and comment["revision"] == rev
        assert comment["text"] == "Sửa tiêu đề tại khung này"
        assert comment["reviewer"] == "Creator"
        assert comment["verdict"] == "revise"
        assert comment["timestamp_ms"] == 233

        # Readable by existing director_revision review storage.
        entries = load_creative_reviews(s, pid, revision=rev)
        assert len(entries) == 1
        entry = entries[0]
        assert entry["frame"] == 7 and entry["timestamp_ms"] == 233
        assert entry["notes"] == "Sửa tiêu đề tại khung này"
        assert entry["comment_id"] == comment["comment_id"]
        review_only = {k: entry[k] for k in CreativeReviewIn.model_fields if k in entry}
        assert CreativeReviewIn.model_validate(review_only).frame == 7

        # Existing MCP director attach_creative_review entry is readable in Studio.
        mcp_res = director_impl(
            s,
            DirectorIn(
                action="attach_creative_review", project_id=pid,
                revision=rev,
                creative_review={
                    "reviewer": "Agent reviewer", "verdict": "comment",
                    "notes": "MCP review note", "frame": 11,
                    "frame_refs": ["frame:11"],
                },
            ),
            trust_store=trust,
        )
        assert mcp_res["ok"], mcp_res
        status, _headers, body = _request(
            server, "GET", f"/api/comments?project_id={pid}&revision={rev}",
        )
        comments = _json(body)["comments"]
        assert len(comments) == 2
        assert any(c["text"] == "MCP review note" and c["frame"] == 11 for c in comments)

        # Comments persist per revision (historical revision accepted).
        proj = load_project(s, pid)
        proj.markers.append({"frame": 1, "label": "second", "lang": "en"})
        proj.revision += 1
        save_revision(s, proj)
        new_rev = proj.revision
        status, _headers, body = _request(
            server, "POST", "/api/comments",
            body={
                "project_id": pid, "revision": rev, "frame": 3,
                "text": "Historical note", "author": "Creator",
            },
        )
        assert status == 200
        old_entries = load_creative_reviews(s, pid, revision=rev)
        new_entries = load_creative_reviews(s, pid, revision=new_rev)
        assert any(e["notes"] == "Historical note" and e["revision"] == rev for e in old_entries)
        assert new_entries == []
        status, _headers, body = _request(
            server, "GET", f"/api/comments?project_id={pid}&revision={new_rev}",
        )
        assert _json(body)["comments"] == []


# ---------------- revisions/history/diff/frame ----------------


def test_p05_revisions_history_diff_and_frontend_contract(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    pid, ids, _trust = _small_project(s, tmp_path)
    p = load_project(s, pid)
    rev_before = p.revision
    p.tracks[0].clips.append(Clip(
        id="second_clip", asset_id=ids["image"], track_id="V1",
        start_frame=30, duration_frames=15, src_out=15,
    ))
    p.revision += 1
    save_revision(s, p)
    rev_after = p.revision

    with _studio(s) as server:
        status, _headers, body = _request(server, "GET", f"/api/revisions?project_id={pid}")
        assert status == 200
        revs = _json(body)
        assert revs["current_revision"] == rev_after
        numbers = [row["revision"] for row in revs["revisions"]]
        assert rev_before in numbers and rev_after in numbers

        status, _headers, body = _request(
            server, "GET",
            f"/api/revisions/diff?project_id={pid}&from={rev_before}&to={rev_after}",
        )
        assert status == 200
        diff = _json(body)["diff"]
        assert diff["from_revision"] == rev_before and diff["to_revision"] == rev_after
        assert diff["summary"]["clips_added"] == 1
        assert diff["duration_delta_frames"] == 15
        assert diff["clips_added"][0]["id"] == "second_clip"

        # Historical timeline summary is revision-pinned.
        status, _headers, body = _request(
            server, "GET", f"/api/timeline?project_id={pid}&revision={rev_before}",
        )
        assert status == 200
        old_tl = _json(body)
        assert old_tl["duration_frames"] == 30 and old_tl["is_current"] is False
        status, _headers, body = _request(
            server, "GET", f"/api/timeline?project_id={pid}&revision={rev_after}",
        )
        assert status == 200
        assert _json(body)["duration_frames"] == 45

        # Frontend contract: required controls/states/shortcuts are present.
        status, headers, html = _request(server, "GET", "/")
        assert status == 200
        assert "Content-Security-Policy" in headers
        text = html.decode("utf-8")
        for marker in (
            'id="player"', 'id="play-pause-btn"', 'id="prev-frame-btn"',
            'id="next-frame-btn"', 'id="seek-slider"', 'id="timeline"',
            'id="waveform"', 'id="asset-list"', 'id="jobs-list"',
            'id="compare-toggle"', 'id="comment-form"', 'id="approve-btn"',
            'id="export-profile"', 'id="loading-bar"', 'id="error-banner"',
            "empty-state", "Keyboard shortcuts", "aria-label",
        ):
            assert marker in text, marker
        status, _headers, js = _request(server, "GET", "/assets/app.js")
        assert status == 200
        js_text = js.decode("utf-8")
        for marker in (
            "function togglePlay", "function stepFrame", "function renderTimeline",
            "function loadWaveform", "function renderComments",
            "decideApproval", "refreshJobs", '"/api/export"', "aria-busy",
            'case "ArrowLeft":', 'case " ":', "empty-state",
        ):
            assert marker in js_text, marker
        status, _headers, css = _request(server, "GET", "/assets/styles.css")
        assert status == 200
        css_text = css.decode("utf-8")
        assert ":focus-visible" in css_text and "@media" in css_text
        assert "--bg:" in css_text


# ---------------- approval + export profiles + export + preview job ----------------


def test_p05_approval_export_profiles_export_and_preview_job(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    pid, _ids, _trust = _small_project(s, tmp_path, duration_frames=15)
    project = load_project(s, pid)
    rev = project.revision
    with _studio(s) as server:
        status, _headers, body = _request(server, "GET", "/api/export/profiles")
        assert status == 200
        profiles = _json(body)["profiles"]
        ids = {p["id"] for p in profiles}
        assert {"standard", "tiktok", "shorts", "reels", "1080p", "4k"} <= ids

        # Export before approval is blocked with a typed conflict envelope.
        status, _headers, body = _request(
            server, "POST", "/api/export",
            body={"project_id": pid, "revision": rev, "profile": "standard",
                  "strict_qa": False, "wait_ms": 0},
        )
        assert status == 409
        err_body = _json(body)
        assert err_body["ok"] is False and err_body["error"]["code"] == "CONFLICT"
        assert "approved" in err_body["error"]["message"].lower()

        # Approval workflow binds revision + reviewer.
        status, _headers, body = _request(
            server, "POST", "/api/approval",
            body={"project_id": pid, "revision": rev, "decision": "approved",
                  "reviewer": "Creator", "notes": "Looks good"},
        )
        assert status == 200 and _json(body)["approved"] is True
        status, _headers, body = _request(
            server, "GET", f"/api/approval?project_id={pid}&revision={rev}",
        )
        approval = _json(body)
        assert approval["approved"] is True
        assert approval["approval"]["reviewer"] == "Creator"
        assert approval["approval"]["notes"] == "Looks good"

        # Unknown profile is rejected.
        status, _headers, body = _request(
            server, "POST", "/api/export",
            body={"project_id": pid, "revision": rev, "profile": "8k"},
        )
        assert status == 400
        assert _json(body)["error"]["code"] == "SCHEMA"

        # Real export via the selected profile (small canvas for fast offline render).
        status, _headers, body = _request(
            server, "POST", "/api/export",
            body={"project_id": pid, "revision": rev, "profile": "tiktok",
                  "strict_qa": False, "wait_ms": 0, "subtitles": False},
        )
        assert status == 200, body
        export_payload = _json(body)
        assert export_payload["profile"] == "tiktok"
        assert export_payload["delivery"] == {"resolution": "1080p", "fps": "30"}
        job = export_payload["job"]
        job_id = job.get("job_id")
        if job.get("status") in ("queued", "running") and job_id:
            job = jobs_mod.wait_job(s, pid, str(job_id), wait_ms=30_000)
        assert job["status"] == "completed", job
        art = Path((job.get("artifacts") or {}).get("export") or "")
        assert art.is_file() and art.stat().st_size > 1000
        # Export artifact is streamable through the bounded stream route.
        status, headers, body = _request(
            server, "GET",
            f"/api/media/stream?project_id={pid}&revision={rev}&kind=export",
        )
        assert status == 200 and headers.get("Content-Type") == "video/mp4"
        assert body[:4] and int(headers.get("Content-Length", "0")) > 1000

        # Preview render route queues a real job and completes.
        status, _headers, body = _request(
            server, "POST", "/api/render/preview",
            body={"project_id": pid, "revision": rev, "wait_ms": 0},
        )
        assert status == 200, body
        preview_job = _json(body)["job"]
        pj_id = preview_job.get("job_id")
        if preview_job.get("status") in ("queued", "running") and pj_id:
            preview_job = jobs_mod.wait_job(s, pid, str(pj_id), wait_ms=30_000)
        assert preview_job["status"] == "completed", preview_job
        assert (s.project_dir(pid) / "renders" / f"preview_r{rev}.mp4").is_file()


# ---------------- isolation + CLI + Playwright skip ----------------


def test_p05_mcp_zero_import_isolation_from_studio() -> None:
    mcp_dir = Path(vidcraft.__file__).resolve().parent / "mcp"
    for py_file in sorted(mcp_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("vidcraft.studio"), (py_file, alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not module.startswith("vidcraft.studio"), (py_file, module)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    for import_stmt in ("import vidcraft.mcp.server", "import vidcraft.cli"):
        proc = subprocess.run(
            [
                sys.executable, "-c",
                f"{import_stmt}; import sys; "
                "assert 'vidcraft.studio' not in sys.modules, "
                "[m for m in sys.modules if m.startswith('vidcraft.studio')]",
            ],
            cwd=REPO_ROOT, env=env, capture_output=True, text=True,
            timeout=60, shell=False,
        )
        assert proc.returncode == 0, (import_stmt, proc.stderr[-1000:])


def test_p05_cli_studio_entrypoint_present() -> None:
    runner = CliRunner()
    res = runner.invoke(cli_main, ["studio", "--help"])
    assert res.exit_code == 0, res.output
    assert "--port" in res.output and "--no-open" in res.output


def test_p05_playwright_browser_ui_optional(tmp_path: Path) -> None:
    if importlib.util.find_spec("playwright") is None:
        pytest.skip(
            "Playwright Python package is not installed in this offline "
            "environment; browser UI test skipped (not run)."
        )
    chromium = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

        with sync_playwright() as pw:
            executable = pw.chromium.executable_path
            if not executable or not Path(executable).is_file():
                if chromium is None:
                    pytest.skip(
                        "Playwright package present but managed Chromium binary "
                        "is not installed offline; browser test skipped (not run)."
                    )
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Playwright/Chromium unavailable offline ({exc}); browser test skipped (not run).")

    # Minimal real browser smoke if Playwright + Chromium are available.
    s = _settings(tmp_path)
    pid, _ids, _trust = _small_project(s, tmp_path)
    proj = load_project(s, pid)
    proj.markers.append({"frame": 2, "label": "browser revision", "lang": "en"})
    proj.revision += 1
    save_revision(s, proj)
    with _studio(s) as server:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(server.launch_url, wait_until="domcontentloaded")
                page.wait_for_selector("#timeline", state="visible", timeout=15000)
                page.wait_for_selector("#frame-image", state="visible", timeout=15000)
                page.wait_for_selector("#timeline .track-row", state="visible", timeout=15000)
                assert page.locator("#timeline .track-row").count() >= 1
                # Playback controls + frame stepping.
                page.click("#next-frame-btn")
                page.wait_for_selector("#frame-readout:has-text('frame 1')", timeout=10000)
                page.click("#prev-frame-btn")
                page.wait_for_selector("#frame-readout:has-text('frame 0')", timeout=10000)
                page.click("#play-pause-btn")  # frame fallback path stays stable
                # Frame-pinned comment creation.
                page.fill("#comment-text", "Playwright frame note")
                page.click("#comment-form button[type='submit']")
                page.wait_for_selector("#comment-list .list-item", timeout=10000)
                assert "Playwright frame note" in page.locator("#comment-list").inner_text()
                assert "Pinned to frame 0" in page.locator("#comment-frame-hint").inner_text()
                # Revision comparison toggle + before/after frames.
                page.check("#compare-toggle")
                page.wait_for_selector("#compare-strip", state="visible", timeout=10000)
                assert page.locator("#compare-from option").count() >= 2
                # Live render job progress panel.
                page.click("#render-preview-btn")
                page.wait_for_selector("#jobs-list .list-item", timeout=15000)
                assert page.locator("#jobs-list [role='progressbar']").count() >= 1
                # Approval workflow.
                page.click("#approve-btn")
                page.wait_for_selector("#approval-status.approved", timeout=10000)
                assert page.locator("#export-btn").is_enabled()
            finally:
                browser.close()
