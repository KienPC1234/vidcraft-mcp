"""Offline contract tests for the reference-only YouTube provider.

Every network path is monkeypatched through ``youtube.safe_fetch``.  No live
YouTube Data API verification is claimed.
"""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from vidcraft.domain.errors import DomainError, err
from vidcraft.providers import youtube
from vidcraft.providers.contracts import SearchRequest
from vidcraft.settings import Settings

VID1 = "dQw4w9WgXcQ"
VID2 = "abcDEF123_-"
PRIV_ID = "privVideo01"
EMBED_FALSE_ID = "embedFalse1"
TOO_LONG_ID = "tooLongVid1"
UNKNOWN_DUR_ID = "unknownDur1"
MISSING_ID = "missingVid1"
RESOLVE_ID = "resolvedId1"
PRIV_RESOLVE_ID = "privateResl"
KEY = "SECRET-KEY-123"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return Settings(data_dir=workspace, allowed_roots=(tmp_path.resolve(),))


def _search_item(
    vid: str,
    title: str = "Video title",
    *,
    channel_id: str = "UC123",
    channel_title: str = "Channel Name",
    description: str = "Description",
) -> dict[str, Any]:
    return {
        "kind": "youtube#searchResult",
        "id": {"kind": "youtube#video", "videoId": vid},
        "snippet": {
            "title": title,
            "channelId": channel_id,
            "channelTitle": channel_title,
            "publishedAt": "2024-01-02T03:04:05Z",
            "description": description,
            "liveBroadcastContent": "none",
        },
    }


def _video_item(
    vid: str,
    *,
    title: str = "Video title",
    channel_title: str = "Channel Name",
    description: str = "Description",
    duration: str = "PT1M30S",
    definition: str = "hd",
    privacy: str = "public",
    embeddable: bool | str | None = True,
    licensed_content: bool | None = True,
    region_restriction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    content_details: dict[str, Any] = {
        "duration": duration,
        "definition": definition,
        "licensedContent": licensed_content,
    }
    if region_restriction is not None:
        content_details["regionRestriction"] = region_restriction
    status: dict[str, Any] = {"privacyStatus": privacy}
    if embeddable is not None:
        status["embeddable"] = embeddable
    return {
        "kind": "youtube#video",
        "id": vid,
        "snippet": {
            "title": title,
            "channelId": "UC123",
            "channelTitle": channel_title,
            "publishedAt": "2024-01-02T03:04:05Z",
            "description": description,
            "liveBroadcastContent": "none",
        },
        "contentDetails": content_details,
        "status": status,
    }


def _install_fetcher(
    monkeypatch: pytest.MonkeyPatch,
    *,
    search: Any = None,
    videos: Any = None,
    calls: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    recorded = calls if calls is not None else []

    def to_response(spec: Any) -> tuple[int, dict[str, str], bytes]:
        if isinstance(spec, tuple):
            status, headers, body = spec
        else:
            status, headers, body = 200, {"content-type": "application/json"}, spec
        if isinstance(body, bytes):
            raw = body
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = json.dumps(body if body is not None else {}).encode("utf-8")
        return int(status), dict(headers or {}), raw

    def fake(url: str, **kwargs: Any) -> tuple[int, dict[str, str], bytes, str]:
        recorded.append({"url": url, "kwargs": kwargs})
        path = urllib.parse.urlsplit(url).path
        if path.endswith("/youtube/v3/search"):
            current = search
        elif path.endswith("/youtube/v3/videos"):
            current = videos
        else:
            raise AssertionError(f"unexpected YouTube URL path: {path}")
        status, headers, body = to_response(current)
        return status, headers, body, url

    monkeypatch.setattr(youtube, "safe_fetch", fake)
    return recorded


def _params(call: dict[str, Any]) -> dict[str, list[str]]:
    query = urllib.parse.urlsplit(call["url"]).query
    return urllib.parse.parse_qs(query, keep_blank_values=True)


def _one(params: dict[str, list[str]], name: str) -> str:
    return params.get(name, [""])[0]


def _assert_google_fetch_boundary(calls: list[dict[str, Any]]) -> None:
    assert calls
    for call in calls:
        parsed = urllib.parse.urlsplit(call["url"])
        assert parsed.scheme == "https"
        assert parsed.hostname == "www.googleapis.com"
        kwargs = call["kwargs"]
        assert set(kwargs["allowed_hosts"]) == set(youtube.API_HOSTS)
        assert kwargs["allowed_hosts"] == youtube.API_HOSTS
        assert kwargs["headers"]["Accept"] == "application/json"
        assert kwargs["max_bytes"] == youtube.MAX_API_BYTES
        assert kwargs["timeout"] > 0
        lowered = call["url"].lower()
        for forbidden in (
            "i.ytimg.com",
            "ytimg.com",
            "youtube.com",
            "googlevideo.com",
        ):
            assert forbidden not in lowered


# ---------------------------------------------------------------------------
# Search normalization
# ---------------------------------------------------------------------------


def test_search_normalizes_candidates_reference_only(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    long_description = "d" * 900
    long_title = "T" * 260
    search_payload = {
        "nextPageToken": "TOKEN-2",
        "pageInfo": {"totalResults": 42, "resultsPerPage": 2},
        "items": [
            _search_item(
                VID1,
                long_title,
                channel_title="Ocean Channel",
                description=long_description,
            ),
            _search_item(VID2, "Second Video", channel_title="Other Channel"),
        ],
    }
    videos_payload = {
        "items": [
            _video_item(
                VID2,
                title="Second Video",
                channel_title="Other Channel",
                duration="PT1H2M3S",
                definition="standard",
                embeddable=False,
                licensed_content=False,
            ),
            _video_item(
                VID1,
                title=long_title,
                channel_title="Ocean Channel",
                description=long_description,
                duration="PT1M30S",
                definition="hd",
                embeddable=True,
                licensed_content=True,
                region_restriction={"blocked": ["US", "CA"]},
            ),
        ]
    }
    calls = _install_fetcher(
        monkeypatch, search=search_payload, videos=videos_payload
    )

    request = SearchRequest(query="ocean waves", limit=12)
    result = youtube.search(settings, request, KEY)

    assert result.provider == "youtube"
    assert result.query == "ocean waves"
    assert result.page == 1
    assert result.per_page == 12
    assert result.total_results == 42
    assert result.rate_limit == {"limited": False}
    assert result.cached is False
    assert result.reference_only is True
    assert result.queries_used == ["ocean waves"]
    assert result.next_page_token == "TOKEN-2"
    assert result.warnings == []
    assert [c.provider_asset_id for c in result.candidates] == [VID1, VID2]

    first = result.candidates[0]
    assert first.provider == "youtube"
    assert first.provider_asset_id == VID1
    assert first.title == long_title[:200]
    assert len(first.title) == 200
    assert first.media_type == "video"
    assert first.creator == "Ocean Channel"
    assert first.page_url == f"https://www.youtube.com/watch?v={VID1}"
    assert first.preview_url == ""
    assert first.thumbnail_url == ""
    assert first.width == 0
    assert first.height == 0
    assert first.duration_sec == 90.0
    assert first.license_id == "youtube-reference"
    assert first.license_url == "https://www.youtube.com/t/terms"
    assert first.license_status == "UNKNOWN"
    assert first.license_status != "ALLOWED"
    assert first.attribution_required is False
    assert first.attribution_text == ""
    assert first.acquisition_eligible is False
    assert first.reference_only is True
    assert first.download_options == []

    metadata = first.source_metadata
    assert metadata["source"] == "youtube"
    assert metadata["channel_id"] == "UC123"
    assert metadata["channel_title"] == "Ocean Channel"
    assert metadata["published_at"] == "2024-01-02T03:04:05Z"
    assert metadata["duration_iso8601"] == "PT1M30S"
    assert metadata["definition"] == "hd"
    assert metadata["embeddable"] is True
    assert metadata["privacy_status"] == "public"
    assert metadata["live_broadcast_content"] == "none"
    assert metadata["licensed_content"] is True
    assert metadata["region_restriction"] == {"blocked": ["US", "CA"]}
    assert metadata["matched_query"] == "ocean waves"
    assert len(metadata["description"]) == 500
    assert metadata["description"] == "d" * 500
    assert "items" not in metadata
    assert "raw" not in metadata

    second = result.candidates[1]
    assert second.duration_sec == 3723.0
    assert second.source_metadata["embeddable"] is False
    assert second.source_metadata["licensed_content"] is False
    assert second.source_metadata["definition"] == "standard"

    dumped = json.dumps([c.model_dump() for c in result.candidates])
    assert KEY not in dumped
    assert "i.ytimg.com" not in dumped
    assert "ytimg.com" not in dumped
    assert "googlevideo.com" not in dumped

    assert len(calls) == 2
    _assert_google_fetch_boundary(calls)
    search_params = _params(calls[0])
    assert _one(search_params, "part") == "snippet"
    assert _one(search_params, "type") == "video"
    assert _one(search_params, "q") == "ocean waves"
    assert _one(search_params, "maxResults") == "12"
    assert _one(search_params, "key") == KEY
    assert _one(search_params, "safeSearch") == "strict"
    assert _one(search_params, "order") == "relevance"
    assert "videoDuration" not in search_params
    videos_params = _params(calls[1])
    assert _one(videos_params, "part") == "snippet,contentDetails,status"
    assert _one(videos_params, "id") == f"{VID1},{VID2}"
    assert _one(videos_params, "key") == KEY
    assert youtube.DOWNLOAD_HOSTS == frozenset()


# ---------------------------------------------------------------------------
# Filter mapping, aliases, pagination, warnings
# ---------------------------------------------------------------------------


def test_filter_query_params_and_pagination(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    search_payload = {
        "nextPageToken": "NEXT-PAGE",
        "pageInfo": {"totalResults": 0},
        "items": [],
    }
    calls = _install_fetcher(monkeypatch, search=search_payload)
    filters = {
        "page_token": "PAGE-TOKEN-1",
        "channel_id": "UC_CHANNEL",
        "region": "US",
        "language": "en",
        "definition": "high",
        "embeddable_only": True,
        "license": "creativeCommon",
        "safe_search": "moderate",
        "order": "viewCount",
        "youtube_published_after": "2024-01-01T00:00:00Z",
        "youtube_published_before": "2024-12-31T23:59:59Z",
    }
    request = SearchRequest(
        query="city timelapse", limit=7, page=2, filters=filters
    )
    result = youtube.search(settings, request, KEY)

    assert len(calls) == 1  # no search ids -> no videos.list enrichment
    _assert_google_fetch_boundary(calls)
    params = _params(calls[0])
    assert _one(params, "part") == "snippet"
    assert _one(params, "type") == "video"
    assert _one(params, "q") == "city timelapse"
    assert _one(params, "maxResults") == "7"
    assert _one(params, "key") == KEY
    assert _one(params, "pageToken") == "PAGE-TOKEN-1"
    assert _one(params, "channelId") == "UC_CHANNEL"
    assert _one(params, "regionCode") == "US"
    assert _one(params, "relevanceLanguage") == "en"
    assert _one(params, "videoDefinition") == "high"
    assert _one(params, "videoEmbeddable") == "true"
    assert _one(params, "videoLicense") == "creativeCommon"
    assert _one(params, "safeSearch") == "moderate"
    assert _one(params, "order") == "viewCount"
    assert _one(params, "publishedAfter") == "2024-01-01T00:00:00Z"
    assert _one(params, "publishedBefore") == "2024-12-31T23:59:59Z"

    assert result.page == 2
    assert result.per_page == 7
    assert result.total_results == 0
    assert result.next_page_token == "NEXT-PAGE"
    assert result.candidates == []
    assert result.warnings
    assert any("no matching" in w.lower() for w in result.warnings)


def test_youtube_prefixed_filter_aliases_and_ignored_definition(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    calls = _install_fetcher(monkeypatch, search={"items": []})
    filters = {
        "youtube_channel_id": "UC_YT",
        "youtube_region": "GB",
        "youtube_language": "fr",
        "youtube_definition": "4k",
        "youtube_embeddable_only": "true",
        "youtube_license": "creativeCommon",
        "youtube_safe_search": "none",
        "order": "date",
        "page_token": "T",
    }
    youtube.search(
        settings,
        SearchRequest(query="q", limit=3, page=2, filters=filters),
        KEY,
    )
    params = _params(calls[0])
    assert _one(params, "channelId") == "UC_YT"
    assert _one(params, "regionCode") == "GB"
    assert _one(params, "relevanceLanguage") == "fr"
    assert "videoDefinition" not in params
    assert _one(params, "videoEmbeddable") == "true"
    assert _one(params, "videoLicense") == "creativeCommon"
    assert _one(params, "safeSearch") == "none"
    assert _one(params, "order") == "date"
    assert _one(params, "pageToken") == "T"


def test_page_gt_one_requires_page_token(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    calls = _install_fetcher(monkeypatch, search={"items": []})
    with pytest.raises(DomainError) as exc:
        youtube.search(settings, SearchRequest(query="x", page=2), KEY)
    assert exc.value.payload["code"] == "SCHEMA"
    assert "page_token" in exc.value.payload["message"]
    assert calls == []


@pytest.mark.parametrize(
    "filters",
    [
        {"safe_search": "off"},
        {"order": "popular"},
    ],
)
def test_invalid_safe_search_or_order_is_schema_error(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    filters: dict[str, Any],
) -> None:
    calls = _install_fetcher(monkeypatch, search={"items": []})
    with pytest.raises(DomainError) as exc:
        youtube.search(
            settings, SearchRequest(query="x", filters=filters), KEY
        )
    assert exc.value.payload["code"] == "SCHEMA"
    assert calls == []


@pytest.mark.parametrize(
    ("min_sec", "max_sec", "expected"),
    [
        (0, 60, "short"),
        (0, 240, "short"),
        (300, 900, "medium"),
        (1500, 0, "long"),
        (1200, 1200, "long"),
        (0, 0, None),
        (0, 1200, None),
        (600, 1800, None),
        (240, 0, None),
    ],
)
def test_video_duration_param_derivation(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    min_sec: float,
    max_sec: float,
    expected: str | None,
) -> None:
    calls = _install_fetcher(monkeypatch, search={"items": []})
    youtube.search(
        settings,
        SearchRequest(
            query="x",
            min_duration_sec=min_sec,
            max_duration_sec=max_sec,
        ),
        KEY,
    )
    params = _params(calls[0])
    assert params.get("videoDuration", [None])[0] == expected


# ---------------------------------------------------------------------------
# videos.list enrichment and post-filtering
# ---------------------------------------------------------------------------


def test_enrichment_skips_private_unembeddable_unavailable_and_duration(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    search_payload = {
        "pageInfo": {"totalResults": 6},
        "items": [
            _search_item(VID1, "Keep me"),
            _search_item(PRIV_ID, "Private"),
            _search_item(EMBED_FALSE_ID, "No embed"),
            _search_item(TOO_LONG_ID, "Too long"),
            _search_item(UNKNOWN_DUR_ID, "Unknown"),
            _search_item(MISSING_ID, "Missing"),
        ],
    }
    videos_payload = {
        "items": [
            _video_item(
                VID1,
                title="Keep me",
                duration="PT1M30S",
                privacy="public",
                embeddable=True,
            ),
            _video_item(
                PRIV_ID,
                title="Private",
                duration="PT30S",
                privacy="private",
                embeddable=True,
            ),
            _video_item(
                EMBED_FALSE_ID,
                title="No embed",
                duration="PT45S",
                privacy="public",
                embeddable=False,
            ),
            _video_item(
                TOO_LONG_ID,
                title="Too long",
                duration="PT10M",
                privacy="public",
                embeddable=True,
            ),
            _video_item(
                UNKNOWN_DUR_ID,
                title="Unknown",
                duration="P0D",
                privacy="public",
                embeddable=True,
            ),
        ]
    }
    calls = _install_fetcher(
        monkeypatch, search=search_payload, videos=videos_payload
    )
    filters = {"embeddable_only": True}
    result = youtube.search(
        settings,
        SearchRequest(
            query="reference",
            limit=10,
            filters=filters,
            min_duration_sec=30,
            max_duration_sec=120,
        ),
        KEY,
    )

    assert [c.provider_asset_id for c in result.candidates] == [VID1]
    assert len(calls) == 2
    assert _one(_params(calls[0]), "videoDuration") == "short"
    warnings = " ".join(result.warnings)
    assert "Excluded 1 non-public YouTube video(s)" in warnings
    assert "Excluded 1 unavailable or deleted YouTube video(s)" in warnings
    assert "Excluded 1 YouTube video(s) that do not allow embedding" in warnings
    assert "unknown duration" in warnings
    assert "Excluded 1 candidate(s) with unknown duration" in warnings
    assert result.total_results == 6


def test_unknown_duration_is_kept_without_duration_range(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    search_payload = {
        "items": [_search_item(UNKNOWN_DUR_ID, "Fallback Title")]
    }
    # Enriched snippet intentionally omits title to exercise fallback.
    videos_payload = {
        "items": [
            {
                "id": UNKNOWN_DUR_ID,
                "snippet": {"channelTitle": "Enriched Channel"},
                "contentDetails": {"duration": "not-a-duration"},
                "status": {"privacyStatus": "public", "embeddable": True},
            }
        ]
    }
    _install_fetcher(monkeypatch, search=search_payload, videos=videos_payload)
    result = youtube.search(
        settings, SearchRequest(query="fallback", limit=5), KEY
    )
    assert [c.provider_asset_id for c in result.candidates] == [UNKNOWN_DUR_ID]
    candidate = result.candidates[0]
    assert candidate.duration_sec == 0.0
    assert candidate.title == "Fallback Title"
    assert candidate.creator == "Enriched Channel"
    assert candidate.source_metadata["duration_iso8601"] == "not-a-duration"
    assert not any("unknown duration" in w.lower() for w in result.warnings)


# ---------------------------------------------------------------------------
# Auth and error mapping
# ---------------------------------------------------------------------------


def test_empty_key_is_not_configured_without_network(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    calls = _install_fetcher(monkeypatch, search={"items": []})
    with pytest.raises(DomainError) as exc:
        youtube.search(settings, SearchRequest(query="x"), "   ")
    payload = exc.value.payload
    assert payload["code"] == "PROVIDER_NOT_CONFIGURED"
    assert "YouTube API key is not configured" in payload["message"]
    assert calls == []

    with pytest.raises(DomainError) as resolve_exc:
        youtube.resolve(settings, VID1, "")
    assert resolve_exc.value.payload["code"] == "PROVIDER_NOT_CONFIGURED"
    assert calls == []


@pytest.mark.parametrize(
    ("status", "headers", "body", "expected"),
    [
        (
            401,
            {},
            {
                "error": {
                    "message": f"bad key {KEY}",
                    "status": "UNAUTHENTICATED",
                    "errors": [{"reason": "keyInvalid", "message": KEY}],
                }
            },
            "PROVIDER_NOT_CONFIGURED",
        ),
        (
            403,
            {},
            {
                "error": {
                    "message": f"bad key {KEY}",
                    "status": "PERMISSION_DENIED",
                    "errors": [{"reason": "keyInvalid", "message": KEY}],
                }
            },
            "PROVIDER_NOT_CONFIGURED",
        ),
        (
            403,
            {},
            {
                "error": {
                    "status": "RESOURCE_EXHAUSTED",
                    "errors": [{"reason": "quotaExceeded"}],
                }
            },
            "QUOTA_EXCEEDED",
        ),
        (
            403,
            {},
            {
                "error": {
                    "status": "RESOURCE_EXHAUSTED",
                    "errors": [{"reason": "dailyLimitExceeded"}],
                }
            },
            "QUOTA_EXCEEDED",
        ),
        (
            403,
            {},
            {
                "error": {
                    "status": "RESOURCE_EXHAUSTED",
                    "errors": [{"reason": "rateLimitExceeded"}],
                }
            },
            "RATE_LIMITED",
        ),
        (
            403,
            {},
            {
                "error": {
                    "status": "RESOURCE_EXHAUSTED",
                    "errors": [
                        {"reason": "userRateLimitExceeded", "message": KEY}
                    ],
                }
            },
            "RATE_LIMITED",
        ),
        (
            429,
            {"retry-after": "17"},
            {
                "error": {
                    "status": "RESOURCE_EXHAUSTED",
                    "errors": [{"reason": "rateLimitExceeded"}],
                }
            },
            "RATE_LIMITED",
        ),
        (
            404,
            {},
            {"error": {"status": "NOT_FOUND", "errors": [{"reason": "notFound"}]}},
            "NOT_FOUND",
        ),
        (
            500,
            {},
            {"error": {"message": f"backend error for {KEY}"}},
            "PROVIDER_UNAVAILABLE",
        ),
        (
            400,
            {},
            f"plain text body with {KEY}",
            "PROVIDER_UNAVAILABLE",
        ),
    ],
)
def test_error_mapping_never_leaks_key(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    status: int,
    headers: dict[str, str],
    body: Any,
    expected: str,
) -> None:
    calls = _install_fetcher(monkeypatch, search=(status, headers, body))
    with pytest.raises(DomainError) as exc:
        youtube.search(settings, SearchRequest(query="x", limit=5), KEY)
    payload = exc.value.payload
    assert payload["code"] == expected
    assert KEY not in str(payload)
    assert KEY not in json.dumps(exc.value.envelope())
    assert len(calls) == 1
    _assert_google_fetch_boundary(calls)
    if status == 429:
        assert payload["details"]["retry_after_sec"] == 17
        assert payload["details"]["limited"] is True


def test_videos_list_error_mapping(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    search_payload = {"items": [_search_item(VID1)]}
    videos_error = (
        403,
        {},
        {
            "error": {
                "status": "RESOURCE_EXHAUSTED",
                "errors": [{"reason": "quotaExceeded"}],
            }
        },
    )
    _install_fetcher(
        monkeypatch, search=search_payload, videos=videos_error
    )
    with pytest.raises(DomainError) as exc:
        youtube.search(settings, SearchRequest(query="x"), KEY)
    assert exc.value.payload["code"] == "QUOTA_EXCEEDED"
    assert KEY not in str(exc.value.payload)


def test_safe_fetch_domain_error_maps_to_unavailable_without_key(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    def fake(url: str, **kwargs: Any) -> tuple[int, dict[str, str], bytes, str]:
        raise err("MEDIA", f"network timeout while contacting API with {KEY}")

    monkeypatch.setattr(youtube, "safe_fetch", fake)
    with pytest.raises(DomainError) as exc:
        youtube.search(settings, SearchRequest(query="x"), KEY)
    payload = exc.value.payload
    assert payload["code"] == "PROVIDER_UNAVAILABLE"
    assert KEY not in str(payload)
    assert KEY not in json.dumps(exc.value.envelope())
    assert "network timeout" in payload["message"]


# ---------------------------------------------------------------------------
# Resolve
# ---------------------------------------------------------------------------


def test_resolve_returns_reference_candidate(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    videos_payload = {
        "items": [
            _video_item(
                RESOLVE_ID,
                title="Resolved Title",
                channel_title="Resolved Channel",
                duration="PT2M5S",
                privacy="public",
                embeddable=True,
                region_restriction={"allowed": ["US"]},
            )
        ]
    }
    calls = _install_fetcher(monkeypatch, videos=videos_payload)
    candidate = youtube.resolve(settings, RESOLVE_ID, KEY)

    assert candidate.provider == "youtube"
    assert candidate.provider_asset_id == RESOLVE_ID
    assert candidate.title == "Resolved Title"
    assert candidate.creator == "Resolved Channel"
    assert candidate.media_type == "video"
    assert candidate.duration_sec == 125.0
    assert candidate.page_url == f"https://www.youtube.com/watch?v={RESOLVE_ID}"
    assert candidate.preview_url == ""
    assert candidate.thumbnail_url == ""
    assert candidate.license_id == "youtube-reference"
    assert candidate.license_url == "https://www.youtube.com/t/terms"
    assert candidate.license_status == "UNKNOWN"
    assert candidate.license_status != "ALLOWED"
    assert candidate.acquisition_eligible is False
    assert candidate.reference_only is True
    assert candidate.download_options == []
    assert candidate.source_metadata["source"] == "youtube"
    assert candidate.source_metadata["region_restriction"] == {"allowed": ["US"]}
    assert KEY not in json.dumps(candidate.model_dump())

    assert len(calls) == 1
    _assert_google_fetch_boundary(calls)
    params = _params(calls[0])
    assert _one(params, "part") == "snippet,contentDetails,status"
    assert _one(params, "id") == RESOLVE_ID
    assert _one(params, "key") == KEY


def test_resolve_missing_raises_not_found(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    _install_fetcher(monkeypatch, videos={"items": []})
    with pytest.raises(DomainError) as exc:
        youtube.resolve(settings, MISSING_ID, KEY)
    assert exc.value.payload["code"] == "NOT_FOUND"
    assert exc.value.payload["location"]["provider_asset_id"] == MISSING_ID

    private_payload = {
        "items": [_video_item(PRIV_RESOLVE_ID, privacy="private")]
    }
    _install_fetcher(monkeypatch, videos=private_payload)
    with pytest.raises(DomainError) as private_exc:
        youtube.resolve(settings, PRIV_RESOLVE_ID, KEY)
    assert private_exc.value.payload["code"] == "NOT_FOUND"


def test_resolve_validates_id_before_network(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    calls = _install_fetcher(monkeypatch, videos={"items": []})
    with pytest.raises(DomainError) as exc:
        youtube.resolve(settings, "too-short", KEY)
    assert exc.value.payload["code"] == "SCHEMA"
    assert calls == []

    with pytest.raises(DomainError) as malformed:
        youtube.resolve(settings, "dQw4w9WgXcQ!", KEY)
    assert malformed.value.payload["code"] == "SCHEMA"
    assert calls == []


def test_resolve_uses_same_error_mapping(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    _install_fetcher(
        monkeypatch,
        videos=(
            403,
            {},
            {
                "error": {
                    "status": "PERMISSION_DENIED",
                    "errors": [{"reason": "keyInvalid"}],
                    "message": f"rejected {KEY}",
                }
            },
        ),
    )
    with pytest.raises(DomainError) as exc:
        youtube.resolve(settings, RESOLVE_ID, KEY)
    assert exc.value.payload["code"] == "PROVIDER_NOT_CONFIGURED"
    assert KEY not in str(exc.value.payload)


def test_http_400_key_invalid_maps_to_not_configured(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    _install_fetcher(
        monkeypatch,
        search=(
            400,
            {},
            {
                "error": {
                    "status": "INVALID_ARGUMENT",
                    "errors": [{"reason": "keyInvalid"}],
                    "message": f"API key {KEY} not valid",
                }
            },
        ),
    )
    with pytest.raises(DomainError) as exc:
        youtube.search(
            settings, SearchRequest(query="ocean", media_type="video"), KEY
        )
    assert exc.value.payload["code"] == "PROVIDER_NOT_CONFIGURED"
    assert KEY not in str(exc.value.payload)
