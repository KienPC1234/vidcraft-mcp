"""Contract tests for Wave 9 asset providers.

LIVE PROVIDER VERIFICATION IS NOT CLAIMED.  Every network path here is
monkeypatched: ``safe_fetch`` and provider ``search``/``resolve`` functions.
These tests pin normalization, ranking, caching, rate-limit mapping and the
SSRF boundary only.  Real credentials/live behaviour remain NOT_VERIFIED.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.providers import pexels, pixabay
from vidcraft.providers import cache as cache_mod
from vidcraft.providers import service
from vidcraft.providers.cache import ProviderCache, cache_key
from vidcraft.providers.contracts import (
    AssetCandidate,
    LicensePolicy,
    SearchRequest,
    SearchResult,
    rate_limit_from_headers,
)
from vidcraft.providers.http import safe_fetch, validate_download_url
from vidcraft.settings import Settings

PEXELS_VIDEO_PAYLOAD: dict[str, Any] = {
    "page": 1,
    "per_page": 12,
    "total_results": 2,
    "videos": [
        {
            "id": 123456,
            "width": 1920,
            "height": 1080,
            "duration": 12,
            "url": "https://www.pexels.com/video/ocean-waves-123456/",
            "image": "https://images.pexels.com/videos/123456/ocean.jpg",
            "user": {"id": 7, "name": "Jane Doe"},
            "video_files": [
                {
                    "id": 1,
                    "quality": "hd",
                    "file_type": "video/mp4",
                    "width": 1920,
                    "height": 1080,
                    "link": "https://videos.pexels.com/video-files/123456/1920.mp4",
                    "size": 987654,
                },
                {
                    "id": 2,
                    "quality": "sd",
                    "file_type": "video/mp4",
                    "width": 640,
                    "height": 360,
                    "link": "https://videos.pexels.com/video-files/123456/640.mp4",
                    "size": 123456,
                },
            ],
        },
        {
            "id": 999,
            "width": 1280,
            "height": 720,
            "duration": 6,
            "url": "https://www.pexels.com/video/mountains-999/",
            "image": "https://images.pexels.com/videos/999/mountains.jpg",
            "user": {"name": "Mountain Media"},
            "video_files": [
                {
                    "file_type": "video/mp4",
                    "width": 1280,
                    "height": 720,
                    "link": "https://videos.pexels.com/video-files/999/1280.mp4",
                }
            ],
        },
    ],
}

PEXELS_PHOTO_PAYLOAD: dict[str, Any] = {
    "page": 1,
    "per_page": 12,
    "total_results": 1,
    "photos": [
        {
            "id": 42,
            "width": 3000,
            "height": 2000,
            "url": "https://www.pexels.com/photo/mountain-lake-42/",
            "photographer": "Ann Photo",
            "alt": "mountain lake at sunrise",
            "avg_color": "#8899aa",
            "src": {
                "original": "https://images.pexels.com/photos/42/original.jpg",
                "large2x": "https://images.pexels.com/photos/42/large2x.jpg",
                "large": "https://images.pexels.com/photos/42/large.jpg",
                "medium": "https://images.pexels.com/photos/42/medium.jpg",
                "small": "https://images.pexels.com/photos/42/small.jpg",
                "portrait": "https://images.pexels.com/photos/42/portrait.jpg",
                "landscape": "https://images.pexels.com/photos/42/landscape.jpg",
                "tiny": "https://images.pexels.com/photos/42/tiny.jpg",
            },
        }
    ],
}

PIXABAY_IMAGE_PAYLOAD: dict[str, Any] = {
    "total": 1,
    "totalHits": 1,
    "hits": [
        {
            "id": 999,
            "pageURL": "https://pixabay.com/photos/mountain-lake-999/",
            "type": "photo",
            "tags": "mountain, lake, sunrise",
            "previewURL": "https://cdn.pixabay.com/photo/2024/01/01/999_150.jpg",
            "previewWidth": 150,
            "previewHeight": 100,
            "webformatURL": "https://cdn.pixabay.com/photo/2024/01/01/999_640.jpg",
            "webformatWidth": 640,
            "webformatHeight": 427,
            "largeImageURL": "https://cdn.pixabay.com/photo/2024/01/01/999_1280.jpg",
            "imageWidth": 4000,
            "imageHeight": 2667,
            "user": "Pix User",
            "likes": 12,
            "downloads": 34,
            "views": 56,
            "collections": 7,
            "comments": 2,
        }
    ],
}

PIXABAY_VIDEO_PAYLOAD: dict[str, Any] = {
    "total": 1,
    "totalHits": 1,
    "hits": [
        {
            "id": 555,
            "pageURL": "https://pixabay.com/videos/ocean-waves-555/",
            "type": "film",
            "tags": "ocean, waves",
            "duration": 18,
            "user": "Sea Media",
            "views": 10,
            "downloads": 4,
            "likes": 2,
            "comments": 0,
            "collections": 1,
            "videos": {
                "large": {
                    "url": "https://cdn.pixabay.com/video/2024/01/01/555_large.mp4",
                    "width": 1920,
                    "height": 1080,
                    "size": 555000,
                    "thumbnail": "https://cdn.pixabay.com/video/2024/01/01/555_large.jpg",
                },
                "medium": {
                    "url": "https://cdn.pixabay.com/video/2024/01/01/555_medium.mp4",
                    "width": 1280,
                    "height": 720,
                    "size": 222000,
                    "thumbnail": "https://cdn.pixabay.com/video/2024/01/01/555_medium.jpg",
                },
                "tiny": {
                    "url": "https://cdn.pixabay.com/video/2024/01/01/555_tiny.mp4",
                    "width": 320,
                    "height": 180,
                    "size": 5000,
                    "thumbnail": "https://cdn.pixabay.com/video/2024/01/01/555_tiny.jpg",
                },
            },
        }
    ],
}


class FakeSecrets:
    def __init__(self, mapping: dict[str, str | None]):
        self.mapping = mapping

    def get(self, provider: str) -> str | None:
        return self.mapping.get(provider)


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return Settings(data_dir=workspace, allowed_roots=(tmp_path.resolve(),))


def _public_dns(monkeypatch: pytest.MonkeyPatch, ip: str = "93.184.216.34") -> None:
    def fake(host: str, port: int, **kwargs: Any) -> list[Any]:
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (ip, port),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def _json_fetch(payload: dict[str, Any], status: int = 200, headers: dict[str, str] | None = None):
    body = json.dumps(payload).encode("utf-8")

    def fake(url: str, **kwargs: Any) -> tuple[int, dict[str, str], bytes, str]:
        return status, {"content-type": "application/json", **(headers or {})}, body, url

    return fake


def _candidate(
    aid: str,
    *,
    title: str,
    tags: list[str] | None = None,
    width: int = 1920,
    height: int = 1080,
    status: str = "REVIEW_REQUIRED",
) -> AssetCandidate:
    return AssetCandidate(
        provider="pexels",
        provider_asset_id=aid,
        title=title,
        media_type="video",
        creator="Creator",
        page_url=f"https://www.pexels.com/video/{aid}/",
        preview_url="https://images.pexels.com/videos/preview.jpg",
        thumbnail_url="https://images.pexels.com/videos/thumb.jpg",
        width=width,
        height=height,
        duration_sec=10,
        license_id="pexels-license",
        license_url="https://www.pexels.com/license/",
        license_status=status,  # type: ignore[arg-type]
        attribution_required=False,
        attribution_text="Pexels license",
        source_metadata={"tags": tags or []},
        acquisition_eligible=True,
        ranking_signals={},
        cached_at=0,
        download_options=[
            {
                "url": f"https://videos.pexels.com/video-files/{aid}/hd.mp4",
                "width": width,
                "height": height,
                "mime": "video/mp4",
                "size_bytes": 1000,
            }
        ],
    )


# ---------------------------------------------------------------------------
# HTTP / SSRF boundary
# ---------------------------------------------------------------------------


def test_http_rejects_non_https_and_userinfo() -> None:
    with pytest.raises(DomainError) as non_https:
        safe_fetch("http://api.pexels.com/v1/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert non_https.value.payload["code"] == "POLICY"

    with pytest.raises(DomainError) as userinfo:
        safe_fetch(
            "https://user:pass@api.pexels.com/v1/x",
            allowed_hosts={"api.pexels.com"},
            max_bytes=100,
        )
    assert userinfo.value.payload["code"] == "POLICY"
    assert "pass" not in json.dumps(userinfo.value.envelope())


def test_http_rejects_non_allowlisted_host() -> None:
    with pytest.raises(DomainError) as exc:
        safe_fetch("https://evil.example/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert exc.value.payload["code"] == "POLICY"


@pytest.mark.parametrize("private_ip", ["127.0.0.1", "10.0.0.5", "169.254.1.1", "::1"])
def test_http_rejects_private_dns(monkeypatch: pytest.MonkeyPatch, private_ip: str) -> None:
    def fake(host: str, port: int, **kwargs: Any) -> list[Any]:
        family = socket.AF_INET6 if ":" in private_ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (private_ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(DomainError) as exc:
        safe_fetch("https://api.pexels.com/v1/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert exc.value.payload["code"] == "POLICY"


def test_http_redirect_revalidates_each_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    import vidcraft.providers.http as http_mod

    _public_dns(monkeypatch)
    monkeypatch.setattr(
        http_mod,
        "_fetch_once",
        lambda **kw: (302, {"location": "http://api.pexels.com/x"}, b""),
    )
    with pytest.raises(DomainError) as exc:
        safe_fetch("https://api.pexels.com/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert exc.value.payload["code"] == "POLICY"

    monkeypatch.setattr(
        http_mod,
        "_fetch_once",
        lambda **kw: (302, {"location": "https://evil.example/x"}, b""),
    )
    with pytest.raises(DomainError) as exc:
        safe_fetch("https://api.pexels.com/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert exc.value.payload["code"] == "POLICY"

    def fake_dns(host: str, port: int, **kwargs: Any) -> list[Any]:
        ip = "10.1.2.3" if host == "cdn.pexels.com" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
    monkeypatch.setattr(
        http_mod,
        "_fetch_once",
        lambda **kw: (302, {"location": "https://cdn.pexels.com/x"}, b""),
    )
    with pytest.raises(DomainError) as exc:
        safe_fetch(
            "https://api.pexels.com/x",
            allowed_hosts={"api.pexels.com", "cdn.pexels.com"},
            max_bytes=100,
        )
    assert exc.value.payload["code"] == "POLICY"


def test_http_aborts_oversize_body_and_declared_length(monkeypatch: pytest.MonkeyPatch) -> None:
    import vidcraft.providers.http as http_mod

    _public_dns(monkeypatch)
    monkeypatch.setattr(
        http_mod, "_fetch_once", lambda **kw: (200, {"content-length": "200"}, b"x" * 200)
    )
    with pytest.raises(DomainError) as exc:
        safe_fetch("https://api.pexels.com/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert exc.value.payload["code"] == "POLICY"

    monkeypatch.setattr(
        http_mod, "_fetch_once", lambda **kw: (200, {"content-length": "1000"}, b"x")
    )
    with pytest.raises(DomainError) as exc:
        safe_fetch("https://api.pexels.com/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert exc.value.payload["code"] == "POLICY"


def test_http_rejects_compressed_response(monkeypatch: pytest.MonkeyPatch) -> None:
    import vidcraft.providers.http as http_mod

    _public_dns(monkeypatch)
    monkeypatch.setattr(
        http_mod,
        "_fetch_once",
        lambda **kw: (200, {"content-encoding": "gzip"}, b"x"),
    )
    with pytest.raises(DomainError) as exc:
        safe_fetch("https://api.pexels.com/x", allowed_hosts={"api.pexels.com"}, max_bytes=100)
    assert exc.value.payload["code"] == "POLICY"


def test_http_redirect_strips_credentials_across_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import vidcraft.providers.http as http_mod

    _public_dns(monkeypatch)
    calls: list[dict[str, str]] = []

    def fake_fetch(**kwargs: Any) -> tuple[int, dict[str, str], bytes]:
        calls.append(dict(kwargs["headers"]))
        if len(calls) == 1:
            return 302, {"location": "https://cdn.pexels.com/x"}, b""
        return 200, {}, b"ok"

    monkeypatch.setattr(http_mod, "_fetch_once", fake_fetch)
    status, _headers, body, final_url = safe_fetch(
        "https://api.pexels.com/x",
        allowed_hosts={"api.pexels.com", "cdn.pexels.com"},
        headers={"Authorization": "SECRET"},
        max_bytes=100,
    )
    assert status == 200
    assert body == b"ok"
    assert final_url == "https://cdn.pexels.com/x"
    assert calls[0]["Authorization"] == "SECRET"
    assert "Authorization" not in calls[1]
    assert "SECRET" not in repr(calls[1])


def test_http_returns_429_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    import vidcraft.providers.http as http_mod

    _public_dns(monkeypatch)
    monkeypatch.setattr(
        http_mod, "_fetch_once", lambda **kw: (429, {"retry-after": "7"}, b"{}")
    )
    status, headers, body, final_url = safe_fetch(
        "https://api.pexels.com/x", allowed_hosts={"api.pexels.com"}, max_bytes=100
    )
    assert status == 429
    assert headers["retry-after"] == "7"
    assert body == b"{}"
    assert final_url == "https://api.pexels.com/x"


def test_validate_download_url_enforces_allowlist_and_private_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(DomainError):
        validate_download_url("https://evil.example/x", {"images.pexels.com"})

    def fake(host: str, port: int, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(DomainError):
        validate_download_url(
            "https://images.pexels.com/x", {"images.pexels.com"}, resolve=True
        )


# ---------------------------------------------------------------------------
# Pexels normalization
# ---------------------------------------------------------------------------


def test_pexels_video_search_normalization(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pexels, "safe_fetch", _json_fetch(PEXELS_VIDEO_PAYLOAD))
    result = pexels.search(
        settings, SearchRequest(query="ocean", media_type="video", limit=12, page=1), "SECRET"
    )
    assert result.provider == "pexels"
    assert result.total_results == 2
    assert len(result.candidates) == 2
    first = result.candidates[0]
    assert first.provider_asset_id == "123456"
    assert first.media_type == "video"
    assert first.width == 1920 and first.height == 1080
    assert first.duration_sec == 12
    assert first.license_status == "REVIEW_REQUIRED"
    assert first.attribution_required is False
    assert "identifiable" in first.attribution_text
    assert first.acquisition_eligible is True
    assert {o["width"] for o in first.download_options} == {1920, 640}
    assert all(o["url"].startswith("https://videos.pexels.com/") for o in first.download_options)
    dumped = json.dumps(result.model_dump())
    assert "SECRET" not in dumped
    assert "Authorization" not in dumped


def test_pexels_photo_search_normalization(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pexels, "safe_fetch", _json_fetch(PEXELS_PHOTO_PAYLOAD))
    result = pexels.search(
        settings, SearchRequest(query="mountain lake", media_type="image"), "SECRET"
    )
    photo = result.candidates[0]
    assert photo.provider_asset_id == "42"
    assert photo.media_type == "image"
    assert photo.title == "mountain lake at sunrise"
    assert photo.width == 3000 and photo.height == 2000
    assert photo.preview_url.endswith("/large.jpg")
    assert photo.thumbnail_url.endswith("/medium.jpg")
    assert photo.acquisition_eligible is True
    assert len(photo.download_options) == 8
    assert photo.download_options[0]["width"] == 3000


def test_pexels_resolve_tries_video_then_photo(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = PEXELS_PHOTO_PAYLOAD["photos"][0]

    def fake(url: str, **kwargs: Any) -> tuple[int, dict[str, str], bytes, str]:
        if "/videos/videos/" in url:
            return 404, {}, b"", url
        if "/v1/photos/" in url:
            return 200, {"content-type": "application/json"}, json.dumps(photo).encode(), url
        raise AssertionError(url)

    monkeypatch.setattr(pexels, "safe_fetch", fake)
    candidate = pexels.resolve(settings, "42", "SECRET")
    assert candidate.provider_asset_id == "42"
    assert candidate.media_type == "image"


def test_pexels_rate_limit_is_structured(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pexels, "safe_fetch", lambda url, **kw: (429, {"retry-after": "7"}, b"", url)
    )
    result = pexels.search(settings, SearchRequest(query="x", media_type="video"), "SECRET")
    assert result.candidates == []
    assert result.rate_limit["limited"] is True
    assert result.rate_limit["retry_after_sec"] == 7
    assert any("rate limit" in w for w in result.warnings)
    assert rate_limit_from_headers(429, {"retry-after": "7"})["retry_after_sec"] == 7


# ---------------------------------------------------------------------------
# Pixabay normalization + redaction + item cache
# ---------------------------------------------------------------------------


def test_pixabay_image_search_normalization_and_item_cache(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pixabay, "safe_fetch", _json_fetch(PIXABAY_IMAGE_PAYLOAD))
    result = pixabay.search(
        settings, SearchRequest(query="mountain lake", media_type="image"), "SECRET"
    )
    image = result.candidates[0]
    assert image.provider_asset_id == "999"
    assert image.media_type == "image"
    assert image.width == 4000 and image.height == 2667
    assert image.license_status == "REVIEW_REQUIRED"
    assert image.acquisition_eligible is True
    assert image.source_metadata["tags"] == ["mountain", "lake", "sunrise"]
    assert any(o["mime"] == "image/jpeg" for o in image.download_options)
    assert any(o["width"] == 1280 for o in image.download_options)
    assert "SECRET" not in json.dumps(result.model_dump())

    item_file = settings.shared_cache_dir / "providers" / "pixabay_items" / "999.json"
    assert item_file.exists()
    cached = pixabay.resolve(settings, "999", "SECRET")
    assert cached.provider_asset_id == "999"
    assert cached.media_type == "image"


def test_pixabay_video_search_normalization(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pixabay, "safe_fetch", _json_fetch(PIXABAY_VIDEO_PAYLOAD))
    result = pixabay.search(
        settings, SearchRequest(query="ocean waves", media_type="video"), "SECRET"
    )
    video = result.candidates[0]
    assert video.provider_asset_id == "555"
    assert video.media_type == "video"
    assert video.width == 1920 and video.height == 1080
    assert video.duration_sec == 18
    assert any(o["width"] == 320 for o in video.download_options)
    assert video.preview_url.endswith("555_large.jpg")


def test_pixabay_resolve_without_search_is_typed_not_found(settings: Settings) -> None:
    with pytest.raises(DomainError) as exc:
        pixabay.resolve(settings, "12345", "SECRET")
    assert exc.value.payload["code"] == "NOT_FOUND"
    assert exc.value.payload["suggestions"]
    assert "SECRET" not in json.dumps(exc.value.envelope())


def test_pixabay_errors_never_echo_api_key(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake(url: str, **kwargs: Any) -> tuple[int, dict[str, str], bytes, str]:
        seen.append(url)
        return 403, {}, b"", url

    monkeypatch.setattr(pixabay, "safe_fetch", fake)
    with pytest.raises(DomainError) as exc:
        pixabay.search(settings, SearchRequest(query="x", media_type="image"), "SECRET123")
    assert seen and "SECRET123" in seen[0]  # the provider must send it in the query
    envelope = json.dumps(exc.value.envelope())
    assert "SECRET123" not in envelope
    assert "key=SECRET123" not in envelope


def test_pixabay_rate_limit_is_structured(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pixabay, "safe_fetch", lambda url, **kw: (429, {"retry-after": "11"}, b"", url)
    )
    result = pixabay.search(settings, SearchRequest(query="x", media_type="image"), "SECRET")
    assert result.rate_limit["limited"] is True
    assert result.rate_limit["retry_after_sec"] == 11
    assert result.candidates == []


# ---------------------------------------------------------------------------
# Service ranking, caching, pagination, policy
# ---------------------------------------------------------------------------


def _service_result(candidates: list[AssetCandidate], page: int = 1) -> SearchResult:
    return SearchResult(
        provider="pexels",
        query="ocean waves mountain",
        candidates=candidates,
        page=page,
        per_page=12,
        total_results=len(candidates),
    )


def test_service_ranking_is_deterministic_and_cache_hits(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}
    candidates = [
        _candidate("20", title="mountain lake", tags=["mountain"]),
        _candidate("10", title="ocean waves", tags=["ocean", "waves"]),
        _candidate("30", title="ocean sunset", tags=["ocean"]),
    ]

    def fake_search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
        calls["n"] += 1
        assert key == "SECRET"
        return _service_result(candidates)

    monkeypatch.setattr(pexels, "search", fake_search)
    secrets = FakeSecrets({"pexels": "SECRET"})
    request = SearchRequest(
        query="ocean waves mountain", media_type="video", provider="pexels", limit=3
    )
    first = service.search(settings, request, secrets)
    assert calls["n"] == 1
    assert [c["provider_asset_id"] for c in first["candidates"]][0] == "10"
    assert first["cached"] is False
    for candidate in first["candidates"]:
        signals = candidate["ranking_signals"]
        assert isinstance(signals["score"], (int, float))
        assert {"token_overlap", "orientation_match", "resolution", "duration", "media_type", "license"} <= set(signals)

    second = service.search(settings, request, secrets)
    assert calls["n"] == 1
    assert second["cached"] is True
    assert first["candidates"][0]["provider_asset_id"] == second["candidates"][0]["provider_asset_id"]

    assert "SECRET" not in json.dumps(first)
    cache_files = list((settings.shared_cache_dir / "providers").glob("*.json"))
    assert cache_files
    for entry in cache_files:
        assert "SECRET" not in entry.read_text(encoding="utf-8")


def test_service_dedupes_and_preserves_pagination(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    duplicate = _candidate("77", title="ocean", tags=["ocean"])
    result = _service_result([duplicate, duplicate], page=2)

    def fake_search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
        return result

    monkeypatch.setattr(pexels, "search", fake_search)
    request = SearchRequest(
        query="ocean", media_type="video", provider="pexels", page=2, limit=5
    )
    out = service.search(settings, request, FakeSecrets({"pexels": "SECRET"}))
    assert out["page"] == 2
    assert len(out["candidates"]) == 1
    assert out["candidates"][0]["provider_asset_id"] == "77"


def test_service_missing_key_is_policy_error(settings: Settings) -> None:
    with pytest.raises(DomainError) as exc:
        service.search(
            settings,
            SearchRequest(query="x", media_type="video", provider="pexels"),
            FakeSecrets({}),
        )
    assert exc.value.payload["code"] == "POLICY"
    assert "not configured" in exc.value.payload["message"]


def test_service_does_not_cache_rate_limited_searches(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}

    def fake_search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
        calls["n"] += 1
        return SearchResult(
            provider="pexels",
            query=request.query,
            candidates=[],
            rate_limit={"limited": True, "status": 429, "retry_after_sec": 3},
            warnings=["rate limit"],
        )

    monkeypatch.setattr(pexels, "search", fake_search)
    request = SearchRequest(query="x", media_type="video", provider="pexels")
    secrets = FakeSecrets({"pexels": "SECRET"})
    one = service.search(settings, request, secrets)
    two = service.search(settings, request, secrets)
    assert calls["n"] == 2
    assert one["cached"] is False and two["cached"] is False
    assert one["rate_limit"]["retry_after_sec"] == 3


def test_service_approve_policy() -> None:
    allowed = _candidate("1", title="a", status="ALLOWED")
    review = _candidate("2", title="b", status="REVIEW_REQUIRED")
    denied = _candidate("3", title="c", status="DENIED")
    unknown = _candidate("4", title="d", status="UNKNOWN")

    assert service.approve(allowed, LicensePolicy())["approved"] is True
    assert service.approve(review, LicensePolicy())["approved"] is False
    assert service.approve(review, LicensePolicy(allow_review_required=True))["approved"] is True
    assert (
        service.approve(review, {"allowed_statuses": ["REVIEW_REQUIRED"]})["approved"]
        is False
    )
    assert service.approve(denied, LicensePolicy(allow_review_required=True))["approved"] is False
    assert service.approve(unknown, LicensePolicy())["approved"] is False
    assert service.approve(allowed, {"allowed_statuses": ["ALLOWED"]})["reason"] == "license_allowed"
    # A wider allowed_statuses set must not turn a hard stop into approval.
    assert service.approve(denied, {"allowed_statuses": ["DENIED"]})["approved"] is False
    assert service.approve(unknown, {"allowed_statuses": ["UNKNOWN"]})["approved"] is False


# ---------------------------------------------------------------------------
# Cache mechanics
# ---------------------------------------------------------------------------


def test_provider_cache_ttl_eviction_stats_and_clear(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(cache_mod, "_now", lambda: clock["now"])
    cache = ProviderCache(settings, ttl_sec=10, max_entries=2)
    key1 = cache_key("pexels", "a", {"page": 1})
    key2 = cache_key("pexels", "b", {"page": 1})
    key3 = cache_key("pexels", "c", {"page": 1})

    cache.put(key1, {"value": 1})
    assert cache.get(key1) == {"value": 1}
    clock["now"] = 1005.0
    assert cache.get(key1) == {"value": 1}
    clock["now"] = 1020.0
    assert cache.get(key1) is None

    clock["now"] = 2000.0
    cache.put(key1, {"value": 1})
    cache.put(key2, {"value": 2})
    cache.put(key3, {"value": 3})
    stats = cache.stats()
    assert stats["entries"] <= 2
    assert stats["max_entries"] == 2
    assert stats["bytes"] > 0
    assert cache.clear() >= 1
    assert cache.stats()["entries"] == 0
