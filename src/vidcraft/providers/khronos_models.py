"""Offline catalog of license-reviewed, self-contained Khronos GLBs."""
from __future__ import annotations

from dataclasses import dataclass

from vidcraft.media.glb import GLB_MIME
from vidcraft.providers.contracts import AssetCandidate, SearchRequest, SearchResult, provider_not_found
from vidcraft.settings import Settings

PROVIDER = "khronos_models"
DOWNLOAD_HOSTS = frozenset({"raw.githubusercontent.com"})
REVISION = "e124e8d8d7330a5372bc2b4d00d39a4a9d7997ea"
REPO = "KhronosGroup/glTF-Sample-Assets"


@dataclass(frozen=True)
class Model:
    folder: str
    title: str
    creator: str
    tags: str
    size: int
    sha256: str

    def candidate(self, asset_id: str) -> AssetCandidate:
        source = f"Models/{self.folder}"
        page_url = f"https://github.com/{REPO}/blob/{REVISION}/{source}/README.md"
        url = f"https://raw.githubusercontent.com/{REPO}/{REVISION}/{source}/glTF-Binary/{self.folder}.glb"
        return AssetCandidate(
            provider=PROVIDER, provider_asset_id=asset_id, title=self.title,
            creator=self.creator, media_type="model_3d", asset_role="model_3d",
            page_url=page_url, license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            license_status="ALLOWED", acquisition_eligible=True,
            source_metadata={"format": "glb", "revision": REVISION, "tags": self.tags.split()},
            download_options=[{"url": url, "mime": GLB_MIME, "size_bytes": self.size,
                               "sha256": self.sha256}],
        )


_MODELS = {
    "avocado": Model("Avocado", "Avocado", "Microsoft", "food fruit product",
                     8_110_040, "ccc9c3ce56423720b09399c2351537207cd5a65f859f9e6e2f30922762f3abd4"),
    "boom-box": Model("BoomBox", "Boom Box", "Microsoft", "music speaker electronics product",
                      10_614_184, "f8b918445ebdd006768232205a62f5182d2208ca57f84c6ccc084943c0bc8f15"),
    "lantern": Model("Lantern", "Lantern", "Microsoft (sbtron)", "lamp light prop product",
                     9_564_264, "a79458c4b02d695187a952f23a63b8bf278e7bc3d316a3c2a314f2d6974181f1"),
    "water-bottle": Model("WaterBottle", "Water Bottle", "Microsoft", "drink bottle product",
                          8_966_700, "b337e526fd6a162013c2984aeec163f5fbb4f717252724dfc3f3458bd51df94b"),
    "barramundi": Model("BarramundiFish", "Barramundi Fish", "Microsoft", "animal fish wildlife",
                        12_488_144, "ecc3bafb6b00f2c8b810863c388e3768a7b7ea0d0335e8cb8c574c266e571f4a"),
}


def search(settings: Settings, request: SearchRequest, key: str) -> SearchResult:
    matches = [
        model.candidate(asset_id) for asset_id, model in _MODELS.items()
        if all(term in f"{asset_id} {model.title} {model.tags} {model.creator}".casefold()
               for term in request.query.casefold().split())
    ]
    offset = (request.page - 1) * request.limit
    return SearchResult(provider=PROVIDER, query=request.query, page=request.page,
                        per_page=request.limit, total_results=len(matches),
                        candidates=matches[offset:offset + request.limit])


def resolve(settings: Settings, provider_asset_id: str, key: str) -> AssetCandidate:
    model = _MODELS.get(provider_asset_id)
    if model is None:
        raise provider_not_found("Model is outside the reviewed Khronos catalog",
                                 provider=PROVIDER, location={"provider_asset_id": provider_asset_id})
    return model.candidate(provider_asset_id)
