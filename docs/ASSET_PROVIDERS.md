# Licensed asset providers

Use `asset_provider(action="catalog")` to list adapters, media types,
catalog roles and whether a required key is configured.

| ID | Media | Search and acquisition |
|---|---|---|
| `production_library` | Sound effects, music, video effects, fonts | Local curated catalog, pinned file checksums |
| `google_fonts` | Fonts | Local curated catalog from a pinned upstream revision, OFL 1.1 |
| `khronos_models` | 3D GLB models | Keyless curated catalog of five CC0 models, pinned SHA-256 |
| `wikimedia` | Images, audio, video | Keyless, license checked per file. SVG is discovery only |
| `internet_archive` | Images, audio, video | Keyless, approved items resolved to compatible file variants |
| `openverse` | Images, audio | Keyless discovery. Allowed downloads are limited to supported Wikimedia and Flickr hosts |
| `pexels`, `pixabay` | Images, video | API key from local Settings, license checked by provider policy |

An unspecified provider uses the Production Library for `sound_effect`,
`music`, `video_effect` and `font`. For generic image or video search,
configured stock providers have priority. Openverse is the keyless image
default and Internet Archive is the keyless video and audio default.
Khronos Models is the default for `model_3d`.
Use an explicit provider to search another source.

## Search and acquire

1. Use `asset_provider(action="search")` with `query` and either
   `media_type` or a production `asset_role`. Use an empty query to
   browse the local font and production catalogs.
2. Resolve a selected item with `provider` and its `provider_asset_id`.
   Inspect the author, source, license, acquisition eligibility and intended use.
3. Use `asset_provider(action="approve")` to check the candidate against
   the project requirements. Review terms before accepting a
   `REVIEW_REQUIRED` candidate. `DENIED` and `UNKNOWN` block acquisition.
4. Use `asset_provider(action="acquire")` with the selected IDs,
   `project_id` and `intended_use`. Use the returned project `asset_id`
   in subsequent operations. `asset_provider(action="status")` provides
   the project's quota and acquisition records.

Video effects are ordinary source clips. Use timeline placement, keying or
blending to integrate them. Asset bytes are acquired via the provider's
approved HTTPS route, checked for type and size, and recorded with provenance.
Commercial exports check reachable assets and generate credits.

## Google Fonts

For a Google Fonts lookup, send this input to `asset_provider`:

```json
{
  "action": "search",
  "provider": "google_fonts",
  "asset_role": "font",
  "query": "vietnamese",
  "limit": 10
}
```

Search supports family names, designers, categories and upstream script
subset labels (for example `arabic`, `japanese` or `devanagari`).
The curated index contains one default face per family. Select one
candidate to download its pinned TTF. Search and resolve are offline.

Acquisition checks the file SHA-256 and reads the family with FreeType.
The project stores the source revision and license provenance plus the
upstream OFL notice under `licenses/`. Project ZIP packages include the
notice. Use `project_maintain(action="font_attach")` with the acquired project
`asset_id` in `asset_ids` and the manifest's `font_family` in `family`.
Use that same family in the `set_caption_font` timeline operation.
Check actual glyph coverage in the caption preview. [Google Fonts repository layout](https://googlefonts.github.io/gf-guide/googlefonts.html)

To update the curated index, verify the upstream `METADATA.pb` and
`OFL.txt` at the selected commit. Record the exact TTF filename,
byte count, SHA-256, designer and subsets in `google_fonts_catalog.json`,
and keep the matching notice in `notices/google_fonts/`. Verify the
font family with FreeType before publishing a changed entry.

## Khronos 3D models

Use `asset_provider(action="search", asset_role="model_3d", query="bottle")`.
Search and resolve are offline. Acquisition downloads the pinned binary
from the Khronos repository and stores its creator, CC0 license, source
revision and checksum with the project asset. The catalog covers Avocado,
Boom Box, Lantern, Water Bottle and Barramundi Fish. Use the project
`asset_id` in the `model` slot of Product Orbit. Local
`asset_ingest` also accepts supported self-contained GLBs.
[Khronos Sample Assets](https://github.khronos.org/glTF-Assets/) ·
[Product Orbit workflow](engineering/VIDEO_3D.md#product-orbit-workflow)

## Add another provider

Implement typed `search` and `resolve` in an adapter under
`src/vidcraft/providers/`. Register supported media, provider ID format,
download hosts, auth policy, and any default routing in `registry.py`.
Normalize asset-level rights before allowing a download. Keep quota,
redirect validation, MIME and checksum checks, immutable ingest and
provenance in the shared service. Add mocked cases covering normalization,
incompatible licenses, disallowed hosts and retries where applicable.
[Architecture](architecture/README.md) · [Live acquisition evidence](engineering/WAVE10_KEYLESS_ASSETS.md)
