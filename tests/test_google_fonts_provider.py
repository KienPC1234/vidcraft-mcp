"""Google Fonts discovery and ingestion share the licensed provider path."""
from hashlib import sha256

from vidcraft.app import assets
from vidcraft.app.projects import create_project
from vidcraft.mcp.contracts import AssetProviderIn
from vidcraft.mcp.tools.asset_provider import asset_provider_impl
from vidcraft.providers import google_fonts, service
from vidcraft.settings import Settings


def test_catalog_and_search(tmp_path, monkeypatch):
    class Secrets:
        def get(self, name):
            assert name in {"pexels", "pixabay"}
            return "fixture-secret" if name == "pixabay" else " "

    monkeypatch.setattr(service, "SecretsStore", Secrets)
    settings = Settings(data_dir=tmp_path)
    catalog = asset_provider_impl(settings, AssetProviderIn(action="catalog"))
    providers = {item["provider"]: item for item in catalog["data"]["providers"]}
    assert providers["google_fonts"]["media_types"] == ["font"]
    assert providers["google_fonts"]["configured"]
    assert not providers["google_fonts"]["needs_api_key"]
    assert providers["pixabay"]["configured"]
    assert not providers["pexels"]["configured"]
    assert "fixture-secret" not in str(catalog)

    def browse(query, page=1):
        return asset_provider_impl(settings, AssetProviderIn(
            action="search", provider="google_fonts", asset_role="font",
            query=query, limit=1, page=page))["data"]

    result = browse("vietnamese")
    assert result["total_results"] > 1
    assert result["candidates"][0]["provider_asset_id"] != browse("vietnamese", 2)["candidates"][0]["provider_asset_id"]
    assert browse("arabic")["candidates"][0]["provider_asset_id"] == "noto-sans-arabic"
    font = browse("Be Vietnam Pro")["candidates"][0]
    assert font["license_id"] == "OFL-1.1"
    assert font["source_metadata"]["revision"] in font["download_options"][0]["url"]
    assert font["creator"] and font["download_options"][0]["sha256"]
    bad = asset_provider_impl(settings, AssetProviderIn(
        action="resolve", provider="google_fonts", provider_asset_id="https://example.com/font.ttf"))
    assert not bad["ok"] and bad["error"]["code"] == "SCHEMA"


def test_google_font_ingest_keeps_verified_provenance_and_notice(tmp_path, monkeypatch):
    from PIL import ImageFont

    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path,))
    project = create_project(settings, "Google Fonts")
    revision, fonts = google_fonts._catalog()
    font = fonts["be-vietnam-pro"]
    payload = b"\x00\x01\x00\x00" + b"fixture font bytes" * 3
    monkeypatch.setitem(fonts, font.id, font.model_copy(update={
        "bytes": len(payload), "sha256": sha256(payload).hexdigest()}))
    req = AssetProviderIn(action="acquire", project_id=project.project_id,
                          provider="google_fonts", provider_asset_id=font.id,
                          intended_use="commercial")
    transfers = []

    def download(url, **kwargs):
        assert revision in url and url.endswith(font.file)
        assert kwargs["allowed_hosts"] == {"raw.githubusercontent.com"}
        transfers.append(url)
        body = payload if len(transfers) > 1 else payload[:-1] + b"!"
        return 200, {"content-type": "application/octet-stream"}, body, url

    class Font:
        def getname(self):
            return font.family, "Regular"

    monkeypatch.setattr(service, "safe_fetch", download)
    monkeypatch.setattr(ImageFont, "truetype", lambda *args, **kwargs: Font())
    refused = asset_provider_impl(settings, req)
    assert not refused["ok"] and "checksum" in refused["error"]["message"]
    assert not assets.get_assets_manifest(settings, project.project_id)

    acquired = asset_provider_impl(settings, req)
    assert acquired["ok"], acquired
    record = acquired["data"]
    assert record["source_metadata"]["revision"] == revision
    info = assets.get_assets_manifest(settings, project.project_id)[record["asset_id"]]
    assert info["font_family"] == "Be Vietnam Pro"
    root = settings.project_dir(project.project_id)
    assert (root / info["rel"]).read_bytes() == payload
    assert (root / record["source_metadata"]["license_file"]).read_text(
        encoding="utf-8") == google_fonts.license_notice(font.id)
    assert asset_provider_impl(settings, req)["data"]["asset_id"] == record["asset_id"]
    assert len(transfers) == 2
