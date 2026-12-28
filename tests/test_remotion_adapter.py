"""Optional Remotion adapter: packaging, contracts, persistence and trust."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from vidcraft.app.projects import create_project
from vidcraft.codevideo.package import inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import VcmRef
from vidcraft.mcp.contracts import PatchIn
from vidcraft.mcp.tools import timeline as timeline_tool
from vidcraft.remotion.contracts import (
    load_source_config,
    validate_props,
    validate_source_tree,
)
from vidcraft.remotion.service import build_remotion_module, render_remotion_still
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _write_source(root: Path, **overrides) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    config = {
        "format": "vidcraft.remotion.composition",
        "version": 1,
        "name": "Test Composition",
        "composition": "TestComp",
        "component": "TestCompComposition",
        "entry": "Root.tsx",
        "component_entry": "Composition.tsx",
        "license": "LicenseRef-Test",
        "alpha": False,
        "width": 640,
        "height": 360,
        "fps": {"num": 30, "den": 1},
        "duration_frames": 45,
        "default_props": {"title": "Hello", "accent": "#22D3EE", "count": 3},
        "props_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["title"],
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 20},
                "accent": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
                "count": {"type": "integer", "minimum": 0, "maximum": 10},
            },
        },
    }
    config.update(overrides)
    (root / "composition.json").write_text(json.dumps(config), encoding="utf-8")
    (root / "Composition.tsx").write_text(
        "import React from 'react';\n"
        "export const TestCompComposition: React.FC<{title: string}> = ({title}) => <div>{title}</div>;\n",
        encoding="utf-8",
    )
    (root / "Root.tsx").write_text(
        "import React from 'react';\n"
        "import {Composition, registerRoot} from 'remotion';\n"
        "import {TestCompComposition} from './Composition';\n"
        "const Root = () => <Composition id='TestComp' component={TestCompComposition} "
        "durationInFrames={45} fps={30} width={640} height={360} defaultProps={{title: 'Hello'}} />;\n"
        "registerRoot(Root);\n",
        encoding="utf-8",
    )
    return root


def _patch(s: Settings, trust: TrustStore, pid: str, ops: list[dict], request_id: str) -> dict:
    project = load_project(s, pid)
    result = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(project_id=pid, base_revision=project.revision,
                          ops=ops, request_id=request_id, dry_run=False),
    )
    assert result["ok"], result
    return result


def test_source_tree_rejects_package_scripts_configs_and_symlinks(tmp_path):
    source = _write_source(tmp_path / "src")
    assert [rel for rel, _ in validate_source_tree(source)] == ["Composition.tsx", "Root.tsx", "composition.json"]
    (source / "package.json").write_text('{"scripts": {"postinstall": "node evil.js"}}', encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        validate_source_tree(source)
    assert exc.value.payload["code"] == "POLICY"
    (source / "package.json").unlink()
    (source / "remotion.config.ts").write_text("export default {};", encoding="utf-8")
    with pytest.raises(DomainError):
        validate_source_tree(source)
    (source / "remotion.config.ts").unlink()
    # Generated package names are reserved and must not crash snapshotting.
    for reserved in ("manifest.json", "bundle.lock.json", "PACKAGE.JSON"):
        (source / reserved).write_text("{}", encoding="utf-8")
        with pytest.raises(DomainError):
            validate_source_tree(source)
        (source / reserved).unlink()
    (source / "link.tsx").symlink_to(source / "Root.tsx")
    with pytest.raises(DomainError):
        validate_source_tree(source)


def test_props_validation_rejects_bad_types_and_unknown_keys(tmp_path):
    source = _write_source(tmp_path / "src")
    schema = load_source_config(source).props_schema
    validate_props(schema, {"title": "Okay", "accent": "#112233", "count": 2})
    for bad in (
        {"title": "x" * 21},
        {"title": "ok", "accent": "red"},
        {"title": "ok", "unknown": True},
        {"accent": "#112233"},
    ):
        with pytest.raises(DomainError) as exc:
            validate_props(schema, bad)
        assert exc.value.payload["code"] == "SCHEMA"
    # A malformed schema keyword type must be a typed SCHEMA error, not a
    # raw TypeError from Python iteration/comparison.
    for broken in (
        {"type": "object", "required": "title"},
        {"enum": 1},
        {"type": "object", "properties": []},
    ):
        with pytest.raises(DomainError) as exc:
            validate_props(broken, {"title": "ok"})
        assert exc.value.payload["code"] == "SCHEMA"


def test_build_is_deterministic_retains_source_and_trust_gates_render(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "remotion", "youtube_landscape")
    source = _write_source(tmp_path / "src")
    first = build_remotion_module(s, source, project.project_id)
    second = build_remotion_module(s, source, project.project_id)
    assert first["sha256"] == second["sha256"]
    assert first["source_retained"] is True and first["trusted"] is False
    package = s.project_dir(project.project_id) / ".vidcraft" / "modules" / first["package_name"]
    info = inspect_package(package)
    assert info["manifest"].runtime.type == "remotion"
    assert info["manifest"].entrypoints[0].role.value == "scene"
    assert info["source_retained"] is True

    trust = TrustStore(tmp_path / "trust.json")
    with pytest.raises(DomainError) as exc:
        render_remotion_still(
            s, project.project_id, first["module_id"], first["module_hash"],
            frame=0, trust_store=trust,
        )
    assert exc.value.payload["code"] == "VCM_UNTRUSTED"
    trust.approve(first["sha256"], level="local", package_id=first["module_id"])
    assert trust.is_trusted(first["sha256"])


def test_remotion_clip_backend_persists_across_reopen_and_prop_edit(tmp_path):
    s = _settings(tmp_path)
    project = create_project(s, "remotion", "youtube_landscape")
    source = _write_source(tmp_path / "src")
    built = build_remotion_module(s, source, project.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    _patch(s, trust, project.project_id, [
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "clip_id": "remotion0",
         "module_id": built["module_id"], "module_hash": built["module_hash"],
         "entrypoint": "scene", "backend": "remotion", "at_frame": 0,
         "duration_frames": 30, "props": {"title": "First"}},
    ], "add-remotion")
    reopened = load_project(s, project.project_id)
    _track, clip = reopened.find_clip("remotion0")
    assert isinstance(clip.vcm, VcmRef)
    assert clip.vcm.backend == "remotion" and clip.vcm.props["title"] == "First"
    _patch(s, trust, project.project_id, [
        {"op": "set_vcm_props", "clip_id": "remotion0", "props": {"title": "Second"}, "mode": "merge"},
    ], "edit-remotion")
    assert load_project(s, project.project_id).find_clip("remotion0")[1].vcm.props["title"] == "Second"
    # Unknown backend values are rejected by the typed op schema before apply.
    latest = load_project(s, project.project_id)
    rejected = timeline_tool.timeline_patch_impl(
        s, trust, PatchIn(
            project_id=project.project_id, base_revision=latest.revision,
            ops=[{"op": "add_vcm_clip", "track_id": "O1", "clip_id": "bad",
                  "module_id": built["module_id"], "module_hash": built["module_hash"],
                  "backend": "native-shell", "duration_frames": 10}],
            request_id="bad-backend", dry_run=False,
        ),
    )
    assert rejected["ok"] is False and rejected["error"]["code"] == "SCHEMA"


def test_remotion_frame_resource_requires_sidecar_digest_and_live_trust(tmp_path, monkeypatch):
    from PIL import Image

    from vidcraft.mcp import server as server_mod
    from vidcraft.mcp.tools.codevideo import _publish_remotion_still

    s = _settings(tmp_path)
    project = create_project(s, "frames", "youtube_landscape")
    source = _write_source(tmp_path / "src")
    built = build_remotion_module(s, source, project.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    cached_png = tmp_path / "cached.png"
    Image.new("RGB", (32, 18), (12, 34, 56)).save(cached_png)
    published = _publish_remotion_still(
        s, project.project_id, built["module_hash"],
        {"path": str(cached_png), "frame": 3, "key": "a" * 64},
    )
    monkeypatch.setattr(server_mod, "SETTINGS", s)
    monkeypatch.setattr(server_mod, "TRUST_STORE", trust)
    name = Path(published["path"]).name
    assert server_mod.frame_screenshot(project.project_id, "remotion", name) == cached_png.read_bytes()
    # Tampering the PNG invalidates the sidecar digest.
    Path(published["path"]).write_bytes(Path(published["path"]).read_bytes() + b"x")
    with pytest.raises(DomainError) as exc:
        server_mod.frame_screenshot(project.project_id, "remotion", name)
    assert exc.value.payload["code"] == "MEDIA"
    # Restore content, then revoke approval: the resource must refuse it.
    Path(published["path"]).write_bytes(cached_png.read_bytes())
    trust.revoke(built["sha256"])
    with pytest.raises(DomainError) as exc:
        server_mod.frame_screenshot(project.project_id, "remotion", name)
    assert exc.value.payload["code"] == "VCM_UNTRUSTED"


def test_sandbox_prefix_is_offline_read_only_and_env_clean():
    from vidcraft.remotion.worker import _bwrap_prefix, _remap_request_for_sandbox

    root = Path("/tmp/runtime")
    prefix = _bwrap_prefix(
        runtime_root=root, source_dir=Path("/tmp/source"),
        work_dir=Path("/tmp/work"), bundle_root=Path("/tmp/bundles"),
        browser_dir=Path("/tmp/browser"), node_bin=Path("/usr/bin/node"),
        timeout_sec=60,
    )
    assert "--unshare-net" in prefix or "--unshare-all" in prefix
    assert "--clearenv" in prefix
    assert "/runtime" in prefix and "/source" in prefix and "/work" in prefix and "/bundles" in prefix
    assert "/nodebin" in prefix
    assert prefix.count("--ro-bind") >= 4
    remapped = _remap_request_for_sandbox({
        "source_dir": "/host/source", "work_dir": "/host/work",
        "bundle_root": "/host/bundles", "browser_executable": "/host/chrome",
        "output": "/host/work/frame.png",
    }, Path("/host/source"), Path("/host/work"))
    assert remapped["source_dir"] == "/source"
    assert remapped["bundle_root"] == "/bundles"
    assert remapped["browser_executable"] == "/browser/chrome"
    assert remapped["output"] == "/work/frame.png"
    from vidcraft.remotion.worker import effective_sandbox_mode

    class _Policy:
        browser_isolation = "ISOLATION_REQUIRED"

    monkeypatch_env = {"VIDCRAFT_REMOTION_SANDBOX": "off"}
    import os

    previous = os.environ.get("VIDCRAFT_REMOTION_SANDBOX")
    os.environ["VIDCRAFT_REMOTION_SANDBOX"] = monkeypatch_env["VIDCRAFT_REMOTION_SANDBOX"]
    try:
        assert effective_sandbox_mode(_Policy()) == "required"
        assert effective_sandbox_mode(None, require_os_isolation=True) == "required"
    finally:
        if previous is None:
            os.environ.pop("VIDCRAFT_REMOTION_SANDBOX", None)
        else:
            os.environ["VIDCRAFT_REMOTION_SANDBOX"] = previous


def test_worker_cancellation_kills_process_tree_and_cleans_paths(tmp_path, monkeypatch):
    import time

    from vidcraft.remotion import worker as worker_mod

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    # Use the host Python as a fake "node" and a tiny long-running worker
    # script, so this regression needs no Node.js or Remotion install.
    (runtime / "worker.mjs").write_text(
        "import sys, time\nfrom pathlib import Path\n"
        "Path(sys.argv[2]).write_text('{\"ok\": true}')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        worker_mod, "require_remotion",
        lambda: {
            "configured": True, "runtime_root": str(runtime),
            "node_path": sys.executable, "browser_path": sys.executable,
            "remotion_version": "test",
        },
    )
    work = tmp_path / "work"
    work.mkdir()
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    started = time.perf_counter()
    with pytest.raises(DomainError) as exc:
        worker_mod.run_worker(
            {
                "action": "still", "source_dir": str(tmp_path), "work_dir": str(work),
                "bundle_root": str(bundles), "browser_executable": sys.executable,
            },
            timeout_sec=20, sandbox="off", cancel=lambda: time.perf_counter() - started > 0.25,
        )
    assert exc.value.payload["code"] == "CANCELLED"
    assert time.perf_counter() - started < 10
    assert not list(work.glob("request-*.json"))
    assert not (work / "response.json").exists()


def test_probe_missing_runtime_is_actionable_and_path_free(tmp_path, monkeypatch):
    from vidcraft.remotion import probe as probe_mod

    monkeypatch.setattr(probe_mod, "remotion_root", lambda: tmp_path / "missing-runtime")
    monkeypatch.setattr(probe_mod, "resolve_node", lambda: None)
    monkeypatch.setattr(probe_mod, "resolve_browser", lambda: None)
    report = probe_mod.probe_remotion()
    assert report["configured"] is False
    assert {"node", "worker", "remotion-packages", "browser"} <= set(report["missing"])
    assert "runtime_root" not in report and "browser_path" not in report
    assert "Remotion License" in report["license_notice"]
    with pytest.raises(DomainError) as exc:
        probe_mod.require_remotion()
    assert exc.value.payload["code"] == "NEEDS_EXTRA"
    assert exc.value.payload["details"]["missing"]


def test_required_sandbox_never_falls_back_to_direct(tmp_path, monkeypatch):
    from vidcraft.remotion import worker as worker_mod

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "worker.mjs").write_text("// fake\n", encoding="utf-8")
    monkeypatch.setattr(
        worker_mod, "require_remotion",
        lambda: {
            "configured": True, "runtime_root": str(runtime),
            "node_path": sys.executable, "browser_path": sys.executable,
            "remotion_version": "test",
        },
    )
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: "/usr/bin/bwrap" if name == "bwrap" else None)
    calls = []

    def fake_execute(argv, **kwargs):
        calls.append(argv)
        return 1, "bwrap: setting up uid map: Permission denied", False, False

    monkeypatch.setattr(worker_mod, "_execute", fake_execute)
    work = tmp_path / "work"
    work.mkdir()
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    request = {
        "action": "still", "source_dir": str(tmp_path), "work_dir": str(work),
        "bundle_root": str(bundles), "browser_executable": sys.executable,
    }
    with pytest.raises(DomainError) as exc:
        worker_mod.run_worker(request, timeout_sec=20, sandbox="required")
    assert exc.value.payload["code"] == "SANDBOX_UNAVAILABLE"
    assert len(calls) == 1 and "bwrap" in calls[0][0]
    # best_effort retries direct once and reports the fallback honestly.
    calls.clear()

    def fake_direct(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 1:
            return 1, "bwrap: setting up uid map: Permission denied", False, False
        (work / "response.json").write_text('{"ok": true, "action": "still"}', encoding="utf-8")
        return 0, "", False, False

    monkeypatch.setattr(worker_mod, "_execute", fake_direct)
    result = worker_mod.run_worker(request, timeout_sec=20, sandbox="best_effort")
    assert result["_adapter"]["sandbox"] == "direct"
    assert len(calls) == 2 and "bwrap" in calls[0][0] and "bwrap" not in calls[1][0]


def test_persistent_still_cache_detects_corruption_and_malformed_meta(tmp_path, monkeypatch):
    from vidcraft.remotion import service as service_mod

    s = _settings(tmp_path)
    project = create_project(s, "still-cache", "youtube_landscape")
    source = _write_source(tmp_path / "src")
    built = build_remotion_module(s, source, project.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    calls = {"n": 0}

    def fake_worker(request, **kwargs):
        calls["n"] += 1
        out = Path(request["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        from PIL import Image

        Image.new("RGB", (64, 36), (calls["n"] * 10 % 255, 0, 0)).save(out)
        return {
            "ok": True, "action": "still", "frame": request["frame"],
            "bundle_reused": True, "_adapter": {"sandbox": "bwrap"},
            "work_output": str(out), "work_dir": str(out.parent),
        }

    monkeypatch.setattr(service_mod, "run_worker_still_persistent", fake_worker)
    monkeypatch.setattr(service_mod, "require_remotion", lambda: {
        "configured": True, "runtime_root": str(tmp_path),
        "node_path": sys.executable, "browser_path": sys.executable,
        "remotion_version": "4.0.551", "browser_version": "test",
        "runtime_fingerprint": "fp-1",
    })
    first = render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=0, trust_store=trust,
    )
    assert first["cache_hit"] is False and calls["n"] == 1
    second = render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=0, trust_store=trust,
    )
    assert second["cache_hit"] is True and calls["n"] == 1
    cached = Path(first["path"])
    before = cached.read_bytes()
    corrupted = bytes([before[0] ^ 0xFF]) + before[1:]
    cached.write_bytes(corrupted)
    third = render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=0, trust_store=trust,
    )
    assert third["cache_hit"] is False and calls["n"] == 2
    assert cached.read_bytes() != corrupted
    # Malformed non-object metadata is a miss, never an AttributeError.
    Path(second["path"]).with_name("meta.json").write_text("[]", encoding="utf-8")
    fourth = render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=0, trust_store=trust,
    )
    assert fourth["cache_hit"] is False
    assert calls["n"] == 3


def test_remotion_preview_accepts_explicit_trusted_package_path(tmp_path, monkeypatch):
    import shutil

    from vidcraft.remotion import service as service_mod

    s = _settings(tmp_path)
    p1 = create_project(s, "one", "youtube_landscape")
    p2 = create_project(s, "two", "youtube_landscape")
    source = _write_source(tmp_path / "src")
    built = build_remotion_module(s, source, p1.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    original = s.project_dir(p1.project_id) / ".vidcraft" / "modules" / built["package_name"]
    copy = tmp_path / "imported.vcm"
    shutil.copyfile(original, copy)

    def fake_worker(request, **kwargs):
        out = Path(request["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        from PIL import Image

        Image.new("RGB", (64, 36), (1, 2, 3)).save(out)
        return {
            "ok": True, "action": "still", "frame": request["frame"],
            "bundle_reused": True, "_adapter": {"sandbox": "bwrap"},
            "work_output": str(out), "work_dir": str(out.parent),
        }

    monkeypatch.setattr(service_mod, "run_worker_still_persistent", fake_worker)
    monkeypatch.setattr(service_mod, "require_remotion", lambda: {
        "configured": True, "runtime_root": str(tmp_path),
        "node_path": sys.executable, "browser_path": sys.executable,
        "remotion_version": "4.0.551", "browser_version": "test",
        "runtime_fingerprint": "fp-1",
    })
    # Hash mismatch must be rejected before any worker runs.
    with pytest.raises(DomainError) as exc:
        render_remotion_still(
            s, p2.project_id, built["module_id"], "sha256:" + "b" * 64,
            frame=0, trust_store=trust, package_path=copy,
        )
    assert exc.value.payload["code"] in {"VCM_HASH_MISMATCH", "VCM_MODULE_MISSING"}
    # A trusted package cannot be previewed under a different module_id.
    with pytest.raises(DomainError):
        render_remotion_still(
            s, p2.project_id, "org.example.Other",
            built["module_hash"], frame=0, trust_store=trust, package_path=copy,
        )
    data = render_remotion_still(
        s, p2.project_id, built["module_id"], built["module_hash"],
        frame=1, trust_store=trust, package_path=copy,
    )
    assert data["cache_hit"] is False and Path(data["path"]).is_file()


@pytest.mark.skipif(
    not pytest.importorskip("shutil").which("node"),
    reason="Node.js not installed",
)
def test_remotion_player_builds_with_image_and_css_imports(tmp_path):
    from vidcraft.remotion.probe import probe_remotion

    if not probe_remotion().get("configured"):
        pytest.skip("optional Remotion runtime not installed in this environment")
    from vidcraft.remotion.service import build_remotion_player

    s = _settings(tmp_path)
    project = create_project(s, "player-assets", "youtube_landscape")
    from PIL import Image

    source = _write_source(tmp_path / "src-player")
    Image.new("RGB", (8, 8), (250, 10, 10)).save(source / "swatch.png")
    (source / "style.css").write_text("body { background: #000; }\n", encoding="utf-8")
    (source / "Composition.tsx").write_text(
        "import React from 'react';\n"
        "import './style.css';\n"
        "import swatch from './swatch.png';\n"
        "export const TestCompComposition: React.FC<{title: string}> = ({title}) => "
        "<div><img src={swatch} width={8} height={8} /><span>{title}</span></div>;\n",
        encoding="utf-8",
    )
    built = build_remotion_module(s, source, project.project_id)
    trust = TrustStore(tmp_path / "trust.json")
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    data = build_remotion_player(
        s, project.project_id, built["module_id"], built["module_hash"],
        trust_store=trust,
    )
    html = Path(data["path"]).read_text(encoding="utf-8")
    assert "data:image/png;base64," in html
    assert "TestCompComposition" in html or data["bytes"] > 1000


def _install_fake_still_worker(monkeypatch, tmp_path, calls):
    from PIL import Image

    from vidcraft.remotion import service as service_mod

    def fake_worker(request, **kwargs):
        source_dir = Path(request["source_dir"])
        files = sorted(
            path.relative_to(source_dir).as_posix()
            for path in source_dir.rglob("*")
            if path.is_file()
        )
        try:
            config = json.loads(
                (source_dir / "composition.json").read_text(encoding="utf-8")
            )
        except Exception as exc:  # noqa: BLE001
            config = {"invalid": f"{type(exc).__name__}: {exc}"}
        from vidcraft.codevideo.build import source_tree_hash

        actual_hash = source_tree_hash(source_dir, exclude=())[0]
        calls.append({
            "source_dir": source_dir,
            "session_key": kwargs.get("session_key"),
            "actual_tree_hash": actual_hash,
            "composition": config.get("composition"),
            "files": files,
            "sizes": {
                rel: (source_dir / rel).stat().st_size
                for rel in files
            },
        })
        out = Path(request["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 36), (len(calls) * 17 % 255, 0, 0)).save(out)
        return {
            "ok": True, "action": "still", "frame": request["frame"],
            "bundle_reused": False, "_adapter": {"sandbox": "bwrap"},
            "work_output": str(out), "work_dir": request["work_dir"],
        }

    monkeypatch.setattr(service_mod, "run_worker_still_persistent", fake_worker)
    monkeypatch.setattr(service_mod, "require_remotion", lambda: {
        "configured": True, "runtime_root": str(tmp_path),
        "node_path": sys.executable, "browser_path": sys.executable,
        "remotion_version": "4.0.551", "browser_version": "test",
        "runtime_fingerprint": "fp-1",
    })
    return service_mod


def _locked_remotion_tree_hash(s, project_id: str, package_name: str) -> str:
    from vidcraft.codevideo.package import read_package_lock

    package = s.project_dir(project_id) / ".vidcraft" / "modules" / package_name
    lock = read_package_lock(package, compiler_name="vidcraft-remotion-package")
    assert lock is not None
    return lock["source_tree_hash"]


def test_remotion_cached_source_repairs_tampering_and_symlinks(tmp_path, monkeypatch):
    from vidcraft.codevideo.build import source_tree_hash
    from vidcraft.remotion.service import _remotion_cache

    s = _settings(tmp_path)
    project = create_project(s, "remotion-cache", "youtube_landscape")
    source = _write_source(tmp_path / "src")
    built = build_remotion_module(s, source, project.project_id)
    expected_hash = _locked_remotion_tree_hash(s, project.project_id, built["package_name"])
    trust = TrustStore(tmp_path / "trust.json")
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    calls: list[dict] = []
    _install_fake_still_worker(monkeypatch, tmp_path, calls)
    cached_source = _remotion_cache(s) / "sources" / built["sha256"]

    first = render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=0, trust_store=trust,
    )
    assert first["cache_hit"] is False
    assert len(calls) == 1
    assert calls[0]["source_dir"] == cached_source
    assert calls[0]["actual_tree_hash"] == expected_hash
    assert calls[0]["composition"] == "TestComp"
    original_root = (cached_source / "Root.tsx").read_bytes()
    original_config = (cached_source / "composition.json").read_text(encoding="utf-8")

    # Mutate a cached source file.
    (cached_source / "Root.tsx").write_text("tampered();", encoding="utf-8")
    render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=1, trust_store=trust,
    )
    assert len(calls) == 2
    assert calls[1]["actual_tree_hash"] == expected_hash
    assert (cached_source / "Root.tsx").read_bytes() == original_root
    assert calls[1]["session_key"] != calls[0]["session_key"]

    # Add an extra file to the cached tree.
    (cached_source / "Injected.tsx").write_text("export const x = 1;", encoding="utf-8")
    render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=2, trust_store=trust,
    )
    assert len(calls) == 3
    assert calls[2]["actual_tree_hash"] == expected_hash
    assert "Injected.tsx" not in calls[2]["files"]
    assert not (cached_source / "Injected.tsx").exists()
    assert calls[2]["session_key"] != calls[1]["session_key"]

    # Corrupt composition.json.
    (cached_source / "composition.json").write_text("{}", encoding="utf-8")
    render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=3, trust_store=trust,
    )
    assert len(calls) == 4
    assert calls[3]["composition"] == "TestComp"
    assert calls[3]["actual_tree_hash"] == expected_hash
    assert (cached_source / "composition.json").read_text(encoding="utf-8") == original_config
    assert calls[3]["session_key"] != calls[2]["session_key"]

    # Reject a symlink substituted for a cached source file.
    outside = tmp_path / "outside.tsx"
    outside.write_text("export const outside = 1;", encoding="utf-8")
    (cached_source / "Root.tsx").unlink()
    (cached_source / "Root.tsx").symlink_to(outside)
    render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=4, trust_store=trust,
    )
    assert len(calls) == 5
    assert calls[4]["actual_tree_hash"] == expected_hash
    assert calls[4]["session_key"] != calls[3]["session_key"]
    assert not (cached_source / "Root.tsx").is_symlink()
    assert (cached_source / "Root.tsx").read_bytes() == original_root
    assert source_tree_hash(cached_source, exclude=())[0] == expected_hash


def test_remotion_cache_revocation_and_reapproval_revalidates(tmp_path, monkeypatch):
    from vidcraft.remotion.service import _remotion_cache

    s = _settings(tmp_path)
    project = create_project(s, "remotion-revoke", "youtube_landscape")
    built = build_remotion_module(s, _write_source(tmp_path / "src"), project.project_id)
    expected_hash = _locked_remotion_tree_hash(s, project.project_id, built["package_name"])
    trust = TrustStore(tmp_path / "trust.json")
    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    calls: list[dict] = []
    _install_fake_still_worker(monkeypatch, tmp_path, calls)
    cached_source = _remotion_cache(s) / "sources" / built["sha256"]

    render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=0, trust_store=trust,
    )
    assert len(calls) == 1
    trust.revoke(built["sha256"])
    (cached_source / "Composition.tsx").write_text("tampered", encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        render_remotion_still(
            s, project.project_id, built["module_id"], built["module_hash"],
            frame=1, trust_store=trust,
        )
    assert exc.value.payload["code"] == "VCM_UNTRUSTED"
    assert len(calls) == 1
    assert (cached_source / "Composition.tsx").read_text(encoding="utf-8") == "tampered"

    trust.approve(built["sha256"], level="local", package_id=built["module_id"])
    render_remotion_still(
        s, project.project_id, built["module_id"], built["module_hash"],
        frame=1, trust_store=trust,
    )
    assert len(calls) == 2
    assert calls[1]["actual_tree_hash"] == expected_hash


def _package_variant(tmp_path: Path, original: Path, name: str, mutate_lock) -> Path:
    from vidcraft.codevideo.package import build_package, extract_package

    unpacked = tmp_path / f"unpacked-{name}"
    extract_package(original, unpacked)
    mutate_lock(unpacked)
    return build_package(unpacked, tmp_path / f"{name}.vcm")


def test_remotion_missing_or_invalid_lock_falls_back_to_private_source(tmp_path, monkeypatch):
    from vidcraft.remotion.service import _remotion_cache

    s = _settings(tmp_path)
    project = create_project(s, "remotion-fallback", "youtube_landscape")
    built = build_remotion_module(s, _write_source(tmp_path / "src"), project.project_id)
    original = s.project_dir(project.project_id) / ".vidcraft" / "modules" / built["package_name"]
    expected_hash = _locked_remotion_tree_hash(s, project.project_id, built["package_name"])
    calls: list[dict] = []
    _install_fake_still_worker(monkeypatch, tmp_path, calls)
    trust = TrustStore(tmp_path / "trust.json")

    def remove_lock(unpacked: Path) -> None:
        (unpacked / "bundle.lock.json").unlink()

    def corrupt_lock(unpacked: Path) -> None:
        (unpacked / "bundle.lock.json").write_text("{not json", encoding="utf-8")

    def wrong_compiler(unpacked: Path) -> None:
        lock_path = unpacked / "bundle.lock.json"
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        lock["compiler"] = {"name": "vidcraft-copy-build", "version": "1", "bundler": None}
        lock_path.write_text(json.dumps(lock), encoding="utf-8")

    variants = [
        ("missing-lock", remove_lock),
        ("corrupt-lock", corrupt_lock),
        ("wrong-compiler", wrong_compiler),
    ]
    for index, (name, mutate) in enumerate(variants):
        variant = _package_variant(tmp_path, original, name, mutate)
        variant_sha = str(inspect_package(variant)["sha256"])
        assert variant_sha != built["sha256"]
        trust.approve(variant_sha, level="local", package_id=built["module_id"])
        for frame in (index, index + 10):
            data = render_remotion_still(
                s, project.project_id, built["module_id"], f"sha256:{variant_sha}",
                frame=frame, trust_store=trust, package_path=variant,
            )
            assert data["cache_hit"] is False
            call = calls[-1]
            source_dir = Path(call["source_dir"])
            sources_root = _remotion_cache(s) / "sources"
            assert sources_root not in source_dir.parents
            assert source_dir.name == "source"
            assert not (sources_root / variant_sha).exists()
            assert call["actual_tree_hash"] == expected_hash
            assert call["composition"] == "TestComp"
        # Private work dirs are per-call: the persistent session key must
        # change so a later still never reuses a deleted source path.
        assert calls[-1]["session_key"] != calls[-2]["session_key"]


def test_read_package_lock_rejects_oversized_and_unsupported_entries(
    tmp_path, monkeypatch,
) -> None:
    import zipfile

    from vidcraft.codevideo.package import read_package_lock

    s = _settings(tmp_path)
    project = create_project(s, "remotion-lock-read", "youtube_landscape")
    built = build_remotion_module(s, _write_source(tmp_path / "src"), project.project_id)
    package = s.project_dir(project.project_id) / ".vidcraft" / "modules" / built["package_name"]
    assert read_package_lock(package, compiler_name="vidcraft-remotion-package") is not None
    assert read_package_lock(package, max_bytes=1) is None

    original_open = zipfile.ZipFile.open

    def raise_unsupported(self, name, *args, **kwargs):
        if getattr(name, "filename", name) == "bundle.lock.json":
            raise NotImplementedError("unsupported compression")
        return original_open(self, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", raise_unsupported)
    assert read_package_lock(package) is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock semantics")
def test_remotion_concurrent_restore_leaves_complete_tree(tmp_path, monkeypatch):
    import shutil
    import tempfile
    import threading

    from vidcraft.codevideo.build import source_tree_hash
    from vidcraft.remotion import service as service_mod
    from vidcraft.remotion.service import _remotion_cache

    s = _settings(tmp_path)
    project = create_project(s, "remotion-concurrent", "youtube_landscape")
    built = build_remotion_module(s, _write_source(tmp_path / "src"), project.project_id)
    package = s.project_dir(project.project_id) / ".vidcraft" / "modules" / built["package_name"]
    expected_hash = _locked_remotion_tree_hash(s, project.project_id, built["package_name"])
    target = _remotion_cache(s) / "sources" / built["sha256"]

    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def _restore() -> None:
        try:
            with tempfile.TemporaryDirectory(dir=tmp_path) as work_name:
                barrier.wait(timeout=5)
                source, tree_hash, identity = service_mod._cached_source(
                    s, package, built["sha256"], Path(work_name)
                )
                assert source == target
                assert tree_hash == expected_hash
                assert identity.startswith("cached:")
                assert source_tree_hash(source, exclude=())[0] == expected_hash
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_restore) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert target.is_dir() and not target.is_symlink()
    assert source_tree_hash(target, exclude=())[0] == expected_hash
    assert not list((_remotion_cache(s) / "sources").glob(".src-*"))
    assert not list((_remotion_cache(s) / "sources").glob(".old-*"))
    shutil.rmtree(target)
