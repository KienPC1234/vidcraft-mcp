"""NASA Image and Video Library provider: offline contract and service tests.

Every HTTP boundary is monkeypatched; no test opens a socket.  The fake
``safe_fetch`` asserts it is only ever called with the NASA API allow-list.
"""
from __future__ import annotations

import hashlib
import io
import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.providers import nasa, service
from vidcraft.providers.contracts import (
    AcquireRequest,
    SearchRequest,
    provider_media_error,
)
from vidcraft.providers.http import validate_download_url
from vidcraft.settings import Settings


class FakeSecrets:
    def __init__(self, mapping: dict[str, str | None] | None = None):
        self.mapping = mapping or {}

    def get(self, provider: str) -> str | None:
        return self.mapping.get(provider)


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir()
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _nasa_item(
    nasa_id: str = "PIA12345",
    media_type: str = "image",
    title: str = "Mars Test Image",
    *,
    links: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "nasa_id": nasa_id,
        "title": title,
        "media_type": media_type,
        "center": "JPL",
        "date_created": "2020-01-01T00:00:00Z",
        "description": "A test image of Mars.",
        "keywords": ["mars", "test"],
        "photographer": "NASA/JPL",
    }
    data.update(extra)
    if links is None:
        links = [{
            "href": (
                f"https://images-assets.nasa.gov/{media_type}/{nasa_id}/"
                f"{nasa_id}_thumb.jpg"
            ),
            "rel": "preview",
        }]
    return {"data": [data], "links": links}


def _search_payload(items: list[Any], total_hits: int | None = None) -> dict[str, Any]:
    return {
        "collection": {
            "version": "1.0",
            "href": "https://images-api.nasa.gov/search",
            "items": items,
            "metadata": {"total_hits": len(items) if total_hits is None else total_hits},
        }
    }


def _json_fake(payload: Any, *, status: int = 200, headers: dict[str, str] | None = None):
    def fake(url: str, **kwargs: Any):
        parsed = urllib.parse.urlsplit(url)
        assert parsed.scheme == "https"
        assert parsed.hostname == "images-api.nasa.gov"
        assert kwargs["allowed_hosts"] == nasa.API_HOSTS
        assert kwargs["headers"]["Accept"] == "application/json"
        assert kwargs["max_bytes"] == nasa.MAX_API_BYTES
        if isinstance(payload, (bytes, bytearray)):
            body = bytes(payload)
        else:
            body = json.dumps(payload).encode("utf-8")
        return (
            status,
            dict(headers or {"content-type": "application/json"}),
            body,
            url,
        )
    return fake


def _search_one(tmp_path: Path, monkeypatch, **overrides: Any):
    s = _settings(tmp_path)
    item = _nasa_item(**overrides)
    monkeypatch.setattr(nasa, "safe_fetch", _json_fake(_search_payload([item])))
    result = nasa.search(
        s,
        SearchRequest(query="mars", media_type="image", provider="nasa"),
        "",
    )
    assert len(result.candidates) == 1
    return result.candidates[0]


# ---------------------------------------------------------------------------
# search()
# ---------------------------------------------------------------------------


def test_search_normalizes_image_fields_and_skips_unusable_items(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    items = [
        _nasa_item("PIA12345", "image", "Mars Test Image"),
        _nasa_item("AUDIO1", "audio", "Not an image"),
        _nasa_item("../bad", "image", "Bad id"),
        "not-a-dict",
        {"data": "not-a-list", "links": []},
        {"data": [{"nasa_id": "MISSINGTYPE", "title": "x"}], "links": []},
    ]
    payload = _search_payload(items, total_hits=42)
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake(url: str, **kwargs: Any):
        calls.append((url, kwargs))
        return _json_fake(payload)(url, **kwargs)

    monkeypatch.setattr(nasa, "safe_fetch", fake)
    result = nasa.search(
        s,
        SearchRequest(
            query="mars rover",
            media_type="image",
            provider="nasa",
            limit=5,
            page=2,
        ),
        "",
    )
    assert result.provider == "nasa"
    assert result.query == "mars rover"
    assert result.page == 2
    assert result.per_page == 5
    assert result.total_results == 42
    assert result.warnings == []
    assert len(result.candidates) == 1
    parsed = urllib.parse.urlsplit(calls[0][0])
    assert parsed.path == "/search"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["q"] == ["mars rover"]
    assert query["media_type"] == ["image"]
    assert query["page"] == ["2"]
    assert query["page_size"] == ["5"]
    assert calls[0][1]["allowed_hosts"] == nasa.API_HOSTS
    assert calls[0][1]["max_bytes"] == nasa.MAX_API_BYTES

    candidate = result.candidates[0]
    assert candidate.provider == "nasa"
    assert candidate.provider_asset_id == "PIA12345"
    assert candidate.title == "Mars Test Image"
    assert candidate.media_type == "image"
    assert candidate.creator == "NASA/JPL"
    assert candidate.page_url == "https://images.nasa.gov/details/PIA12345"
    assert candidate.preview_url == (
        "https://images-assets.nasa.gov/image/PIA12345/PIA12345_thumb.jpg"
    )
    assert candidate.thumbnail_url == candidate.preview_url
    assert candidate.width == 0
    assert candidate.height == 0
    assert candidate.duration_sec == 0
    assert candidate.acquisition_eligible is True
    assert candidate.reference_only is False
    assert candidate.download_options == []
    assert candidate.license_status == "REVIEW_REQUIRED"
    assert candidate.license_id == nasa.LICENSE_ID
    assert candidate.license_url == nasa.LICENSE_URL
    assert candidate.attribution_required is True
    assert candidate.attribution_text
    assert len(candidate.attribution_text) <= 500
    meta = candidate.source_metadata
    assert meta["source"] == "nasa"
    assert meta["nasa_id"] == "PIA12345"
    assert meta["center"] == "JPL"
    assert meta["date_created"] == "2020-01-01T00:00:00Z"
    assert meta["description"] == "A test image of Mars."
    assert meta["keywords"] == ["mars", "test"]
    assert meta["photographer"] == "NASA/JPL"
    assert meta["secondary_creator"] == ""
    assert meta["location"] == ""
    assert meta["rights_note"] == (
        "Review NASA media guidelines; third-party content may be present"
    )
    assert meta["matched_query"] == "mars rover"


def test_search_video_and_filters(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    item = _nasa_item(
        "VID001",
        "video",
        "Launch Video",
        photographer="",
        secondary_creator="Jane Doe",
        center="KSC",
    )
    payload = _search_payload([item], total_hits=7)
    calls: list[str] = []

    def fake(url: str, **kwargs: Any):
        calls.append(url)
        return _json_fake(payload)(url, **kwargs)

    monkeypatch.setattr(nasa, "safe_fetch", fake)
    result = nasa.search(
        s,
        SearchRequest(
            query="",
            media_type="video",
            provider="nasa",
            limit=50,
            page=1,
            filters={
                "nasa_center": "KSC",
                "year_start": 2019,
                "year_end": "2021",
                "location": "Kennedy Space Center",
                "photographer": "Bob",
                "secondary_creator": "Jane",
            },
        ),
        "",
    )
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0]).query)
    assert "q" not in query
    assert query["media_type"] == ["video"]
    assert query["page_size"] == ["50"]
    assert query["center"] == ["KSC"]
    assert query["year_start"] == ["2019"]
    assert query["year_end"] == ["2021"]
    assert query["location"] == ["Kennedy Space Center"]
    assert query["photographer"] == ["Bob"]
    assert query["secondary_creator"] == ["Jane"]
    candidate = result.candidates[0]
    assert candidate.media_type == "video"
    assert candidate.creator == "Jane Doe"
    assert result.total_results == 7


def test_search_center_alias_and_empty_query_browse(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    payload = _search_payload([_nasa_item("PIA1")])
    calls: list[str] = []

    def fake(url: str, **kwargs: Any):
        calls.append(url)
        return _json_fake(payload)(url, **kwargs)

    monkeypatch.setattr(nasa, "safe_fetch", fake)
    nasa.search(
        s,
        SearchRequest(
            query="   ",
            media_type="image",
            provider="nasa",
            filters={"center": "GSFC"},
        ),
        "",
    )
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0]).query)
    assert "q" not in query
    assert query["center"] == ["GSFC"]


def test_search_empty_warning(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(nasa, "safe_fetch", _json_fake(_search_payload([], total_hits=0)))
    result = nasa.search(
        s, SearchRequest(query="nothing", media_type="image", provider="nasa"), ""
    )
    assert result.candidates == []
    assert result.total_results == 0
    assert result.warnings == [
        "NASA Image and Video Library returned no media for the query."
    ]


@pytest.mark.parametrize("media", ["audio", "font", "model_3d"])
def test_search_unsupported_media_type(tmp_path, monkeypatch, media):
    s = _settings(tmp_path)

    def unexpected(*args, **kwargs):
        raise AssertionError("safe_fetch must not be called")

    monkeypatch.setattr(nasa, "safe_fetch", unexpected)
    with pytest.raises(DomainError) as excinfo:
        nasa.search(
            s, SearchRequest(query="x", media_type=media, provider="nasa"), ""
        )
    assert excinfo.value.payload["code"] in ("UNSUPPORTED", "SCHEMA")
    assert excinfo.value.payload["code"] == "UNSUPPORTED"


def test_search_empty_media_type_defaults_to_video(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    payload = _search_payload([_nasa_item("VID9", "video", "Empty media")])
    calls: list[str] = []

    def fake(url: str, **kwargs: Any):
        calls.append(url)
        return _json_fake(payload)(url, **kwargs)

    monkeypatch.setattr(nasa, "safe_fetch", fake)
    result = nasa.search(s, SearchRequest(query="x", media_type=""), "")
    assert result.candidates[0].media_type == "video"
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0]).query)["media_type"] == [
        "video"
    ]


def test_search_invalid_filter_is_schema_error(tmp_path, monkeypatch):
    s = _settings(tmp_path)

    def unexpected(*args, **kwargs):
        raise AssertionError("safe_fetch must not be called")

    monkeypatch.setattr(nasa, "safe_fetch", unexpected)
    for bad_filter in (
        {"year_start": "20x0"},
        {"year_start": True},
        {"center": "bad\ncenter"},
        {"center": "x" * 101},
        {"location": 123},
    ):
        with pytest.raises(DomainError) as excinfo:
            nasa.search(
                s,
                SearchRequest(
                    query="x",
                    media_type="image",
                    provider="nasa",
                    filters=bad_filter,
                ),
                "",
            )
        assert excinfo.value.payload["code"] == "SCHEMA"


def test_search_malformed_json_and_payload_are_media_errors(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(nasa, "safe_fetch", _json_fake(b"{not json"))
    with pytest.raises(DomainError) as excinfo:
        nasa.search(s, SearchRequest(query="x", media_type="image"), "")
    assert excinfo.value.payload["code"] == "MEDIA"

    monkeypatch.setattr(nasa, "safe_fetch", _json_fake({"unexpected": True}))
    with pytest.raises(DomainError) as excinfo:
        nasa.search(s, SearchRequest(query="x", media_type="image"), "")
    assert excinfo.value.payload["code"] == "MEDIA"

    monkeypatch.setattr(nasa, "safe_fetch", _json_fake({"collection": {"items": "x"}}))
    with pytest.raises(DomainError) as excinfo:
        nasa.search(s, SearchRequest(query="x", media_type="image"), "")
    assert excinfo.value.payload["code"] == "MEDIA"


def test_search_http_429_rate_limited(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(
        nasa,
        "safe_fetch",
        _json_fake({}, status=429, headers={"retry-after": "7"}),
    )
    with pytest.raises(DomainError) as excinfo:
        nasa.search(s, SearchRequest(query="x", media_type="image"), "")
    payload = excinfo.value.payload
    assert payload["code"] == "RATE_LIMITED"
    assert payload["details"]["limited"] is True
    assert payload["details"]["status"] == 429
    assert payload["details"]["retry_after_sec"] == 7


def test_search_http_500_provider_unavailable(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(nasa, "safe_fetch", _json_fake({}, status=500))
    with pytest.raises(DomainError) as excinfo:
        nasa.search(s, SearchRequest(query="x", media_type="image"), "")
    assert excinfo.value.payload["code"] == "PROVIDER_UNAVAILABLE"


def test_search_http_404_not_found(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr(nasa, "safe_fetch", _json_fake({}, status=404))
    with pytest.raises(DomainError) as excinfo:
        nasa.search(s, SearchRequest(query="x", media_type="image"), "")
    assert excinfo.value.payload["code"] == "NOT_FOUND"


def test_search_transport_failure_maps_to_unavailable_and_scrubs(tmp_path, monkeypatch):
    s = _settings(tmp_path)

    def boom(url: str, **kwargs: Any):
        raise provider_media_error(
            "connect failed https://user:pass@evil.example api_key=supersecret",
            provider="nasa",
        )

    monkeypatch.setattr(nasa, "safe_fetch", boom)
    with pytest.raises(DomainError) as excinfo:
        nasa.search(s, SearchRequest(query="x", media_type="image"), "")
    payload = excinfo.value.payload
    assert payload["code"] == "PROVIDER_UNAVAILABLE"
    assert "supersecret" not in payload["message"]
    assert "user:pass" not in payload["message"]


# ---------------------------------------------------------------------------
# Rights normalization
# ---------------------------------------------------------------------------


def test_rights_default_review_required_attribution(tmp_path, monkeypatch):
    candidate = _search_one(tmp_path, monkeypatch)
    assert candidate.license_status == "REVIEW_REQUIRED"
    assert candidate.license_id == nasa.LICENSE_ID
    assert candidate.license_url == nasa.LICENSE_URL
    assert candidate.attribution_required is True
    text = candidate.attribution_text
    assert "NASA" in text
    assert "Mars Test Image" in text
    assert "PIA12345" in text
    assert "NASA Media Usage Guidelines; do not imply NASA endorsement" in text


@pytest.mark.parametrize(
    "marker",
    [
        "© 2020 Getty Images",
        "All rights reserved",
        "Copyright NASA",
        "Contains third-party material",
        "Used with permission",
        "Associated Press photo",
    ],
)
def test_rights_third_party_markers_stay_review_required(tmp_path, monkeypatch, marker):
    candidate = _search_one(
        tmp_path,
        monkeypatch,
        description=f"Mars photo. {marker}",
    )
    assert candidate.license_status == "REVIEW_REQUIRED"
    assert candidate.license_id == "NASA-THIRD-PARTY-REVIEW"
    assert candidate.attribution_required is True


def test_rights_public_domain_with_copyright_marker_stays_review(tmp_path, monkeypatch):
    candidate = _search_one(
        tmp_path,
        monkeypatch,
        description="Public domain per NASA, but © third-party photo used with permission.",
    )
    assert candidate.license_status == "REVIEW_REQUIRED"
    assert candidate.license_id == "NASA-THIRD-PARTY-REVIEW"


@pytest.mark.parametrize(
    "text",
    [
        "This image is in the public domain.",
        "Released under CC0.",
        "Creative Commons Zero (CC0) image.",
    ],
)
def test_rights_explicit_public_domain_is_allowed(tmp_path, monkeypatch, text):
    candidate = _search_one(tmp_path, monkeypatch, description=text)
    assert candidate.license_status == "ALLOWED"
    assert candidate.license_id == "Public Domain/CC0 (NASA metadata)"
    assert candidate.attribution_required is True
    assert "NASA" in candidate.attribution_text
    assert "Mars Test Image" in candidate.attribution_text


@pytest.mark.parametrize(
    "text",
    [
        "Licensed CC BY-NC 4.0",
        "CC BY-ND 4.0",
        "Non-commercial use only",
        "No derivatives allowed",
    ],
)
def test_rights_restricted_cc_denied_by_approve(tmp_path, monkeypatch, text):
    candidate = _search_one(tmp_path, monkeypatch, description=text)
    assert candidate.license_status == "DENIED"
    decision = service.approve(candidate)
    assert decision["approved"] is False
    assert decision["license_status"] == "DENIED"


# ---------------------------------------------------------------------------
# Preview / thumbnail URL allow-list
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "href, expected",
    [
        (
            "https://images-assets.nasa.gov/image/PIA1/PIA1_thumb.jpg",
            "https://images-assets.nasa.gov/image/PIA1/PIA1_thumb.jpg",
        ),
        ("http://images-assets.nasa.gov/image/PIA1/PIA1_thumb.jpg", ""),
        ("https://evil.example/image/PIA1/PIA1_thumb.jpg", ""),
        ("https://sub.images-assets.nasa.gov/image/PIA1/PIA1_thumb.jpg", ""),
        ("https://user:pass@images-assets.nasa.gov/image/PIA1/PIA1_thumb.jpg", ""),
        ("https://images-assets.nasa.gov/image/PIA1/PIA1_thumb.jpg?token=secret", ""),
        ("https://images-assets.nasa.gov/image/PIA1/PIA1_thumb.txt", ""),
        ("https://images-assets.nasa.gov:8443/image/PIA1/PIA1_thumb.jpg", ""),
    ],
)
def test_preview_url_host_allowlist(tmp_path, monkeypatch, href, expected):
    candidate = _search_one(
        tmp_path, monkeypatch, links=[{"href": href, "rel": "preview"}]
    )
    assert candidate.preview_url == expected
    assert candidate.thumbnail_url == expected


def test_preview_url_uses_only_first_link(tmp_path, monkeypatch):
    candidate = _search_one(
        tmp_path,
        monkeypatch,
        links=[
            {"href": "https://evil.example/x.jpg"},
            {"href": "https://images-assets.nasa.gov/image/PIA1/PIA1_thumb.jpg"},
        ],
    )
    assert candidate.preview_url == ""
    assert candidate.thumbnail_url == ""


# ---------------------------------------------------------------------------
# resolve()
# ---------------------------------------------------------------------------


def _resolve_fake(
    search_items: list[Any],
    manifest_items: list[Any],
    calls: list[str] | None = None,
):
    def fake(url: str, **kwargs: Any):
        parsed = urllib.parse.urlsplit(url)
        assert parsed.scheme == "https"
        assert parsed.hostname == "images-api.nasa.gov"
        assert kwargs["allowed_hosts"] == nasa.API_HOSTS
        assert kwargs["headers"]["Accept"] == "application/json"
        if calls is not None:
            calls.append(url)
        if parsed.path.startswith("/asset/"):
            payload: Any = {"collection": {"items": manifest_items}}
        else:
            payload = _search_payload(search_items)
        return (
            200,
            {"content-type": "application/json"},
            json.dumps(payload).encode("utf-8"),
            url,
        )
    return fake


def test_resolve_video_options_filtered_and_sorted(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    aid = "V1"
    item = _nasa_item(aid, "video", "Moon Video", links=[])
    base = f"https://images-assets.nasa.gov/video/{aid}/{aid}"
    manifest = [
        {"href": f"{base}_small.mp4"},
        {"href": f"{base}_medium.mp4"},
        {"href": f"{base}_large.mp4"},
        {"href": f"{base}_orig.mp4"},
        {"href": f"{base}_other.mp4"},
        {"href": f"{base}_orig.mp4"},  # duplicate
        {"href": "https://evil.example/V1_orig.mp4"},
        {"href": "https://sub.images-assets.nasa.gov/video/V1/V1_orig.mp4"},
        {"href": "http://images-assets.nasa.gov/video/V1/V1_orig.mp4"},
        {"href": "https://images-assets.nasa.gov/video/V1/V1_thumb.jpg"},
        {"href": f"{base}_orig.mp4?token=x"},
        {"href": "https://user:pass@images-assets.nasa.gov/video/V1/V1_orig.mp4"},
        {"href": "https://images-assets.nasa.gov/video/V1/metadata.json"},
        {"href": "https://images-assets.nasa.gov/video/V1/notes.xml"},
        {"href": 123},
        {"nope": 1},
    ]
    calls: list[str] = []
    monkeypatch.setattr(nasa, "safe_fetch", _resolve_fake([item], manifest, calls))

    candidate = nasa.resolve(s, aid, "")
    assert candidate.provider == "nasa"
    assert candidate.provider_asset_id == aid
    assert candidate.media_type == "video"
    assert candidate.acquisition_eligible is True
    assert len(calls) == 2
    search_call = next(u for u in calls if "/search" in u)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(search_call).query)["nasa_id"] == [
        aid
    ]
    assert any(urllib.parse.urlsplit(u).path == f"/asset/{aid}" for u in calls)

    options = candidate.download_options
    assert [o["variant"] for o in options] == [
        "orig",
        "large",
        "medium",
        "small",
        "other",
    ]
    assert len({o["url"] for o in options}) == 5
    for option in options:
        parsed = urllib.parse.urlsplit(option["url"])
        assert parsed.scheme == "https"
        assert parsed.hostname == "images-assets.nasa.gov"
        assert parsed.query == ""
        assert option["mime"] == "video/mp4"
        assert option["width"] == 0
        assert option["height"] == 0
        assert option["size_bytes"] == 0
        assert not option["url"].startswith("http://")
        assert "evil.example" not in option["url"]
        assert "sub.images-assets.nasa.gov" not in option["url"]


def test_resolve_image_options_mime_and_thumb_last(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    aid = "PIA1"
    item = _nasa_item(aid, "image", "Nebula")
    base = f"https://images-assets.nasa.gov/image/{aid}/{aid}"
    manifest = [
        {"href": f"{base}_thumb.jpg"},
        {"href": f"{base}_small.webp"},
        {"href": f"{base}_medium.png"},
        {"href": f"{base}_large.jpg"},
        {"href": f"{base}_orig.tif"},
        {"href": f"{base}_preview.txt"},
    ]
    monkeypatch.setattr(nasa, "safe_fetch", _resolve_fake([item], manifest))
    candidate = nasa.resolve(s, aid, "")
    options = candidate.download_options
    assert [o["variant"] for o in options] == [
        "orig",
        "large",
        "medium",
        "small",
        "thumb",
    ]
    assert [o["mime"] for o in options] == [
        "image/tiff",
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/jpeg",
    ]
    assert all(o["url"].startswith("https://images-assets.nasa.gov/") for o in options)


def test_resolve_upgrades_official_http_asset_links_to_https(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    aid = "PIA-HTTP"
    item = _nasa_item(aid, "image", "Legacy HTTP manifest")
    manifest = [
        {"href": f"http://images-assets.nasa.gov/image/{aid}/{aid}~orig.jpg"},
        {"href": f"http://images-assets.nasa.gov/image/{aid}/{aid}~thumb.jpg"},
        {"href": f"http://images-assets.nasa.gov:8080/image/{aid}/{aid}~orig.jpg"},
        {"href": f"http://user:pass@images-assets.nasa.gov/image/{aid}/{aid}~orig.jpg"},
    ]
    monkeypatch.setattr(nasa, "safe_fetch", _resolve_fake([item], manifest))
    candidate = nasa.resolve(s, aid, "")
    assert [o["url"] for o in candidate.download_options] == [
        f"https://images-assets.nasa.gov/image/{aid}/{aid}~orig.jpg",
        f"https://images-assets.nasa.gov/image/{aid}/{aid}~thumb.jpg",
    ]
    assert all(o["url"].startswith("https://images-assets.nasa.gov/") for o in candidate.download_options)


def test_resolve_no_usable_options_is_unsupported(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    aid = "PIA2"
    item = _nasa_item(aid, "image", "No Files")
    manifest = [
        {"href": "https://evil.example/PIA2_orig.jpg"},
        {"href": "https://images-assets.nasa.gov/image/PIA2/metadata.json"},
        {"href": "https://images-assets.nasa.gov/image/PIA2/notes.xml"},
    ]
    monkeypatch.setattr(nasa, "safe_fetch", _resolve_fake([item], manifest))
    with pytest.raises(DomainError) as excinfo:
        nasa.resolve(s, aid, "")
    assert excinfo.value.payload["code"] == "UNSUPPORTED"
    assert "no downloadable media variants" in excinfo.value.payload["message"]


@pytest.mark.parametrize(
    "bad_id", ["", "../etc", "bad/id", "a" * 129, "space id", "-leading"]
)
def test_resolve_invalid_id_is_schema_error(tmp_path, monkeypatch, bad_id):
    s = _settings(tmp_path)

    def unexpected(*args, **kwargs):
        raise AssertionError("safe_fetch must not be called")

    monkeypatch.setattr(nasa, "safe_fetch", unexpected)
    with pytest.raises(DomainError) as excinfo:
        nasa.resolve(s, bad_id, "")
    assert excinfo.value.payload["code"] == "SCHEMA"


def test_resolve_missing_item_is_not_found(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(nasa, "safe_fetch", _resolve_fake([], [], calls))
    with pytest.raises(DomainError) as excinfo:
        nasa.resolve(s, "PIA404", "")
    assert excinfo.value.payload["code"] == "NOT_FOUND"
    assert len(calls) == 1
    assert "/asset/" not in calls[0]


def test_download_hosts_are_exact_not_suffix():
    assert nasa.DOWNLOAD_HOSTS == frozenset({"images-assets.nasa.gov"})
    assert validate_download_url(
        "https://images-assets.nasa.gov/image/PIA1/PIA1_orig.jpg",
        nasa.DOWNLOAD_HOSTS,
        resolve=False,
    )
    for bad in (
        "https://sub.images-assets.nasa.gov/image/PIA1/PIA1_orig.jpg",
        "https://evil.example/image/PIA1/PIA1_orig.jpg",
        "http://images-assets.nasa.gov/image/PIA1/PIA1_orig.jpg",
    ):
        with pytest.raises(DomainError):
            validate_download_url(bad, nasa.DOWNLOAD_HOSTS, resolve=False)


# ---------------------------------------------------------------------------
# Service integration
# ---------------------------------------------------------------------------


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 3), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _ensure_nasa_registered(monkeypatch) -> None:
    if "nasa" not in service.PROVIDERS:
        from vidcraft.providers.registry import Provider

        monkeypatch.setitem(
            service.PROVIDERS,
            "nasa",
            Provider(nasa, frozenset({"image", "video"}), nasa.ID_RE, keyed=False),
        )


def test_service_acquire_nasa_review_policy_and_manifest(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    _ensure_nasa_registered(monkeypatch)
    project = create_project(s, "nasa acquire")
    png = _png_bytes()
    aid = "PIA12345"
    search_payload = _search_payload(
        [
            _nasa_item(
                aid,
                "image",
                "Mars Test Image",
                links=[{
                    "href": (
                        f"https://images-assets.nasa.gov/image/{aid}/"
                        f"{aid}_thumb.jpg"
                    )
                }],
            )
        ],
        total_hits=1,
    )
    manifest_payload = {
        "collection": {
            "items": [
                {
                    "href": (
                        f"https://images-assets.nasa.gov/image/{aid}/"
                        f"{aid}_orig.png"
                    )
                },
                {
                    "href": (
                        f"https://images-assets.nasa.gov/image/{aid}/"
                        f"{aid}_thumb.jpg"
                    )
                },
                {"href": "https://evil.example/image/PIA12345/orig.png"},
            ]
        }
    }
    api_calls: list[str] = []

    def fake_nasa_fetch(url: str, **kwargs: Any):
        parsed = urllib.parse.urlsplit(url)
        assert parsed.scheme == "https"
        assert parsed.hostname == "images-api.nasa.gov"
        assert kwargs["allowed_hosts"] == nasa.API_HOSTS
        api_calls.append(url)
        if parsed.path.startswith("/asset/"):
            payload: Any = manifest_payload
        else:
            payload = search_payload
        return (
            200,
            {"content-type": "application/json"},
            json.dumps(payload).encode("utf-8"),
            url,
        )

    download_calls: list[str] = []

    def fake_download(url: str, **kwargs: Any):
        parsed = urllib.parse.urlsplit(url)
        assert parsed.scheme == "https"
        assert parsed.hostname == "images-assets.nasa.gov"
        assert kwargs["allowed_hosts"] == nasa.DOWNLOAD_HOSTS
        download_calls.append(url)
        return (
            200,
            {"content-type": "image/png", "content-length": str(len(png))},
            png,
            url,
        )

    monkeypatch.setattr(nasa, "safe_fetch", fake_nasa_fetch)
    monkeypatch.setattr(service, "safe_fetch", fake_download)

    result = service.search(
        s,
        SearchRequest(query="mars", media_type="image", provider="nasa"),
        secrets=FakeSecrets({}),
    )
    assert result["provider"] == "nasa"
    cached = result["candidates"][0]
    assert cached["acquisition_eligible"] is True
    assert cached["download_options"] == []

    with pytest.raises(DomainError) as excinfo:
        service.acquire(
            s,
            AcquireRequest(
                project_id=project.project_id,
                provider="nasa",
                provider_asset_id=aid,
                intended_use="personal_noncommercial",
            ),
            secrets=FakeSecrets({}),
        )
    assert excinfo.value.payload["code"] == "POLICY"
    assert excinfo.value.payload["details"]["reason"] == "review_required"
    assert download_calls == []

    record = service.acquire(
        s,
        AcquireRequest(
            project_id=project.project_id,
            provider="nasa",
            provider_asset_id=aid,
            intended_use="personal_noncommercial",
            allow_review_required=True,
        ),
        secrets=FakeSecrets({}),
    )
    assert record.provider == "nasa"
    assert record.provider_asset_id == aid
    assert record.license_status == "REVIEW_REQUIRED"
    assert record.license_id == nasa.LICENSE_ID
    assert record.license_url == nasa.LICENSE_URL
    assert record.attribution_required is True
    assert "NASA" in record.attribution_text
    assert "Mars Test Image" in record.attribution_text
    assert record.sha256 == hashlib.sha256(png).hexdigest()
    assert record.bytes == len(png)
    assert record.asset_id
    assert record.source_metadata["source"] == "nasa"
    assert record.source_metadata["nasa_id"] == aid

    manifest = get_assets_manifest(s, project.project_id)
    provenance = manifest[record.asset_id]["provenance"]
    assert provenance["provider"] == "nasa"
    assert provenance["provider_asset_id"] == aid
    assert provenance["license_status"] == "REVIEW_REQUIRED"
    assert provenance["sha256"] == hashlib.sha256(png).hexdigest()

    assert len(download_calls) == 1
    assert download_calls[0].startswith("https://images-assets.nasa.gov/")
    assert all(
        urllib.parse.urlsplit(url).hostname == "images-api.nasa.gov"
        for url in api_calls
    )
    assert all(
        urllib.parse.urlsplit(url).hostname == "images-assets.nasa.gov"
        for url in download_calls
    )


@pytest.mark.parametrize(
    "description",
    [
        "This image is not public domain.",
        "Not CC0; contact the rights holder.",
        "No public domain status has been confirmed.",
        "Public domain not confirmed for this item.",
        "This work is not in the public domain.",
        "Not in the public domain",
    ],
)
def test_rights_negated_public_domain_terms_stay_review_required(tmp_path, monkeypatch, description):
    candidate = _search_one(tmp_path, monkeypatch, description=description)
    assert candidate.license_status == "REVIEW_REQUIRED"
    decision = service.approve(candidate)
    assert decision["approved"] is False
    assert decision["reason"] == "review_required"
