"""Read-only `.vcm` service: inspect, describe and project module listing."""
from __future__ import annotations

import json

import pytest

from vidcraft.app import codevideo as codevideo_module
from vidcraft.app.codevideo import (
    describe_codevideo,
    inspect_codevideo,
    list_codevideo_modules,
)
from vidcraft.codevideo.build import source_tree_hash
from vidcraft.codevideo.package import build_package
from vidcraft.domain.errors import DomainError
from vidcraft.render.cache_store import CacheStore
from vidcraft.settings import Settings


def _manifest_data(module_id: str = "org.vidcraft.tests.overlay", role: str = "overlay"):
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "0.2.0",
        "runtime": {
            "type": "browser-html",
            "entry": "src/index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": 1920,
            "height": 1080,
            "fps": {"num": 30000, "den": 1001},
            "duration_frames": 180,
            "alpha_mode": "straight",
            "background": "transparent",
            "color_space": "srgb",
        },
        "entrypoints": [
            {
                "id": "product_card",
                "role": role,
                "entry": "src/index.html",
                "input_ports": [{"name": "title", "type": "text", "required": True}],
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }


def _write_source(root, *, module_id: str = "org.vidcraft.tests.overlay",
                  role: str = "overlay"):
    (root / "src").mkdir(parents=True)
    (root / "assets").mkdir()
    (root / "manifest.json").write_text(
        json.dumps(_manifest_data(module_id, role)), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    (root / "src" / "scene.js").write_text(
        "export function renderAt() {}", encoding="utf-8")
    (root / "assets" / "logo.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    return root


def _settings(tmp_path, roots=None):
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=roots or (tmp_path.resolve(),))


def test_inspect_source_directory_is_deterministic_and_relative(tmp_path):
    s = _settings(tmp_path)
    source = _write_source(tmp_path / "modules" / "card")

    result = inspect_codevideo(s, source)

    assert result["kind"] == "source"
    assert len(result["sha256"]) == 64
    assert result["file_count"] >= 3
    assert result["manifest"]["id"] == "org.vidcraft.tests.overlay"
    assert str(tmp_path) not in json.dumps(result)


def test_inspect_built_package_matches_source_manifest(tmp_path):
    s = _settings(tmp_path)
    source = _write_source(tmp_path / "modules" / "card")
    package = build_package(source, tmp_path / "card.vcm")

    result = inspect_codevideo(s, package)

    assert result["kind"] == "package"
    assert result["manifest"]["id"] == "org.vidcraft.tests.overlay"
    assert len(result["sha256"]) == 64
    assert str(tmp_path) not in json.dumps(result)


def test_describe_adds_entrypoints_capabilities_and_canvas(tmp_path):
    s = _settings(tmp_path)
    source = _write_source(tmp_path / "modules" / "card")

    result = describe_codevideo(s, source)

    assert len(result["sha256"]) == 64
    entrypoint = result["entrypoints"][0]
    assert entrypoint["role"] == "overlay"
    assert entrypoint["inputs"][0]["type"] == "text"
    assert entrypoint["inputs"][0]["required"] is True
    assert entrypoint["outputs"][0]["type"] == "video_frame"
    assert result["capabilities"] == ["rgba-output", "deterministic-seek"]
    assert result["runtime"]["type"] == "browser-html"
    assert result["canvas"]["fps"] == {"num": 30000, "den": 1001}
    assert result["license"] == "Apache-2.0"
    assert str(tmp_path) not in json.dumps(result)


def test_path_outside_approved_roots_is_policy_error(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "card.vcm"
    target.write_bytes(b"not a package")
    s = Settings(data_dir=ws, allowed_roots=(ws.resolve(),))

    with pytest.raises(DomainError) as caught:
        inspect_codevideo(s, target)

    payload = caught.value.payload
    assert payload["code"] == "POLICY"
    assert str(outside) not in payload["message"]
    assert str(outside) not in json.dumps(payload["suggestions"])


def test_non_vcm_file_is_schema_error(tmp_path):
    s = _settings(tmp_path)
    notes = tmp_path / "notes.txt"
    notes.write_text("not a module", encoding="utf-8")

    with pytest.raises(DomainError) as caught:
        inspect_codevideo(s, notes)

    assert caught.value.payload["code"] == "SCHEMA"
    assert ".vcm" in caught.value.payload["message"]


def test_list_modules_reports_valid_broken_and_package_entries(tmp_path):
    ws = tmp_path / "ws"
    project_id = "demo"
    modules = ws / project_id / ".vidcraft" / "modules"
    _write_source(modules / "foo", module_id="org.vidcraft.tests.foo")
    _write_source(modules / "bad", module_id="org.vidcraft.tests.bad",
                  role="wizard")
    package_source = _write_source(tmp_path / "pkg_src",
                                   module_id="org.vidcraft.tests.pack")
    build_package(package_source, modules / "pack.vcm")
    (modules / ".hidden").mkdir()
    (modules / ".hidden" / "manifest.json").write_text("{}", encoding="utf-8")
    s = _settings(tmp_path)

    result = list_codevideo_modules(s, project_id)

    entries = result["modules"]
    assert result["warnings"] == []
    assert [entry["name"] for entry in entries] == ["bad", "foo", "pack.vcm"]

    by_name = {entry["name"]: entry for entry in entries}
    assert by_name["foo"]["kind"] == "source"
    assert by_name["foo"]["ok"] is True
    assert len(by_name["foo"]["sha256"]) == 64
    assert by_name["foo"]["sha256"] == inspect_codevideo(
        s, modules / "foo")["sha256"]
    assert by_name["foo"]["roles"] == ["overlay"]
    assert by_name["foo"]["format_version"] == "1.1.0-draft"

    assert by_name["pack.vcm"]["kind"] == "package"
    assert by_name["pack.vcm"]["ok"] is True
    assert len(by_name["pack.vcm"]["sha256"]) == 64

    assert by_name["bad"]["ok"] is False
    assert by_name["bad"]["error"]["code"] == "VCM_SCHEMA_INVALID"
    assert str(tmp_path) not in json.dumps(result)


def test_list_modules_reports_source_missing_entrypoint_file(tmp_path):
    ws = tmp_path / "ws"
    project_id = "demo"
    modules = ws / project_id / ".vidcraft" / "modules"
    _write_source(modules / "good", module_id="org.vidcraft.tests.good")
    broken = _write_source(modules / "broken",
                           module_id="org.vidcraft.tests.broken")
    (broken / "src" / "index.html").unlink()
    s = _settings(tmp_path)

    result = list_codevideo_modules(s, project_id)

    by_name = {entry["name"]: entry for entry in result["modules"]}
    assert by_name["good"]["ok"] is True
    assert by_name["broken"]["ok"] is False
    assert by_name["broken"]["error"]["code"] == "VCM_SCHEMA_INVALID"
    assert str(tmp_path) not in json.dumps(result)


def test_list_modules_unknown_project_is_not_found(tmp_path):
    s = _settings(tmp_path)

    with pytest.raises(DomainError) as caught:
        list_codevideo_modules(s, "missing_project")

    assert caught.value.payload["code"] == "NOT_FOUND"


def _spy_inspect(monkeypatch):
    """Count real ``inspect_codevideo`` calls made by the listing service."""
    calls: list[str] = []
    real = inspect_codevideo

    def spy(s, path):
        calls.append(str(path))
        return real(s, path)

    monkeypatch.setattr(codevideo_module, "inspect_codevideo", spy)
    return calls


def _modules_dir(tmp_path, project_id="demo"):
    return tmp_path / "ws" / project_id / ".vidcraft" / "modules"


def _cache_summaries(s):
    root = s.shared_cache_dir / "vcm-inspect"
    if not root.is_dir():
        return []
    return [
        (path.name, (path / "summary.json").read_text(encoding="utf-8"))
        for path in root.glob("*/*")
        if (path / "summary.json").is_file()
    ]


def test_list_modules_reuses_summary_cache_for_unchanged_source(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    modules = _modules_dir(tmp_path)
    source = _write_source(modules / "card", module_id="org.vidcraft.tests.card")
    calls = _spy_inspect(monkeypatch)

    first = list_codevideo_modules(s, "demo")
    second = list_codevideo_modules(s, "demo")

    assert len(calls) == 1
    assert second == first
    assert second["modules"][0]["ok"] is True
    assert len(second["modules"][0]["sha256"]) == 64

    cache_root = s.shared_cache_dir / "vcm-inspect"
    assert cache_root.is_dir()
    assert cache_root.parent == s.shared_cache_dir == tmp_path / "ws" / "cache"
    key, _ = source_tree_hash(source)
    directory = CacheStore(cache_root).get(key)
    assert directory is not None
    assert directory.parent.name == key[:2]
    assert directory.name == key[2:]
    summary_text = (directory / "summary.json").read_text(encoding="utf-8")
    cached = json.loads(summary_text)
    assert cached["ok"] is True
    assert cached["name"] == "card"
    assert str(tmp_path) not in summary_text
    assert str(tmp_path) not in json.dumps(second)


def test_list_modules_cache_misses_when_source_tree_changes(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    modules = _modules_dir(tmp_path)
    source = _write_source(modules / "card", module_id="org.vidcraft.tests.card")
    calls = _spy_inspect(monkeypatch)

    first = list_codevideo_modules(s, "demo")
    (source / "src" / "scene.js").write_text(
        "export function renderAt() { return 1 }", encoding="utf-8")
    second = list_codevideo_modules(s, "demo")

    assert len(calls) == 2
    assert first["modules"][0]["sha256"] != second["modules"][0]["sha256"]
    assert len(_cache_summaries(s)) == 2


def test_list_modules_survives_cache_write_failure(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    modules = _modules_dir(tmp_path)
    _write_source(modules / "card", module_id="org.vidcraft.tests.card")

    def boom(self, key, files, meta=None):
        raise OSError("cache is read-only")

    monkeypatch.setattr(CacheStore, "put", boom)

    result = list_codevideo_modules(s, "demo")

    assert result["modules"][0]["ok"] is True
    assert len(result["modules"][0]["sha256"]) == 64
    assert str(tmp_path) not in json.dumps(result)
    assert _cache_summaries(s) == []


def test_list_modules_caches_broken_source_error_inline(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    modules = _modules_dir(tmp_path)
    broken = _write_source(modules / "broken", module_id="org.vidcraft.tests.broken")
    (broken / "src" / "index.html").unlink()
    calls = _spy_inspect(monkeypatch)

    first = list_codevideo_modules(s, "demo")
    second = list_codevideo_modules(s, "demo")

    assert len(calls) == 1
    assert second == first
    entry = second["modules"][0]
    assert entry["ok"] is False
    assert entry["error"]["code"] == "VCM_SCHEMA_INVALID"
    assert str(tmp_path) not in json.dumps(second)
    cached = json.loads(_cache_summaries(s)[0][1])
    assert cached["ok"] is False


def test_list_modules_cache_never_bypasses_hidden_or_disallowed_rules(
        tmp_path, monkeypatch):
    project = "demo"
    modules = _modules_dir(tmp_path, project)
    allowed = _write_source(modules / "ok", module_id="org.vidcraft.tests.ok")
    _write_source(modules / "denied", module_id="org.vidcraft.tests.denied")
    hidden = _write_source(modules / ".hidden", module_id="org.vidcraft.tests.hidden")
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(allowed.resolve(),))

    # Pre-seed valid-looking cache entries for the two entries the walk must skip.
    store = CacheStore(s.shared_cache_dir / "vcm-inspect")
    for entry in (modules / "denied", hidden):
        key, _ = source_tree_hash(entry)
        summary = {
            "name": entry.name, "kind": "source", "ok": True,
            "id": "org.vidcraft.tests.preseeded", "version": "0.2.0",
            "format_version": "1.1.0-draft", "roles": ["overlay"],
            "sha256": "0" * 64,
        }
        store.put(key, {"summary.json": json.dumps(summary).encode("utf-8")})
    calls = _spy_inspect(monkeypatch)

    result = list_codevideo_modules(s, project)

    assert [entry["name"] for entry in result["modules"]] == ["ok"]
    assert "0" * 64 not in json.dumps(result)
    assert len(calls) == 1

