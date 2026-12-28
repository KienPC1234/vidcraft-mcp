"""Phase 4B local footage finder: metadata, transcripts, filters, index and service."""
from __future__ import annotations

import shutil
import subprocess
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest, ingest_local, save_assets_manifest
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError, err
from vidcraft.media import local_search, transcripts
from vidcraft.providers import service
from vidcraft.providers.contracts import AcquireRequest, SearchRequest
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _png(path: Path, size: tuple[int, int] = (640, 360), color=(20, 40, 60)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _wav(path: Path, *, duration_sec: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 8000
    n = int(sr * duration_sec)
    pcm = np.zeros(n, dtype=np.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(pcm.tobytes())
    return path


def _video(settings: Settings, path: Path, size: tuple[int, int] = (320, 180),
           duration_sec: float = 1.5) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", f"testsrc2=s={size[0]}x{size[1]}:r=30:d={duration_sec}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(path)],
        capture_output=True, text=True, timeout=30, shell=False, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return path


def _annotate(settings: Settings, pid: str, aid: str, **fields) -> None:
    manifest = get_assets_manifest(settings, pid)
    manifest[aid].update(fields)
    save_assets_manifest(settings, pid, manifest)


def _base_project(settings: Settings, name: str = "Footage Library"):
    project = create_project(settings, name, profile="short_vertical")
    return project


def test_local_metadata_search_vietnamese_unicode_and_index_cache(tmp_path):
    settings = _settings(tmp_path)
    project = _base_project(settings)
    pid = project.project_id
    city = ingest_local(settings, pid, _png(tmp_path / "city_night.png"), mode="copy")
    sea = ingest_local(settings, pid, _png(tmp_path / "ocean_day.png", (360, 640)), mode="copy")
    _annotate(settings, pid, city["asset_id"],
              title="Thành phố hiện đại ban đêm",
              description="modern city skyline at night with cool blue lights",
              tags=["công nghệ", "drone"])
    _annotate(settings, pid, sea["asset_id"],
              title="Bãi biển nhiệt đới", description="tropical ocean waves",
              tags=["du lịch"])
    # Unrelated asset outside the project must not leak into project scope.
    other = _base_project(settings, "Other Project")
    hidden = ingest_local(settings, other.project_id, _png(tmp_path / "hidden.png"), mode="copy")
    _annotate(settings, other.project_id, hidden["asset_id"], title="Newly renamed harbour ẩn")

    # Vietnamese with diacritics and ASCII-folded input both match.
    for query in ("thành phố", "thanh pho", "Thành Phố"):
        result = local_search.search(settings, pid, query, media_type="image")
        assert result["mode"] == "local"
        assert result["hits"], query
        assert result["hits"][0]["asset_id"] == city["asset_id"]
        assert result["hits"][0]["match_type"] == "metadata"
        assert result["hits"][0]["collection"] == "Footage Library"
        assert result["hits"][0]["orientation"] == "landscape"
        assert result["hits"][0]["timestamps_available"] is False
        assert result["requires_review"] is True

    # English description + tag, and another Vietnamese title.
    assert local_search.search(settings, pid, "blue skyline", media_type="image")["hits"][0]["asset_id"] == city["asset_id"]
    assert local_search.search(settings, pid, "công nghệ", media_type="image")["hits"][0]["asset_id"] == city["asset_id"]
    assert local_search.search(settings, pid, "bai bien", media_type="image")["hits"][0]["asset_id"] == sea["asset_id"]

    # In-memory index cache hits on repeated query and invalidates on manifest edit.
    cache_project = _base_project(settings, "Cache Project")
    cached_asset = ingest_local(
        settings, cache_project.project_id, _png(tmp_path / "cache.png"), mode="copy")
    _annotate(settings, cache_project.project_id, cached_asset["asset_id"],
              title="Cached harbour")
    cold = local_search.search(settings, cache_project.project_id, "harbour", media_type="image")
    warm = local_search.search(settings, cache_project.project_id, "harbour", media_type="image")
    assert cold["index"]["cache_hits"] == 0
    assert warm["index"]["cache_hits"] == 1
    assert warm["index"]["assets_scanned"] == 1
    _annotate(settings, pid, city["asset_id"], title="Newly renamed harbour")
    renamed = local_search.search(settings, pid, "harbour", media_type="image")
    assert renamed["hits"] and renamed["hits"][0]["asset_id"] == city["asset_id"]
    assert renamed["hits"][0]["title"] == "Newly renamed harbour"

    # Workspace scope requires explicit opt-in and finds assets in both projects.
    assert all(hit["project_id"] == pid for hit in local_search.search(
        settings, pid, "thanh pho", media_type="image")["hits"])
    ws_result = local_search.search(
        settings, pid, "harbour", media_type="image",
        filters={"scope": "workspace"})
    project_ids = {hit["project_id"] for hit in ws_result["hits"]}
    assert pid in project_ids and other.project_id in project_ids
    assert ws_result["index"]["projects_scanned"] >= 2


def test_local_transcript_search_returns_timestamped_project_frames(tmp_path):
    settings = _settings(tmp_path)
    project = _base_project(settings, "Transcript Library")
    pid = project.project_id
    clip = ingest_local(settings, pid, _png(tmp_path / "lecture.png"), mode="copy")
    aid = clip["asset_id"]
    transcripts.attach_transcript(
        settings, pid, aid, lang="en",
        cues=[
            {"start_ms": 1000, "end_ms": 2500, "text": "Welcome to the overview."},
            {"start_ms": 3000, "end_ms": 5250, "text": "Discussion of GPU acceleration and machine learning."},
        ],
    )
    timebase = load_project(settings, pid).timebase
    result = local_search.search(settings, pid, "GPU acceleration", media_type="image")
    tr_hits = [h for h in result["hits"] if h["match_type"] == "transcript"]
    assert tr_hits
    hit = tr_hits[0]
    assert hit["asset_id"] == aid
    assert hit["start_ms"] == 3000 and hit["end_ms"] == 5250
    assert hit["start_frame"] == round(Fraction(3000 * timebase.fps_num, 1000 * timebase.fps_den))
    assert hit["end_frame"] == round(Fraction(5250 * timebase.fps_num, 1000 * timebase.fps_den))
    assert hit["timestamps_available"] is True
    assert any("GPU acceleration" in snippet for snippet in hit["snippets"])
    assert hit["lang"] == "en"
    # Diacritic-folded Vietnamese transcript query also works.
    transcripts.attach_transcript(
        settings, pid, aid, lang="vi",
        cues=[{"start_ms": 6000, "end_ms": 8000, "text": "Tìm cảnh drone bay trên biển lúc hoàng hôn"}],
    )
    vi = local_search.search(settings, pid, "drone bay tren bien", media_type="image")
    vi_hits = [h for h in vi["hits"] if h["match_type"] == "transcript"]
    assert vi_hits and vi_hits[0]["start_ms"] == 6000
    assert vi_hits[0]["lang"] == "vi"


def test_local_filters_rights_metadata_and_unknown_metadata(tmp_path):
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg is required for video filter coverage")
    settings = _settings(tmp_path)
    project = _base_project(settings)
    pid = project.project_id
    landscape = ingest_local(settings, pid, _png(tmp_path / "land.png", (640, 360)), mode="copy")
    portrait = ingest_local(settings, pid, _png(tmp_path / "port.png", (360, 640)), mode="copy")
    video = ingest_local(settings, pid, _video(settings, tmp_path / "clip.mp4"), mode="copy")
    audio = ingest_local(settings, pid, _wav(tmp_path / "tone.wav", duration_sec=2.0), mode="copy")
    for item in (landscape, portrait, video, audio):
        _annotate(settings, pid, item["asset_id"], title=f"asset {item['asset_id']}")
    # Provenance rights metadata on one asset, review-required on another.
    _annotate(settings, pid, landscape["asset_id"], provenance={
        "provider": "local", "license_id": "CC0", "license_status": "ALLOWED",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "attribution_required": False, "attribution_text": "",
    })
    _annotate(settings, pid, portrait["asset_id"], provenance={
        "provider": "local", "license_id": "review", "license_status": "REVIEW_REQUIRED",
        "attribution_required": True, "attribution_text": "Review terms",
    })

    assert {h["asset_id"] for h in local_search.search(
        settings, pid, "asset", media_type="image",
        filters={"orientation": "portrait"})["hits"]} == {portrait["asset_id"]}
    assert {h["asset_id"] for h in local_search.search(
        settings, pid, "asset", media_type="image",
        filters={"aspect_ratio": "16:9", "min_width": 600})["hits"]} == {landscape["asset_id"]}
    video_hits = local_search.search(
        settings, pid, "asset", media_type="video",
        filters={"min_duration_sec": 1.0, "max_duration_sec": 2.0,
                 "min_frame_rate": 24})["hits"]
    assert [h["asset_id"] for h in video_hits] == [video["asset_id"]]
    audio_hits = local_search.search(
        settings, pid, "asset", media_type="audio",
        filters={"audio_required": True, "min_duration_sec": 1.0})["hits"]
    assert [h["asset_id"] for h in audio_hits] == [audio["asset_id"]]
    # Commercial filter requires verified ALLOWED rights; review-required dropped.
    commercial = local_search.search(
        settings, pid, "asset", media_type="image",
        filters={"commercial_use": True})["hits"]
    assert {h["asset_id"] for h in commercial} == {landscape["asset_id"]}
    # Unknown metadata is excluded for a hard frame-rate constraint, with report.
    img_fps = local_search.search(
        settings, pid, "asset", media_type="image",
        filters={"min_frame_rate": 24})
    assert img_fps["hits"] == []
    assert img_fps["filter_report"]["unknown"].get("unknown_frame_rate", 0) >= 1
    # Tag filter.
    _annotate(settings, pid, landscape["asset_id"], tags=["công nghệ"])
    tagged = local_search.search(
        settings, pid, "asset", media_type="image",
        filters={"tags": ["cong nghe"]})["hits"]
    assert [h["asset_id"] for h in tagged] == [landscape["asset_id"]]


def test_local_missing_files_are_diagnosed_and_index_scope_is_bounded(tmp_path):
    settings = _settings(tmp_path)
    project = _base_project(settings)
    pid = project.project_id
    item = ingest_local(settings, pid, _png(tmp_path / "stale.png"), mode="copy")
    aid = item["asset_id"]
    _annotate(settings, pid, aid, title="Stale harbour clip")
    # Delete the immutable source file to simulate a stale/missing index entry.
    (settings.project_dir(pid) / item["rel"]).unlink()
    result = local_search.search(settings, pid, "harbour", media_type="image")
    assert result["hits"] == []
    codes = {d.get("code") for d in result["diagnostics"]}
    assert "ASSET_OFFLINE" in codes and "STALE_INDEX" in codes
    assert result["index"]["missing_files"] == 1
    unverified = local_search.search(
        settings, pid, "harbour", media_type="image", filters={"verify_files": False})
    assert unverified["hits"] and unverified["hits"][0]["available"] is None


def test_local_semantic_is_optional_and_degrades_cleanly(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    project = _base_project(settings)
    pid = project.project_id
    item = ingest_local(settings, pid, _png(tmp_path / "city.png"), mode="copy")
    aid = item["asset_id"]
    _annotate(settings, pid, aid, title="City skyline")

    from vidcraft.media import semantic, transcript_search

    monkeypatch.setattr(
        semantic, "search",
        lambda *a, **k: {"mode": "semantic", "hits": [
            {"asset_id": aid, "kind": "image", "score": 0.87, "sample_ms": 0,
             "samples_scored": 1}]},
    )
    monkeypatch.setattr(
        transcript_search, "search",
        lambda *a, **k: (_ for _ in ()).throw(err("NEEDS_MODEL", "text model not fetched")),
    )
    result = local_search.search(
        settings, pid, "city", media_type="image", filters={"semantic": True})
    assert result["hits"]
    semantic_hits = [h for h in result["hits"] if h["match_type"] == "semantic"]
    assert semantic_hits and semantic_hits[0]["relevance"] == 0.87
    assert any(d.get("code") == "NEEDS_MODEL" for d in result["diagnostics"])
    assert result["capabilities"]["semantic_requested"] is True
    assert result["capabilities"]["semantic_available"] is False

    # Semantic hits obey the same hard filters/rights policy as lightweight hits.
    filtered_sem = local_search.search(
        settings, pid, "city", media_type="image",
        filters={"semantic": True, "commercial_use": True})
    assert [h for h in filtered_sem["hits"] if h["match_type"] == "semantic"] == []
    assert not filtered_sem["hits"]
    assert filtered_sem["filter_report"]["dropped"].get("rights", 0) >= 1
    wrong_media = local_search.search(
        settings, pid, "city", media_type="video", filters={"semantic": True})
    assert wrong_media["hits"] == []
    assert wrong_media["filter_report"]["dropped"].get("media_type", 0) >= 1
    # Boolean filter strings are normalized explicitly; invalid types are SCHEMA.
    coerced = local_search.search(
        settings, pid, "city", media_type="image", filters={"verify_files": "false"})
    assert coerced["hits"] and coerced["hits"][0]["available"] is None
    with pytest.raises(DomainError) as bad_bool:
        local_search.search(
            settings, pid, "city", media_type="image",
            filters={"commercial_use": "maybe"})
    assert bad_bool.value.payload["code"] == "SCHEMA"
    # Unsupported local filter is reported explicitly.
    unsupported = local_search.search(
        settings, pid, "city", media_type="image", filters={"bogus_local": 1})
    assert unsupported["unsupported_filters"] == ["bogus_local"]
    assert unsupported["warnings"]

    # When both semantic backends are unavailable, lightweight metadata still works.
    monkeypatch.setattr(
        semantic, "search",
        lambda *a, **k: (_ for _ in ()).throw(err("NEEDS_EXTRA", "vision extra missing")),
    )
    fallback = local_search.search(
        settings, pid, "city", media_type="image", filters={"semantic": True})
    assert fallback["hits"] and fallback["hits"][0]["match_type"] == "metadata"
    assert {d.get("code") for d in fallback["diagnostics"]} >= {"NEEDS_EXTRA", "NEEDS_MODEL"}


def test_local_library_provider_contract_catalog_service_and_multi(tmp_path):
    settings = _settings(tmp_path)
    project = _base_project(settings)
    pid = project.project_id
    item = ingest_local(settings, pid, _png(tmp_path / "drone.png"), mode="copy")
    _annotate(settings, pid, item["asset_id"], title="Drone bay trên biển",
              tags=["drone", "biển"])
    catalog = {c.provider: c for c in service.catalog(secrets=object())}
    cap = catalog["local_library"]
    assert cap.category == "LOCAL_LIBRARY"
    assert cap.requires_project is True
    assert cap.capabilities["search"] is True
    assert cap.capabilities["local_search"] is True
    assert cap.capabilities["acquire"] is False
    assert cap.configured is True
    assert "youtube" in catalog and catalog["youtube"].capabilities["reference_only"] is True

    out = service.search(settings, SearchRequest(
        query="drone bay", media_type="image", provider="local_library", project_id=pid))
    assert out["provider"] == "local_library"
    assert out["candidates"]
    cand = out["candidates"][0]
    assert cand["provider_asset_id"] == f"{pid}:{item['asset_id']}"
    assert cand["source_metadata"]["asset_id"] == item["asset_id"]
    assert cand["acquisition_eligible"] is False
    assert cand["match_type"] == "metadata"
    assert cand["start_frame"] == 0

    # Missing project_id is a typed schema error.
    with pytest.raises(DomainError) as exc:
        service.search(settings, SearchRequest(
            query="drone", media_type="image", provider="local_library"))
    assert exc.value.payload["code"] == "SCHEMA"

    # Resolve works for local ids; acquisition is refused with a typed policy error.
    resolved = service.resolve(settings, "local_library", cand["provider_asset_id"])
    assert resolved["provider_asset_id"] == cand["provider_asset_id"]
    with pytest.raises(DomainError) as acq_exc:
        service.acquire(settings, AcquireRequest(
            project_id=pid, provider="local_library",
            provider_asset_id=cand["provider_asset_id"],
            intended_use="personal_noncommercial"))
    assert acq_exc.value.payload["code"] == "POLICY"

    multi = service.multi_search(settings, SearchRequest(
        query="drone", media_type="image", providers=["local_library"],
        project_id=pid, filters={"verify_files": True}))
    assert multi["providers_succeeded"] == ["local_library"]
    assert multi["providers_failed"] == []
    assert len(multi["candidates"]) == 1
    assert multi["diagnostics"] == []


def test_local_search_workspace_requires_authorized_workspace(tmp_path):
    settings = _settings(tmp_path)
    with pytest.raises(DomainError) as exc:
        local_search.search(settings, "", "city", filters={"scope": "workspace"})
    assert exc.value.payload["code"] in ("NOT_FOUND", "SCHEMA")
    with pytest.raises(DomainError) as bad_scope:
        local_search.search(settings, "", "city", filters={"scope": "everything"})
    assert bad_scope.value.payload["code"] == "SCHEMA"


def test_simple_mcp_local_search_reuses_existing_analyze_action(tmp_path):
    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.mcp.session import SessionManager
    from vidcraft.mcp.simple_tools import SimpleToolsService

    settings = _settings(tmp_path)
    svc = SimpleToolsService(
        get_settings=lambda: settings,
        get_trust_store=lambda: TrustStore(tmp_path / "trust.json"),
        session_manager=SessionManager(),
    )
    img = _png(tmp_path / "pho_dem.png", (360, 640))
    created = svc.video_project(action="create", name="Local Find", media_paths=[str(img)])
    assert created["ok"], created
    sid = created["session_id"]
    project_id = created["project_id"]
    asset_id = created["data"]["ingested"][0]["asset_id"]
    _annotate(settings, project_id, asset_id,
              title="Thành phố về đêm", tags=["thành phố", "công nghệ"])
    out = svc.video_analyze(
        session_id=sid, action="search", query="thanh pho dem", search_mode="local")
    assert out["ok"] is True, out
    hits = out["data"]["hits"]
    assert hits and hits[0]["asset_id"] == asset_id
    assert hits[0]["match_type"] == "metadata"
    assert hits[0]["available"] is True
