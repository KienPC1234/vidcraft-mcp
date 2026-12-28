"""Phase 4B real-world creative discovery scenarios A-H (offline fixtures)."""
from __future__ import annotations

import io
import json
import shutil
import time
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local, save_assets_manifest
from vidcraft.app.projects import create_project, open_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import AssetProviderIn, PatchIn, PreviewIn, QAInspectIn
from vidcraft.mcp.tools.asset_provider import asset_provider_impl
from vidcraft.mcp.tools.preview import preview_impl
from vidcraft.mcp.tools.render import qa_inspect_impl, render_export_impl
from vidcraft.mcp.tools.timeline import job_get_impl, timeline_patch_impl
from vidcraft.media import local_search, transcripts
from vidcraft.providers import nasa, pexels, pixabay, service, wikimedia, youtube
from vidcraft.providers.contracts import AssetCandidate, SearchRequest, SearchResult
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


class FakeSecrets:
    def __init__(self, mapping: dict[str, str | None] | None = None):
        self.mapping = mapping or {}

    def get(self, provider: str) -> str | None:
        return self.mapping.get(provider)


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _png(path: Path, size: tuple[int, int] = (640, 360), color=(20, 40, 60)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _png_bytes(size: tuple[int, int] = (320, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (180, 60, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _candidate(provider: str, aid: str, **fields: Any) -> AssetCandidate:
    base: dict[str, Any] = {
        "provider": provider,
        "provider_asset_id": aid,
        "title": "data center servers",
        "media_type": "image",
        "creator": f"{provider} creator",
        "page_url": f"https://{provider}.example/asset/{aid}",
        "width": 1920,
        "height": 1080,
        "duration_sec": 0.0,
        "license_id": "cc0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "license_status": "ALLOWED",
        "acquisition_eligible": True,
        "source_metadata": {"tags": ["data center", "servers"]},
        "download_options": [],
    }
    base.update(fields)
    return AssetCandidate(**base)


def _result(provider: str, candidates: list[AssetCandidate], **fields: Any) -> SearchResult:
    return SearchResult(
        provider=provider, query=fields.pop("query", ""),
        candidates=candidates, per_page=fields.pop("per_page", 12),
        total_results=len(candidates), **fields,
    )


def _annotate(settings: Settings, pid: str, aid: str, **fields) -> None:
    manifest = get_assets_manifest(settings, pid)
    manifest[aid].update(fields)
    save_assets_manifest(settings, pid, manifest)


def test_scenario_a_technology_documentary_multi_source_provenance(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    project = create_project(settings, "AI Infrastructure Documentary", profile="youtube_landscape")
    pid = project.project_id
    local = ingest_local(settings, pid, _png(tmp_path / "server_room.png", (1920, 1080)), mode="copy")
    _annotate(settings, pid, local["asset_id"], title="data center cooling aisle",
              description="server racks operating in a modern data center",
              tags=["data center", "servers", "infrastructure"],
              provenance={"provider": "local", "creator": "Local Studio",
                          "license_id": "CC0", "license_status": "ALLOWED",
                          "attribution_required": False, "attribution_text": ""})
    monkeypatch.setattr(pexels, "search", lambda s, req, key: _result("pexels", [
        _candidate("pexels", "501", title="data center server racks"),
    ]))
    monkeypatch.setattr(nasa, "search", lambda s, req, key: _result("nasa", [
        _candidate("nasa", "GSFC_001", title="data center facility",
                   license_status="REVIEW_REQUIRED", license_id="NASA-MEDIA-USAGE-GUIDELINES",
                   license_url="https://www.nasa.gov/nasa-brand-center/images-and-media/",
                   attribution_required=True, page_url="https://images.nasa.gov/details/GSFC_001"),
    ]))
    out = service.multi_search(
        settings,
        SearchRequest(
            query="data center", media_type="image",
            providers=["local_library", "pexels", "nasa"], project_id=pid,
            intent={"subject": "data center", "action": "servers operating",
                    "camera": "slow tracking shot", "lighting": "cool blue"},
            query_variants=["blue server room tracking shot"],
            filters={"verify_files": True},
        ),
        FakeSecrets({"pexels": "k"}),
    )
    assert out["providers_succeeded"] == ["local_library", "pexels", "nasa"]
    assert out["providers_failed"] == []
    providers = {c["provider"] for c in out["candidates"]}
    assert providers == {"local_library", "pexels", "nasa"}
    assert len(out["queries_used"]) >= 2
    for candidate in out["candidates"]:
        assert candidate["license_status"] in {"ALLOWED", "REVIEW_REQUIRED"}
        assert candidate["creator"]
        assert "score" in candidate["ranking_signals"]
        assert "reasons" in candidate
    nasa_cand = next(c for c in out["candidates"] if c["provider"] == "nasa")
    assert nasa_cand["attribution_required"] is True
    assert nasa_cand["acquisition_eligible"] is True


def _nasa_item_payload(nasa_id: str = "PIA12345") -> dict[str, Any]:
    return {
        "collection": {
            "items": [{
                "data": [{
                    "nasa_id": nasa_id,
                    "title": "Mars horizon panorama",
                    "description": "NASA rover view of the Martian horizon.",
                    "media_type": "image",
                    "date_created": "2026-01-02T00:00:00Z",
                    "center": "JPL",
                    "photographer": "NASA/JPL-Caltech",
                    "keywords": ["Mars", "rover"],
                }],
                "links": [{"href": f"https://images-assets.nasa.gov/image/{nasa_id}/{nasa_id}~thumb.png"}],
            }],
            "metadata": {"total_hits": 1},
        }
    }


def _nasa_asset_payload(nasa_id: str = "PIA12345") -> dict[str, Any]:
    return {
        "collection": {"items": [
            {"href": f"https://images-assets.nasa.gov/image/{nasa_id}/{nasa_id}~orig.png"},
            {"href": f"https://images-assets.nasa.gov/image/{nasa_id}/{nasa_id}~medium.png"},
        ]}
    }


def _nasa_api_fetch(url: str, **kwargs):
    if "/asset/" in url:
        body = _nasa_asset_payload()
    elif "nasa_id=" in url:
        body = _nasa_item_payload()
    else:
        body = _nasa_item_payload()
    return 200, {"content-type": "application/json"}, json.dumps(body).encode(), url


def test_scenario_b_space_explainer_nasa_rights_attribution_and_acquisition(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(service, "_secrets_store", lambda secrets=None: FakeSecrets({}))
    project = create_project(settings, "Mars Explainer", profile="youtube_landscape")
    pid = project.project_id
    monkeypatch.setattr(nasa, "safe_fetch", _nasa_api_fetch)
    png = _png_bytes()
    monkeypatch.setattr(service, "safe_fetch", lambda url, **kwargs: (
        200, {"content-type": "image/png"}, png, url))

    searched = asset_provider_impl(settings, AssetProviderIn(
        action="search", provider="nasa", query="Mars rover", media_type="image",
        limit=5))
    assert searched["ok"] is True
    cand = searched["data"]["candidates"][0]
    assert cand["provider"] == "nasa"
    assert cand["license_status"] == "REVIEW_REQUIRED"
    assert cand["attribution_required"] is True
    assert "NASA" in cand["attribution_text"]
    assert cand["download_options"] == []

    refused = asset_provider_impl(settings, AssetProviderIn(
        action="approve", provider="nasa", provider_asset_id="PIA12345"))
    assert refused["ok"] is True
    assert refused["data"]["decision"]["approved"] is False
    assert refused["data"]["decision"]["reason"] == "review_required"
    allowed = asset_provider_impl(settings, AssetProviderIn(
        action="approve", provider="nasa", provider_asset_id="PIA12345",
        allow_review_required=True))
    assert allowed["ok"] is True and allowed["data"]["decision"]["approved"] is True

    acquired = asset_provider_impl(settings, AssetProviderIn(
        action="acquire", project_id=pid, provider="nasa",
        provider_asset_id="PIA12345", intended_use="personal_noncommercial",
        allow_review_required=True))
    assert acquired["ok"] is True, acquired
    record = acquired["data"]
    assert record["provider"] == "nasa"
    assert record["license_status"] == "REVIEW_REQUIRED"
    assert record["attribution_required"] is True
    assert record["page_url"].endswith("/PIA12345")
    assert record["sha256"]
    manifest = get_assets_manifest(settings, pid)
    assert record["asset_id"] in manifest
    assert manifest[record["asset_id"]]["provenance"]["provider"] == "nasa"
    attribution = asset_provider_impl(settings, AssetProviderIn(
        action="attribution", project_id=pid))
    assert attribution["ok"] is True
    assert any("NASA" in item["attribution_text"] for item in attribution["data"]["items"])


def test_scenario_c_vietnamese_vertical_short_local_preference(tmp_path):
    settings = _settings(tmp_path)
    project = create_project(settings, "Phố hiện đại", profile="short_vertical")
    pid = project.project_id
    portrait = ingest_local(settings, pid, _png(tmp_path / "pho_doc.png", (360, 640)), mode="copy")
    landscape = ingest_local(settings, pid, _png(tmp_path / "pho_ngang.png", (640, 360)), mode="copy")
    _annotate(settings, pid, portrait["asset_id"],
              title="Thành phố hiện đại ban đêm", tags=["công nghệ", "thành phố"])
    _annotate(settings, pid, landscape["asset_id"],
              title="Thành phố ban ngày", tags=["thành phố"])
    out = local_search.search(
        settings, pid, "thành phố hiện đại", media_type="image",
        queries=["thành phố hiện đại", "thanh pho cong nghe"],
        filters={"orientation": "portrait", "min_height": 600},
    )
    assert out["hits"]
    assert all(hit["asset_id"] == portrait["asset_id"] for hit in out["hits"])
    assert "thành phố hiện đại" in out["queries_used"]
    assert out["filter_report"]["applied"]


def test_scenario_d_local_footage_search_timestamps_and_staleness(tmp_path):
    settings = _settings(tmp_path)
    project = create_project(settings, "Local Footage", profile="youtube_landscape")
    pid = project.project_id
    clip = ingest_local(settings, pid, _png(tmp_path / "city_night.png"), mode="copy")
    aid = clip["asset_id"]
    _annotate(settings, pid, aid, title="City at night",
              description="modern skyline with lights")
    transcripts.attach_transcript(settings, pid, aid, lang="en", cues=[
        {"start_ms": 4000, "end_ms": 6500, "text": "Discussion of machine learning infrastructure"},
    ])
    meta = local_search.search(
        settings, pid, "city night", media_type="image", filters={"verify_files": True})
    assert meta["hits"][0]["match_type"] == "metadata"
    tr = local_search.search(
        settings, pid, "machine learning", media_type="image", filters={"verify_files": True})
    hit = next(h for h in tr["hits"] if h["match_type"] == "transcript")
    tb = load_project(settings, pid).timebase
    assert hit["start_ms"] == 4000 and hit["end_ms"] == 6500
    assert hit["start_frame"] == round(Fraction(4000 * tb.fps_num, 1000 * tb.fps_den))
    assert hit["end_frame"] == round(Fraction(6500 * tb.fps_num, 1000 * tb.fps_den))
    # Index invalidation + missing file diagnostics.
    (settings.project_dir(pid) / clip["rel"]).unlink()
    stale = local_search.search(
        settings, pid, "machine learning", media_type="image", filters={"verify_files": True})
    assert stale["hits"] == []
    assert any(d.get("code") == "ASSET_OFFLINE" for d in stale["diagnostics"])


def test_scenario_e_product_video_reuses_local_and_avoids_duplicates(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    project = create_project(settings, "Product Video", profile="youtube_landscape")
    pid = project.project_id
    local = ingest_local(settings, pid, _png(tmp_path / "premium_bg.png", (1920, 1080)), mode="copy")
    _annotate(settings, pid, local["asset_id"],
              title="premium technology background",
              description="abstract dark blue product background",
              provenance={
                  "provider": "local", "creator": "Studio", "license_id": "CC0",
                  "license_status": "ALLOWED", "attribution_required": False,
                  "page_url": "https://pexels.com/photo/premium-1/",
              })
    monkeypatch.setattr(pexels, "search", lambda s, req, key: _result("pexels", [
        _candidate("pexels", "777", title="premium technology background",
                   page_url="https://www.pexels.com/photo/premium-1/"),
    ]))
    out = service.multi_search(settings, SearchRequest(
        query="premium technology background", media_type="image",
        providers=["local_library", "pexels"], project_id=pid,
        filters={"verify_files": True}), FakeSecrets({"pexels": "k"}))
    assert out["providers_succeeded"] == ["local_library", "pexels"]
    assert out["duplicates_suppressed"] >= 1
    assert [c["provider"] for c in out["candidates"]] == ["local_library"]
    assert out["candidates"][0]["source_metadata"]["asset_id"] == local["asset_id"]
    # Existing offline production catalog remains compatible for fonts/audio.
    font = service.search(settings, SearchRequest(
        query="vietnamese", media_type="font", asset_role="font",
        provider="production_library"))
    assert font["provider"] == "production_library"


def test_scenario_f_youtube_reference_discovery_quota_and_missing_key(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    vid = "dQw4w9WgXcQ"
    calls: list[str] = []

    def fake_fetch(url: str, **kwargs):
        calls.append(url.split("?", 1)[0])
        assert kwargs.get("allowed_hosts") == youtube.API_HOSTS
        if "/search" in url:
            body = {
                "items": [{
                    "id": {"videoId": vid},
                    "snippet": {
                        "title": "Semiconductor manufacturing and EUV lithography",
                        "channelId": "UC123", "channelTitle": "Fab Reference",
                        "publishedAt": "2026-01-01T00:00:00Z",
                        "description": "Reference overview of EUV lithography.",
                    },
                }],
                "pageInfo": {"totalResults": 1},
                "nextPageToken": "NEXTPAGE",
            }
        else:
            body = {"items": [{
                "id": vid,
                "snippet": {"title": "Semiconductor manufacturing and EUV lithography"},
                "contentDetails": {"duration": "PT12M30S", "definition": "hd"},
                "status": {"privacyStatus": "public", "embeddable": True},
            }]}
        return 200, {"content-type": "application/json"}, json.dumps(body).encode(), url

    monkeypatch.setattr(youtube, "safe_fetch", fake_fetch)
    secrets = FakeSecrets({"youtube": "YT-LIVE-KEY-SECRET"})
    out = service.multi_search(settings, SearchRequest(
        query="semiconductor manufacturing EUV lithography", media_type="video",
        providers=["youtube"], limit=5,
        filters={"channel_id": "UC123", "language": "en", "definition": "high",
                 "embeddable_only": True}), secrets)
    assert out["providers_succeeded"] == ["youtube"]
    assert out["candidates"] == []
    assert len(out["reference_candidates"]) == 1
    ref = out["reference_candidates"][0]
    assert ref["provider"] == "youtube" and ref["reference_only"] is True
    assert ref["acquisition_eligible"] is False
    assert ref["page_url"] == f"https://www.youtube.com/watch?v={vid}"
    assert ref["creator"] == "Fab Reference"
    assert ref["download_options"] == [] and ref["preview_url"] == "" and ref["thumbnail_url"] == ""
    assert "YT-LIVE-KEY-SECRET" not in json.dumps(out)
    assert all("youtube.com" not in base for base in calls)
    assert any(c.endswith("www.googleapis.com/youtube/v3/search") for c in calls)

    with pytest.raises(DomainError) as acq:
        service.acquire(settings, service.AcquireRequest(
            project_id="unused", provider="youtube", provider_asset_id=vid,
            intended_use="personal_noncommercial"))
    assert acq.value.payload["code"] == "REFERENCE_ONLY"

    # Quota exhaustion is a typed, partial-failure diagnostic.
    def quota_fetch(url: str, **kwargs):
        body = {"error": {"status": "RESOURCE_EXHAUSTED", "errors": [
            {"reason": "quotaExceeded", "message": "quota"}]}}
        return 403, {"content-type": "application/json"}, json.dumps(body).encode(), url

    monkeypatch.setattr(youtube, "safe_fetch", quota_fetch)
    quota = service.multi_search(settings, SearchRequest(
        query="EUV", media_type="video", providers=["youtube"]), secrets)
    assert quota["providers_failed"] == ["youtube"]
    assert any(d["code"] == "QUOTA_EXCEEDED" for d in quota["diagnostics"])
    assert any("QUOTA_EXCEEDED" in w for w in quota["warnings"])
    assert "YT-LIVE-KEY-SECRET" not in json.dumps(quota)

    # Missing credential in multi is an explicit diagnostic; single-provider
    # compatibility still raises POLICY (existing contract).
    missing = service.multi_search(settings, SearchRequest(
        query="EUV", media_type="video", providers=["youtube"]), FakeSecrets({}))
    assert any(d["code"] == "PROVIDER_NOT_CONFIGURED" for d in missing["diagnostics"])
    with pytest.raises(DomainError) as single:
        service.search(settings, SearchRequest(
            query="EUV", media_type="video", provider="youtube"), FakeSecrets({}))
    assert single.value.payload["code"] == "POLICY"


def test_scenario_g_provider_failure_recovery_keeps_usable_results(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    project = create_project(settings, "Recovery", profile="short_vertical")
    pid = project.project_id
    local = ingest_local(settings, pid, _png(tmp_path / "local_recovery.png"), mode="copy")
    _annotate(settings, pid, local["asset_id"], title="data center local")
    monkeypatch.setattr(pexels, "search", lambda s, req, key: _result("pexels", [
        _candidate("pexels", "1", title="data center servers")]))
    monkeypatch.setattr(pixabay, "search", lambda s, req, key: _result("pixabay", []))

    def limited(settings_arg, request, key):
        from vidcraft.providers.contracts import provider_rate_limited

        raise provider_rate_limited("Wikidata rate limit", provider="wikimedia")

    monkeypatch.setattr(wikimedia, "search", limited)
    out = service.multi_search(settings, SearchRequest(
        query="data center", media_type="image",
        providers=["pexels", "pixabay", "wikimedia", "local_library"],
        project_id=pid, filters={"verify_files": True}), FakeSecrets({"pexels": "k"}))
    assert out["providers_succeeded"] == ["pexels", "local_library"]
    assert set(out["providers_failed"]) == {"pixabay", "wikimedia"}
    codes = {d["code"] for d in out["diagnostics"]}
    assert {"PROVIDER_NOT_CONFIGURED", "RATE_LIMITED"} <= codes
    assert {c["provider"] for c in out["candidates"]} == {"pexels", "local_library"}
    assert out["warnings"]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for timeline export")
def test_scenario_h_search_to_editable_timeline_e2e(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(service, "_secrets_store", lambda secrets=None: FakeSecrets({}))
    monkeypatch.setattr(nasa, "safe_fetch", _nasa_api_fetch)
    png = _png_bytes((640, 360))
    monkeypatch.setattr(service, "safe_fetch", lambda url, **kwargs: (
        200, {"content-type": "image/png"}, png, url))
    project = create_project(settings, "Search to Timeline", profile="youtube_landscape")
    pid = project.project_id
    trust = TrustStore(tmp_path / "trust.json")

    # 1. Search (NASA mocked fixture).
    found = asset_provider_impl(settings, AssetProviderIn(
        action="search", provider="nasa", query="Mars horizon", media_type="image"))
    assert found["ok"] is True
    candidate = found["data"]["candidates"][0]
    # 2. Inspect candidate metadata/attribution/capability.
    inspected = asset_provider_impl(settings, AssetProviderIn(
        action="inspect", provider="nasa", provider_asset_id="PIA12345"))
    assert inspected["ok"] is True
    assert inspected["data"]["attribution"]["attribution_required"] is True
    # 3. Rights verification (review-required needs explicit opt-in).
    approved = asset_provider_impl(settings, AssetProviderIn(
        action="approve", provider="nasa", provider_asset_id="PIA12345",
        allow_review_required=True))
    assert approved["ok"] is True and approved["data"]["decision"]["approved"] is True
    # 4. Acquire -> manifest/provenance.
    acquired = asset_provider_impl(settings, AssetProviderIn(
        action="acquire", project_id=pid, provider="nasa",
        provider_asset_id="PIA12345", intended_use="personal_noncommercial",
        allow_review_required=True))
    assert acquired["ok"] is True, acquired
    asset_id = acquired["data"]["asset_id"]
    assert get_assets_manifest(settings, pid)[asset_id]["provenance"]["provider"] == "nasa"

    # 5. Editable timeline clip (existing canonical timeline ops).
    patched = timeline_patch_impl(settings, trust, PatchIn(
        project_id=pid, base_revision=1, request_id="phase4b-e2e",
        ops=[{"op": "insert_clip", "track_id": "V1", "clip_id": "bg",
              "asset_id": asset_id, "at_frame": 0, "duration_frames": 30}],
    ))
    assert patched["ok"], patched
    revision = int(patched["revision"])
    # 6. Preview frame through the existing engine.
    preview = preview_impl(settings, trust, PreviewIn(
        project_id=pid, revision=revision, frame=0, quality="draft"))
    assert preview["ok"], preview
    assert Path(preview["data"]["path"]).is_file()
    # 7. QA preflight (personal use: review-required is a warning, not block).
    qa = qa_inspect_impl(settings, trust, QAInspectIn(
        project_id=pid, revision=revision))
    assert qa["ok"], qa
    assert qa["data"]["preflight"]["ok"] is True
    # 8. Export with existing renderer.
    exported = render_export_impl(
        settings, trust, pid, revision=revision, resolution="320x180",
        preset="ultrafast")
    assert exported["ok"], exported
    data = exported["data"]
    if data.get("status") == "completed":
        job = data
    else:
        job_id = data["job_id"]
        deadline = time.monotonic() + 120
        job = {}
        try:
            while time.monotonic() < deadline:
                res = job_get_impl(settings, pid, job_id, wait_ms=15000)
                job = res["data"]["job"]
                if job["status"] in {"completed", "failed", "cancelled"}:
                    break
            else:
                pytest.fail(f"export timed out: {job}")
        finally:
            if job.get("status") not in {"completed", "failed", "cancelled"}:
                from vidcraft.mcp.tools.timeline import job_cancel_impl

                job_cancel_impl(settings, pid, job_id)
    assert job["status"] == "completed", job
    output = Path(job["artifacts"]["export"])
    assert output.is_file() and output.stat().st_size > 1000
    # 9. Reopen project and verify persistence/provenance.
    reopened = open_project(settings, pid)
    assert reopened["revision"] == revision
    project_reopened = load_project(settings, pid)
    clip = project_reopened.track("V1").clips[0]
    assert clip.asset_id == asset_id and clip.duration_frames == 30
    assert candidate["provider"] == "nasa"
