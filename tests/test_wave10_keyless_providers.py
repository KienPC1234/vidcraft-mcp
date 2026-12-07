"""Wave 10 keyless providers: Wikimedia Commons, Internet Archive, Openverse.

Offline only: API JSON is injected through the module's ``safe_fetch``.  No
test opens a socket.  Live keyless API verification remains a separate gate.
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.providers import internet_archive, openverse, service, wikimedia
from vidcraft.providers.contracts import (
    AcquireRequest,
    AssetCandidate,
    LicensePolicy,
    SearchRequest,
    SearchResult,
)
from vidcraft.providers.http import validate_download_url
from vidcraft.settings import Settings


class FakeSecrets:
    def __init__(self, mapping: dict[str, str | None] | None = None,
                 *, fail: bool = False):
        self.mapping = mapping or {}
        self.fail = fail

    def get(self, provider: str) -> str | None:
        if self.fail:
            raise RuntimeError("keychain unavailable")
        return self.mapping.get(provider)


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir()
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _json_response(payload: dict[str, Any], status: int = 200):
    def fake(url: str, **kwargs):
        return status, {"content-type": "application/json"}, json.dumps(
            payload).encode("utf-8"), url
    return fake


def _wikimedia_image(pageid: int, license_short: str, media: str = "BITMAP",
                     mime: str = "image/jpeg") -> dict[str, Any]:
    return {
        "pageid": pageid,
        "title": f"File:Asset {pageid}.jpg",
        "imageinfo": [{
            "url": f"https://upload.wikimedia.org/wikipedia/commons/{pageid}.jpg",
            "thumburl": f"https://upload.wikimedia.org/thumb/{pageid}.jpg",
            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{pageid}",
            "width": 800, "height": 600, "size": 12345,
            "mime": mime, "mediatype": media, "sha1": "abc",
            "duration": 0,
            "extmetadata": {
                "LicenseShortName": {"value": license_short},
                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                "Artist": {"value": "<a href='x'>Alice</a>"},
                "AttributionRequired": {"value": "true"},
                "ImageDescription": {"value": "A <b>cat</b>"},
            },
        }],
    }


def test_wikimedia_search_maps_license_and_strips_html(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    payload = {"query": {"pages": [
        _wikimedia_image(11, "CC0"),
        _wikimedia_image(12, "CC BY-SA 4.0"),
        _wikimedia_image(13, "Fair use"),
        _wikimedia_image(14, "CC BY 4.0", media="AUDIO", mime="audio/ogg"),
    ]}}
    monkeypatch.setattr(wikimedia, "safe_fetch", _json_response(payload))
    result = wikimedia.search(s, SearchRequest(
        query="cat", media_type="image", provider="wikimedia", limit=10), "")
    assert len(result.candidates) == 3  # audio filtered out
    by_id = {c.provider_asset_id: c for c in result.candidates}
    assert by_id["11"].license_status == "ALLOWED"
    assert by_id["11"].attribution_required is False  # CC0 needs no credit
    assert by_id["11"].creator == "Alice"  # HTML stripped
    assert "cat" in by_id["11"].source_metadata["description"]
    assert by_id["12"].license_status == "REVIEW_REQUIRED"
    assert by_id["12"].attribution_required is True
    assert by_id["13"].license_status == "DENIED"
    assert by_id["11"].download_options[0]["url"].startswith(
        "https://upload.wikimedia.org/")


def test_wikimedia_resolve_returns_one_file(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    payload = {"query": {"pages": [_wikimedia_image(42, "CC0")]}}
    monkeypatch.setattr(wikimedia, "safe_fetch", _json_response(payload))
    candidate = wikimedia.resolve(s, "42", "")
    assert candidate.provider_asset_id == "42"
    assert candidate.media_type == "image"
    with pytest.raises(DomainError):
        wikimedia.resolve(s, "not-numeric", "")


def _ia_search_payload() -> dict[str, Any]:
    return {"response": {"numFound": 2, "docs": [
        {"identifier": "test_audio", "title": "Test Audio",
         "creator": ["A", "B"], "mediatype": "audio",
         "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
         "description": "<p>desc</p>", "downloads": 5,
         "length": "00:01:02"},
        {"identifier": "test_movie", "title": "Test Movie",
         "mediatype": "movies",
         "licenseurl": "https://creativecommons.org/publicdomain/zero/1.0/",
         "length": "10"},
    ]}}


def _ia_metadata_payload() -> dict[str, Any]:
    return {
        "metadata": {
            "identifier": "test_audio", "title": "Test Audio",
            "creator": "A", "mediatype": "audio",
            "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
            "length": "00:01:02",
        },
        "files": [
            {"name": "track.mp3", "format": "VBR MP3", "size": "1234",
             "length": "62"},
            {"name": "track.ogg", "format": "Ogg Vorbis", "size": "9999"},
            {"name": "__ia_thumb.jpg", "format": "JPEG"},
        ],
    }


def test_internet_archive_search_and_resolve_files(tmp_path, monkeypatch):
    s = _settings(tmp_path)

    def fake(url: str, **kwargs):
        payload = _ia_metadata_payload() if "metadata" in url else _ia_search_payload()
        return 200, {"content-type": "application/json"}, json.dumps(
            payload).encode("utf-8"), url

    monkeypatch.setattr(internet_archive, "safe_fetch", fake)
    result = internet_archive.search(s, SearchRequest(
        query="test", media_type="audio", provider="internet_archive"), "")
    assert result.total_results == 2
    assert len(result.candidates) == 2
    audio = next(c for c in result.candidates if c.provider_asset_id == "test_audio")
    assert audio.license_status == "ALLOWED"
    assert audio.duration_sec == 62.0
    assert audio.acquisition_eligible is False  # search doesn't fetch files

    candidate = internet_archive.resolve(s, "test_audio", "")
    assert candidate.acquisition_eligible is True
    assert len(candidate.download_options) == 2
    assert all(o["url"].startswith("https://archive.org/download/test_audio/")
               for o in candidate.download_options)
    assert all("__ia_thumb" not in o["url"] for o in candidate.download_options)


def test_internet_archive_suffix_allowlist_and_unknown_license(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    assert validate_download_url(
        "https://ia800.us.archive.org/1/items/x/y.mp3",
        internet_archive.DOWNLOAD_HOSTS, resolve=False)
    with pytest.raises(DomainError):
        validate_download_url(
            "https://notarchive.example/y.mp3",
            internet_archive.DOWNLOAD_HOSTS, resolve=False)

    meta = {"metadata": {"identifier": "unknown", "mediatype": "audio",
                         "title": "Unknown"},
            "files": [{"name": "a.mp3", "format": "MP3", "size": "12"}]}
    monkeypatch.setattr(internet_archive, "safe_fetch", _json_response(meta))
    candidate = internet_archive.resolve(s, "unknown", "")
    assert candidate.license_status == "UNKNOWN"
    assert candidate.acquisition_eligible is True  # files exist; policy blocks


def _openverse_image(i: int, license_name: str, url: str) -> dict[str, Any]:
    return {
        "id": f"00000000-0000-0000-0000-{i:012d}",
        "title": f"Openverse {i}", "creator": "Alice",
        "url": url, "thumbnail": url.replace("x.jpg", "thumb.jpg"),
        "width": 800, "height": 600, "license": license_name,
        "license_version": "4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "foreign_landing_url": f"https://example.org/{i}",
        "source": "wikimedia", "source_name": "Wikimedia Commons",
        "filetype": "jpg", "filesize": 1234, "duration": 0,
        "attribution": "",
    }


def test_openverse_search_license_and_host_allowlist(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    payload = {"result_count": 3, "page": 1, "page_size": 10, "results": [
        _openverse_image(1, "cc0",
                         "https://upload.wikimedia.org/x.jpg"),
        _openverse_image(2, "by-sa",
                         "https://live.staticflickr.com/x.jpg"),
        _openverse_image(3, "by-nc",
                         "https://example.com/x.jpg"),
    ]}
    monkeypatch.setattr(openverse, "safe_fetch", _json_response(payload))
    result = openverse.search(s, SearchRequest(
        query="cat", media_type="image", provider="openverse"), "")
    by_id = {c.provider_asset_id: c for c in result.candidates}
    cc0 = by_id["00000000-0000-0000-0000-000000000001"]
    sa = by_id["00000000-0000-0000-0000-000000000002"]
    nc = by_id["00000000-0000-0000-0000-000000000003"]
    assert cc0.license_status == "ALLOWED"
    assert cc0.acquisition_eligible is True
    assert sa.license_status == "REVIEW_REQUIRED"
    assert sa.acquisition_eligible is True
    assert nc.license_status == "DENIED"
    assert nc.acquisition_eligible is False  # host not allow-listed
    assert "discovery only" in nc.source_metadata["acquisition_note"]


def test_openverse_audio_duration_ms_and_resolve_from_cache(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    item = _openverse_image(4, "by", "https://upload.wikimedia.org/a.mp3")
    item["filetype"] = "mp3"
    item["duration"] = 62000
    payload = {"result_count": 1, "page": 1, "page_size": 10, "results": [item]}
    def mock_audio(url, **kwargs):
        assert url.startswith("https://api.openverse.org/v1/audio/?")
        return _json_response(payload)(url, **kwargs)

    monkeypatch.setattr(openverse, "safe_fetch", mock_audio)
    result = openverse.search(s, SearchRequest(
        query="music", media_type="audio", provider="openverse"), "")
    candidate = result.candidates[0]
    assert candidate.media_type == "audio"
    assert candidate.duration_sec == 62.0
    # service.search writes the item cache; emulate that write for resolve.
    path = openverse._item_path(s, candidate.provider_asset_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(candidate.model_dump_json(), encoding="utf-8")
    resolved = openverse.resolve(s, candidate.provider_asset_id, "")
    assert resolved.provider_asset_id == candidate.provider_asset_id


@pytest.mark.parametrize("license_path", ["by-nc", "by-nd", "by-nc-sa"])
def test_restricted_cc_is_refused_in_providers_and_stale_search_items(license_path):
    url = f"https://creativecommons.org/licenses/{license_path}/4.0/"
    assert internet_archive._license({"licenseurl": url})[0] == "DENIED"
    assert wikimedia._license({"LicenseUrl": {"value": url}})[0] == "DENIED"
    old_item = {"license_status": "ALLOWED", "license_id": "CC-BY", "license_url": url}
    assert service.approve(old_item)["license_status"] == "DENIED"


def test_acquisition_variant_fits_budget():
    large = {"width": 1920, "size_bytes": 1000}
    small = {"width": 640, "size_bytes": 250}
    assert service._choose_option([large, small], 1920, 500) == small
    with pytest.raises(DomainError, match="byte budget"):
        service._choose_option([large, small], 1920, 100)


def test_service_keyless_search_does_not_touch_secrets(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    candidate = AssetCandidate(
        provider="internet_archive", provider_asset_id="test_audio",
        title="Test Audio", media_type="audio", creator="A",
        page_url="https://archive.org/details/test_audio",
        license_status="ALLOWED", acquisition_eligible=False,
        cached_at=time.time())
    monkeypatch.setattr(
        internet_archive, "search",
        lambda settings, request, key: SearchResult(
            provider="internet_archive", query=request.query,
            candidates=[candidate], page=1, per_page=10, total_results=1))
    result = service.search(
        s, SearchRequest(query="test", media_type="audio",
                         provider="internet_archive"),
        secrets=FakeSecrets(fail=True))
    assert result["provider"] == "internet_archive"
    assert result["candidates"][0]["provider_asset_id"] == "test_audio"


def test_service_default_picks_keyless_provider_without_keys(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    calls: list[str] = []

    def fake_search(provider: str):
        def inner(settings, request, key):
            calls.append(provider)
            return SearchResult(provider=provider, query=request.query,
                                candidates=[], page=1, per_page=1,
                                total_results=0)
        return inner

    monkeypatch.setattr(openverse, "search", fake_search("openverse"))
    monkeypatch.setattr(internet_archive, "search",
                        fake_search("internet_archive"))
    service.search(s, SearchRequest(query="x", media_type="image"),
                   secrets=FakeSecrets({}))
    service.search(s, SearchRequest(query="x", media_type="video"),
                   secrets=FakeSecrets({}))
    service.search(s, SearchRequest(query="x", media_type="audio"),
                   secrets=FakeSecrets({}))
    assert calls == ["openverse", "internet_archive", "internet_archive"]


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 3), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def test_service_acquire_resolves_missing_search_options(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    p = create_project(s, "keyless acquire")
    png = _png_bytes()
    url = "https://archive.org/download/test_image/item.png"
    search_candidate = AssetCandidate(
        provider="internet_archive", provider_asset_id="test_image",
        title="Test Image", media_type="image", creator="A",
        page_url="https://archive.org/details/test_image",
        license_status="ALLOWED", acquisition_eligible=False,
        cached_at=time.time())
    resolved = search_candidate.model_copy(update={
        "acquisition_eligible": True,
        "download_options": [{"url": url, "width": 4, "height": 3,
                              "mime": "image/png", "size_bytes": len(png)}],
    })
    monkeypatch.setattr(service, "SecretsStore", lambda: FakeSecrets({}))
    monkeypatch.setattr(
        internet_archive, "search",
        lambda settings, request, key: SearchResult(
            provider="internet_archive", query=request.query,
            candidates=[search_candidate], page=1, per_page=10,
            total_results=1))
    monkeypatch.setattr(service, "resolve",
                        lambda settings, provider, aid, secrets=None:
                        resolved.model_dump())
    monkeypatch.setattr(
        service, "safe_fetch",
        lambda url, **kwargs: (200, {"content-type": "image/png",
                                     "content-length": str(len(png))},
                               png, url))
    result = service.search(s, SearchRequest(
        query="x", media_type="image", provider="internet_archive"),
        secrets=FakeSecrets({}))
    assert result["candidates"][0]["download_options"] == []
    record = service.acquire(s, AcquireRequest(
        project_id=p.project_id, provider="internet_archive",
        provider_asset_id="test_image", intended_use="personal_noncommercial"),
        secrets=FakeSecrets({}))
    assert record.asset_id
    assert record.license_status == "ALLOWED"
    assert get_assets_manifest(s, p.project_id)[record.asset_id]["provenance"][
        "provider"] == "internet_archive"


def test_svg_is_searchable_but_not_acquirable(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    wiki = _wikimedia_image(21, "CC0", mime="image/svg+xml")
    wiki["imageinfo"][0]["url"] = "https://upload.wikimedia.org/x.svg"
    monkeypatch.setattr(wikimedia, "safe_fetch", _json_response(
        {"query": {"pages": [wiki]}}))
    result = wikimedia.search(s, SearchRequest(
        query="logo", media_type="image", provider="wikimedia"), "")
    assert result.candidates[0].media_type == "image"
    assert result.candidates[0].acquisition_eligible is False
    assert result.candidates[0].download_options == []

    ov = _openverse_image(9, "cc0", "https://upload.wikimedia.org/x.svg")
    ov["filetype"] = "svg"
    monkeypatch.setattr(openverse, "safe_fetch", _json_response(
        {"result_count": 1, "page": 1, "page_size": 10, "results": [ov]}))
    openverse_result = openverse.search(s, SearchRequest(
        query="logo", media_type="image", provider="openverse"), "")
    assert openverse_result.candidates[0].acquisition_eligible is False


def test_license_policy_applies_to_keyless_candidates():
    cc0 = AssetCandidate(provider="openverse", provider_asset_id="x" * 12,
                         media_type="image", license_status="ALLOWED")
    sa = cc0.model_copy(update={"license_status": "REVIEW_REQUIRED"})
    nc = cc0.model_copy(update={"license_status": "DENIED"})
    assert service.approve(cc0)["approved"] is True
    assert service.approve(sa)["approved"] is False
    assert service.approve(sa, LicensePolicy(
        allow_review_required=True))["approved"] is True
    assert service.approve(nc, LicensePolicy(
        allow_review_required=True))["approved"] is False
