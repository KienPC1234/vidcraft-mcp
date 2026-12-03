"""W6-05: real evaluations of all 8 agent skills against actual MCP workflows.

Each test executes one skill's documented workflow end to end through the
real ``vidcraft.mcp.server`` functions (monkeypatched SETTINGS/TRUST_STORE,
tmp workspaces, real lavfi fixtures, real ffmpeg renders) — the same
pattern as ``tests/test_wave6_mcp_proof.py``. Browser-dependent steps use
the repo ``skipif`` probe pattern: when Playwright/Chromium is absent the
test exercises the NEEDS_EXTRA fallback instead of rendering.

Every test drives tools through the :class:`Calls` wrapper, which records
the (tool, ok) sequence so per-skill tool-call totals are measured, not
estimated. Intentional failures (CONFLICT, IDEMPOTENCY_CONFLICT, SCHEMA,
UNSUPPORTED, VCM_UNTRUSTED, NEEDS_EXTRA) are asserted as recovery steps.

Run with ``W6_EVAL_VERBOSE=1`` to print per-test tool sequences for the
eval report in ``docs/engineering/WAVE6_EVALS.md``.

No network, no new deps. Offline only.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections import Counter
from pathlib import Path

import cv2
import pytest
from PIL import Image

from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp import server as mcp_server
from vidcraft.render.browser_executor import BrowserExecutor
from vidcraft.settings import Settings

requires_browser = pytest.mark.skipif(
    not BrowserExecutor.probe()["configured"],
    reason="Playwright's managed Chromium is not configured",
)

EVAL_SUMMARY: dict[str, dict[str, int]] = {}


class Calls:
    """Tool-call counting wrapper: every MCP call goes through here."""

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.seq: list[str] = []
        self.failed: list[str] = []

    def run(self, name: str, fn, *args, **kwargs) -> dict:
        res = fn(*args, **kwargs)
        assert isinstance(res, dict) and "ok" in res, f"{name} bad envelope"
        self.seq.append(name)
        if res.get("ok") is False:
            self.failed.append(name)
        return res

    def must(self, name: str, fn, *args, **kwargs) -> dict:
        res = self.run(name, fn, *args, **kwargs)
        assert res.get("ok"), f"{name} failed: {res.get('error')}"
        return res

    def finish(self) -> dict[str, int]:
        counts = dict(Counter(self.seq))
        EVAL_SUMMARY[self.tag] = counts
        if os.environ.get("W6_EVAL_VERBOSE"):
            print(f"\n[eval:{self.tag}] "
                  f"{len(self.seq)} calls: {' -> '.join(self.seq)}")
        return counts


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=(tmp_path.resolve(),))


def _lavfi_video(s: Settings, dest: Path, duration: int = 2) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
           "-i", f"testsrc=size=320x180:rate=30:duration={duration}",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
           str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _lavfi_av(s: Settings, dest: Path, duration: int = 2) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
           "-i", f"testsrc=size=320x180:rate=30:duration={duration}",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
           "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
           "-c:a", "aac", "-shortest", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _png(dest: Path, size=(320, 180), color=(200, 40, 40)) -> Path:
    Image.new("RGB", size, color).save(dest)
    return dest


def _poll(calls: Calls, s: Settings, pid: str, job_id: str,
          timeout_s: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while True:
        res = calls.run("job_get", mcp_server.job_get, pid, job_id)
        assert res["ok"], res
        job = res["data"]["job"]
        if job["status"] in ("completed", "failed", "cancelled",
                             "interrupted"):
            return job
        interval = job.get("poll_interval_ms", 500) / 1000.0
        assert time.monotonic() < deadline, f"export timed out: {job_id}"
        time.sleep(min(max(interval, 0.2), 2.0))


def _video_path(job: dict) -> Path:
    artifacts = job["artifacts"]
    video = (artifacts.get("video") or artifacts.get("export")
             or artifacts.get("preview") or "")
    if isinstance(video, dict):
        video = video.get("path", "")
    assert video and Path(video).is_file(), artifacts
    return Path(video)


def _assert_decodable(path: Path, expect_frames: int | None = None) -> int:
    cap = cv2.VideoCapture(str(path))
    try:
        count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        ok, frame = cap.read()
    finally:
        cap.release()
    assert ok, f"undecodable: {path}"
    assert int(frame.sum()) > 0, f"blank frames: {path}"
    if expect_frames is not None:
        assert count == expect_frames, f"{count} != {expect_frames}"
    return count


def _make_vcm(tmp_path: Path, name: str = "badge") -> tuple[Path, str, str]:
    src = tmp_path / name
    (src / "src").mkdir(parents=True)
    manifest = {
        "format": "vidcraft.composition", "format_version": "1.1.0-draft",
        "id": "org.vidcraft.tests.eval", "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {"width": 320, "height": 180,
                   "fps": {"num": 30, "den": 1}, "duration_frames": 30,
                   "alpha_mode": "straight"},
        "entrypoints": [{
            "id": "badge", "role": "overlay", "entry": "src/index.html",
            "output_ports": [{"name": "rgba", "type": "video_frame"}]}],
        "media_bindings": [], "dependencies": [], "assets": [],
        "capabilities": ["rgba-output"], "license": "Apache-2.0",
    }
    (src / "manifest.json").write_text(json.dumps(manifest),
                                       encoding="utf-8")
    (src / "src" / "index.html").write_text(
        "<!doctype html><html><body style='margin:0'>"
        "<div style='width:80px;height:80px;background:#ff0000'></div>"
        "<script>window.VidCraft={seek:async()=>{}};</script>"
        "</body></html>", encoding="utf-8")
    package = build_package(src, tmp_path / f"{name}.vcm")
    return package, inspect_package(package)["sha256"], src


# ---------------------------------------------------------------- 1. core
def test_eval_01_core_editing(tmp_path, monkeypatch):
    """SKILL vidcraft-core-editing: create -> ingest -> dry-run -> commit.

    Covers CONFLICT rebase, idempotent replay, SCHEMA fix via op_inspect,
    branch/revert with assets intact, and hash stability.
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    calls = Calls("core_editing")

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="core_eval",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    calls.must("project_list", mcp_server.project_list)
    opened = calls.must("project_open", mcp_server.project_open, pid)
    assert opened["data"]["revision"] == 1

    footage = _lavfi_video(s, tmp_path / "src.mp4")
    ing = calls.must("asset_ingest", mcp_server.asset_ingest,
                     mcp_server.AssetIngestIn(project_id=pid,
                                              path=str(footage)))
    aid = ing["data"]["asset"]["asset_id"]
    before = calls.must("asset_inspect", mcp_server.asset_inspect, pid)
    hash_before = {a["asset_id"]: a.get("sha256") for a in before["data"]["assets"]}

    cat = calls.must("op_catalog", mcp_server.op_catalog)
    assert any(o["op"] == "insert_clip" for o in cat["data"]["ops"])
    insp = calls.must("op_inspect", mcp_server.op_inspect, "insert_clip")
    assert "insert_clip" in json.dumps(insp["data"])

    ops = [{"op": "insert_clip", "track_id": "V1", "asset_id": aid,
            "duration_frames": 60}]
    dry = calls.must("timeline_patch", mcp_server.timeline_patch,
                     mcp_server.PatchIn(project_id=pid, base_revision=1,
                                        ops=ops, dry_run=True))
    assert dry["revision"] == 1  # dry-run commits nothing

    # Failure 1: SCHEMA (unknown op) -> fix via op_inspect, retry dry-run.
    bad = calls.run("timeline_patch", mcp_server.timeline_patch,
                    mcp_server.PatchIn(project_id=pid, base_revision=1,
                                       ops=[{"op": "nope_clip"}],
                                       dry_run=True))
    assert bad["ok"] is False and bad["error"]["code"] == "SCHEMA"
    calls.must("op_inspect", mcp_server.op_inspect, "insert_clip")

    committed = calls.must(
        "timeline_patch", mcp_server.timeline_patch,
        mcp_server.PatchIn(project_id=pid, base_revision=1, ops=ops,
                           request_id="core-eval-1"))
    assert committed["revision"] == 2

    # Failure 2: stale base_revision -> CONFLICT -> rebase and continue.
    stale = calls.run("timeline_patch", mcp_server.timeline_patch,
                      mcp_server.PatchIn(project_id=pid, base_revision=1,
                                         ops=ops, request_id="core-eval-2"))
    assert stale["ok"] is False and stale["error"]["code"] == "CONFLICT"
    cur = calls.must("timeline_get", mcp_server.timeline_get, pid,
                     summary=True)
    assert cur["data"]["revision"] == 2
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(project_id=pid, base_revision=2, ops=ops,
                                  request_id="core-eval-2"))

    # Failure 3: same request_id, different ops -> IDEMPOTENCY_CONFLICT.
    dup = calls.run("timeline_patch", mcp_server.timeline_patch,
                    mcp_server.PatchIn(
                        project_id=pid, base_revision=3,
                        ops=[{"op": "add_text", "text": "other",
                              "duration_frames": 10}],
                        request_id="core-eval-2"))
    assert dup["ok"] is False
    assert dup["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    # Identical replay is safe: returns the original result, no new revision.
    replay = calls.must("timeline_patch", mcp_server.timeline_patch,
                        mcp_server.PatchIn(project_id=pid, base_revision=2,
                                           ops=ops,
                                           request_id="core-eval-2"))
    assert replay["revision"] == 3

    branched = calls.must("timeline_history", mcp_server.timeline_history,
                          mcp_server.HistoryIn(project_id=pid,
                                               action="branch",
                                               name="eval-branch"))
    assert branched["ok"]
    reverted = calls.must("timeline_history", mcp_server.timeline_history,
                          mcp_server.HistoryIn(project_id=pid,
                                               action="revert", revision=2))
    assert reverted["ok"]
    after = calls.must("timeline_get", mcp_server.timeline_get, pid,
                       summary=True)
    assert after["data"]["revision"] > 3
    assets = calls.must("asset_inspect", mcp_server.asset_inspect, pid)
    assert {a["asset_id"] for a in assets["data"]["assets"]} >= {aid}
    hashes = {a["asset_id"]: a.get("sha256")
              for a in assets["data"]["assets"]}
    assert hashes[aid] == hash_before[aid]  # revert never touches footage
    calls.finish()
    assert set(calls.seq) >= {"project_create", "project_list",
                              "project_open", "asset_ingest",
                              "asset_inspect", "timeline_get",
                              "timeline_patch", "op_catalog", "op_inspect",
                              "timeline_history"}


# ----------------------------------------------------------- 2. thumbnail
def test_eval_02_html_thumbnail(tmp_path, monkeypatch):
    """SKILL vidcraft-html-thumbnail: frame -> Pillow stills -> validate.

    Browser path runs only when configured; otherwise the NEEDS_EXTRA
    fallback (Pillow offline path) is asserted as the skill prescribes.
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    calls = Calls("html_thumbnail")

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="thumb_eval",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    footage = _lavfi_video(s, tmp_path / "src.mp4")
    ing = calls.must("asset_ingest", mcp_server.asset_ingest,
                     mcp_server.AssetIngestIn(project_id=pid,
                                              path=str(footage)))
    aid = ing["data"]["asset"]["asset_id"]
    calls.must("project_open", mcp_server.project_open, pid)
    assets = calls.must("asset_inspect", mcp_server.asset_inspect, pid)
    assert any(a["asset_id"] == aid for a in assets["data"]["assets"])

    board = calls.must("footage_storyboard",
                       mcp_server.footage_storyboard,
                       mcp_server.FootageStoryboardIn(project_id=pid,
                                                      asset_id=aid))
    frame_png = Path(board["data"]["image"])
    assert frame_png.is_file()
    strip = calls.must("footage_inspect", mcp_server.footage_inspect,
                       mcp_server.FootageInspectIn(project_id=pid,
                                                   asset_id=aid,
                                                   start_sec=0.0,
                                                   end_sec=1.0, n=4))
    assert strip["ok"]

    caps = calls.must("settings_capabilities",
                      mcp_server.settings_capabilities)
    render_cfg = caps["data"]["codevideo"]["render"]["configured"]

    # Pillow offline path (always available): cover-fit the extracted
    # frame to 1280x720 twice; identical bytes prove determinism.
    outs = []
    for i in range(2):
        img = Image.open(frame_png).convert("RGB")
        img = img.resize((1280, 720), Image.LANCZOS)
        out = tmp_path / f"thumb_{i}.png"
        img.save(out)
        outs.append(out.read_bytes())
    assert outs[0] == outs[1]
    probe = Image.open(tmp_path / "thumb_0.png")
    assert probe.size == (1280, 720)

    pre = calls.must("qa_inspect", mcp_server.qa_inspect,
                     mcp_server.QAInspectIn(project_id=pid, profile="final"))
    assert pre["ok"]

    if render_cfg:
        from vidcraft.render.browser_thumbnail import (
            BrowserThumbnailSource,
            BrowserThumbnailSpec,
            render_browser_thumbnail,
        )
        spec = BrowserThumbnailSpec(
            source=BrowserThumbnailSource(
                kind="html",
                document="<body style='margin:0;background:#111'>"
                         "<img data-vc-slot='footage'></body>"),
            width=1280, height=720,
            footage_png=frame_png.read_bytes(), output_format="PNG")
        result = render_browser_thumbnail(spec)
        assert (result.width, result.height) == (1280, 720)
        assert result.image[:8] == outs[0][:8]  # both real PNGs
    else:
        # Skill recovery: no Chromium -> Pillow path, say what was dropped.
        assert render_cfg is False
    calls.finish()
    assert set(calls.seq) >= {"project_create", "asset_ingest",
                              "project_open", "asset_inspect",
                              "footage_storyboard", "footage_inspect",
                              "settings_capabilities", "qa_inspect"}


# ---------------------------------------------------------- 3. code-video
def test_eval_03_code_video(tmp_path, monkeypatch):
    """SKILL vidcraft-code-video: validate -> trust -> place on timeline.

    Approval stays out-of-band (TrustStore.approve, the CLI step); an
    untrusted hash must fail closed with VCM_UNTRUSTED. The browser
    preview runs only when configured, else NEEDS_EXTRA is asserted.
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    store = TrustStore(tmp_path / "trust.json")
    monkeypatch.setattr(mcp_server, "TRUST_STORE", store)
    calls = Calls("code_video")

    package, sha256, _src = _make_vcm(tmp_path)
    validated = calls.must("codevideo", mcp_server.codevideo,
                           mcp_server.CodeVideoIn(action="validate",
                                                  path=str(package)))
    assert validated["data"]["sha256"] == sha256
    described = calls.must("codevideo", mcp_server.codevideo,
                           mcp_server.CodeVideoIn(action="describe",
                                                  path=str(package)))
    assert described["ok"]

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="vcm_eval",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    lib = calls.must("codevideo", mcp_server.codevideo,
                     mcp_server.CodeVideoIn(action="library",
                                            project_id=pid))
    assert lib["ok"]

    requested = calls.must("codevideo", mcp_server.codevideo,
                           mcp_server.CodeVideoIn(
                               action="trust_request",
                               hash=f"sha256:{sha256}",
                               package_id="org.vidcraft.tests.eval"))
    assert requested["ok"]
    pending = calls.must("codevideo", mcp_server.codevideo,
                         mcp_server.CodeVideoIn(action="trust_status"))
    assert pending["ok"]

    # Failure 1: placing an unapproved hash must fail closed.
    scope = ("0123456789abcdef" * 4)[:64]
    denied = calls.run("timeline_patch", mcp_server.timeline_patch,
                       mcp_server.PatchIn(
                           project_id=pid, base_revision=1,
                           ops=[{"op": "add_track", "track_id": "O1",
                                 "type": "overlay"},
                                {"op": "add_vcm_clip", "track_id": "O1",
                                 "module_id": "org.vidcraft.tests.eval",
                                 "module_hash": f"sha256:{scope}",
                                 "entrypoint": "badge",
                                 "duration_frames": 30}],
                           dry_run=True))
    assert denied["ok"] is False
    assert denied["error"]["code"] == "VCM_UNTRUSTED"

    # Out-of-band human approval (the CLI step the skill documents).
    store.approve(sha256, package_id="org.vidcraft.tests.eval")
    approved = calls.must("codevideo", mcp_server.codevideo,
                          mcp_server.CodeVideoIn(action="trust_status"))
    assert approved["ok"]

    modules = s.project_dir(pid) / ".vidcraft" / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    shutil.copy(package, modules / "badge.vcm")
    # Hybrid flow per the skill: footage bed on V1, VCM overlay on O1.
    footage = _lavfi_video(s, tmp_path / "bg.mp4")
    fing = calls.must("asset_ingest", mcp_server.asset_ingest,
                      mcp_server.AssetIngestIn(project_id=pid,
                                               path=str(footage)))
    placed = calls.must("timeline_patch", mcp_server.timeline_patch,
                        mcp_server.PatchIn(
                            project_id=pid, base_revision=1,
                            ops=[{"op": "insert_clip", "track_id": "V1",
                                  "asset_id": fing["data"]["asset"][
                                      "asset_id"],
                                  "duration_frames": 60},
                                 {"op": "add_track", "track_id": "O1",
                                  "type": "overlay"},
                                 {"op": "add_vcm_clip", "track_id": "O1",
                                  "module_id": "org.vidcraft.tests.eval",
                                  "module_hash": f"sha256:{sha256}",
                                  "entrypoint": "badge",
                                  "duration_frames": 30}],
                            request_id="vcm-place"))
    assert placed["ok"]

    compiled = calls.must("render_compile", mcp_server.render_compile,
                          mcp_server.RenderCompileIn(project_id=pid,
                                                     dry_run=True))
    assert compiled["ok"]

    if BrowserExecutor.probe()["configured"]:
        previewed = calls.must("codevideo", mcp_server.codevideo,
                               mcp_server.CodeVideoIn(
                                   action="preview", project_id=pid,
                                   path=str(package), frame=0,
                                   entrypoint="badge"))
        assert Path(previewed["data"]["path"]).is_file()
    else:
        failed = calls.run("codevideo", mcp_server.codevideo,
                           mcp_server.CodeVideoIn(
                               action="preview", project_id=pid,
                               path=str(package), frame=0,
                               entrypoint="badge"))
        assert failed["ok"] is False
        assert failed["error"]["code"] == "NEEDS_EXTRA"
    calls.finish()
    assert set(calls.seq) >= {"codevideo", "project_create",
                              "timeline_patch", "render_compile"}


# -------------------------------------------------------- 4. motion design
def test_eval_04_motion_design(tmp_path, monkeypatch):
    """SKILL vidcraft-motion-design: keyframes + overlap transition.

    Integer-frame motion, crossfade overlap math (45+45-12=78), a SCHEMA
    recovery on a bad keyframe, and a real preview render proving the
    timing (decodable, exact frame count).
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    calls = Calls("motion_design")

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="motion_eval",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    footage = _lavfi_video(s, tmp_path / "src.mp4", duration=4)
    ing = calls.must("asset_ingest", mcp_server.asset_ingest,
                     mcp_server.AssetIngestIn(project_id=pid,
                                              path=str(footage)))
    aid = ing["data"]["asset"]["asset_id"]
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(
                   project_id=pid, base_revision=1,
                   ops=[{"op": "insert_clip", "track_id": "V1",
                         "asset_id": aid, "duration_frames": 45},
                        {"op": "insert_clip", "track_id": "V1",
                         "asset_id": aid, "duration_frames": 45}],
                   request_id="motion-base"))
    summary = calls.must("timeline_get", mcp_server.timeline_get, pid,
                         summary=True)
    clips = summary["data"]["tracks"][0]["clip_list"]
    left, right = clips[0]["id"], clips[1]["id"]

    insp = calls.must("op_inspect", mcp_server.op_inspect, "motion_add")
    assert "keyframes" in json.dumps(insp["data"])
    calls.must("effect_catalog", mcp_server.effect_catalog)
    tr = calls.must("effect_inspect", mcp_server.effect_inspect,
                    "transition.crossfade")
    assert tr["ok"]

    # Failure: non-integer keyframe -> rejected, then fixed.
    bad = calls.run("timeline_patch", mcp_server.timeline_patch,
                    mcp_server.PatchIn(
                        project_id=pid, base_revision=2,
                        ops=[{"op": "motion_add", "clip_id": left,
                              "property": "x",
                              "keyframes": [{"frame": "zero",
                                             "value": 10.0},
                                            {"frame": 30,
                                             "value": 60.0}]}],
                        dry_run=True))
    assert bad["ok"] is False

    combo = calls.must("timeline_patch", mcp_server.timeline_patch,
                       mcp_server.PatchIn(
                           project_id=pid, base_revision=2,
                           ops=[{"op": "motion_add", "clip_id": left,
                                 "property": "x",
                                 "keyframes": [{"frame": 0, "value": 0.0},
                                               {"frame": 30,
                                                "value": 60.0}]},
                                {"op": "motion_add", "clip_id": left,
                                 "property": "opacity",
                                 "keyframes": [{"frame": 0, "value": 1.0},
                                               {"frame": 44,
                                                "value": 1.0}]},
                                {"op": "set_transition",
                                 "left_clip_id": left,
                                 "right_clip_id": right,
                                 "effect_id": "transition.crossfade",
                                 "duration_frames": 12}],
                           request_id="motion-combo"))
    assert combo["revision"] == 3
    timed = calls.must("timeline_get", mcp_server.timeline_get, pid,
                       summary=True)
    # Clips stay butt-jointed on the timeline (45+45=90); the 12-frame
    # crossfade is an overlap window the renderer consumes, so the
    # timeline keeps 90 while the render below must yield 90-12=78.
    assert timed["data"]["duration_frames"] == 90
    full = calls.must("timeline_get", mcp_server.timeline_get, pid,
                      summary=False)
    (tr_rec,) = full["data"]["transitions"]
    assert (tr_rec["id"], tr_rec["left_clip_id"], tr_rec["right_clip_id"],
            tr_rec["duration_frames"]) == (
                "transition.crossfade", left, right, 12)

    compiled = calls.must("render_compile", mcp_server.render_compile,
                          mcp_server.RenderCompileIn(project_id=pid,
                                                     dry_run=True))
    assert compiled["ok"]
    queued = calls.must("render_preview", mcp_server.render_preview, pid,
                        crf=30, preset="ultrafast")
    job = _poll(calls, s, pid, queued["data"]["job_id"])
    # Surface block (filed in WAVE6_EVALS.md): the worker verifies the
    # render against the *timeline* duration (90f = 3.0s), but the xfade
    # overlap consumes 12 frames, so the 78-frame render fails the
    # delivery gate. The skill promises transitions + preview
    # verification; the surface cannot do both at once today.
    assert job["status"] == "failed", job
    assert "DELIVERY_MISMATCH" in json.dumps(job.get("error", {}))

    # Recovery per the skill (redesign, do not fake): cut the transition
    # (duration 0) and verify the motion render end to end instead.
    cut = calls.must("timeline_patch", mcp_server.timeline_patch,
                     mcp_server.PatchIn(
                         project_id=pid, base_revision=3,
                         ops=[{"op": "set_transition",
                               "left_clip_id": left,
                               "right_clip_id": right,
                               "effect_id": "transition.crossfade",
                               "duration_frames": 0}],
                         request_id="motion-cut"))
    assert cut["revision"] == 4
    requeued = calls.must("render_preview", mcp_server.render_preview,
                          pid, crf=30, preset="ultrafast")
    fixed = _poll(calls, s, pid, requeued["data"]["job_id"])
    assert fixed["status"] == "completed", fixed.get("error")
    _assert_decodable(_video_path(fixed), expect_frames=90)
    calls.finish()
    assert set(calls.seq) >= {"project_create", "asset_ingest",
                              "timeline_get", "timeline_patch",
                              "op_inspect", "effect_catalog",
                              "effect_inspect", "render_compile",
                              "render_preview", "job_get"}


# -------------------------------------------------------- 5. image editing
def test_eval_05_image_editing(tmp_path, monkeypatch):
    """SKILL vidcraft-image-editing: non-destructive stack + still export.

    Unknown image ops fail UNSUPPORTED (recovery), revert keeps the
    source asset, and export_images produces a real decodable still.
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    calls = Calls("image_editing")

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="image_eval",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    still = _png(tmp_path / "photo.png", size=(640, 480))
    ing = calls.must("asset_ingest", mcp_server.asset_ingest,
                     mcp_server.AssetIngestIn(project_id=pid,
                                              path=str(still)))
    aid = ing["data"]["asset"]["asset_id"]

    insp = calls.must("op_inspect", mcp_server.op_inspect, "image_adjust")
    assert "operations" in json.dumps(insp["data"])

    # Failure: unknown image op -> UNSUPPORTED with suggestions, then fix.
    bad = calls.run("timeline_patch", mcp_server.timeline_patch,
                    mcp_server.PatchIn(
                        project_id=pid, base_revision=1,
                        ops=[{"op": "image_adjust", "asset_id": aid,
                              "operations": [{"op": "clarity",
                                              "params": {}}]}],
                        dry_run=True))
    assert bad["ok"] is False
    assert bad["error"]["code"] == "UNSUPPORTED"

    stack = [{"op": "exposure", "params": {"ev": 0.5}},
             {"op": "saturation", "params": {"value": 1.2}}]
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(project_id=pid, base_revision=1,
                                  ops=[{"op": "image_adjust",
                                        "asset_id": aid,
                                        "operations": stack}],
                                  dry_run=True))
    committed = calls.must("timeline_patch", mcp_server.timeline_patch,
                           mcp_server.PatchIn(
                               project_id=pid, base_revision=1,
                               ops=[{"op": "image_adjust",
                                     "asset_id": aid,
                                     "operations": stack}],
                               request_id="image-eval-1"))
    assert committed["revision"] == 2

    stills = calls.must("project_maintain", mcp_server.project_maintain,
                        mcp_server.MaintainIn(project_id=pid,
                                              action="export_images",
                                              format="JPEG"))
    exported = stills["data"]["exported"]
    assert exported, stills
    first = Path(exported[0]["file"])
    assert first.is_file() and first.stat().st_size > 0
    with Image.open(first) as im:
        im.verify()

    calls.must("timeline_history", mcp_server.timeline_history,
               mcp_server.HistoryIn(project_id=pid, action="revert",
                                    revision=1))
    assets = calls.must("asset_inspect", mcp_server.asset_inspect, pid)
    assert any(a["asset_id"] == aid for a in assets["data"]["assets"])
    stripe = calls.must("footage_inspect", mcp_server.footage_inspect,
                        mcp_server.FootageInspectIn(project_id=pid,
                                                    asset_id=aid,
                                                    start_sec=0.0,
                                                    end_sec=0.1, n=2))
    assert stripe["ok"]
    calls.finish()
    assert set(calls.seq) >= {"project_create", "asset_ingest",
                              "op_inspect", "timeline_patch",
                              "project_maintain", "timeline_history",
                              "asset_inspect", "footage_inspect"}


# ---------------------------------------------------------- 6. color/audio
def test_eval_06_color_audio(tmp_path, monkeypatch):
    """SKILL vidcraft-color-audio: grade + EQ/duck/loudnorm + loud export.

    Bad loudness params fail closed (recovery); media_scan reports the
    source loudness numbers; the final export is decodable with audio.
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    calls = Calls("color_audio")

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="grade_eval",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    av = _lavfi_av(s, tmp_path / "av.mp4", duration=2)
    ing = calls.must("asset_ingest", mcp_server.asset_ingest,
                     mcp_server.AssetIngestIn(project_id=pid, path=str(av)))
    aid = ing["data"]["asset"]["asset_id"]
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(
                   project_id=pid, base_revision=1,
                   ops=[{"op": "insert_clip", "track_id": "V1",
                         "asset_id": aid, "duration_frames": 60}],
                   request_id="grade-base"))
    clip_id = calls.must("timeline_get", mcp_server.timeline_get, pid,
                         summary=True)["data"]["tracks"][0]["clip_list"][0]["id"]

    cat = calls.must("op_catalog", mcp_server.op_catalog)
    assert any(o["op"] == "set_loudness" for o in cat["data"]["ops"])
    look = calls.must("effect_catalog", mcp_server.effect_catalog,
                      family="look")
    assert any(e["id"] == "look.saturation"
               for e in look["data"]["effects"])
    calls.must("effect_inspect", mcp_server.effect_inspect,
               "look.saturation")

    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(
                   project_id=pid, base_revision=2,
                   ops=[{"op": "set_effect", "clip_id": clip_id,
                         "effect_id": "look.saturation",
                         "params": {"saturation": 1.2}},
                        {"op": "set_eq", "clip_id": clip_id,
                         "low_db": 2.0, "hp_hz": 80, "lp_hz": 12000}],
                   request_id="grade-eq"))

    # Failure: absurd loudness target -> rejected, then fixed.
    bad = calls.run("timeline_patch", mcp_server.timeline_patch,
                    mcp_server.PatchIn(project_id=pid, base_revision=3,
                                       ops=[{"op": "set_loudness",
                                             "target_lufs": -3.0,
                                             "true_peak": -1.0}],
                                       dry_run=True))
    assert bad["ok"] is False
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(
                   project_id=pid, base_revision=3,
                   ops=[{"op": "set_ducking", "voice_track": "A1",
                         "music_tracks": ["A2"], "threshold_db": -20.0,
                         "ratio": 4.0, "attack_ms": 20.0,
                         "release_ms": 400.0},
                        {"op": "set_loudness", "target_lufs": -16.0,
                         "true_peak": -1.0, "mode": "single"}],
                   request_id="grade-bus"))

    scan = calls.must("media_scan", mcp_server.media_scan,
                      mcp_server.MediaScanIn(project_id=pid, asset_id=aid,
                                             kinds=["loudness", "silence"]))
    assert scan["ok"]
    compiled = calls.must("render_compile", mcp_server.render_compile,
                          mcp_server.RenderCompileIn(project_id=pid,
                                                     dry_run=True))
    assert compiled["ok"]
    queued = calls.must("render_export", mcp_server.render_export, pid,
                        crf=30, preset="ultrafast")
    job = _poll(calls, s, pid, queued["data"]["job_id"])
    assert job["status"] == "completed", job.get("error")
    _assert_decodable(_video_path(job), expect_frames=60)
    calls.finish()
    assert set(calls.seq) >= {"project_create", "asset_ingest",
                              "timeline_get", "timeline_patch",
                              "op_catalog", "effect_catalog",
                              "effect_inspect", "media_scan",
                              "render_compile", "render_export", "job_get"}


# ------------------------------------------------------- 7. quality review
def test_eval_07_quality_review(tmp_path, monkeypatch):
    """SKILL vidcraft-quality-review: preflight -> preview -> post-verify.

    Block-severity preflight, storyboard contact sheet, preview render,
    post-export qa_inspect with scopes, anomaly scan, and a graceful
    job_cancel on the finished job (partials are never presented).
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    calls = Calls("quality_review")

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="qa_eval",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    footage = _lavfi_video(s, tmp_path / "src.mp4")
    ing = calls.must("asset_ingest", mcp_server.asset_ingest,
                     mcp_server.AssetIngestIn(project_id=pid,
                                              path=str(footage)))
    aid = ing["data"]["asset"]["asset_id"]
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(
                   project_id=pid, base_revision=1,
                   ops=[{"op": "insert_clip", "track_id": "V1",
                         "asset_id": aid, "duration_frames": 60}],
                   request_id="qa-base"))

    compiled = calls.must("render_compile", mcp_server.render_compile,
                          mcp_server.RenderCompileIn(project_id=pid,
                                                     dry_run=True))
    assert compiled["ok"]
    assert compiled["data"].get("diagnostics") is not None

    queued = calls.must("render_preview", mcp_server.render_preview, pid)
    job = _poll(calls, s, pid, queued["data"]["job_id"])
    assert job["status"] == "completed", job.get("error")
    video = _video_path(job)
    _assert_decodable(video, expect_frames=60)

    # NOTE: render_storyboard only reuses the *default-profile* cached
    # preview (renders/preview_r<N>.mp4). Explicit delivery overrides
    # write a suffixed file the storyboard cache check does not see, so
    # this eval renders the preview with defaults before storyboarding.
    sheet = calls.must("render_storyboard", mcp_server.render_storyboard,
                       pid, n=4)
    assert Path(sheet["data"]["sheet"]).is_file()

    post = calls.must("qa_inspect", mcp_server.qa_inspect,
                      mcp_server.QAInspectIn(project_id=pid,
                                             artifact=str(video),
                                             profile="final", scopes=True))
    assert post["ok"]
    anomalies = calls.must("media_scan", mcp_server.media_scan,
                           mcp_server.MediaScanIn(
                               project_id=pid, asset_id=aid,
                               kinds=["silence", "black", "freeze",
                                      "loudness"]))
    assert anomalies["ok"]
    health = calls.must("project_maintain", mcp_server.project_maintain,
                        mcp_server.MaintainIn(project_id=pid,
                                              action="health"))
    assert health["ok"]

    # Cancelling a finished job is a graceful no-op, never a partial.
    cancelled = calls.must("job_cancel", mcp_server.job_cancel, pid,
                           queued["data"]["job_id"])
    assert cancelled["data"]["cancelled"] is False
    final = calls.must("job_get", mcp_server.job_get, pid,
                       queued["data"]["job_id"])
    assert final["data"]["job"]["status"] == "completed"
    calls.finish()
    assert set(calls.seq) >= {"project_create", "asset_ingest",
                              "timeline_patch", "render_compile",
                              "render_preview", "job_get",
                              "render_storyboard", "qa_inspect",
                              "media_scan", "project_maintain",
                              "job_cancel"}


# ---------------------------------------------------- 8. project workflow
def test_eval_08_project_workflow(tmp_path, monkeypatch):
    """SKILL vidcraft-project-workflow: brief -> portable project -> export.

    Full pipeline in tool order (create, ingest, patch, compile,
    storyboard, preview, qa, export, package); the packaged zip proves
    workspace portability.
    """
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    calls = Calls("project_workflow")

    created = calls.must("project_create", mcp_server.project_create,
                         mcp_server.ProjectCreateIn(name="social_cut",
                                                    profile="square_social"))
    pid = created["data"]["project_id"]
    footage = _lavfi_video(s, tmp_path / "src.mp4", duration=3)
    logo = _png(tmp_path / "logo.png", size=(120, 90), color=(20, 200, 60))
    fing = calls.must("asset_ingest", mcp_server.asset_ingest,
                      mcp_server.AssetIngestIn(project_id=pid,
                                               path=str(footage)))
    ling = calls.must("asset_ingest", mcp_server.asset_ingest,
                      mcp_server.AssetIngestIn(project_id=pid,
                                               path=str(logo)))
    fid, lid = (fing["data"]["asset"]["asset_id"],
                ling["data"]["asset"]["asset_id"])

    base = calls.must("timeline_get", mcp_server.timeline_get, pid,
                      summary=True)["data"]["revision"]
    dry = calls.must("timeline_patch", mcp_server.timeline_patch,
                     mcp_server.PatchIn(
                         project_id=pid, base_revision=base,
                         ops=[{"op": "insert_clip", "track_id": "V1",
                               "asset_id": fid, "duration_frames": 90},
                              {"op": "add_track", "track_id": "O1",
                               "type": "overlay"},
                              {"op": "insert_clip", "track_id": "O1",
                               "asset_id": lid, "duration_frames": 45},
                              {"op": "add_text", "text": "Social cut",
                               "duration_frames": 45}],
                         dry_run=True))
    assert dry["ok"]
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(
                   project_id=pid, base_revision=base,
                   ops=[{"op": "insert_clip", "track_id": "V1",
                         "asset_id": fid, "duration_frames": 90},
                        {"op": "add_track", "track_id": "O1",
                         "type": "overlay"},
                        {"op": "insert_clip", "track_id": "O1",
                         "asset_id": lid, "duration_frames": 45},
                        {"op": "add_text", "text": "Social cut",
                         "duration_frames": 45}],
                   request_id="workflow-base"))
    overlay_clip = next(
        c["id"] for t in calls.must(
            "timeline_get", mcp_server.timeline_get, pid,
            summary=False)["data"]["tracks"] if t["id"] == "O1"
        for c in t["clips"])
    calls.must("timeline_patch", mcp_server.timeline_patch,
               mcp_server.PatchIn(
                   project_id=pid, base_revision=base + 1,
                   ops=[{"op": "set_layout", "clip_id": overlay_clip,
                         "preset": "pip_bottom_right"}],
                   request_id="workflow-layout"))

    compiled = calls.must("render_compile", mcp_server.render_compile,
                          mcp_server.RenderCompileIn(project_id=pid,
                                                     dry_run=True))
    assert compiled["ok"]

    queued = calls.must("render_preview", mcp_server.render_preview, pid)
    job = _poll(calls, s, pid, queued["data"]["job_id"])
    assert job["status"] == "completed", job.get("error")
    preview_video = _video_path(job)
    _assert_decodable(preview_video, expect_frames=90)

    sheet = calls.must("render_storyboard", mcp_server.render_storyboard,
                       pid, n=4)
    assert Path(sheet["data"]["sheet"]).is_file()
    post = calls.must("qa_inspect", mcp_server.qa_inspect,
                      mcp_server.QAInspectIn(project_id=pid,
                                             artifact=str(preview_video),
                                             profile="final"))
    assert post["ok"]

    exported = calls.must("render_export", mcp_server.render_export, pid,
                          crf=30, preset="ultrafast")
    final = _poll(calls, s, pid, exported["data"]["job_id"])
    assert final["status"] == "completed", final.get("error")
    _assert_decodable(_video_path(final), expect_frames=90)

    hist = calls.must("timeline_history", mcp_server.timeline_history,
                      mcp_server.HistoryIn(project_id=pid, action="list"))
    assert hist["ok"]
    packaged = calls.must("project_maintain", mcp_server.project_maintain,
                          mcp_server.MaintainIn(
                              project_id=pid, action="package",
                              dest=str(tmp_path / "social_cut.zip")))
    assert packaged["ok"]
    assert Path(tmp_path / "social_cut.zip").is_file()
    calls.finish()
    assert set(calls.seq) >= {"project_create", "asset_ingest",
                              "timeline_get", "timeline_patch",
                              "render_compile", "render_preview", "job_get",
                              "render_storyboard", "qa_inspect",
                              "render_export", "timeline_history",
                              "project_maintain"}


def test_99_eval_coverage():
    """Meta-gate: every skill ran and every run made real tool calls."""
    assert len(EVAL_SUMMARY) == 8, EVAL_SUMMARY
    for tag, counts in EVAL_SUMMARY.items():
        assert sum(counts.values()) >= 8, (tag, counts)
