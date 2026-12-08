"""Single-frame `codevideo preview`: trust gate, temp build, PNG artifact."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.codevideo import inspect_codevideo, preview_codevideo
from vidcraft.codevideo.package import build_package, inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.render.browser_executor import BrowserExecutor
from vidcraft.settings import Settings

CANVAS_WIDTH = 200
CANVAS_HEIGHT = 120
DURATION_FRAMES = 30
MODULE_ID = "org.vidcraft.tests.preview"

requires_browser = pytest.mark.skipif(
    not BrowserExecutor.probe()["configured"],
    reason="Playwright's managed Chromium is not configured",
)

INDEX_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    background: transparent;
    overflow: hidden;
  }
  #box {
    position: absolute;
    top: 10px;
    left: 100px;
    width: 40px;
    height: 40px;
    background: #ff0000;
  }
</style>
</head>
<body>
<div id="box"></div>
<script>
  window.VidCraft = {
    seek: async (frame) => {
      document.getElementById("box").style.left = (frame % 2 ? 10 : 100) + "px";
    }
  };
</script>
</body>
</html>
"""


def _manifest_data():
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_ID,
        "version": "0.1.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {
            "width": CANVAS_WIDTH,
            "height": CANVAS_HEIGHT,
            "fps": {"num": 30, "den": 1},
            "duration_frames": DURATION_FRAMES,
        },
        "entrypoints": [
            {
                "id": "scene",
                "role": "scene",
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


def _write_source(root: Path) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(_manifest_data()), encoding="utf-8")
    (root / "src" / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    return root


def _write_two_entry_source(root: Path) -> Path:
    """Same HTML under two entrypoints; only the requested entry may render."""
    _write_source(root)
    (root / "src" / "overlay.html").write_text(INDEX_HTML, encoding="utf-8")
    manifest = _manifest_data()
    manifest["entrypoints"].append({
        "id": "overlay",
        "role": "overlay",
        "entry": "src/overlay.html",
        "output_ports": [{"name": "rgba", "type": "video_frame"}],
    })
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=(tmp_path.resolve(),))


def _trusted_store(tmp_path: Path, sha256: str) -> TrustStore:
    store = TrustStore(tmp_path / "trust.json")
    store.approve(sha256, package_id=MODULE_ID)
    return store


def _cache_outputs(s: Settings) -> list[Path]:
    return list((s.shared_cache_dir / "codevideo-preview").glob("*.png"))


def _is_redish(pixel: tuple[int, int, int, int]) -> bool:
    red, green, blue, alpha = pixel
    return red >= 200 and green <= 50 and blue <= 50 and alpha == 255


@requires_browser
def test_preview_trusted_package_writes_decodable_png(tmp_path):
    s = _settings(tmp_path)
    source = _write_source(tmp_path / "preview_mod")
    package = build_package(source, tmp_path / "preview_mod.vcm")
    sha256 = inspect_package(package)["sha256"]
    store = _trusted_store(tmp_path, sha256)

    result = preview_codevideo(s, package, frame=0, trust_store=store)

    assert set(result) == {
        "frame", "width", "height", "path", "sha256",
        "package_id", "entrypoint", "cached", "isolation",
    }
    assert result["frame"] == 0
    assert result["width"] == CANVAS_WIDTH
    assert result["height"] == CANVAS_HEIGHT
    assert result["package_id"] == MODULE_ID
    assert result["entrypoint"] == "scene"
    assert result["cached"] is False

    output = Path(result["path"])
    assert output.is_file()
    assert result["isolation"] == "approved"
    assert output.name == f"{sha256}_0_{result['sha256']}_approved.png"
    assert _cache_outputs(s) == [output]
    assert result["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()

    with Image.open(output) as image:
        assert image.size == (CANVAS_WIDTH, CANVAS_HEIGHT)
        assert image.mode == "RGBA"
        rgba = image.convert("RGBA")
        assert _is_redish(rgba.getpixel((120, 30)))
        assert rgba.getpixel((5, 5))[3] == 0

    # Only the final artifact path may be absolute: no build/extract path leaks.
    assert "vidcraft-vcm-preview-" not in json.dumps(result)
    response_without_path = dict(result)
    response_without_path.pop("path")
    assert str(tmp_path) not in json.dumps(response_without_path)


def test_preview_untrusted_package_is_refused_and_writes_nothing(tmp_path):
    s = _settings(tmp_path)
    package = build_package(
        _write_source(tmp_path / "untrusted_mod"), tmp_path / "untrusted_mod.vcm")
    sha256 = inspect_package(package)["sha256"]
    store = TrustStore(tmp_path / "trust.json")
    store.request(MODULE_ID, sha256)  # pending is not approval

    with pytest.raises(DomainError) as caught:
        preview_codevideo(s, package, trust_store=store)

    payload = caught.value.payload
    assert payload["code"] == "VCM_UNTRUSTED"
    assert sha256 in payload["message"]
    assert sha256 in json.dumps(payload["details"])
    assert any("vidcraft codevideo trust" in json.dumps(item)
               for item in payload["suggestions"])
    assert not _cache_outputs(s)


def test_preview_rechecks_approved_archive_before_opening_browser(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    package = build_package(_write_source(tmp_path / "mod"), tmp_path / "mod.vcm")
    report = inspect_package(package)
    expected = "a" * 64
    store = _trusted_store(tmp_path, expected)
    monkeypatch.setattr("vidcraft.app.codevideo.inspect_package",
                        lambda path: {**report, "sha256": expected})
    monkeypatch.setattr("vidcraft.app.codevideo.BrowserExecutor",
                        lambda *args, **kwargs: pytest.fail("opened browser before verifying package"))
    with pytest.raises(DomainError) as caught:
        preview_codevideo(s, package, trust_store=store)
    assert caught.value.payload["code"] == "VCM_UNTRUSTED"
    assert caught.value.payload["details"]["reason"] == "package_changed_after_inspection"


@requires_browser
def test_preview_renders_the_requested_entrypoint(tmp_path):
    s = _settings(tmp_path)
    source = _write_two_entry_source(tmp_path / "two_entry")
    package = build_package(source, tmp_path / "two_entry.vcm")
    sha256 = inspect_package(package)["sha256"]
    store = _trusted_store(tmp_path, sha256)

    result = preview_codevideo(s, package, frame=0, trust_store=store,
                               entrypoint="overlay")

    assert result["entrypoint"] == "overlay"
    assert Path(result["path"]).is_file()


def test_preview_unknown_entrypoint_is_refused_before_browser(tmp_path):
    s = _settings(tmp_path)
    package = build_package(
        _write_source(tmp_path / "entry_mod"), tmp_path / "entry_mod.vcm")
    sha256 = inspect_package(package)["sha256"]
    store = _trusted_store(tmp_path, sha256)

    with pytest.raises(DomainError) as caught:
        preview_codevideo(s, package, trust_store=store,
                          entrypoint="not_there")

    payload = caught.value.payload
    assert payload["code"] == "VCM_ENTRYPOINT_MISSING"
    assert payload["details"]["available"] == ["scene"]
    assert not _cache_outputs(s)


@requires_browser
def test_preview_out_of_range_frame_is_schema_error(tmp_path):
    s = _settings(tmp_path)
    package = build_package(
        _write_source(tmp_path / "range_mod"), tmp_path / "range_mod.vcm")
    sha256 = inspect_package(package)["sha256"]
    store = _trusted_store(tmp_path, sha256)

    with pytest.raises(DomainError) as caught:
        preview_codevideo(s, package, frame=DURATION_FRAMES, trust_store=store)

    payload = caught.value.payload
    assert payload["code"] == "SCHEMA"
    assert payload["details"]["frame"] == DURATION_FRAMES
    assert payload["details"]["duration_frames"] == DURATION_FRAMES
    assert not _cache_outputs(s)


@requires_browser
def test_preview_source_directory_builds_then_requires_its_hash(tmp_path):
    s = _settings(tmp_path)
    source = _write_source(tmp_path / "source_mod")
    store = TrustStore(tmp_path / "trust.json")

    with pytest.raises(DomainError) as caught:
        preview_codevideo(s, source, frame=0, trust_store=store)

    payload = caught.value.payload
    assert payload["code"] == "VCM_UNTRUSTED"
    built_hash = payload["details"]["sha256"]
    assert len(built_hash) == 64
    # The throwaway package is byte-identical to what validate/library reports.
    assert built_hash == inspect_codevideo(s, source)["sha256"]
    assert not _cache_outputs(s)

    store.approve(built_hash, package_id=MODULE_ID)
    result = preview_codevideo(s, source, frame=0, trust_store=store)

    assert result["package_id"] == MODULE_ID
    assert result["entrypoint"] == "scene"
    output = Path(result["path"])
    assert _cache_outputs(s) == [output]
    assert output.is_file()
    assert "vidcraft-vcm-preview-" not in json.dumps(result)


def test_preview_needs_extra_when_browser_is_not_configured(monkeypatch, tmp_path):
    s = _settings(tmp_path)
    package = build_package(
        _write_source(tmp_path / "no_browser"), tmp_path / "no_browser.vcm")
    sha256 = inspect_package(package)["sha256"]
    store = _trusted_store(tmp_path, sha256)

    monkeypatch.setattr(
        BrowserExecutor,
        "probe",
        staticmethod(lambda: {
            "configured": False,
            "reason": "no OS sandbox helper",
            "chromium": None,
        }),
    )

    with pytest.raises(DomainError) as caught:
        preview_codevideo(s, package, trust_store=store)

    assert caught.value.payload["code"] == "NEEDS_EXTRA"
    assert not _cache_outputs(s)


@requires_browser
def test_frame_resource_rechecks_exact_hash_after_revocation(tmp_path, monkeypatch):
    from vidcraft.mcp import server

    settings = _settings(tmp_path)
    project_id = "prj_preview_resource"
    settings.project_dir(project_id).mkdir(parents=True)
    package = build_package(_write_source(tmp_path / "source"), tmp_path / "scene.vcm")
    digest = inspect_package(package)["sha256"]
    store = _trusted_store(tmp_path, digest)
    monkeypatch.setattr(server, "SETTINGS", settings)
    monkeypatch.setattr(server, "TRUST_STORE", store)

    result = preview_codevideo(settings, package, project_id=project_id, trust_store=store)
    output = Path(result["path"])
    assert server.frame_screenshot(project_id, "codevideo", output.name) == output.read_bytes()
    store.revoke(digest)
    with pytest.raises(DomainError) as caught:
        server.frame_screenshot(project_id, "codevideo", output.name)
    assert caught.value.payload["code"] == "POLICY"
    assert output.is_file()


@requires_browser
def test_opt_in_os_isolated_preview_renders_exact_approved_hash(tmp_path):
    import os
    import shutil
    import subprocess
    import sys

    if not sys.platform.startswith("linux") or os.geteuid() == 0:
        pytest.skip("Chromium namespace requires a non-root Linux process")
    bwrap = shutil.which("bwrap")
    if bwrap is None or shutil.which("prlimit") is None:
        pytest.skip("Chromium namespace requires bubblewrap and prlimit")
    probe = subprocess.run(
        [bwrap, "--unshare-all", "--unshare-user", "--disable-userns",
         "--ro-bind", "/", "/", "--", sys.executable, "-I", "-c", "pass"],
        capture_output=True, timeout=10,
    )
    if probe.returncode:
        pytest.skip("Host does not permit the required Linux namespaces")

    settings = _settings(tmp_path)
    package = build_package(_write_source(tmp_path / "source"), tmp_path / "scene.vcm")
    digest = inspect_package(package)["sha256"]
    store = _trusted_store(tmp_path, digest)
    plain = preview_codevideo(settings, package, frame=1, trust_store=store)
    isolated = preview_codevideo(
        settings, package, frame=1, trust_store=store, require_os_isolation=True,
    )
    assert isolated["isolation"] == "linux-bwrap"
    assert isolated["path"] != plain["path"]
    assert isolated["sha256"] == plain["sha256"]
    store.revoke(digest)
    with pytest.raises(DomainError) as caught:
        preview_codevideo(settings, package, frame=1, trust_store=store, require_os_isolation=True)
    assert caught.value.payload["code"] == "VCM_UNTRUSTED"


def test_os_isolated_preview_refuses_unsupported_host(tmp_path, monkeypatch):
    import sys

    settings = _settings(tmp_path)
    package = build_package(_write_source(tmp_path / "source"), tmp_path / "scene.vcm")
    store = _trusted_store(tmp_path, inspect_package(package)["sha256"])
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(DomainError) as caught:
        preview_codevideo(settings, package, trust_store=store, require_os_isolation=True)
    assert caught.value.payload["code"] == "SANDBOX_UNAVAILABLE"
    assert not _cache_outputs(settings)


@requires_browser
def test_timeline_resource_checks_prefixed_vcm_dependency_and_revocation(tmp_path, monkeypatch):
    from vidcraft.app.projects import create_project
    from vidcraft.mcp import server
    from vidcraft.mcp.contracts import CodeVideoIn, PatchIn, PreviewIn

    settings = _settings(tmp_path)
    settings.data_dir.mkdir()
    project = create_project(settings, "Trusted preview", "youtube_landscape")
    pid = project.project_id
    store = TrustStore(tmp_path / "trust.json")
    monkeypatch.setattr(server, "SETTINGS", settings)
    monkeypatch.setattr(server, "TRUST_STORE", store)
    source = _write_source(tmp_path / "source")
    built = server.codevideo(CodeVideoIn(
        action="build", project_id=pid, path=str(source), retain_source=True,
    ))
    assert built["ok"], built
    digest = built["data"]["sha256"]
    store.approve(digest, package_id=MODULE_ID)
    patched = server.timeline_patch(PatchIn(
        project_id=pid, base_revision=project.revision,
        ops=[{"op": "add_vcm_clip", "track_id": "V1", "module_id": MODULE_ID,
              "module_hash": f"sha256:{digest}", "duration_frames": 3}],
    ))
    assert patched["ok"], patched
    output = server.preview(PreviewIn(project_id=pid, frame=1))
    assert output["ok"], output
    path = Path(output["data"]["path"])
    assert server.frame_screenshot(pid, "timeline", path.name) == path.read_bytes()
    store.revoke(digest)
    with pytest.raises(DomainError) as caught:
        server.frame_screenshot(pid, "timeline", path.name)
    assert caught.value.payload["code"] == "VCM_UNTRUSTED"


def test_preview_artifact_folder_cannot_redirect_outside_workspace(tmp_path):
    from vidcraft.app.codevideo import _preview_output
    from vidcraft.app.projects import create_project

    settings = _settings(tmp_path)
    settings.data_dir.mkdir()
    project = create_project(settings, "Preview path policy")
    outside = tmp_path / "outside"
    outside.mkdir()
    root = settings.project_dir(project.project_id) / "renders" / "codevideo"
    root.parent.mkdir(parents=True, exist_ok=True)
    try:
        root.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable to this user")
    with pytest.raises(DomainError) as caught:
        _preview_output(settings, "frame.png", project.project_id)
    assert caught.value.payload["code"] == "POLICY"
    assert not list(outside.iterdir())
