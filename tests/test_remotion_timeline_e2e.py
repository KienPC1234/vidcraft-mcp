"""Real end-to-end Remotion timeline test (no mocked worker).

Opt-in via ``VIDCRAFT_REMOTION_E2E=1`` and skipped cleanly when ffmpeg or
the operator-installed Remotion runtime/browser is absent. It builds a real
``.vcm`` package, exercises the exact-hash trust gate, mounts the composition
on a timeline, runs QA preflight, exports twice through the real background
job manager (cold Node/Remotion bundle + FFmpeg delivery), probes/pixel-checks
both MP4s, reopens the project from disk and restores retained source.

Run from the repository root with a configured Remotion runtime, e.g.::

    PYTHONPATH=$PWD/src \
    VIDCRAFT_REMOTION_RUNTIME=/path/to/integrations/remotion \
    VIDCRAFT_REMOTION_E2E=1 \
    python -m pytest -q tests/test_remotion_timeline_e2e.py -s
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import ingest_local
from vidcraft.app.execution import inspect_project_qa
from vidcraft.app.projects import create_project, list_profiles, open_project
from vidcraft.codevideo.authoring import restore_source
from vidcraft.codevideo.package import inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools import timeline as timeline_tool
from vidcraft.mcp.tools.render import render_export_impl
from vidcraft.remotion.service import (
    build_remotion_module,
    render_remotion_media,
    render_remotion_still,
)
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project

PROJECT_PROFILE = "square_social"
DURATION_FRAMES = 6
DEFAULT_BG = "#808080"
DEFAULT_LABEL = "Default"
INITIAL_BG = "#E53935"
INITIAL_LABEL = "Initial"
UPDATED_BG = "#1E88E5"
UPDATED_LABEL = "Edited"
EXPORT_TIMEOUT_SEC = 180.0


def _skip_reason() -> str:
    if os.environ.get("VIDCRAFT_REMOTION_E2E", "").strip() != "1":
        return "opt-in Remotion E2E: set VIDCRAFT_REMOTION_E2E=1"
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return "ffmpeg/ffprobe are not available on PATH"
    from vidcraft.remotion.probe import probe_remotion

    report = probe_remotion()
    if not report.get("configured"):
        missing = ", ".join(report.get("missing", [])) or "unknown prerequisite"
        return f"optional Remotion runtime not configured ({missing})"
    return ""


_SKIP_REASON = _skip_reason()
pytestmark = pytest.mark.skipif(bool(_SKIP_REASON), reason=_SKIP_REASON)


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _profile(name: str) -> dict:
    profiles = {item["id"]: item for item in list_profiles()}
    assert name in profiles, f"project profile {name!r} not found in formats.yaml"
    return profiles[name]


def _write_source(
    root: Path, *, width: int, height: int, fps_num: int, fps_den: int,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    config = {
        "format": "vidcraft.remotion.composition",
        "version": 1,
        "name": "Timeline E2E Composition",
        "composition": "TimelineE2E",
        "component": "TimelineE2EComposition",
        "entry": "Root.tsx",
        "component_entry": "Composition.tsx",
        "license": "LicenseRef-E2E",
        "alpha": False,
        "width": width,
        "height": height,
        "fps": {"num": fps_num, "den": fps_den},
        "duration_frames": DURATION_FRAMES,
        "default_props": {"background": DEFAULT_BG, "label": DEFAULT_LABEL},
        "props_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["background", "label"],
            "properties": {
                "background": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
                "label": {"type": "string", "minLength": 1, "maxLength": 30},
            },
        },
    }
    (root / "composition.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8",
    )
    (root / "Composition.tsx").write_text(
        "import React from 'react';\n"
        "import {AbsoluteFill} from 'remotion';\n"
        "type Props = {background: string; label: string};\n"
        "export const TimelineE2EComposition: React.FC<Props> = ({background, label}) => (\n"
        "  <AbsoluteFill style={{backgroundColor: background, alignItems: 'center', "
        "justifyContent: 'center', color: '#ffffff', fontSize: 64}}>\n"
        "    <div>{label}</div>\n"
        "  </AbsoluteFill>\n"
        ");\n",
        encoding="utf-8",
    )
    (root / "Root.tsx").write_text(
        "import React from 'react';\n"
        "import {Composition, registerRoot} from 'remotion';\n"
        "import {TimelineE2EComposition} from './Composition';\n"
        "const Root = () => (\n"
        f"  <Composition id='TimelineE2E' component={{TimelineE2EComposition}} "
        f"durationInFrames={{{DURATION_FRAMES}}} fps={{{fps_num}/{fps_den}}} "
        f"width={{{width}}} height={{{height}}} "
        f"defaultProps={{{{background: '{DEFAULT_BG}', label: '{DEFAULT_LABEL}'}}}} />\n"
        ");\n"
        "registerRoot(Root);\n",
        encoding="utf-8",
    )
    return root


def _patch(
    s: Settings, trust: TrustStore, pid: str, ops: list[dict], request_id: str,
) -> tuple[int, dict]:
    project = load_project(s, pid)
    before = project.revision
    result = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(
            project_id=pid, base_revision=before, ops=ops,
            request_id=request_id, dry_run=False,
        ),
    )
    assert result.get("ok"), f"timeline patch {request_id!r} failed: {result}"
    assert result["revision"] > before, (
        f"timeline patch {request_id!r} did not bump revision: {result}"
    )
    return result["revision"], result


def _qa_preflight(
    s: Settings, trust: TrustStore, pid: str, *, revision: int | None = None,
) -> tuple[dict, int]:
    out, rev = inspect_project_qa(
        s, trust, project_id=pid, revision=revision, commercial=False,
    )
    return out, rev


def _assert_preflight_ok(out: dict, revision: int, context: str) -> str:
    pre = out.get("preflight") or {}
    assert pre.get("ok") is True, (
        f"{context}: preflight blocked at revision {revision}: {pre.get('blocks')}"
    )
    blocks = [str(item) for item in pre.get("blocks") or []]
    for block in blocks:
        assert "VCM_UNTRUSTED" not in block, f"{context}: unexpected trust block: {block}"
        assert "NEEDS_EXTRA" not in block, f"{context}: unexpected browser/runtime block: {block}"
        assert "managed Chromium" not in block, (
            f"{context}: Remotion path demanded managed Chromium: {block}"
        )
    warns = [str(item) for item in pre.get("warns") or []]
    for warning in warns:
        assert "managed Chromium" not in warning, (
            f"{context}: Remotion path warned about managed Chromium: {warning}"
        )
    token = out.get("review_token")
    assert isinstance(token, str) and re.fullmatch(r"[0-9a-f]{64}", token), (
        f"{context}: review_token must be 64 lowercase hex, got {token!r}"
    )
    assert out.get("post_export") is None, f"{context}: unexpected post_export block"
    return token


def _wait_for_job(
    s: Settings, pid: str, job_id: str, *, timeout: float = EXPORT_TIMEOUT_SEC,
) -> dict:
    started = time.monotonic()
    deadline = started + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        rec = timeline_tool.job_get_impl(s, pid, job_id, wait_ms=2000)
        assert rec.get("ok"), f"job_get failed for {job_id}: {rec}"
        job = rec["data"]["job"]
        last = job
        if job["status"] == "completed":
            return job
        assert job["status"] in {"queued", "running"}, (
            f"export job {job_id} ended with status {job['status']}: {job}"
        )
    pytest.fail(
        f"export job {job_id} did not complete within {timeout:.0f}s; last={last}"
    )


def _run_job(
    s: Settings, trust: TrustStore, pid: str, *, review_token: str, label: str,
) -> tuple[dict, Path]:
    response = render_export_impl(
        s, trust, pid, review_token=review_token, commercial=False,
    )
    assert response.get("ok"), f"{label}: export submission failed: {response}"
    data = response.get("data") or {}
    assert data.get("job_id"), f"{label}: export response has no job_id: {response}"
    job = _wait_for_job(s, pid, str(data["job_id"]))
    assert job["status"] == "completed", f"{label}: job did not complete: {job}"
    artifacts = job.get("artifacts") or {}
    export_path = Path(str(artifacts.get("export") or ""))
    assert export_path.is_file() and export_path.stat().st_size > 0, (
        f"{label}: missing/empty export artifact: {artifacts.get('export')!r}"
    )
    assert artifacts.get("revision") == response.get("revision"), (
        f"{label}: artifact revision {artifacts.get('revision')} != response revision "
        f"{response.get('revision')}"
    )
    delivery_qa = artifacts.get("delivery_qa") or {}
    assert delivery_qa.get("ok") is True, (
        f"{label}: in-job delivery QA failed: {delivery_qa}"
    )
    return job, export_path


def _ffprobe_video(s: Settings, path: Path) -> tuple[dict, dict]:
    proc = subprocess.run(
        [s.ffprobe_bin, "-v", "error", "-show_format", "-show_streams",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, shell=False,
    )
    assert proc.returncode == 0, (
        f"ffprobe failed for {path.name}: {proc.stderr[-400:]}"
    )
    payload = json.loads(proc.stdout or "{}")
    video = next(
        (stream for stream in payload.get("streams", [])
         if stream.get("codec_type") == "video"),
        {},
    )
    assert video, f"no video stream in {path.name}: {payload}"
    return payload.get("format") or {}, video


def _assert_delivery(
    s: Settings, path: Path, *, width: int, height: int, fps_num: int, fps_den: int,
    label: str,
) -> dict:
    fmt, video = _ffprobe_video(s, path)
    duration = float(fmt.get("duration") or 0.0)
    expected_duration = DURATION_FRAMES / (fps_num / fps_den)
    assert duration == pytest.approx(expected_duration, abs=0.08), (
        f"{label}: duration {duration}s != expected {expected_duration}s"
    )
    assert video.get("codec_name") == "h264", f"{label}: codec {video.get('codec_name')}"
    assert int(video.get("width") or 0) == width, f"{label}: width {video.get('width')}"
    assert int(video.get("height") or 0) == height, f"{label}: height {video.get('height')}"
    assert str(video.get("avg_frame_rate") or video.get("r_frame_rate")) == (
        f"{fps_num}/{fps_den}"
    ), f"{label}: fps {video.get('avg_frame_rate')} != {fps_num}/{fps_den}"
    assert video.get("pix_fmt") == "yuv420p", f"{label}: pix_fmt {video.get('pix_fmt')}"
    assert str(video.get("color_range") or "").lower() == "tv", (
        f"{label}: color_range {video.get('color_range')!r} != tv"
    )
    for field in ("color_space", "color_primaries", "color_transfer"):
        assert str(video.get(field) or "").lower() == "bt709", (
            f"{label}: {field} {video.get(field)!r} != bt709"
        )
    nb_frames = str(video.get("nb_frames") or "").strip()
    if nb_frames.isdigit():
        assert int(nb_frames) == DURATION_FRAMES, (
            f"{label}: nb_frames {nb_frames} != {DURATION_FRAMES}"
        )
    return video


def _frames(path: Path) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(path))
    frames: list[np.ndarray] = []
    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            frames.append(frame)
    finally:
        cap.release()
    return frames


def _corner_bgr(frame: np.ndarray) -> tuple[float, float, float]:
    # Top-left 20% square avoids the centered label/text.
    h, w = frame.shape[:2]
    patch = frame[: max(1, h // 5), : max(1, w // 5)]
    mean = patch.mean(axis=(0, 1))
    return float(mean[0]), float(mean[1]), float(mean[2])


def _assert_frames(
    path: Path, *, label: str, expect: str, width: int, height: int,
) -> np.ndarray:
    frames = _frames(path)
    assert len(frames) == DURATION_FRAMES, (
        f"{label}: decoded {len(frames)} frames, expected {DURATION_FRAMES}"
    )
    for index, frame in enumerate(frames):
        assert frame.shape == (height, width, 3), (
            f"{label}: frame {index} shape {frame.shape} != {(height, width, 3)}"
        )
        assert frame.size > 0, f"{label}: frame {index} is empty"
        assert float(frame.mean()) > 20.0, (
            f"{label}: frame {index} is black/empty (mean={float(frame.mean()):.2f})"
        )
    first = frames[0]
    b, g, r = _corner_bgr(first)
    if expect == "red":
        assert r > 150 and r - b > 90, (
            f"{label}: expected red-dominant background, got BGR=({b:.1f},{g:.1f},{r:.1f})"
        )
    elif expect == "blue":
        assert b > 150 and b - r > 90, (
            f"{label}: expected blue-dominant background, got BGR=({b:.1f},{g:.1f},{r:.1f})"
        )
    else:  # pragma: no cover - test helper misuse
        raise AssertionError(f"unknown expectation {expect!r}")
    return first


def _remotion_report(job: dict) -> dict:
    cv = (job.get("artifacts") or {}).get("codevideo") or {}
    entries = cv.get("remotion") or []
    assert len(entries) == 1, f"expected one Remotion render report, got {entries}"
    return {"entry": entries[0], "rendered": cv.get("rendered", 0),
            "cached": cv.get("cached", 0)}


def test_remotion_timeline_trust_preflight_export_and_prop_edit(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    trust = TrustStore(tmp_path / "trust.json")
    profile = _profile(PROJECT_PROFILE)
    width = int(profile["canvas"]["width"])
    height = int(profile["canvas"]["height"])
    fps_num = int(profile["timebase"]["fps_num"])
    fps_den = int(profile["timebase"]["fps_den"])

    project = create_project(s, "remotion_timeline_e2e", PROJECT_PROFILE)
    pid = project.project_id
    assert (project.canvas.width, project.canvas.height) == (width, height)
    assert (project.timebase.fps_num, project.timebase.fps_den) == (fps_num, fps_den)

    source = _write_source(
        tmp_path / "remotion_src", width=width, height=height,
        fps_num=fps_num, fps_den=fps_den,
    )
    built = build_remotion_module(s, source, pid)
    sha = str(built["sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", sha), f"built sha256 is not 64 hex: {sha!r}"
    assert built["module_hash"] == f"sha256:{sha}", (
        f"module_hash {built['module_hash']!r} does not match sha256 {sha!r}"
    )
    assert built["source_retained"] is True, f"source not retained: {built}"
    assert built["trusted"] is False, f"build must not auto-trust the module: {built}"
    assert trust.is_trusted(sha) is False, "trust store must be empty for this hash"

    package = (
        s.project_dir(pid) / ".vidcraft" / "modules" / str(built["package_name"])
    )
    assert package.is_file(), f"built package missing at {package}"
    package_info = inspect_package(package)
    assert package_info["sha256"] == sha
    assert package_info["source_retained"] is True
    assert package_info["manifest"].runtime.type == "remotion"

    # Before approval the service-level still/media entrypoints fail closed and
    # never start the Node/Remotion worker.
    for action, call in (
        ("still", lambda: render_remotion_still(
            s, pid, built["module_id"], built["module_hash"],
            frame=0, trust_store=trust,
        )),
        ("media", lambda: render_remotion_media(
            s, pid, built["module_id"], built["module_hash"],
            trust_store=trust,
        )),
    ):
        with pytest.raises(DomainError) as exc:
            call()
        assert exc.value.payload["code"] == "VCM_UNTRUSTED", (
            f"unapproved Remotion {action} must fail VCM_UNTRUSTED, got "
            f"{exc.value.payload}"
        )

    # Human approval of the exact package hash.
    trust.approve(sha, level="local", package_id=built["module_id"])
    assert trust.is_trusted(sha) is True

    backdrop = tmp_path / "backdrop.png"
    Image.new("RGB", (width, height), (12, 16, 24)).save(backdrop)
    backdrop_id = ingest_local(s, pid, backdrop)["asset_id"]

    revision, patch_result = _patch(
        s, trust, pid,
        [
            {"op": "insert_clip", "track_id": "V1", "clip_id": "backdrop",
             "asset_id": backdrop_id, "at_frame": 0,
             "duration_frames": DURATION_FRAMES},
            {"op": "add_track", "track_id": "O1", "type": "overlay"},
            {"op": "add_vcm_clip", "track_id": "O1", "clip_id": "remotion0",
             "module_id": built["module_id"], "module_hash": built["module_hash"],
             "entrypoint": built["entrypoint"], "backend": "remotion",
             "at_frame": 0, "duration_frames": DURATION_FRAMES,
             "props": {"background": INITIAL_BG, "label": INITIAL_LABEL}},
        ],
        "mount-remotion",
    )
    assert revision == 2, f"expected revision 2 after mount patch, got {revision}"
    assert patch_result["ok"] is True

    # Timeline preflight/export with an empty trust store must also fail closed
    # (the real export path checks trust before queueing any job).
    untrusted = TrustStore(tmp_path / "untrusted.json")
    blocked_qa, _ = inspect_project_qa(
        s, untrusted, project_id=pid, commercial=False,
    )
    blocked_pre = blocked_qa.get("preflight") or {}
    assert blocked_pre.get("ok") is False, (
        f"untrusted preflight unexpectedly passed: {blocked_pre}"
    )
    assert any("VCM_UNTRUSTED" in str(block) for block in blocked_pre.get("blocks") or []), (
        f"untrusted preflight missing VCM_UNTRUSTED: {blocked_pre.get('blocks')}"
    )
    assert "review_token" not in blocked_qa, (
        "untrusted preflight must not issue a review_token"
    )
    blocked_export = render_export_impl(s, untrusted, pid, commercial=False)
    assert blocked_export.get("ok") is False, (
        f"untrusted export must not queue a job: {blocked_export}"
    )
    assert blocked_export["error"]["code"] == "PREFLIGHT", blocked_export
    assert "VCM_UNTRUSTED" in str(blocked_export["error"].get("message", "")), (
        f"untrusted export did not report VCM_UNTRUSTED: {blocked_export}"
    )

    qa1, rev1 = _qa_preflight(s, trust, pid, revision=revision)
    assert rev1 == revision
    token1 = _assert_preflight_ok(qa1, rev1, "initial QA")

    try:
        job1, export1 = _run_job(
            s, trust, pid, review_token=token1, label="first export",
        )
        assert export1.name == f"export_r{revision}.mp4", (
            f"unexpected export artifact name: {export1.name}"
        )
        report1 = _remotion_report(job1)
        assert report1["rendered"] == 1 and report1["cached"] == 0, report1
        key1 = str(report1["entry"].get("key") or "")
        assert re.fullmatch(r"[0-9a-f]{64}", key1), (
            f"missing Remotion cache key in report: {report1}"
        )
        _assert_delivery(
            s, export1, width=width, height=height,
            fps_num=fps_num, fps_den=fps_den, label="first export",
        )
        first_frame = _assert_frames(
            export1, label="first export", expect="red",
            width=width, height=height,
        )

        post1, post_rev1 = inspect_project_qa(
            s, trust, project_id=pid, artifact=str(export1), revision=revision,
            commercial=False,
        )
        assert post_rev1 == revision
        assert (post1.get("post_export") or {}).get("ok") is True, (
            f"post-export QA failed for {export1.name}: {post1.get('post_export')}"
        )

        # Reopen from disk; clip/backend/props persist and source is restorable.
        reopened = load_project(s, pid)
        assert reopened.revision == revision
        _track, clip = reopened.find_clip("remotion0")
        assert clip.vcm is not None, "reopened Remotion clip lost its vcm ref"
        assert clip.vcm.backend == "remotion"
        assert clip.vcm.module_id == built["module_id"]
        assert clip.vcm.module_hash == built["module_hash"]
        assert clip.vcm.entrypoint == built["entrypoint"]
        assert clip.vcm.props == {
            "background": INITIAL_BG, "label": INITIAL_LABEL,
        }, f"persisted props changed: {clip.vcm.props}"
        opened = open_project(s, pid)
        assert opened["revision"] == revision
        assert opened["canvas"] == {"width": width, "height": height}
        restored = restore_source(s, package, tmp_path / "restored_source")
        assert (restored / "composition.json").read_text(encoding="utf-8") == (
            (source / "composition.json").read_text(encoding="utf-8")
        ), "restored composition.json differs from the authored source"
        assert "TimelineE2EComposition" in (
            restored / "Composition.tsx"
        ).read_text(encoding="utf-8"), "restored Composition.tsx is missing the component"

        # Prop edit bumps revision; the old review token must be rejected.
        revision2, _ = _patch(
            s, trust, pid,
            [{"op": "set_vcm_props", "clip_id": "remotion0",
              "props": {"background": UPDATED_BG, "label": UPDATED_LABEL},
              "mode": "merge"}],
            "edit-remotion-props",
        )
        assert revision2 == revision + 1, (
            f"expected revision {revision + 1} after prop edit, got {revision2}"
        )
        stale = render_export_impl(
            s, trust, pid, review_token=token1, commercial=False,
        )
        assert stale.get("ok") is False, (
            f"stale review_token was accepted after prop edit: {stale}"
        )
        assert stale["error"]["code"] in {"CONFLICT", "PREFLIGHT"}, (
            f"stale review_token produced unexpected error: {stale}"
        )
        assert stale["error"]["code"] == "CONFLICT", (
            f"contract expects CONFLICT for stale review_token: {stale}"
        )

        qa2, rev2 = _qa_preflight(s, trust, pid, revision=revision2)
        assert rev2 == revision2
        token2 = _assert_preflight_ok(qa2, rev2, "edited QA")
        assert token2 != token1, "prop edit must invalidate the review token"

        job2, export2 = _run_job(
            s, trust, pid, review_token=token2, label="second export",
        )
        assert export2.name == f"export_r{revision2}.mp4", (
            f"unexpected second export name: {export2.name}"
        )
        assert export2 != export1 and export2.stat().st_size > 0
        report2 = _remotion_report(job2)
        assert report2["rendered"] == 1 and report2["cached"] == 0, report2
        key2 = str(report2["entry"].get("key") or "")
        assert re.fullmatch(r"[0-9a-f]{64}", key2), (
            f"missing second Remotion cache key in report: {report2}"
        )
        assert key2 != key1, "props change must produce a new Remotion cache key"
        _assert_delivery(
            s, export2, width=width, height=height,
            fps_num=fps_num, fps_den=fps_den, label="second export",
        )
        second_frame = _assert_frames(
            export2, label="second export", expect="blue",
            width=width, height=height,
        )
        diff = float(np.abs(
            first_frame.astype(np.int16) - second_frame.astype(np.int16)
        ).mean())
        assert diff > 30.0, (
            f"prop edit did not visibly change the rendered pixels (MAE={diff:.2f})"
        )

        post2, _ = inspect_project_qa(
            s, trust, project_id=pid, artifact=str(export2), revision=revision2,
            commercial=False,
        )
        assert (post2.get("post_export") or {}).get("ok") is True, (
            f"post-export QA failed for {export2.name}: {post2.get('post_export')}"
        )

        # Revoking trust re-closes the timeline preflight and export gate.
        assert trust.revoke(sha) is True
        assert trust.is_trusted(sha) is False
        revoked_qa, _ = _qa_preflight(s, trust, pid, revision=revision2)
        revoked_pre = revoked_qa.get("preflight") or {}
        assert revoked_pre.get("ok") is False, (
            f"revoked preflight unexpectedly passed: {revoked_pre}"
        )
        assert any(
            "VCM_UNTRUSTED" in str(block) for block in revoked_pre.get("blocks") or []
        ), f"revoked preflight missing VCM_UNTRUSTED: {revoked_pre.get('blocks')}"
        revoked_export = _assert_preflight_blocked_export(
            s, trust, pid, commercial=False,
        )
        assert "VCM_UNTRUSTED" in revoked_export, revoked_export
        trust.approve(sha, level="local", package_id=built["module_id"])
        assert trust.is_trusted(sha) is True
    finally:
        from vidcraft.render.codevideo_render import close_preview_browser_pool
        from vidcraft.remotion.worker import close_persistent_sessions

        close_persistent_sessions()
        close_preview_browser_pool()


def _assert_preflight_blocked_export(
    s: Settings, trust: TrustStore, pid: str, *, commercial: bool,
) -> str:
    response = render_export_impl(s, trust, pid, commercial=commercial)
    assert response.get("ok") is False, (
        f"export with revoked trust must not queue a job: {response}"
    )
    assert response["error"]["code"] == "PREFLIGHT", response
    return str(response["error"].get("message", ""))
