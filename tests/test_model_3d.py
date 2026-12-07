"""Licensed GLB discovery, bounded ingestion and real Code Video compositing."""
from __future__ import annotations

import json
import struct
import time
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, save_assets_manifest
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.mcp import server
from vidcraft.media.glb import GLB_MIME, inspect_glb
from vidcraft.providers import khronos_models, service
from vidcraft.render.browser_executor import BrowserExecutor
from vidcraft.settings import Settings


def triangle_glb(**updates) -> bytes:
    binary = struct.pack("<9f", -1, -1, 0, 1, -1, 0, 0, 1, 0)
    doc = {
        "asset": {"version": "2.0"}, "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteLength": len(binary)}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3,
                       "type": "VEC3", "min": [-1, -1, 0], "max": [1, 1, 0]}],
        "materials": [{"doubleSided": True,
                       "pbrMetallicRoughness": {"baseColorFactor": [0.7, 0.3, 0.1, 1],
                                                "metallicFactor": 0}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "material": 0}]}],
        "nodes": [{"mesh": 0}], "scene": 0, "scenes": [{"nodes": [0]}],
    }
    doc.update(updates)
    encoded = json.dumps(doc).encode()
    encoded += b" " * (-len(encoded) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28 + len(encoded) + len(binary), len(encoded), b"JSON")
            + encoded + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


@pytest.mark.parametrize("bad", [
    {"buffers": [{"byteLength": 36, "uri": "https://example.invalid/model.bin"}]},
    {"images": [{"uri": "other.png"}]},
    {"extensionsRequired": ["KHR_draco_mesh_compression"]},
    {"nodes": [{"mesh": 0, "children": [0]}]},
    {"bufferViews": [{"buffer": 0, "byteLength": 100_000}]},
])
def test_glb_rejects_out_of_contract_models(bad):
    assert inspect_glb(triangle_glb()).triangle_count == 1
    with pytest.raises(DomainError, match="Unsupported GLB"):
        inspect_glb(triangle_glb(**bad))


@pytest.fixture
def project(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path,))
    monkeypatch.setattr(server, "SETTINGS", settings)
    monkeypatch.setattr(server, "TRUST_STORE", TrustStore(tmp_path / "trust.json"))
    response = server.project_create(server.ProjectCreateIn(name="Product", profile="square_social"))
    assert response["ok"], response
    return settings, response["data"]["project_id"]


def _acquire(project, monkeypatch) -> str:
    settings, pid = project
    valid = triangle_glb()
    model = khronos_models._MODELS["avocado"]
    monkeypatch.setitem(khronos_models._MODELS, "avocado", replace(
        model, size=len(valid), sha256=sha256(valid).hexdigest()))
    transfers = []

    def fetch(url, **kwargs):
        assert kwargs["allowed_hosts"] == {"raw.githubusercontent.com"}
        assert khronos_models.REVISION in url
        transfers.append(url)
        return 200, {"content-type": "text/plain"}, valid if len(transfers) > 1 else b"!" + valid[1:], url

    monkeypatch.setattr(service, "safe_fetch", fetch)
    request = server.AssetProviderIn(action="acquire", provider="khronos_models",
                                     project_id=pid, provider_asset_id="avocado", intended_use="commercial")
    bad = server.asset_provider(request)
    assert not bad["ok"] and "checksum" in bad["error"]["message"], bad
    assert not get_assets_manifest(settings, pid)
    response = server.asset_provider(request)
    assert response["ok"], response
    record = response["data"]
    assert record["license_id"] == "CC0-1.0" and record["mime"] == GLB_MIME
    assert server.asset_provider(request)["data"]["asset_id"] == record["asset_id"]
    assert len(transfers) == 2
    return record["asset_id"]


def test_model_provider_discovery_and_in_model_manifest(project, monkeypatch):
    settings, pid = project
    search = server.asset_provider(server.AssetProviderIn(action="search", asset_role="model_3d",
                                                         query="bottle"))
    assert search["ok"], search
    assert search["data"]["provider"] == "khronos_models"
    assert [item["provider_asset_id"] for item in search["data"]["candidates"]] == ["water-bottle"]
    aid = _acquire(project, monkeypatch)
    manifest = get_assets_manifest(settings, pid)
    assert manifest[aid]["kind"] == "model_3d" and manifest[aid]["triangle_count"] == 1


@pytest.mark.skipif(not BrowserExecutor.probe()["configured"], reason="managed Chromium unavailable")
def test_product_orbit_preview_and_commercial_export(project, tmp_path, monkeypatch):
    settings, pid = project
    aid = _acquire(project, monkeypatch)
    request = server.CodeVideoIn(action="model_scene", project_id=pid, duration_frames=8)
    result = server.codevideo(request)
    assert result["ok"], result
    scene = result["data"]
    assert server.codevideo(request)["data"]["sha256"] == scene["sha256"]
    preview = server.CodeVideoIn(action="preview", project_id=pid, path=scene["path"],
                                 bindings={"model": aid}, props={"orbit_degrees": 65})
    assert server.codevideo(preview)["error"]["code"] == "VCM_UNTRUSTED"
    server.TRUST_STORE.approve(scene["sha256"], package_id=scene["module_id"])
    assert server.codevideo(preview.model_copy(update={"bindings": {}}))["error"]["code"] == "MISSING_BINDING"
    assert server.codevideo(preview.model_copy(update={"props": {"camera_pitch": 90}}))["error"]["code"] == "SCHEMA"
    first = server.codevideo(preview)
    later = server.codevideo(preview.model_copy(update={"frame": 6}))
    assert first["ok"] and later["ok"], (first, later)
    assert first["data"]["sha256"] != later["data"]["sha256"]
    assert server.codevideo(preview)["data"]["sha256"] == first["data"]["sha256"]
    with Image.open(first["data"]["path"]) as frame:
        lo, hi = frame.getchannel("A").getextrema()
        assert (lo, hi) == (0, 255)
    background = tmp_path / "background.png"
    Image.new("RGB", (64, 64), (60, 120, 190)).save(background)
    still = server.asset_ingest(server.AssetIngestIn(project_id=pid, path=str(background)))
    assert still["ok"], still
    still_id = still["data"]["asset"]["asset_id"]
    manifest = get_assets_manifest(settings, pid)
    manifest[still_id]["license_status"] = "ALLOWED"  # original color plate generated by this test
    save_assets_manifest(settings, pid, manifest)
    ops = [
        {"op": "insert_clip", "track_id": "V1", "asset_id": still_id,
         "duration_frames": 8},
        {"op": "add_track", "track_id": "V2", "type": "overlay"},
        {"op": "add_vcm_clip", "track_id": "V2", "module_id": scene["module_id"],
         "module_hash": scene["sha256"], "duration_frames": 8, "bindings": {"model": aid},
         "props": {"orbit_degrees": 65}},
    ]
    patch = server.timeline_patch(server.PatchIn(project_id=pid, base_revision=1, ops=ops))
    assert patch["ok"], patch
    result = server.render_export(pid, revision=2, strict=True, commercial=True, resolution="240x240")
    assert result["ok"], result
    job_id = result["data"]["job_id"]
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        time.sleep(result["data"]["poll_interval_ms"] / 1000)
        job = server.job_get(pid, job_id)["data"]["job"]
        if job["status"] not in {"queued", "running"}:
            break
    assert job["status"] == "completed", job
    artifacts = job["artifacts"]
    assert Path(artifacts["export"]).is_file()
    assert aid in Path(artifacts["asset_provenance"]).read_text(encoding="utf-8")
