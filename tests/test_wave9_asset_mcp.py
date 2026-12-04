"""MCP-level asset discovery/approval/acquisition integration (mocked network).

No live provider call is made. The provider HTTP layer is monkeypatched with a
real tiny PNG; the MCP tool, policy, ingest, manifest provenance and quota are
exercised end to end.
"""
from __future__ import annotations

import io
import time
from pathlib import Path

from PIL import Image

from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.projects import create_project
from vidcraft.mcp.contracts import AssetProviderIn
from vidcraft.mcp.tools import asset_provider as _t_asset
from vidcraft.providers import service
from vidcraft.providers.contracts import AssetCandidate, SearchResult
from vidcraft.settings import Settings


class FakeSecrets:
    def __init__(self, mapping: dict[str, str | None]):
        self.mapping = mapping

    def get(self, provider: str) -> str | None:
        return self.mapping.get(provider)


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir()
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 3), (220, 30, 40)).save(buf, format="PNG")
    return buf.getvalue()


def _candidate(png: bytes) -> AssetCandidate:
    url = "https://images.pexels.com/photos/42/preview.png"
    return AssetCandidate(
        provider="pexels", provider_asset_id="42", title="tiny red",
        media_type="image", creator="Test Creator",
        page_url="https://www.pexels.com/photo/42/", preview_url=url,
        thumbnail_url=url, width=4, height=3, duration_sec=0,
        license_id="pexels-license",
        license_url="https://www.pexels.com/license/",
        license_status="ALLOWED", attribution_required=False,
        attribution_text="Pexels license: credit not required",
        source_metadata={"tags": ["red"]}, acquisition_eligible=True,
        cached_at=time.time(),
        download_options=[{"url": url, "width": 4, "height": 3,
                           "mime": "image/png",
                           "size_bytes": len(png)}])


def _fake_fetch(body: bytes):
    def fake(url: str, *, allowed_hosts, headers=None, max_bytes,
             timeout=20, max_redirects=4, method="GET"):
        assert "images.pexels.com" in allowed_hosts
        assert max_bytes > 0
        return 200, {"content-type": "image/png",
                     "content-length": str(len(body))}, body, url
    return fake


def test_mcp_search_approve_acquire_status(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    p = create_project(s, "wave9 asset mcp")
    png = _png()
    candidate = _candidate(png)

    monkeypatch.setattr(service, "SecretsStore",
                        lambda: FakeSecrets({"pexels": "secret-key"}))
    monkeypatch.setattr(
        service.pexels, "search",
        lambda settings, request, key: SearchResult(
            provider="pexels", query=request.query, candidates=[candidate],
            page=request.page, per_page=request.limit, total_results=1))
    search = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="search", query="red",
                           provider="pexels", media_type="image", limit=5))
    assert search.get("ok"), search
    data = search["data"]
    assert data["provider"] == "pexels"
    assert data["candidates"][0]["provider_asset_id"] == "42"
    assert "secret-key" not in str(search)

    approve = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="approve", candidate=data["candidates"][0]))
    assert approve.get("ok"), approve
    assert approve["data"]["decision"]["approved"] is True

    monkeypatch.setattr(service, "safe_fetch", _fake_fetch(png))
    acquired = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="acquire", project_id=p.project_id,
                           provider="pexels", provider_asset_id="42",
                           intended_use="personal_noncommercial"))
    assert acquired.get("ok"), acquired
    record = acquired["data"]
    assert record["asset_id"]
    assert record["sha256"]
    assert record["license_status"] == "ALLOWED"
    manifest = get_assets_manifest(s, p.project_id)
    info = manifest[record["asset_id"]]
    assert info["provenance"]["provider"] == "pexels"
    assert info["provenance"]["provider_asset_id"] == "42"
    assert info["provenance"]["asset_id"] == record["asset_id"]

    status = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="status", project_id=p.project_id))
    assert status.get("ok"), status
    assert status["data"]["count"] == 1
    assert status["data"]["quota"]["used_bytes"] == len(png)
    assert "secret-key" not in str(status)


def test_mcp_missing_key_is_policy_error(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(service, "SecretsStore", lambda: FakeSecrets({}))
    res = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="search", query="x", provider="pexels"))
    assert res.get("ok") is False
    assert res["error"]["code"] == "POLICY"


def test_mcp_unknown_provider_and_action(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(service, "SecretsStore",
                        lambda: FakeSecrets({"pexels": "k"}))
    bad = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="search", query="x", provider="notreal"))
    assert bad.get("ok") is False
    assert bad["error"]["code"] == "UNSUPPORTED"
    bad_action = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="search", query=""))  # type: ignore[arg-type]
    assert bad_action.get("ok") is False
    assert bad_action["error"]["code"] == "SCHEMA"


def test_mcp_acquire_requires_review_opt_in(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    p = create_project(s, "wave9 asset review")
    png = _png()
    candidate = _candidate(png).model_copy(
        update={"license_status": "REVIEW_REQUIRED"})
    monkeypatch.setattr(service, "SecretsStore",
                        lambda: FakeSecrets({"pexels": "k"}))
    monkeypatch.setattr(
        service.pexels, "search",
        lambda settings, request, key: SearchResult(
            provider="pexels", query=request.query, candidates=[candidate],
            page=1, per_page=12, total_results=1))
    search = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="search", query="red", provider="pexels",
                           media_type="image"))
    assert search.get("ok"), search
    monkeypatch.setattr(service, "safe_fetch", _fake_fetch(png))
    refused = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="acquire", project_id=p.project_id,
                           provider="pexels", provider_asset_id="42",
                           intended_use="commercial_ad"))
    assert refused.get("ok") is False
    assert refused["error"]["code"] == "POLICY"
    accepted = _t_asset.asset_provider_impl(
        s, AssetProviderIn(action="acquire", project_id=p.project_id,
                           provider="pexels", provider_asset_id="42",
                           intended_use="commercial_ad",
                           allow_review_required=True))
    assert accepted.get("ok"), accepted
    assert accepted["data"]["license_status"] == "REVIEW_REQUIRED"
