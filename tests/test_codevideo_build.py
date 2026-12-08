"""Copy-build `.vcm`: deterministic plain packages, honest NEEDS_EXTRA."""
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from vidcraft.codevideo.build import build_module, requires_toolchain, source_tree_hash
from vidcraft.codevideo.package import inspect_package
from vidcraft.domain.errors import DomainError
from vidcraft.mcp import server
from vidcraft.settings import Settings


def _manifest_data(module_id: str = "org.vidcraft.tests.build") -> dict:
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


def _write_plain(root):
    (root / "src").mkdir(parents=True)
    (root / "assets").mkdir()
    (root / "manifest.json").write_text(
        json.dumps(_manifest_data()), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    (root / "src" / "scene.js").write_text(
        "export function renderAt() {}", encoding="utf-8")
    (root / "assets" / "logo.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    return root


def _settings(tmp_path):
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def _build_error(s, source, **kwargs) -> dict:
    with pytest.raises(DomainError) as exc:
        build_module(s, source, **kwargs)
    return exc.value.payload


def test_plain_package_builds_deterministically(tmp_path):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")

    first = build_module(s, source)
    out = tmp_path / "mod.vcm"

    assert out.is_file()
    assert first["path_kind"] == "sibling"
    assert first["name"] == "mod.vcm"
    assert first["build_id"] == first["source_tree_hash"][:16]

    info = inspect_package(out)
    assert "bundle.lock.json" in info["files"]
    assert first["sha256"] == info["sha256"]
    assert first["file_count"] == len(info["files"])
    assert first["manifest"]["id"] == "org.vidcraft.tests.build"

    lock = first["lock"]
    assert lock["format_version"] == "1.1.0-draft"
    assert lock["source_tree_hash"] == first["source_tree_hash"]
    assert lock["compiler"] == {
        "name": "vidcraft-copy-build", "version": "1", "bundler": None}
    assert lock["runtime"]["entry"] == "src/index.html"
    assert len(lock["manifest_sha256"]) == 64
    assert set(lock["files"]) == {
        "manifest.json", "src/index.html", "src/scene.js", "assets/logo.svg"}
    assert "bundle.lock.json" not in lock["files"]

    # The lock is regenerated inside the archive, not taken from the source.
    with zipfile.ZipFile(out) as archive:
        packaged_lock = json.loads(archive.read("bundle.lock.json"))
    assert packaged_lock == lock

    # No absolute host path nor timestamp crosses the boundary.
    assert str(tmp_path) not in json.dumps(first)

    second = build_module(s, source, force=True)
    assert second["sha256"] == first["sha256"]
    assert second["source_tree_hash"] == first["source_tree_hash"]
    assert second["lock"] == first["lock"]


def test_build_into_project_modules_dir(tmp_path):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")
    (s.project_dir("demo") / ".vidcraft").mkdir(parents=True)
    (s.project_dir("demo") / ".vidcraft" / "project.json").write_text(
        "{}", encoding="utf-8")

    result = build_module(s, source, project_id="demo")

    expected = s.project_dir("demo") / ".vidcraft" / "modules" / "mod.vcm"
    assert expected.is_file()
    assert result["path_kind"] == "project_module"
    assert result["name"] == "mod.vcm"
    assert str(tmp_path) not in json.dumps(result)


def test_missing_project_is_not_found_and_creates_nothing(tmp_path):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")

    payload = _build_error(s, source, project_id="missing")

    assert payload["code"] == "NOT_FOUND"
    assert payload["location"]["project_id"] == "missing"
    assert not s.project_dir("missing").exists()
    assert not (tmp_path / "ws").exists()


def test_project_without_marker_is_not_found(tmp_path):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")
    s.project_dir("hollow").mkdir(parents=True)

    payload = _build_error(s, source, project_id="hollow")

    assert payload["code"] == "NOT_FOUND"
    assert not (s.project_dir("hollow") / ".vidcraft").exists()


def test_source_tree_hash_stable_and_sensitive(tmp_path):
    source = _write_plain(tmp_path / "mod")

    first_hash, first_files = source_tree_hash(source)
    again_hash, again_files = source_tree_hash(source)
    assert first_hash == again_hash
    assert first_files == again_files
    assert set(first_files) == {
        "manifest.json", "src/index.html", "src/scene.js", "assets/logo.svg"}

    (source / "src" / "scene.js").write_text(
        "export function renderAt() { return 1; }", encoding="utf-8")
    changed_hash, changed_files = source_tree_hash(source)
    assert changed_hash != first_hash
    assert changed_files["src/scene.js"] != first_files["src/scene.js"]
    assert changed_files["manifest.json"] == first_files["manifest.json"]


def test_source_tree_hash_skips_caches_and_keeps_dist(tmp_path):
    source = _write_plain(tmp_path / "mod")
    (source / "node_modules" / "pkg").mkdir(parents=True)
    (source / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")
    (source / "__pycache__").mkdir()
    (source / "__pycache__" / "mod.pyc").write_text("x", encoding="utf-8")
    (source / "dist").mkdir()
    (source / "dist" / "bundle.js").write_text("// prebuilt", encoding="utf-8")

    _, files = source_tree_hash(source)

    assert "dist/bundle.js" in files
    assert not any(rel.startswith(("node_modules/", "__pycache__/")) for rel in files)


def test_source_tree_hash_rejects_symlink(tmp_path):
    source = _write_plain(tmp_path / "mod")
    link = source / "src" / "linked.js"
    try:
        link.symlink_to(source / "src" / "scene.js")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted on this platform")

    payload = _build_error(_settings(tmp_path), source)

    assert payload["code"] == "POLICY"
    assert payload["details"]["entry"] == "src/linked.js"


def _force_no_toolchain(monkeypatch):
    """Make 'no JS toolchain installed' deterministic on every host."""
    from vidcraft.codevideo import build as _build
    from vidcraft.codevideo.worker import toolchain as _toolchain

    monkeypatch.setattr(_build, "probe_build", lambda: {
        "configured": False, "missing": ["node", "esbuild"],
        "reason": "test: no pinned toolchain"})

    def _raise(*a, **k):
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "test: no pinned toolchain",
                   details={"missing": ["node", "esbuild"]})

    monkeypatch.setattr(_toolchain, "probe_toolchain", _raise)


def test_typescript_source_needs_extra_when_toolchain_is_absent(tmp_path, monkeypatch):
    _force_no_toolchain(monkeypatch)
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "tsmod")
    (source / "src" / "app.ts").write_text("export const x = 1;", encoding="utf-8")

    payload = _build_error(s, source)

    assert payload["code"] == "NEEDS_EXTRA"
    reasons = payload["details"]["reasons"]
    assert any(".ts" in reason and "src/app.ts" in reason for reason in reasons)
    probe = payload["details"]["probe"]
    assert set(probe) == {"configured", "missing", "reason"}
    assert isinstance(probe["reason"], str) and probe["reason"]
    assert all(name in {"node", "esbuild"} for name in probe["missing"])
    envelope = json.dumps(payload)
    assert str(tmp_path) not in envelope
    assert not (tmp_path / "tsmod.vcm").exists()


def test_tailwind_version_is_normalised_and_env_gets_node_path(tmp_path, monkeypatch):
    import shutil

    from vidcraft.codevideo.worker.toolchain import parse_tailwind_version
    from vidcraft.codevideo.worker.compiler import child_argv, module_root_for, scrubbed_env

    # v4 CLI prints a banner and/or a CSS bundle; never store the bundle.
    assert parse_tailwind_version("≈ tailwindcss v4.3.5\n") == "4.3.5"
    assert parse_tailwind_version("/*! tailwindcss v4.0.1 */ @layer{}") == "4.0.1"
    assert parse_tailwind_version("garbage") == "unknown"

    # NODE_PATH is a path, never a credential, and only for node_modules bins.
    env = scrubbed_env({"PATH": "/usr/bin", "API_KEY": "secret"}, binary="/usr/bin/not-node")
    assert "API_KEY" not in env
    assert module_root_for("/usr/bin/tailwindcss") is None or "node_modules" in (
        module_root_for("/usr/bin/tailwindcss") or "")

    prefix = tmp_path / "npm"
    shim = prefix / "tailwindcss.cmd"
    cli = prefix / "node_modules" / "@tailwindcss" / "cli" / "dist" / "index.mjs"
    cli.parent.mkdir(parents=True)
    cli.touch()
    shim.touch()
    node = tmp_path / "node.exe"
    monkeypatch.setattr(shutil, "which", lambda name: str(node) if name == "node.exe" else None)
    assert child_argv([str(shim), "--version"]) == [str(node), str(cli), "--version"]
    assert scrubbed_env({}, binary=shim)["NODE_PATH"] == str(prefix / "node_modules")

    from vidcraft.platforms import windows

    native = prefix / "node_modules" / "esbuild" / "node_modules" / "@esbuild" / "win32-x64" / "esbuild.exe"
    native.parent.mkdir(parents=True)
    native.touch()
    esbuild_shim = prefix / "esbuild.cmd"
    esbuild_shim.touch()
    monkeypatch.setattr(windows.platform, "machine", lambda: "AMD64")
    assert child_argv([str(esbuild_shim), "--version"]) == [str(native), "--version"]


def test_package_json_build_script_needs_extra(tmp_path):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "jsmod")
    (source / "package.json").write_text(
        json.dumps({"scripts": {"build": "esbuild src/index.js"}}), encoding="utf-8")

    assert any("scripts.build" in reason for reason in requires_toolchain(source))
    payload = _build_error(s, source)
    assert payload["code"] == "NEEDS_EXTRA"
    assert not (tmp_path / "jsmod.vcm").exists()


def test_package_json_without_build_script_stays_plain(tmp_path):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "plainjs")
    (source / "package.json").write_text(
        json.dumps({"name": "plain", "scripts": {"test": "true"}}), encoding="utf-8")

    assert requires_toolchain(source) == []
    result = build_module(s, source)
    assert "package.json" in result["lock"]["files"]


def test_out_path_outside_allowed_roots_is_policy(tmp_path, tmp_path_factory):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")
    outside = tmp_path_factory.mktemp("outside") / "mod.vcm"

    payload = _build_error(s, source, out_path=outside)

    assert payload["code"] == "POLICY"
    assert payload["details"]["reason"] == "outside_approved_roots"
    assert not outside.exists()


def test_existing_output_requires_force(tmp_path):
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")
    out = tmp_path / "custom.vcm"
    out.write_bytes(b"not a zip")

    payload = _build_error(s, source, out_path=out)
    assert payload["code"] == "POLICY"
    assert payload["details"]["reason"] == "output_exists"
    assert out.read_bytes() == b"not a zip"

    result = build_module(s, source, out_path=out, force=True)
    assert result["path_kind"] == "explicit"
    assert result["name"] == "custom.vcm"
    assert result["sha256"] == inspect_package(out)["sha256"]


def test_restore_source_resolves_tilde_and_refuses_overwrite(tmp_path, monkeypatch):
    from vidcraft.app.projects import create_project
    from vidcraft.codevideo.authoring import restore_source

    home = tmp_path / "home"
    home.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(elsewhere)
    settings = _settings(home)
    project = create_project(settings, "Portable source")
    source = _write_plain(home / "source")
    (source / "asset.js").write_text("/* bundle */", encoding="utf-8")
    (source / "asset.js.txt").mkdir()
    (source / "asset.js.txt" / "part.js").write_text("/* part */", encoding="utf-8")
    assert _build_error(settings, source, retain_source=True)["code"] == "SCHEMA"
    saved = build_module(settings, source, project_id=project.project_id, retain_source=True)
    module = (settings.project_dir(project.project_id) / ".vidcraft" / "modules" / saved["name"])
    restored = restore_source(settings, Path("~") / module.relative_to(home), Path("~/draft"))
    assert restored == home / "draft"
    assert (restored / "src" / "scene.js").read_bytes() == (source / "src" / "scene.js").read_bytes()
    assert (restored / "asset.js").read_text(encoding="utf-8") == "/* bundle */"
    assert (restored / "asset.js.txt" / "part.js").read_text(encoding="utf-8") == "/* part */"
    with pytest.raises(DomainError) as conflict:
        restore_source(settings, module, restored)
    assert conflict.value.payload["code"] == "CONFLICT"
    assert not (elsewhere / "~").exists()


def test_runtime_extraction_keeps_existing_files_with_legacy_authoring_name(tmp_path):
    from vidcraft.codevideo.package import AUTHORING_MANIFEST, extract_package

    settings = _settings(tmp_path)
    source = _write_plain(tmp_path / "legacy")
    legacy_file = source / AUTHORING_MANIFEST
    legacy_file.parent.mkdir()
    legacy_file.write_text("ordinary legacy resource", encoding="utf-8")
    build_module(settings, source)
    runtime = extract_package(tmp_path / "legacy.vcm", tmp_path / "runtime", include_authoring=False)
    assert (runtime / AUTHORING_MANIFEST).read_text(encoding="utf-8") == "ordinary legacy resource"


def test_tool_build_plain_ok_and_typescript_needs_extra(monkeypatch, tmp_path):
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", _settings(tmp_path))
    plain = _write_plain(tmp_path / "plain")

    result = server.codevideo(server.CodeVideoIn(action="build", path=str(plain)))

    assert result["ok"] is True
    assert result["data"]["name"] == "plain.vcm"
    assert result["data"]["path_kind"] == "sibling"
    assert len(result["data"]["sha256"]) == 64
    assert str(tmp_path) not in json.dumps(result)

    # Force the no-toolchain branch so the assertion is host-independent.
    _force_no_toolchain(monkeypatch)
    ts = _write_plain(tmp_path / "ts")
    (ts / "src" / "app.ts").write_text("export const x = 1;", encoding="utf-8")

    failed = server.codevideo(server.CodeVideoIn(action="build", path=str(ts)))

    assert failed["ok"] is False
    assert failed["error"]["code"] == "NEEDS_EXTRA"
    assert set(failed["error"]["details"]["probe"]) == {
        "configured", "missing", "reason"}
    assert not (tmp_path / "ts.vcm").exists()


@pytest.mark.parametrize(
    ("filename", "source_text", "compiler", "code", "line", "column", "encoding"),
    [
        ("app.tsx", "const scene = <div>\n</span>;", "esbuild", "JSX_MISMATCHED_TAG", 2, 3, "utf-8"),
        ("app.ts", "const 日本語: = 1;", "esbuild", "SCRIPT_SYNTAX", 1, 18, "utf-8"),
        ("style.css", "/* 🐍 */ .foo { color: red;\n", "tailwindcss", "CSS_SYNTAX", 1, 10, "utf-16"),
    ],
)
def test_tool_reports_real_compiler_diagnostics(
    monkeypatch, tmp_path, filename, source_text, compiler, code, line, column, encoding,
):
    from vidcraft.codevideo.worker.toolchain import probe_toolchain

    try:
        probe_toolchain()
    except DomainError as exc:
        pytest.skip(f"real JS toolchain unavailable: {exc}")
    if compiler == "tailwindcss" and not shutil.which("tailwindcss"):
        pytest.skip("real Tailwind CLI unavailable")
    monkeypatch.setattr("vidcraft.mcp.server.SETTINGS", _settings(tmp_path))
    source = _write_plain(tmp_path / "broken")
    if compiler == "tailwindcss":
        # The controlled build path handles CSS in packages with TS/TSX inputs.
        (source / "src" / "app.ts").write_text("const x = 1;", encoding="utf-8")
    (source / "src" / filename).write_text(source_text, encoding="utf-8")

    result = server.codevideo(server.CodeVideoIn(action="build", path=str(source)))

    assert result["ok"] is False
    payload = result["error"]
    assert payload["code"] == "POLICY"
    assert payload["details"]["compiler"] == compiler
    assert payload["details"]["diagnostic_code"] == code
    assert payload["location"] == {"stage": "build", "source_file": f"src/{filename}",
                                   "line": line, "column": column, "column_encoding": encoding}
    serialized = json.dumps(result, ensure_ascii=False)
    assert str(tmp_path) not in serialized
    assert source_text.splitlines()[0] not in serialized
    assert not (tmp_path / "broken.vcm").exists()
