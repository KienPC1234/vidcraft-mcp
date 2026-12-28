"""Phase 4B multi-provider discovery, ranking, filters, reference boundary and MCP."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local, save_assets_manifest
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import AssetProviderIn
from vidcraft.mcp.tools.asset_provider import asset_provider_impl
from vidcraft.providers import pexels, pixabay, service, wikimedia, youtube
from vidcraft.providers.cache import ProviderCache, cache_key
from vidcraft.providers.contracts import (
    AssetCandidate,
    ProviderCapability,
    SearchRequest,
    SearchResult,
)
from vidcraft.providers.query import MAX_ONLINE_QUERIES, plan_queries, provider_queries
from vidcraft.settings import Settings


class FakeSecrets:
    def __init__(self, mapping: dict[str, str | None] | None = None):
        self.mapping = mapping or {}

    def get(self, provider: str) -> str | None:
        return self.mapping.get(provider)


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _candidate(provider: str, aid: str, **fields: Any) -> AssetCandidate:
    base: dict[str, Any] = {
        "provider": provider,
        "provider_asset_id": aid,
        "title": "ocean waves",
        "media_type": "video",
        "width": 1920,
        "height": 1080,
        "duration_sec": 8.0,
        "license_status": "ALLOWED",
        "license_id": "cc0",
        "acquisition_eligible": True,
        "source_metadata": {"tags": ["ocean", "waves"]},
        "download_options": [{
            "url": f"https://cdn.example.test/{provider}/{aid}.mp4",
            "width": 1920,
            "height": 1080,
            "mime": "video/mp4",
            "size_bytes": 1000,
        }],
    }
    base.update(fields)
    return AssetCandidate(**base)


def _result(provider: str, candidates: list[AssetCandidate], **fields: Any) -> SearchResult:
    return SearchResult(
        provider=provider,
        query=fields.pop("query", "ocean waves"),
        candidates=candidates,
        per_page=fields.pop("per_page", 12),
        total_results=len(candidates),
        **fields,
    )


def test_capabilities_are_additive_and_old_contract_shapes_remain_valid() -> None:
    catalog = {item.provider: item for item in service.catalog(FakeSecrets({"pexels": "k"}))}
    for old in ("pexels", "pixabay", "wikimedia", "internet_archive", "openverse",
                "production_library", "google_fonts", "khronos_models"):
        assert old in catalog
        item = catalog[old]
        assert item.media_types and isinstance(item.configured, bool)
        assert "search" in item.capabilities and "acquire" in item.capabilities
    assert catalog["pexels"].category == "STOCK_MEDIA"
    assert catalog["pexels"].configured is True
    assert catalog["pixabay"].configured is False
    assert catalog["wikimedia"].category == "OPEN_MEDIA"
    assert catalog["nasa"].category == "SCIENTIFIC_MEDIA"
    assert catalog["nasa"].capabilities["acquire"] is True
    assert catalog["youtube"].category == "REFERENCE_ONLY"
    assert catalog["youtube"].capabilities["reference_only"] is True
    assert catalog["youtube"].capabilities["acquire"] is False
    assert catalog["local_library"].category == "LOCAL_LIBRARY"
    assert catalog["local_library"].requires_project is True
    assert catalog["local_library"].capabilities["local_search"] is True
    assert catalog["local_library"].capabilities["acquire"] is False

    # Old ProviderCapability payload (without Phase 4 fields) still validates.
    old_cap = ProviderCapability(
        provider="x", media_types=["image"], catalog_roles=[], local_catalog=False,
        needs_api_key=False, configured=True,
    )
    assert old_cap.category == "" and old_cap.capabilities == {}
    # Old SearchRequest defaults are empty/backward compatible.
    request = SearchRequest(query="x", provider="pexels")
    assert request.providers == [] and request.filters == {} and request.project_id == ""
    # Cache-key params omit empty new fields but include non-empty filters.
    params = service._cache_params(request)
    assert not ({"providers", "project_id", "filters", "query_variants", "intent"} & set(params))
    with_filter = service._cache_params(SearchRequest(query="x", provider="pexels", filters={"commercial_use": True}))
    assert with_filter["filters"] == {"commercial_use": True}


def test_multi_provider_partial_failures_timeout_and_secret_redaction(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    project = create_project(settings, "Multi Project", profile="short_vertical")
    pid = project.project_id
    img = tmp_path / "local.png"
    Image.new("RGB", (640, 360), (10, 20, 30)).save(img)
    asset = ingest_local(settings, pid, img, mode="copy")
    manifest = get_assets_manifest(settings, pid)
    manifest[asset["asset_id"]]["title"] = "ocean local waves"
    save_assets_manifest(settings, pid, manifest)

    monkeypatch.setattr(pexels, "search", lambda s, req, key: _result(
        "pexels", [_candidate("pexels", "100", title="ocean waves", media_type="image")]))
    monkeypatch.setattr(pixabay, "search", lambda s, req, key: _result("pixabay", []))

    def slow_wikimedia(settings, request, key):
        time.sleep(0.15)
        return _result("wikimedia", [_candidate("wikimedia", "200", media_type="image")])

    monkeypatch.setattr(wikimedia, "search", slow_wikimedia)

    out = service.multi_search(
        settings,
        SearchRequest(
            query="ocean waves", media_type="image",
            providers=["pexels", "pixabay", "wikimedia", "local_library"],
            project_id=pid,
            filters={"provider_timeout_sec": 0.05, "verify_files": True},
        ),
        FakeSecrets({"pexels": "SECRET-PEXELS-KEY"}),
    )
    assert out["providers_requested"] == ["pexels", "pixabay", "wikimedia", "local_library"]
    assert out["providers_succeeded"] == ["pexels", "local_library"]
    assert set(out["providers_failed"]) == {"pixabay", "wikimedia"}
    codes = {d["code"] for d in out["diagnostics"]}
    assert "PROVIDER_NOT_CONFIGURED" in codes
    assert "PROVIDER_UNAVAILABLE" in codes
    assert any(d["provider"] == "wikimedia" and "timed out" in d["message"] for d in out["diagnostics"])
    assert all(d["provider"] != "pexels" for d in out["diagnostics"])
    assert any(c["provider"] == "pexels" for c in out["candidates"])
    assert any(c["provider"] == "local_library" for c in out["candidates"])
    assert out["reference_candidates"] == []
    assert out["filter_report"]
    assert "SECRET-PEXELS-KEY" not in json.dumps(out)
    assert out["warnings"]


def test_multi_provider_ranking_dedupe_explanations_and_filters(tmp_path, monkeypatch):
    settings = _settings(tmp_path)

    pexels_items = [
        _candidate("pexels", "1", title="ocean waves at sunset", creator="Same Creator",
                   page_url="https://www.pexels.com/video/shared-source/"),
        _candidate("pexels", "2", title="ocean waves drone", creator="Same Creator",
                   width=1280, height=720, duration_sec=6.0,
                   license_status="REVIEW_REQUIRED"),
        _candidate("pexels", "3", title="ocean waves unknown fps", creator="Same Creator",
                   source_metadata={"tags": ["ocean"], "has_audio": None}),
        _candidate("pexels", "4", title="ocean waves stale restricted", creator="Restricted",
                   license_status="ALLOWED", license_id="CC BY-NC 4.0",
                   license_url="https://creativecommons.org/licenses/by-nc/4.0/"),
    ]
    pixabay_items = [
        # Same canonical source page as pexels 1 -> cross-provider duplicate.
        _candidate("pixabay", "9", title="ocean waves mirror", creator="Other",
                   page_url="https://pexels.com/video/shared-source/?utm=1",
                   source_metadata={"tags": ["ocean"], "frame_rate": 60.0}),
        _candidate("pixabay", "10", title="ocean waves pinned", creator="Other",
                   source_metadata={"tags": ["ocean"]},
                   download_options=[{
                       "url": "https://cdn.pixabay.com/10.mp4", "width": 1920,
                       "height": 1080, "mime": "video/mp4", "size_bytes": 10,
                       "sha256": "a" * 64,
                   }]),
    ]
    wikimedia_items = [
        # Same pinned sha256 as pixabay 10 -> duplicate by verified hash.
        _candidate("wikimedia", "55", title="ocean waves pinned copy", creator="Wiki",
                   source_metadata={"tags": ["ocean"], "frame_rate": 60.0},
                   download_options=[{
                       "url": "https://upload.wikimedia.org/55.mp4", "width": 1920,
                       "height": 1080, "mime": "video/mp4", "size_bytes": 10,
                       "sha256": "a" * 64,
                   }]),
    ]
    monkeypatch.setattr(pexels, "search", lambda s, req, key: _result("pexels", pexels_items))
    monkeypatch.setattr(pixabay, "search", lambda s, req, key: _result("pixabay", pixabay_items))
    monkeypatch.setattr(wikimedia, "search", lambda s, req, key: _result("wikimedia", wikimedia_items))
    secrets = FakeSecrets({"pexels": "k", "pixabay": "k"})

    request = SearchRequest(
        query="ocean waves", media_type="video",
        providers=["pexels", "pixabay", "wikimedia"],
        filters={"orientation": "landscape", "audio_required": True,
                 "orientation_strict": True, "bogus_filter": 1},
    )
    # orientation_strict and bogus_filter are unsupported; the supported
    # orientation filter still applies.
    request.filters.pop("orientation_strict")
    first = service.multi_search(settings, request, secrets)
    second = service.multi_search(settings, request, secrets)
    assert [c["provider_asset_id"] for c in first["candidates"]] == [
        c["provider_asset_id"] for c in second["candidates"]
    ]
    assert first["duplicates_suppressed"] >= 2
    # Cross-provider duplicate page URL kept only once.
    assert sum(1 for c in first["candidates"]
               if c["provider_asset_id"] in ("1", "9")) == 1
    # Pinned hash duplicate removed; the first scored copy is retained.
    assert sum(1 for c in first["candidates"]
               if c["provider_asset_id"] in ("10", "55")) == 1
    assert all("reasons" in c and "warnings" in c for c in first["candidates"])
    # Unknown audio presence is kept with a warning rather than invented.
    unknown_audio = [c for c in first["candidates"] if c["provider_asset_id"] == "3"]
    if unknown_audio:
        assert any("audio presence unknown" in w for w in unknown_audio[0]["warnings"])
    assert "bogus_filter" in first["unsupported_filters"]
    assert any("bogus_filter" in w for w in first["warnings"])
    reports = {r["provider"]: r for r in first["filter_report"]}
    assert reports["pexels"]["filters_applied"]
    assert reports["pexels"]["dropped"].get("rights", 0) == 0

    # Commercial-only filter drops REVIEW_REQUIRED and UNKNOWN candidates.
    commercial_request = SearchRequest(
        query="ocean waves", media_type="video",
        providers=["pexels", "pixabay", "wikimedia"],
        filters={"commercial_use": True},
    )
    commercial = service.multi_search(settings, commercial_request, secrets)
    assert all(c["license_status"] == "ALLOWED" for c in commercial["candidates"])
    assert all(c["provider_asset_id"] not in ("2", "4") for c in commercial["candidates"])

    # Frame-rate filter excludes unknown metadata and reports it.
    fps_request = SearchRequest(
        query="ocean waves", media_type="video",
        providers=["pexels", "pixabay", "wikimedia"],
        filters={"min_frame_rate": 50},
    )
    fps_out = service.multi_search(settings, fps_request, secrets)
    assert fps_out["candidates"]
    assert all(c["source_metadata"].get("frame_rate") == 60.0 for c in fps_out["candidates"])
    fps_reports = {r["provider"]: r for r in fps_out["filter_report"]}
    assert fps_reports["pexels"]["unknown_metadata"].get("frame_rate", 0) >= 1

    # Unsupported filter alone yields an explicit diagnostic/warning.
    unsupported = service.multi_search(
        settings,
        SearchRequest(query="ocean", media_type="video", providers=["pexels"],
                      filters={"not_a_real_filter": True}),
        secrets,
    )
    assert "not_a_real_filter" in unsupported["unsupported_filters"]
    assert any("not_a_real_filter" in w for w in unsupported["warnings"])


def test_reference_only_results_are_separate_ordered_and_never_acquirable(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    project = create_project(settings, "Reference Project", profile="short_vertical")
    pid = project.project_id

    def _yt(aid: str, title: str) -> AssetCandidate:
        return AssetCandidate(
            provider="youtube", provider_asset_id=aid, title=title, media_type="video",
            creator="Channel", page_url=f"https://www.youtube.com/watch?v={aid}",
            license_status="UNKNOWN", license_id="youtube-reference",
            license_url="https://www.youtube.com/t/terms",
            acquisition_eligible=False, reference_only=True,
            download_options=[], preview_url="", thumbnail_url="",
            source_metadata={"source": "youtube"},
        )

    calls: list[str] = []

    def fake_youtube(settings_arg, request, key):
        calls.append(request.query)
        assert key == "YT-SECRET"
        # Deliberately reverse query-relevance order; provider order must win.
        return _result("youtube", [_yt("AAAAAAAAAAA", "unrelated"), _yt("BBBBBBBBBBB", "ocean waves")],
                       reference_only=True)

    monkeypatch.setattr(youtube, "search", fake_youtube)
    monkeypatch.setattr(pexels, "search", lambda s, req, key: _result(
        "pexels", [_candidate("pexels", "1", title="ocean waves")]))
    secrets = FakeSecrets({"youtube": "YT-SECRET", "pexels": "k"})

    out = service.search(settings, SearchRequest(
        query="ocean waves", media_type="video", provider="youtube",
        query_variants=["variant one", "variant two", "variant three"],
    ), secrets)
    assert out["reference_only"] is True
    assert [c["provider_asset_id"] for c in out["candidates"]] == ["AAAAAAAAAAA", "BBBBBBBBBBB"]
    assert len(calls) <= MAX_ONLINE_QUERIES
    for candidate in out["candidates"]:
        assert candidate["reference_only"] is True
        assert candidate["acquisition_eligible"] is False
        assert candidate["download_options"] == []
        assert candidate["preview_url"] == "" and candidate["thumbnail_url"] == ""
        assert candidate["license_status"] != "ALLOWED"
    assert any("Reference-only" in w for w in out["warnings"])
    # Reference-only search must not persist item or result caches.
    assert not list((settings.shared_cache_dir / "providers").rglob("*.json"))

    with pytest.raises(DomainError) as acq_exc:
        service.acquire(settings, service.AcquireRequest(
            project_id=pid, provider="youtube", provider_asset_id="AAAAAAAAAAA",
            intended_use="personal_noncommercial"))
    assert acq_exc.value.payload["code"] == "REFERENCE_ONLY"

    decision = service.approve({
        "provider": "youtube", "provider_asset_id": "AAAAAAAAAAA",
        "license_status": "REVIEW_REQUIRED", "reference_only": True,
    }, {"allowed_statuses": ["ALLOWED"], "allow_review_required": True})
    assert decision["approved"] is False
    assert decision["reason"] == "reference_only"

    multi = service.multi_search(settings, SearchRequest(
        query="ocean waves", media_type="video",
        providers=["youtube", "pexels"],
    ), secrets)
    assert multi["providers_succeeded"] == ["youtube", "pexels"]
    assert all(c["provider"] != "youtube" for c in multi["candidates"])
    assert [c["provider_asset_id"] for c in multi["reference_candidates"]] == [
        "AAAAAAAAAAA", "BBBBBBBBBBB"]
    assert multi["candidates"][0]["provider"] == "pexels"
    assert any("separately" in w for w in multi["warnings"])
    assert "YT-SECRET" not in json.dumps(multi)


def test_query_planner_bounds_variants_and_uses_structured_intent(monkeypatch):
    intent = {
        "subject": "data center", "action": "servers operating",
        "environment": "cold aisle", "camera": "slow tracking shot",
        "lighting": "cool blue",
    }
    req = SearchRequest(
        query="data center", media_type="video", intent=intent,
        query_variants=["blue server room", "server racks", "extra 3", "extra 4"],
    )
    planned = plan_queries(req)
    assert planned[0] == "data center"
    assert 1 <= len(planned) <= 3
    assert all(planned.count(q) == 1 for q in planned)
    assert "data center servers operating cold aisle slow tracking shot cool blue" in planned
    assert len(provider_queries(req, "pexels")) <= MAX_ONLINE_QUERIES
    assert len(provider_queries(req, "local_library")) <= 3
    # Intent-only query composes a bounded query.
    intent_only = SearchRequest(query="", media_type="video", intent={"subject": "Mars", "action": "rover"})
    assert plan_queries(intent_only)[0] == "Mars rover"
    # Explicit expansion opt-out keeps the primary query only.
    no_expand = SearchRequest(query="data center", intent=intent,
                              filters={"expand_intent": False})
    assert plan_queries(no_expand) == ["data center"]
    # Explicit variants survive expand_intent=false; only intent composition is disabled.
    variants_no_expand = SearchRequest(
        query="data center", intent=intent,
        query_variants=["blue server room"], filters={"expand_intent": False})
    assert plan_queries(variants_no_expand) == ["data center", "blue server room"]


def test_multi_search_query_variant_calls_are_bounded(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    seen: list[str] = []

    def fake_pexels(settings_arg, request, key):
        seen.append(request.query)
        return _result("pexels", [_candidate("pexels", request.query.replace(" ", "_")[:8])])

    monkeypatch.setattr(pexels, "search", fake_pexels)
    out = service.multi_search(
        settings,
        SearchRequest(query="alpha", media_type="video", providers=["pexels"],
                      query_variants=["beta", "gamma", "delta"]),
        FakeSecrets({"pexels": "k"}),
    )
    assert seen == ["alpha", "beta"]
    assert out["queries_used"][:2] == ["alpha", "beta"]
    assert len(out["candidates"]) == 2
    assert any(c["provider_asset_id"] == "beta" for c in out["candidates"])


def test_rate_limited_provider_is_reported_while_others_succeed(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(pexels, "search", lambda s, req, key: SearchResult(
        provider="pexels", query="x", candidates=[],
        rate_limit={"limited": True, "status": 429, "retry_after_sec": 4},
        warnings=["Pexels rate limited"]))
    monkeypatch.setattr(pixabay, "search", lambda s, req, key: _result(
        "pixabay", [_candidate("pixabay", "7", title="ocean")]))
    out = service.multi_search(
        settings,
        SearchRequest(query="ocean", media_type="video", providers=["pexels", "pixabay"]),
        FakeSecrets({"pexels": "k", "pixabay": "k"}),
    )
    assert out["providers_succeeded"] == ["pexels", "pixabay"]
    assert any(d["code"] == "RATE_LIMITED" and d["provider"] == "pexels" for d in out["diagnostics"])
    assert [c["provider"] for c in out["candidates"]] == ["pixabay"]
    assert any("rate" in w.lower() for w in out["warnings"])


def test_mcp_asset_provider_actions_capabilities_inspect_attribution_and_errors(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(service, "_secrets_store", lambda secrets=None: FakeSecrets({}))
    project = create_project(settings, "MCP Discovery", profile="short_vertical")
    pid = project.project_id
    img = tmp_path / "mcp_local.png"
    Image.new("RGB", (640, 360), (1, 2, 3)).save(img)
    asset = ingest_local(settings, pid, img, mode="copy")
    manifest = get_assets_manifest(settings, pid)
    manifest[asset["asset_id"]].update({"title": "Modern city skyline", "tags": ["city"]})
    manifest[asset["asset_id"]]["provenance"] = {
        "provider": "local", "provider_asset_id": asset["asset_id"],
        "page_url": "", "creator": "Tester", "license_id": "CC0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "license_status": "ALLOWED", "attribution_required": True,
        "attribution_text": "Tester / CC0", "intended_use": "personal_noncommercial",
        "approved_by": "agent", "approved_at": "2026-01-01T00:00:00+00:00",
        "downloaded_at": "2026-01-01T00:00:00+00:00", "sha256": asset["sha256"],
        "bytes": asset["size"], "mime": "image/png", "asset_id": asset["asset_id"],
        "asset_role": "", "source_metadata": {},
    }
    save_assets_manifest(settings, pid, manifest)

    catalog = asset_provider_impl(settings, AssetProviderIn(action="catalog"))
    assert catalog["ok"] is True
    assert set(catalog) == {"ok", "data", "revision", "warnings", "next_actions"}
    names = {p["provider"] for p in catalog["data"]["providers"]}
    assert {"nasa", "youtube", "local_library"} <= names

    caps = asset_provider_impl(settings, AssetProviderIn(action="capabilities"))
    assert caps["ok"] is True
    assert "filters" in caps["data"] and "multi_provider" in caps["data"]
    assert "local_library" in {p["provider"] for p in caps["data"]["providers"]}

    ambiguity = asset_provider_impl(settings, AssetProviderIn(
        action="search", provider="local_library", providers=["local_library"],
        project_id=pid, query="city", media_type="image"))
    assert ambiguity["ok"] is False and ambiguity["error"]["code"] == "SCHEMA"

    local_search = asset_provider_impl(settings, AssetProviderIn(
        action="search", provider="local_library", project_id=pid,
        query="city", media_type="image", filters={"verify_files": True}))
    assert local_search["ok"] is True
    assert local_search["data"]["provider"] == "local_library"
    cand = local_search["data"]["candidates"][0]
    inspected = asset_provider_impl(settings, AssetProviderIn(
        action="inspect", provider="local_library",
        provider_asset_id=cand["provider_asset_id"]))
    assert inspected["ok"] is True
    assert inspected["data"]["attribution"]["creator"] == "Tester"
    assert inspected["data"]["acquisition"]["eligible"] is False
    assert inspected["data"]["capabilities"]["provider"] == "local_library"

    attribution = asset_provider_impl(settings, AssetProviderIn(
        action="attribution", project_id=pid))
    assert attribution["ok"] is True
    item = attribution["data"]["items"][0]
    assert item["attribution_text"] == "Tester / CC0"
    assert item["license_status"] == "ALLOWED"
    bad_attr = asset_provider_impl(settings, AssetProviderIn(action="attribution"))
    assert bad_attr["ok"] is False and bad_attr["error"]["code"] == "SCHEMA"

    # Multi-provider search through MCP: local succeeds, unconfigured pexels diagnostic.
    multi = asset_provider_impl(settings, AssetProviderIn(
        action="search", project_id=pid, query="city", media_type="image",
        providers=["local_library", "pexels"], filters={"verify_files": True}))
    assert multi["ok"] is True
    assert multi["data"]["providers_succeeded"] == ["local_library"]
    assert any(d["code"] == "PROVIDER_NOT_CONFIGURED" for d in multi["data"]["diagnostics"])
    assert len(multi["data"]["candidates"]) >= 1

    # Reference-only MCP flow: search/inspect/approve never authorizes acquisition.
    def _yt(settings_arg, request, key):
        return _result("youtube", [AssetCandidate(
            provider="youtube", provider_asset_id="CCCCCCCCCCC", title="Reference",
            media_type="video", creator="Chan", page_url="https://www.youtube.com/watch?v=CCCCCCCCCCC",
            license_status="UNKNOWN", acquisition_eligible=False, reference_only=True,
            download_options=[], preview_url="", thumbnail_url="")], reference_only=True)

    monkeypatch.setattr(youtube, "search", lambda s, req, key: _yt(s, req, key))
    monkeypatch.setattr(youtube, "resolve", lambda s, aid, key: _yt(s, SearchRequest(query=""), key).candidates[0])
    monkeypatch.setattr(service, "_configured_key", lambda store, name: "YTKEY" if name == "youtube" else "")
    yt = asset_provider_impl(settings, AssetProviderIn(
        action="search", provider="youtube", query="EUV lithography", media_type="video"))
    assert yt["ok"] is True and yt["data"]["reference_only"] is True
    assert yt["next_actions"] == ["asset_provider(inspect)"]
    assert "YTKEY" not in json.dumps(yt)
    inspected_yt = asset_provider_impl(settings, AssetProviderIn(
        action="inspect", provider="youtube", provider_asset_id="CCCCCCCCCCC"))
    assert inspected_yt["ok"] is True
    assert inspected_yt["data"]["acquisition"]["reference_only"] is True
    assert inspected_yt["data"]["acquisition"]["eligible"] is False
    approved = asset_provider_impl(settings, AssetProviderIn(
        action="approve", provider="youtube", provider_asset_id="CCCCCCCCCCC",
        allow_review_required=True))
    assert approved["ok"] is True
    assert approved["data"]["decision"]["approved"] is False
    assert approved["data"]["decision"]["reason"] == "reference_only"
    denied = asset_provider_impl(settings, AssetProviderIn(
        action="acquire", project_id=pid, provider="youtube",
        provider_asset_id="CCCCCCCCCCC", intended_use="personal_noncommercial"))
    assert denied["ok"] is False
    assert denied["error"]["code"] == "REFERENCE_ONLY"


def test_old_cache_entry_without_new_fields_still_loads(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(pexels, "search", lambda s, req, key: _result(
        "pexels", [_candidate("pexels", "42", title="ocean")]))
    request = SearchRequest(query="ocean", media_type="video", provider="pexels")
    params = service._cache_params(request)
    key = cache_key("pexels", request.query, params)
    old_payload = {
        "provider": "pexels", "query": "ocean", "page": 1, "per_page": 12,
        "total_results": 1, "rate_limit": {}, "cached": False, "warnings": [],
        "candidates": [{
            "provider": "pexels", "provider_asset_id": "42", "title": "ocean",
            "media_type": "video", "license_status": "ALLOWED",
            "acquisition_eligible": True, "source_metadata": {}, "download_options": [],
        }],
    }
    ProviderCache(settings).put(key, old_payload)
    out = service.search(settings, request, FakeSecrets({"pexels": "k"}))
    assert out["cached"] is True
    assert out["candidates"][0]["provider_asset_id"] == "42"
    assert out["candidates"][0]["reference_only"] is False
    assert out["queries_used"] == ["ocean"]


def test_diversity_penalty_reorders_and_unknown_dimensions_are_filtered():
    from vidcraft.providers.ranking import dedupe_candidates, filter_candidates, rank_candidates

    request = SearchRequest(
        query="ocean waves", media_type="video",
        limit=10, filters={"commercial_use": "true"},
    )
    candidates = [
        _candidate("pexels", "1", title="ocean waves", creator="Repeated"),
        _candidate("pexels", "2", title="ocean waves", creator="Repeated"),
        _candidate("pexels", "3", title="ocean waves", creator="Other"),
        _candidate("pexels", "4", title="ocean waves", creator="UnknownDim",
                   width=0, height=0),
    ]
    ranked, _warnings = rank_candidates(request, candidates, diversify=True)
    ids = [c.provider_asset_id for c in ranked]
    # Repeated creator's second item is penalized and re-sorted behind "Other".
    assert ids.index("3") < ids.index("2")
    penalized = next(c for c in ranked if c.provider_asset_id == "2")
    assert penalized.ranking_signals["diversity_penalty"] > 0
    assert any("diversity" in reason for reason in penalized.reasons)
    penalties = [c.ranking_signals.get("diversity_penalty", 0) for c in ranked]
    assert max(penalties) == 0.05

    # Invalid boolean filter values fail typed instead of silently disappearing.
    with pytest.raises(DomainError) as bad_bool:
        filter_candidates(
            SearchRequest(query="ocean", media_type="video",
                          filters={"audio_required": "maybe"}),
            [_candidate("pexels", "5")], provider="pexels")
    assert bad_bool.value.payload["code"] == "SCHEMA"
    request_width = SearchRequest(query="ocean", media_type="video", min_width=100)
    kept, fw, report, unsupported = filter_candidates(
        request_width, [_candidate("pexels", "6", width=0, height=1080)],
        provider="pexels")
    assert kept == []
    assert report["dropped"].get("unknown_width") == 1
    assert report["unknown_metadata"].get("width") == 1
    assert fw and unsupported == []

    # Dedupe prefers an existing local candidate over an external duplicate even
    # when the external candidate appears first/higher.
    external = _candidate("pexels", "9", page_url="https://example.test/shared")
    local = _candidate("local_library", "proj:1", page_url="https://example.test/shared")
    deduped, suppressed = dedupe_candidates([external, local], prefer_local=True)
    assert suppressed == 1
    assert [c.provider for c in deduped] == ["local_library"]


def test_mcp_inspect_does_not_trust_unknown_provider_eligibility_and_local_browse(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(service, "_secrets_store", lambda secrets=None: FakeSecrets({}))
    project = create_project(settings, "Browse", profile="short_vertical")
    pid = project.project_id
    img = tmp_path / "browse.png"
    Image.new("RGB", (320, 180), (5, 6, 7)).save(img)
    ingest_local(settings, pid, img, mode="copy")
    # Empty query is allowed for local_library browse.
    browsed = asset_provider_impl(settings, AssetProviderIn(
        action="search", provider="local_library", project_id=pid,
        query="", media_type="image", filters={"verify_files": True}))
    assert browsed["ok"] is True
    assert browsed["data"]["candidates"]
    # Caller-supplied unknown-provider candidate cannot claim eligibility.
    inspected = asset_provider_impl(settings, AssetProviderIn(
        action="inspect",
        candidate={"provider": "made_up", "provider_asset_id": "x",
                   "acquisition_eligible": True, "license_status": "ALLOWED"}))
    assert inspected["ok"] is True
    assert inspected["data"]["acquisition"]["eligible"] is False
    rejected = asset_provider_impl(settings, AssetProviderIn(
        action="search", query="x" * 513, media_type="video"))
    assert rejected["ok"] is False and rejected["error"]["code"] == "SCHEMA"


def test_acquire_falls_back_to_next_variant_when_first_exceeds_byte_cap(tmp_path, monkeypatch):
    import io
    from vidcraft.providers import nasa
    from vidcraft.providers.contracts import AcquireRequest, provider_policy_error

    settings = _settings(tmp_path)
    monkeypatch.setattr(service, "_secrets_store", lambda secrets=None: FakeSecrets({}))
    project = create_project(settings, "Variant Fallback", profile="short_vertical")
    pid = project.project_id
    png = io.BytesIO()
    Image.new("RGB", (64, 64), (9, 9, 9)).save(png, format="PNG")
    body = png.getvalue()
    candidate = _candidate(
        "nasa", "PIA-VAR", title="Variant test", media_type="image",
        creator="NASA/JPL", creator_field="", license_status="ALLOWED",
        license_id="Public Domain/CC0", license_url="https://www.nasa.gov/",
        attribution_required=True, attribution_text="NASA/JPL test",
        page_url="https://images.nasa.gov/details/PIA-VAR",
        download_options=[
            {"url": "https://images-assets.nasa.gov/image/PIA-VAR/PIA-VAR~orig.png",
             "width": 0, "height": 0, "mime": "image/png", "size_bytes": 0,
             "variant": "orig"},
            {"url": "https://images-assets.nasa.gov/image/PIA-VAR/PIA-VAR~thumb.png",
             "width": 0, "height": 0, "mime": "image/png", "size_bytes": 0,
             "variant": "thumb"},
        ],
    )
    monkeypatch.setattr(nasa, "resolve", lambda s, aid, key: candidate)
    calls: list[str] = []

    def fake_fetch(url, **kwargs):
        calls.append(url)
        if url.endswith("~orig.png"):
            raise provider_policy_error("Response exceeds max_bytes=50000")
        return 200, {"content-type": "image/png"}, body, url

    monkeypatch.setattr(service, "safe_fetch", fake_fetch)
    # Avoid needing a real NASA adapter registration override: the registry already has nasa.
    record = service.acquire(settings, AcquireRequest(
        project_id=pid, provider="nasa", provider_asset_id="PIA-VAR",
        intended_use="personal_noncommercial", allow_review_required=True))
    assert record.provider == "nasa" and record.bytes == len(body)
    assert len(calls) == 2 and calls[1].endswith("~thumb.png")


def test_strict_filter_validation_and_service_provider_ambiguity(tmp_path, monkeypatch):
    from vidcraft.providers.ranking import filter_candidates

    settings = _settings(tmp_path)
    monkeypatch.setattr(service, "_secrets_store", lambda secrets=None: FakeSecrets({}))
    # String "false" is coerced rather than treated as truthy.
    req = SearchRequest(query="ocean", intent={"subject": "data center"},
                        filters={"expand_intent": "false"})
    assert plan_queries(req) == ["ocean"]
    # Invalid license_statuses shape and boolean values are typed SCHEMA errors.
    with pytest.raises(DomainError) as bad_statuses:
        filter_candidates(
            SearchRequest(query="x", filters={"license_statuses": "ALLOWED"}),
            [_candidate("pexels", "1")], provider="pexels")
    assert bad_statuses.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError) as bad_bool:
        filter_candidates(
            SearchRequest(query="x", filters={"commercial_use": "not-a-bool"}),
            [_candidate("pexels", "1")], provider="pexels")
    assert bad_bool.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError) as ambiguous:
        service.multi_search(
            settings,
            SearchRequest(query="x", provider="pexels", providers=["pixabay"]),
            FakeSecrets({"pexels": "k"}),
        )
    assert ambiguous.value.payload["code"] == "SCHEMA"
    # MCP rejects >3 variants instead of silently truncating them.
    rejected = asset_provider_impl(settings, AssetProviderIn(
        action="search", provider="nasa", query="mars", media_type="image",
        query_variants=["a", "b", "c", "d"]))
    assert rejected["ok"] is False and rejected["error"]["code"] == "SCHEMA"
