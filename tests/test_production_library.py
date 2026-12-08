"""Offline checks for routing, verified font ingest, and retry safety."""
from hashlib import sha256

import pytest
from PIL import ImageFont

from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.providers import production_library, service
from vidcraft.providers.contracts import AcquireRequest, SearchRequest
from vidcraft.settings import Settings


def test_production_roles_search_without_network(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("catalog search must stay local")

    monkeypatch.setattr(service, "safe_fetch", unexpected)
    settings = Settings(data_dir=tmp_path)
    for role, media, aid in (
        ("sound_effect", "audio", "clicker"), ("music", "audio", "bright-bgm"),
        ("video_effect", "video", "particle-sphere"), ("font", "font", "noto-sans"),
    ):
        result = service.search(settings, SearchRequest(query="", asset_role=role))
        assert result["provider"] == "production_library"
        assert aid in {candidate["provider_asset_id"] for candidate in result["candidates"]}
        assert {candidate["media_type"] for candidate in result["candidates"]} == {media}


def test_font_hash_manifest_and_retry(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path,))
    project = create_project(settings, "Fonts")
    payload = b"\x00\x01\x00\x00" + b"fixture only" * 4
    expected = sha256(payload).hexdigest()
    entry = production_library._CATALOG["noto-sans"]
    monkeypatch.setitem(production_library._CATALOG, entry.id,
                        entry.model_copy(update={"bytes": len(payload), "sha256": expected}))
    request = AcquireRequest(project_id=project.project_id, provider="production_library",
                             provider_asset_id=entry.id, intended_use="commercial")

    monkeypatch.setattr(service, "safe_fetch", lambda *args, **kwargs: (
        200, {"content-type": "application/octet-stream"}, payload + b"!", entry.url))
    with pytest.raises(DomainError, match="checksum"):
        service.acquire(settings, request)
    assert get_assets_manifest(settings, project.project_id) == {}

    monkeypatch.setattr(service, "safe_fetch", lambda *args, **kwargs: (
        200, {"content-type": "application/octet-stream"}, payload, entry.url))
    monkeypatch.setattr(ImageFont, "truetype", lambda *args, **kwargs:
                        type("Font", (), {"getname": lambda self: ("Noto Sans", "Regular")})())
    record = service.acquire(settings, request)
    root = settings.project_dir(project.project_id)
    asset = get_assets_manifest(settings, project.project_id)[record.asset_id]
    assert asset["font_family"] == "Noto Sans" and asset["origin"] == "provider"
    assert asset["provenance"]["sha256"] == expected
    assert "SIL OPEN FONT LICENSE" in (root / record.source_metadata["license_file"]).read_text(encoding="utf-8")
    assert (root / asset["rel"]).read_bytes() == payload

    def unexpected(*args, **kwargs):
        pytest.fail("already imported font should be reused")

    monkeypatch.setattr(service, "safe_fetch", unexpected)
    assert service.acquire(settings, request).asset_id == record.asset_id
    assert service.status(settings, project.project_id)["used_bytes"] == len(payload)
