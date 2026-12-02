"""Wave 1 packaging/CI repair: zip-backed resources, version parsing, toolchain errors."""
from __future__ import annotations

import gc
import importlib
import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

from vidcraft.codevideo import build as _build
from vidcraft.codevideo.build import build_module, requires_toolchain
from vidcraft.codevideo.worker import toolchain as _toolchain
from vidcraft.domain.errors import DomainError
from vidcraft.resources import packaged_yaml
from vidcraft.settings import Settings


def _manifest_data(module_id: str = "org.vidcraft.tests.wave1") -> dict:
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


def _write_plain(root: Path) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(_manifest_data()), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    (root / "src" / "scene.js").write_text(
        "export function renderAt() {}", encoding="utf-8")
    return root


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


def test_packaged_yaml_rejects_unknown_and_traversal():
    assert packaged_yaml("no-such-pack.yaml") is None
    assert packaged_yaml("") is None
    assert packaged_yaml("..") is None
    assert packaged_yaml("../pyproject.toml") is None
    assert packaged_yaml("sub/dir.yaml") is None
    assert packaged_yaml("sub\\dir.yaml") is None


_ZIP_MODULES = (
    "vidcraft",
    "vidcraft.resources",
    "vidcraft.effects",
    "vidcraft.effects.registry",
)


def _make_resource_zip(tmp_path: Path) -> tuple[Path, Path]:
    """Zip a minimal ``vidcraft`` package whose resources are zip-backed."""
    import vidcraft.resources as _live

    res_dir = Path(_live.__file__).parent
    repo_pkg = res_dir.parent
    stage = tmp_path / "zipstage" / "vidcraft"
    (stage / "resources").mkdir(parents=True)
    (stage / "effects").mkdir(parents=True)
    shutil.copy(repo_pkg / "__init__.py", stage / "__init__.py")
    shutil.copy(res_dir / "__init__.py", stage / "resources" / "__init__.py")
    for name in ("formats.yaml", "effects.yaml"):
        shutil.copy(res_dir / name, stage / "resources" / name)
    shutil.copy(
        repo_pkg / "effects" / "__init__.py", stage / "effects" / "__init__.py")
    shutil.copy(
        repo_pkg / "effects" / "registry.py", stage / "effects" / "registry.py")
    zip_path = tmp_path / "vidcraft-pkg.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted((tmp_path / "zipstage").rglob("*")):
            if path.is_file():
                archive.write(
                    path, path.relative_to(tmp_path / "zipstage").as_posix())
    return zip_path, res_dir


def test_zip_backed_packaged_yaml_survives_return(tmp_path, monkeypatch):
    zip_path, res_dir = _make_resource_zip(tmp_path)
    saved = {}
    for key in _ZIP_MODULES:
        if key in sys.modules:
            saved[key] = sys.modules.pop(key)
    monkeypatch.syspath_prepend(str(zip_path))
    try:
        zres = importlib.import_module("vidcraft.resources")
        origin = getattr(getattr(zres, "__spec__", None), "origin", "") or ""
        assert ".zip" in origin, origin
        for name in ("formats.yaml", "effects.yaml"):
            found = zres.packaged_yaml(name)
            assert found is not None
            # The persistent cache lives outside the zip, not in a temp dir
            # that vanishes when the lookup returns.
            assert ".zip" not in str(found)
            assert found.exists()
            expected = (res_dir / name).read_bytes()
            assert expected
            assert found.read_bytes() == expected
            gc.collect()
            assert found.exists()
            assert found.read_bytes() == expected
        zreg = importlib.import_module("vidcraft.effects.registry")
        assert len(zreg.load_catalog()) > 0
    finally:
        for key in _ZIP_MODULES:
            sys.modules.pop(key, None)
        sys.modules.update(saved)
        from vidcraft.effects import registry as _live_registry

        _live_registry.load_catalog.cache_clear()


def test_version_parsing_helpers():
    assert _toolchain._parse_dotted("v20.11.1") == (20, 11, 1)
    assert _toolchain._parse_dotted("0.21.0") == (0, 21, 0)
    assert _toolchain._parse_dotted("v0.21.0") == (0, 21, 0)
    assert _toolchain._check_esbuild_version("0.21.0") == "0.21.0"
    assert _toolchain._check_node_version("v20.11.1") == "v20.11.1"
    assert _toolchain.parse_tailwind_version("tailwindcss v4.1.3") == "4.1.3"
    assert _toolchain.parse_tailwind_version("no version here") == "unknown"


def test_version_gates_reject_old_toolchains():
    with pytest.raises(DomainError) as exc:
        _toolchain._check_esbuild_version("0.14.0")
    assert exc.value.payload["code"] == "NEEDS_EXTRA"
    with pytest.raises(DomainError) as exc:
        _toolchain._check_node_version("v18.19.0")
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


def test_toolchain_missing_keeps_typescript_reasons(monkeypatch, tmp_path):
    """Mocked-absent ``which`` must still report the ``src/app.ts`` cause."""
    monkeypatch.setattr("vidcraft.codevideo.runtime.which", lambda _name: None)
    monkeypatch.setattr(
        "vidcraft.codevideo.worker.toolchain.which", lambda _name: None)
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "tsmod")
    (source / "src" / "app.ts").write_text("export const x = 1;", encoding="utf-8")

    with pytest.raises(DomainError) as exc:
        build_module(s, source)

    payload = exc.value.payload
    assert payload["code"] == "NEEDS_EXTRA"
    reasons = payload["details"]["reasons"]
    assert any(".ts" in reason and "src/app.ts" in reason for reason in reasons)
    probe = payload["details"]["probe"]
    assert set(probe) == {"configured", "missing", "reason"}
    assert probe["configured"] is False
    assert probe["missing"] == ["node", "esbuild"]
    assert "esbuild" in probe["reason"]
    assert not (tmp_path / "tsmod.vcm").exists()
    assert not (source / "bundle.lock.json").exists()


def test_stage_controlled_missing_esbuild_keeps_original_reasons(
    monkeypatch, tmp_path
):
    """The staged controlled build must not discard ``requires_toolchain``."""
    source = _write_plain(tmp_path / "tsmod")
    (source / "src" / "app.ts").write_text("export const x = 1;", encoding="utf-8")
    reasons = requires_toolchain(source)
    assert any("src/app.ts" in reason for reason in reasons)
    monkeypatch.setattr(_build, "probe_build", lambda: {
        "configured": False, "node": None, "esbuild": None,
        "missing": ["node", "esbuild"], "reason": "test: no pinned toolchain"})
    staged = tmp_path / "staged"
    staged.mkdir()

    with pytest.raises(DomainError) as exc:
        _build._stage_controlled(source, staged, reasons)

    payload = exc.value.payload
    assert payload["code"] == "NEEDS_EXTRA"
    assert payload["details"]["reasons"] == reasons
    assert any("src/app.ts" in reason for reason in payload["details"]["reasons"])
    assert payload["details"]["probe"]["missing"] == ["node", "esbuild"]
