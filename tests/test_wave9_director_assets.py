"""Wave 9G: Director asset requirements -> provider search -> acquire -> brief."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from vidcraft import director_assets
from vidcraft.app.projects import create_project
from vidcraft.domain.edit_plan import validate_brief
from vidcraft.domain.errors import err
from vidcraft.mcp.contracts import DirectorIn
from vidcraft.mcp.tools import director as director_tool
from vidcraft.providers.contracts import (
    AcquisitionRecord,
    AssetCandidate,
    SearchResult,
)
from vidcraft.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir()
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _candidate(asset_id: str = "42") -> dict[str, Any]:
    return {
        "provider": "wikimedia", "provider_asset_id": asset_id,
        "title": "Cat", "media_type": "video", "creator": "Alice",
        "page_url": "https://commons.wikimedia.org/wiki/File:Cat.webm",
        "thumbnail_url": "https://upload.wikimedia.org/thumb.jpg",
        "width": 640, "height": 360, "duration_sec": 4.0,
        "license_status": "ALLOWED", "license_id": "CC0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "attribution_required": False, "attribution_text": "CC0",
        "acquisition_eligible": True,
        "download_options": [{"url": "https://upload.wikimedia.org/cat.webm",
                              "width": 640, "height": 360,
                              "mime": "video/webm", "size_bytes": 1234}],
        "ranking_signals": {"score": 1.0},
        "source_metadata": {"source": "wikimedia"},
    }


def _brief() -> dict[str, Any]:
    return {
        "goal": "Two-shot cat intro",
        "target_duration_frames": 60,
        "aspect": "16:9",
        "footage": [
            {"requirement_id": "req_0", "asset_id": "", "label": "cat"},
            {"requirement_id": "req_1", "asset_id": "", "label": "dog"},
        ],
    }


def _record(asset_id: str, provider_asset_id: str) -> AcquisitionRecord:
    return AcquisitionRecord(
        provider="wikimedia", provider_asset_id=provider_asset_id,
        page_url="https://commons.wikimedia.org/wiki/File:X",
        creator="Alice", license_id="CC0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        license_status="ALLOWED", attribution_required=False,
        attribution_text="CC0", intended_use="personal_noncommercial",
        approved_by="agent", approved_at="2026-12-04T00:00:00Z",
        downloaded_at="2026-12-04T00:00:01Z", sha256="a" * 64,
        bytes=1234, mime="video/webm", asset_id=asset_id,
        source_metadata={"source": "wikimedia"})


def test_derive_requirements_skips_satisfied_footage():
    brief = _brief()
    brief["footage"][0]["asset_id"] = "vid_existing.webm"
    reqs = director_assets.derive_requirements(brief)
    assert [r["requirement_id"] for r in reqs] == ["req_1"]


def test_plan_assets_returns_candidates_without_download(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    calls: list[str] = []

    def fake_search(settings, request, secrets=None):
        calls.append(request.query)
        return SearchResult(
            provider="wikimedia", query=request.query,
            candidates=[AssetCandidate(**_candidate())],
            page=1, per_page=5, total_results=1).model_dump()

    monkeypatch.setattr("vidcraft.providers.service.search", fake_search)
    result = director_assets.plan_assets(s, _brief(), limit=3)
    assert calls == ["cat", "dog"]
    assert len(result["requirements"]) == 2
    first = result["requirements"][0]
    assert first["candidates"][0]["provider_asset_id"] == "42"
    assert first["candidates"][0]["license_status"] == "ALLOWED"
    assert "director(action=acquire_assets" in " ".join(result["next_actions"])


def test_plan_assets_surfaces_provider_error_per_requirement(tmp_path, monkeypatch):
    s = _settings(tmp_path)

    def fake_search(settings, request, secrets=None):
        if request.query == "cat":
            raise err("POLICY", "no key", location={"provider": "pexels"})
        return SearchResult(provider="wikimedia", query=request.query,
                            candidates=[], page=1, per_page=5,
                            total_results=0).model_dump()

    monkeypatch.setattr("vidcraft.providers.service.search", fake_search)
    result = director_assets.plan_assets(s, _brief())
    assert result["requirements"][0]["provider_error"] == "POLICY"
    assert any("PROVIDER_ERROR" in w for w in result["warnings"])


def test_acquire_assets_returns_valid_brief(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    p = create_project(s, "director assets")
    brief = _brief()

    def fake_acquire(settings, request, secrets=None):
        return _record(f"img_{request.provider_asset_id}.webm",
                       request.provider_asset_id)

    monkeypatch.setattr("vidcraft.providers.service.acquire", fake_acquire)
    result = director_assets.acquire_assets(
        s, p.project_id, brief,
        [{"requirement_id": "req_0", "provider": "wikimedia",
          "provider_asset_id": "11"},
         {"requirement_id": "req_1", "provider": "wikimedia",
          "provider_asset_id": "22"}])
    assert len(result["acquired"]) == 2
    assert result["brief"]["footage"][0]["asset_id"] == "img_11.webm"
    assert result["brief"]["footage"][1]["asset_id"] == "img_22.webm"
    check = validate_brief(result["brief"],
                           asset_ids={"img_11.webm", "img_22.webm"})
    assert check["ok"], check


def test_acquire_assets_reports_denied_selection(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    p = create_project(s, "director denied")
    monkeypatch.setattr(
        "vidcraft.providers.service.acquire",
        lambda settings, request, secrets=None: (_ for _ in ()).throw(
            err("POLICY", "license_denied", location={})))
    result = director_assets.acquire_assets(
        s, p.project_id, _brief(),
        [{"requirement_id": "req_0", "provider": "wikimedia",
          "provider_asset_id": "11"}])
    assert result["acquired"] == []
    assert result["unresolved"] == ["req_0"]
    assert any("ACQUIRE_ERROR" in w for w in result["warnings"])


def test_director_mcp_surface(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(
        "vidcraft.providers.service.search",
        lambda settings, request, secrets=None: SearchResult(
            provider="wikimedia", query=request.query, candidates=[],
            page=1, per_page=5, total_results=0).model_dump())
    res = director_tool.director_impl(
        s, DirectorIn(action="plan_assets", brief=_brief(), limit=2))
    assert res.get("ok"), res
    assert len(res["data"]["requirements"]) == 2
    bad = director_tool.director_impl(
        s, DirectorIn(action="acquire_assets", brief=_brief(), selections=[]))
    assert bad.get("ok") is False
    assert bad["error"]["code"] == "SCHEMA"
