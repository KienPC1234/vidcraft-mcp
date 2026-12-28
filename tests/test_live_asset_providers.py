"""Opt-in live provider smoke tests (never run in standard CI).

Enable with ``VIDCRAFT_LIVE_ASSET_TESTS=1``.  These tests perform small official
API metadata requests only; they never print credentials and never download
large media.  Mocked automated tests remain the default verification.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from vidcraft.config.secrets import SecretsStore
from vidcraft.providers import nasa, youtube
from vidcraft.providers.contracts import SearchRequest
from vidcraft.settings import Settings

pytestmark = pytest.mark.skipif(
    os.environ.get("VIDCRAFT_LIVE_ASSET_TESTS", "").strip() != "1",
    reason="set VIDCRAFT_LIVE_ASSET_TESTS=1 for opt-in live provider smoke tests",
)


def _settings(tmp_path: Path) -> Settings:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def test_live_nasa_search_and_resolve_metadata(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    result = nasa.search(settings, SearchRequest(
        query="Mars rover", media_type="image", limit=3), "")
    assert result.provider == "nasa"
    assert result.candidates, "NASA API returned no Mars image candidates"
    candidate = result.candidates[0]
    assert candidate.provider_asset_id
    assert candidate.page_url.startswith("https://images.nasa.gov/details/")
    assert candidate.license_status in {"REVIEW_REQUIRED", "ALLOWED"}
    resolved = nasa.resolve(settings, candidate.provider_asset_id, "")
    assert resolved.provider_asset_id == candidate.provider_asset_id
    assert resolved.download_options
    for option in resolved.download_options:
        assert option["url"].startswith("https://images-assets.nasa.gov/")


def test_live_youtube_reference_search_only_if_configured(tmp_path: Path) -> None:
    key = SecretsStore().get(youtube.PROVIDER)
    if not key:
        pytest.skip("YouTube API key is not configured in the local credential store")
    settings = _settings(tmp_path)
    result = youtube.search(settings, SearchRequest(
        query="EUV lithography semiconductor", media_type="video", limit=3), key)
    assert result.provider == youtube.PROVIDER
    assert result.reference_only is True
    for candidate in result.candidates:
        assert candidate.reference_only is True
        assert candidate.acquisition_eligible is False
        assert candidate.download_options == []
        assert key not in repr(candidate.model_dump())
