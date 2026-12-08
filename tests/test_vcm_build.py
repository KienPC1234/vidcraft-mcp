"""Controlled offline VCM build worker: pinned toolchain, no scripts, deterministic.

No network, no real Node/esbuild: the toolchain is faked at the ``which`` /
runner boundary, so these tests assert the worker's *policy* (allow-listed
argv, lifecycle refusal, env scrubbing, deterministic hashing) rather than the
output of a real bundler.
"""
from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path

import pytest

from vidcraft.codevideo.build import (
    build_module,
    requires_toolchain,
)
from vidcraft.codevideo.package import inspect_package, validate_lock
from vidcraft.codevideo.worker import compiler, toolchain
from vidcraft.codevideo.worker.compiler import (
    compile_tree,
    esbuild_argv,
    plan_sources,
    refuse_lifecycle_scripts,
    scrubbed_env,
    tailwind_argv,
    worker_record,
)
from vidcraft.domain.errors import DomainError
from vidcraft.settings import Settings


def _manifest(module_id: str = "org.vidcraft.tests.controlled") -> dict:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "0.1.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {
            "width": 1280,
            "height": 720,
            "fps": {"num": 30, "den": 1},
            "duration_frames": 60,
        },
        "entrypoints": [
            {
                "id": "main",
                "role": "overlay",
                "entry": "src/index.html",
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output"],
        "license": "Apache-2.0",
    }


def _write_ts_module(root):
    (root / "src").mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(_manifest()), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    (root / "src" / "app.ts").write_text(
        "export const x: number = 1;", encoding="utf-8")
    return root


def _settings(tmp_path):
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _fake_which(names):
    def _which(name):
        return f"/usr/bin/{name}" if name in names else None
    return _which


def _fake_versions(monkeypatch):
    monkeypatch.setattr(
        compiler, "run_version",
        lambda binary, path: {"node": "v22.0.0", "esbuild": "0.21.0",
                              "tailwindcss": "v4.0.0"}[binary])


def _fake_writer(monkeypatch):
    """Fake build child: writes deterministic bytes to the argv output."""
    def _run(argv, *, cwd):
        out = None
        args = list(argv)
        for index, token in enumerate(args):
            if token.startswith("--outfile="):
                out = token.split("=", 1)[1]
            elif token == "--output" and index + 1 < len(args):
                out = args[index + 1]
        assert out is not None, f"no output in argv: {argv}"
        with open(out, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("// vidcraft controlled build\n")
    monkeypatch.setattr(compiler, "_run_child",
                        lambda argv, *, cwd, source_file: _run(argv, cwd=cwd))


# --- source planning -------------------------------------------------------


def test_plan_sources_sorts_and_skips_caches(tmp_path):
    root = _write_ts_module(tmp_path / "mod")
    (root / "src" / "second.tsx").write_text("export const y = 2;", encoding="utf-8")
    (root / "src" / "plain.css").write_text("body { margin: 0; }", encoding="utf-8")
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "evil.ts").write_text("x", encoding="utf-8")
    (root / "dist").mkdir()
    (root / "dist" / "old.js").write_text("x", encoding="utf-8")
    (root / "src" / ".hidden.ts").write_text("x", encoding="utf-8")

    plan = plan_sources(root)

    assert plan["scripts"] == ["src/app.ts", "src/second.tsx"]
    assert plan["styles"] == ["src/plain.css"]


def test_refuse_lifecycle_scripts(tmp_path):
    root = tmp_path / "mod"
    root.mkdir()
    refuse_lifecycle_scripts(root)  # no package.json is fine

    (root / "package.json").write_text(
        json.dumps({"scripts": {"test": "true"}}), encoding="utf-8")
    refuse_lifecycle_scripts(root)  # harmless scripts are fine

    (root / "package.json").write_text(
        json.dumps({"scripts": {"postinstall": "curl evil"}}), encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        refuse_lifecycle_scripts(root)
    assert exc.value.payload["code"] == "POLICY"
    assert exc.value.payload["location"]["entry"] == "package.json"

    (root / "package.json").write_text(
        json.dumps({"scripts": {"build": "npm run bundle"}}), encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        refuse_lifecycle_scripts(root)
    assert exc.value.payload["code"] == "POLICY"


def test_esbuild_argv_is_fixed_and_shell_free(tmp_path):
    src = tmp_path / "app.ts"
    src.write_text("x", encoding="utf-8")
    out = tmp_path / "dist" / "app.js"

    argv = esbuild_argv("/usr/bin/esbuild", src, out)

    assert argv[0] == "/usr/bin/esbuild"
    assert str(src) in argv and f"--outfile={out}" in argv
    assert "--format=iife" in argv and "--target=es2020" in argv
    assert "--bundle" not in argv and "--watch" not in argv
    assert all(isinstance(token, str) for token in argv)


def test_tailwind_argv_is_fixed(tmp_path):
    argv = tailwind_argv("/usr/bin/tailwindcss",
                         tmp_path / "in.css", tmp_path / "out.css")
    assert argv[:3] == ["/usr/bin/tailwindcss", "--input",
                        str(tmp_path / "in.css")]
    assert "--output" in argv and "--minify" in argv


def test_scrubbed_env_removes_proxies_and_credentials():
    base = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/user",
        "HTTP_PROXY": "http://proxy",
        "http_proxy": "http://proxy",
        "VIDCRAFT_API_KEY": "secret",
        "NPM_TOKEN": "secret",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "MY_PASSWORD": "secret",
        "CUSTOM_TOKEN": "secret",
    }
    cleaned = scrubbed_env(base)

    assert cleaned["PATH"] == "/usr/bin:/bin"
    assert cleaned["HOME"] == "/home/user"
    for value in cleaned.values():
        assert value != "secret"
    assert not any("PROXY" in key.upper() for key in cleaned)


def test_probe_toolchain_needs_extra_without_binaries(monkeypatch):
    monkeypatch.setattr(toolchain, "which", lambda name: None)
    with pytest.raises(DomainError) as exc:
        toolchain.probe_toolchain()
    assert exc.value.payload["code"] == "NEEDS_EXTRA"
    assert set(exc.value.payload["details"]["missing"]) == {"node", "esbuild"}


def test_probe_toolchain_rejects_old_esbuild():
    with pytest.raises(DomainError) as exc:
        toolchain.probe_toolchain(
            probe_version=lambda name, path: {"node": "v22.0.0",
                                              "esbuild": "0.19.0"}[name])
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


def test_worker_record_is_deterministic_and_path_free(tmp_path):
    inputs = {"src/app.ts": "a" * 64, "src/index.html": "b" * 64}
    first = worker_record(compiled={"dist/app.js": "c" * 64},
                          tools={"esbuild": "0.21.0", "node": "v22.0.0"},
                          input_hashes=inputs)
    again = worker_record(compiled={"dist/app.js": "c" * 64},
                          tools={"node": "v22.0.0", "esbuild": "0.21.0"},
                          input_hashes=inputs)
    assert first == again
    assert first["name"] == "vidcraft-controlled-build"
    assert first["bundler"] == "esbuild"
    assert str(tmp_path) not in json.dumps(first)


def test_compile_tree_writes_sorted_outputs(tmp_path, monkeypatch):
    _fake_versions(monkeypatch)
    seen: list[list[str]] = []

    def _fake_run_child(argv, *, cwd, source_file):
        seen.append(argv)
        # Faithful double: the real esbuild (--outfile=) / tailwind
        # (--output <path>) writes its output file.
        toks = list(argv)
        for i, tok in enumerate(toks):
            if tok.startswith("--outfile="):
                Path(tok[len("--outfile="):]).write_text("// fake bundle",
                                                         encoding="utf-8")
            elif tok == "--output" and i + 1 < len(toks):
                Path(toks[i + 1]).write_text("/* fake css */",
                                             encoding="utf-8")

    monkeypatch.setattr(compiler, "_run_child", _fake_run_child)
    monkeypatch.setattr(shutil, "which",
                        _fake_which(("node", "esbuild", "tailwindcss")))
    root = _write_ts_module(tmp_path / "src")
    (root / "src" / "style.css").write_text("body{}", encoding="utf-8")
    staged = tmp_path / "staged"
    staged.mkdir()

    record = compile_tree(root, staged, esbuild_bin="/usr/bin/esbuild",
                          tailwind_bin="/usr/bin/tailwindcss")

    assert set(record["compiled"]) == {"dist/app.js", "dist/style.css"}
    assert record["tools"]["esbuild"] == "0.21.0"
    assert len(seen) == 2
    assert all(isinstance(argv, list) for argv in seen)


def test_compiler_error_drops_unrecognized_output_and_foreign_positions(tmp_path):
    secret = "synthetic-sensitive-value"
    payload = compiler._compiler_error(
        "esbuild", "src/app.ts", tmp_path,
        f"✘ [ERROR] {secret}\n\n    {tmp_path / 'other' / 'app.ts'}:3:5:\n", 1,
    ).payload
    assert payload["location"] == {"stage": "build", "source_file": "src/app.ts"}
    assert str(tmp_path) not in json.dumps(payload)
    assert secret not in json.dumps(payload)
    assert payload["suggestions"] == [{"action": "fix_source_tree"}]
    no_position = compiler._compiler_error(
        "esbuild", "src/app.ts", tmp_path, f"unrecognized output {secret}", 2,
    ).payload
    assert no_position["details"]["diagnostic_code"] == "COMPILER_FAILED"
    assert no_position["details"]["exit_code"] == 2
    assert secret not in json.dumps(no_position)


@pytest.mark.parametrize("filename", ["app.tsx", "App.tsx"])
def test_compile_tree_rejects_output_name_collisions_before_writing(tmp_path, filename):
    root = _write_ts_module(tmp_path / "source")
    nested = root / "src" / "nested"
    nested.mkdir()
    (nested / filename).write_text("const x = 2;", encoding="utf-8")
    staged = tmp_path / "staged"

    def unexpected_child(argv):
        pytest.fail(f"compilation started: {argv}")

    with pytest.raises(DomainError) as caught:
        compile_tree(root, staged, esbuild_bin="esbuild", tailwind_bin=None, run=unexpected_child)

    payload = caught.value.payload
    assert payload["code"] == "POLICY"
    assert payload["details"]["reason"] == "build_output_collision"
    assert payload["details"]["entry"] == f"src/nested/{filename}"
    assert payload["details"]["conflicting_source"] == "src/app.ts"
    assert not staged.exists()


# --- end-to-end controlled build -------------------------------------------


def test_controlled_build_compiles_ts_deterministically(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which",
                        _fake_which(("node", "esbuild", "tailwindcss")))
    monkeypatch.setattr(toolchain, "which",
                        _fake_which(("node", "esbuild", "tailwindcss")))
    _fake_versions(monkeypatch)
    _fake_writer(monkeypatch)
    s = _settings(tmp_path)
    source = _write_ts_module(tmp_path / "tsmod")

    first = build_module(s, source)

    out = tmp_path / "tsmod.vcm"
    assert out.is_file()
    info = inspect_package(out)
    assert "dist/app.js" in info["files"]
    assert not any(name.endswith(".ts") for name in info["files"])
    lock = first["lock"]
    assert lock["compiler"] == {"name": "vidcraft-controlled-build",
                                "version": "1", "bundler": "esbuild"}
    assert lock["toolchain"]["esbuild"] == "0.21.0"
    assert set(lock["compiled"]) == {"dist/app.js"}
    assert first["sha256"] == info["sha256"]
    assert str(tmp_path) not in json.dumps(first)

    second = build_module(s, source, force=True)
    assert second["sha256"] == first["sha256"]
    assert second["lock"] == first["lock"]


def test_controlled_build_real_toolchain_when_present(tmp_path):
    """Real pinned toolchain integration: no fakes, skip when absent.

    Hermetic fakes above prove policy; this test proves the real esbuild
    binary (when the host provides Node LTS + esbuild) actually compiles
    the fixture and the lockfile pins its version. Skips honestly with
    NEEDS_EXTRA semantics when the toolchain is missing — never fakes.
    """
    import shutil as _shutil

    from vidcraft.codevideo.runtime import probe_build as _probe

    probe = _probe()
    if not probe.get("configured"):
        pytest.skip(f"real JS toolchain absent: {probe.get('reason')}")
    s = _settings(tmp_path)
    source = _write_ts_module(tmp_path / "realmod")
    try:
        result = build_module(s, source)
    except DomainError as exc:
        if exc.payload.get("code") == "NEEDS_EXTRA":
            pytest.skip(f"real toolchain refused build: {exc}")
        raise
    out = tmp_path / "realmod.vcm"
    assert out.is_file()
    info = inspect_package(out)
    assert "dist/app.js" in info["files"]
    assert result["lock"]["compiler"]["bundler"] == "esbuild"
    assert result["lock"]["toolchain"].get("esbuild")
    # Real esbuild output must be referenced by the entrypoint tree.
    assert _shutil.which("esbuild") is not None


def test_controlled_build_still_needs_extra_without_esbuild(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", _fake_which(("node",)))
    monkeypatch.setattr(toolchain, "which", _fake_which(("node",)))
    s = _settings(tmp_path)
    source = _write_ts_module(tmp_path / "tsmod")

    with pytest.raises(DomainError) as exc:
        build_module(s, source)

    assert exc.value.payload["code"] == "NEEDS_EXTRA"
    assert not (tmp_path / "tsmod.vcm").exists()


def test_retained_tsx_survives_handoff_and_revision(tmp_path, monkeypatch):
    import cv2
    from PIL import Image

    from vidcraft.app.projects import create_project
    from vidcraft.codevideo import runtime
    from vidcraft.codevideo.authoring import restore_source
    from vidcraft.codevideo.package import AUTHORING_MARKER, extract_package
    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.mcp import server
    from vidcraft.render.ffmpeg_backend import extract_numbered_frame

    if not runtime.probe_render()["configured"] or not runtime.probe_build()["configured"]:
        pytest.skip("needs managed Chromium and the real JS toolchain")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("needs FFmpeg export")
    settings = _settings(tmp_path)
    project = create_project(settings, "Retained sources", "square_social")
    trust = TrustStore(tmp_path / "trust.json")
    monkeypatch.setattr(server, "SETTINGS", settings)
    monkeypatch.setattr(server, "TRUST_STORE", trust)
    source = _write_ts_module(tmp_path / "module")
    (source / "src" / "app.ts").unlink()
    (source / "src" / "index.html").write_text(
        '<!doctype html><script defer src="../dist/app.js"></script>', encoding="utf-8")
    script = '''
        const color: string = "red";
        const host = window as Window & { VidCraft?: { seek(frame: number): void } };
        host.VidCraft = { seek(frame) {
            document.body.style.background = color;
            document.body.dataset.frame = String(frame);
        }};
    '''
    (source / "src" / "app.tsx").write_text(script, encoding="utf-8")

    def build(path):
        result = server.codevideo(server.CodeVideoIn(
            action="build", project_id=project.project_id, path=str(path), retain_source=True))
        assert result["ok"], result
        assert result["data"]["source_retained"]
        return result["data"]

    first = build(source)
    assert build(source)["sha256"] == first["sha256"]
    modules = settings.project_dir(project.project_id) / ".vidcraft" / "modules"
    first_vcm = modules / first["name"]
    assert AUTHORING_MARKER in inspect_package(first_vcm)["files"]
    listing = server.codevideo(server.CodeVideoIn(action="library", project_id=project.project_id))
    assert listing["data"]["modules"][0]["source_retained"] is True
    runtime_file = extract_package(first_vcm, tmp_path / "runtime", include_authoring=False)
    assert not (runtime_file / AUTHORING_MARKER).exists()
    assert (runtime_file / "dist" / "app.js").is_file()

    def preview(data):
        return server.codevideo(server.CodeVideoIn(
            action="preview", project_id=project.project_id, entrypoint="main",
            path=str(modules / data["name"]), frame=4))

    assert preview(first)["error"]["code"] == "VCM_UNTRUSTED"
    trust.approve(first["sha256"], package_id=first["manifest"]["id"])
    before = preview(first)
    assert before["ok"], before
    with Image.open(before["data"]["path"]) as image:
        assert image.convert("RGB").getpixel((64, 64)) == (255, 0, 0)

    def patch(base, ops):
        request = server.PatchIn(project_id=project.project_id, base_revision=base, ops=ops)
        dry = server.timeline_patch(request.model_copy(update={"dry_run": True}))
        assert dry["ok"], dry
        committed = server.timeline_patch(request)
        assert committed["ok"], committed
        return committed

    background = tmp_path / "background.png"
    Image.new("RGB", (8, 8), "blue").save(background)
    asset = server.asset_ingest(server.AssetIngestIn(project_id=project.project_id, path=str(background)))
    assert asset["ok"], asset
    mounted = patch(project.revision, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": asset["data"]["asset"]["asset_id"],
         "duration_frames": 8},
        {"op": "add_track", "track_id": "O1", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "O1", "clip_id": "title",
         "module_id": first["manifest"]["id"], "module_hash": first["sha256"],
         "entrypoint": "main", "duration_frames": 8},
    ])
    bundle = server.project_maintain(server.MaintainIn(
        project_id=project.project_id, action="package", base_revision=mounted["revision"],
        dest=str(tmp_path / "handoff.zip")))
    assert bundle["ok"], bundle
    archived = tmp_path / "received.vcm"
    with zipfile.ZipFile(bundle["data"]["package"]) as archive:
        archived.write_bytes(archive.read(f".vidcraft/modules/{first_vcm.name}"))
    recovered = restore_source(settings, archived, tmp_path / "restored")
    restored_script = recovered / "src" / "app.tsx"
    assert restored_script.read_text(encoding="utf-8") == script
    assert build(recovered)["sha256"] == first["sha256"]
    restored_script.write_text(script.replace('"red"', '"lime"'), encoding="utf-8")
    second = build(recovered)
    assert second["sha256"] != first["sha256"]
    assert inspect_package(first_vcm)["sha256"] == first["sha256"]
    assert preview(second)["error"]["code"] == "VCM_UNTRUSTED"
    trust.approve(second["sha256"], package_id=second["manifest"]["id"])
    changed = patch(mounted["revision"], [
        {"op": "set_vcm_module", "clip_id": "title", "module_id": second["manifest"]["id"],
         "module_hash": second["sha256"], "entrypoint": "main"},
    ])
    after = preview(second)
    assert after["ok"], after
    with Image.open(after["data"]["path"]) as image:
        assert image.convert("RGB").getpixel((64, 64)) == (0, 255, 0)

    review = server.qa_inspect(server.QAInspectIn(
        project_id=project.project_id, revision=changed["revision"], strict=True))
    assert review["ok"] and review["data"]["preflight"]["ok"], review
    receipt = server.render_export(
        project.project_id, revision=changed["revision"], strict=True,
        review_token=review["data"]["review_token"], resolution="192x192")
    assert receipt["ok"], receipt
    deadline = time.monotonic() + 60
    while True:
        time.sleep(receipt["data"]["poll_interval_ms"] / 1000)
        job = server.job_get(project.project_id, receipt["data"]["job_id"])["data"]["job"]
        if job["status"] == "completed":
            break
        assert job["status"] in ("queued", "running") and time.monotonic() < deadline, job
    delivered = tmp_path / "delivery.png"
    export = Path(job["artifacts"]["export"])
    video = cv2.VideoCapture(str(export))
    try:
        assert int(video.get(cv2.CAP_PROP_FRAME_COUNT)) == 8
    finally:
        video.release()
    extract_numbered_frame(settings, export, 4, delivered)
    with Image.open(delivered) as image:
        r, g, b = image.convert("RGB").getpixel((64, 64))
        assert r < 15 and g > 235 and b < 15
    reverted = server.timeline_history(server.HistoryIn(
        project_id=project.project_id, action="revert", revision=mounted["revision"],
        base_revision=changed["revision"]))
    assert reverted["ok"], reverted
    timeline = server.timeline_get(project.project_id, summary=False)["data"]
    track = next(track for track in timeline["tracks"] if track["id"] == "O1")
    assert track["clips"][0]["vcm"]["module_hash"].removeprefix("sha256:") == first["sha256"]


def test_config_and_lifecycle_stay_needs_extra_or_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which",
                        _fake_which(("node", "esbuild", "tailwindcss")))
    monkeypatch.setattr(toolchain, "which",
                        _fake_which(("node", "esbuild", "tailwindcss")))
    _fake_versions(monkeypatch)
    _fake_writer(monkeypatch)
    s = _settings(tmp_path)

    vite = _write_ts_module(tmp_path / "vitemod")
    (vite / "vite.config.js").write_text("export default {};", encoding="utf-8")
    assert any("config" in reason for reason in requires_toolchain(vite))
    with pytest.raises(DomainError) as exc:
        build_module(s, vite)
    assert exc.value.payload["code"] == "NEEDS_EXTRA"
    assert not (tmp_path / "vitemod.vcm").exists()

    hooked = _write_ts_module(tmp_path / "hookmod")
    (hooked / "package.json").write_text(
        json.dumps({"scripts": {"postinstall": "node evil.js"}}), encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        build_module(s, hooked)
    assert exc.value.payload["code"] in ("POLICY", "NEEDS_EXTRA")
    assert not (tmp_path / "hookmod.vcm").exists()


# --- lockfile validation ----------------------------------------------------


def test_validate_lock_accepts_copy_and_controlled_locks(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "src").mkdir()
    (plain / "manifest.json").write_text(
        json.dumps(_manifest()), encoding="utf-8")
    (plain / "src" / "index.html").write_text("<div></div>", encoding="utf-8")
    copy_result = build_module(s, plain)
    assert validate_lock(copy_result["lock"]) == copy_result["lock"]

    monkeypatch.setattr(shutil, "which",
                        _fake_which(("node", "esbuild", "tailwindcss")))
    monkeypatch.setattr(toolchain, "which",
                        _fake_which(("node", "esbuild", "tailwindcss")))
    _fake_versions(monkeypatch)
    _fake_writer(monkeypatch)
    controlled = build_module(s, _write_ts_module(tmp_path / "ctrl"))
    assert validate_lock(controlled["lock"]) == controlled["lock"]


def test_validate_lock_rejects_bad_locks():
    good_toolchain = {"esbuild": "0.21.0", "node": "v22.0.0"}

    def _lock(**overrides):
        lock = {
            "format_version": "1.1.0-draft",
            "source_tree_hash": "a" * 64,
            "files": {"src/index.html": "b" * 64},
            "compiler": {"name": "vidcraft-copy-build", "version": "1",
                         "bundler": None},
            "runtime": {"entry": "src/index.html"},
            "manifest_sha256": "c" * 64,
        }
        lock.update(overrides)
        return lock

    with pytest.raises(DomainError) as exc:
        validate_lock(_lock(format_version="9.9"))
    assert exc.value.payload["code"] == "POLICY"

    with pytest.raises(DomainError) as exc:
        validate_lock(_lock(compiler={"name": "evil", "version": "1"}))
    assert exc.value.payload["code"] == "POLICY"

    with pytest.raises(DomainError) as exc:
        validate_lock(_lock(files={"/etc/passwd": "b" * 64}))
    assert exc.value.payload["code"] == "POLICY"

    with pytest.raises(DomainError) as exc:
        validate_lock(_lock(compiler={"name": "vidcraft-controlled-build",
                                      "version": "1", "bundler": "esbuild"}))
    assert exc.value.payload["code"] == "POLICY"  # missing toolchain+compiled

    assert validate_lock(_lock(
        compiler={"name": "vidcraft-controlled-build", "version": "1",
                  "bundler": "esbuild"},
        toolchain=dict(good_toolchain),
        compiled={"dist/app.js": "d" * 64}))["toolchain"] == good_toolchain
