# Licensed asset providers and footage discovery

Use `asset_provider(action="catalog")` or `asset_provider(action="capabilities")`
to list adapters, media types, categories, capabilities and credential status.
Discovery is read-only: nothing is downloaded until an explicit `acquire`.

| ID | Category | Media | Search / acquisition | Auth | Rights / notes |
|---|---|---|---|---|---|
| `production_library` | Curated catalog | Audio, video, fonts | Offline curated catalog, pinned checksums | None | License notice per item |
| `google_fonts` | Curated catalog | Fonts | Offline pinned index, OFL 1.1 | None | OFL notice stored with asset |
| `khronos_models` | Curated catalog | 3D GLB | Offline CC0 catalog, pinned SHA-256 | None | CC0 |
| `wikimedia` | Open media | Image, audio, video | Keyless search; per-file license check; SVG discovery only | None | Attribution/license per file |
| `internet_archive` | Open media | Image, audio, video | Keyless item search, resolve compatible file variants | None | Rights vary; unknown/copyright stays review-required |
| `openverse` | Open media | Image, audio | Keyless discovery; downloads limited to Wikimedia/Flickr hosts | None | License metadata per item; disallowed hosts are discovery-only |
| `pexels`, `pixabay` | Stock media | Image, video | Keyed search and allowed acquisition | Local Settings key | Provider license; review-required by default |
| `nasa` | Scientific media | Image, video | Keyless official NASA Image and Video Library API | None | Conservative `REVIEW_REQUIRED` unless metadata explicitly allows; attribution required |
| `local_library` | Local library | Image, video, audio | **Local only:** metadata + transcript (+ optional existing semantic index) search over authorized project assets | None | Uses existing project manifest/provenance; no acquisition/download; requires `project_id` |
| `youtube` | Reference only | Video | Official YouTube Data API v3 search/detail enrichment; **reference only** | YouTube API key in local Settings | Never downloadable, never `ALLOWED`; no thumbnail fetch; separate from eligible results |

Unspecified single-provider search keeps pre-existing defaults: Production
Library for `sound_effect`, `music`, `video_effect` and `font`; configured stock
providers for generic image/video; Openverse for keyless image; Internet Archive
for keyless video/audio; Khronos Models for `model_3d`. `youtube` and
`local_library` are never automatic defaults.

## Search and acquire

1. Use `asset_provider(action="search")` with `query` and either `media_type` or
   a production `asset_role`. Use an empty query to browse local catalogs.
   Pass `providers=[...]` for bounded multi-provider search; pass `filters`,
   `query_variants` (at most three total queries) and structured `intent` for
   richer discovery. See [Multi-provider discovery](#multi-provider-discovery).
2. Resolve a selected item with `provider` and its `provider_asset_id`, or use
   `asset_provider(action="inspect")` to return the candidate together with
   provider capabilities, acquisition eligibility and attribution. Review the
   author, source, license and any warnings. YouTube references stay in
   `reference_candidates` and are never acquisition candidates.
3. Use `asset_provider(action="approve")` to check the candidate against the
   project requirements. Review terms before accepting a `REVIEW_REQUIRED`
   candidate (`allow_review_required=true`). `DENIED` and `UNKNOWN` block
   acquisition; reference-only items always return `approved=false`.
4. Use `asset_provider(action="acquire")` with the selected IDs, `project_id`
   and `intended_use`. Use the returned project `asset_id` in subsequent
   timeline operations. `asset_provider(action="attribution")` returns credits
   for project assets or one candidate; `asset_provider(action="status")`
   reports quota and acquisition provenance.

Asset bytes are acquired only through the provider's approved HTTPS route,
checked for type/size/checksum and recorded with provenance. Commercial exports
check reachable assets and write credits/provenance sidecars. Discovery result
ranking never overrides license/acquisition eligibility.

## Multi-provider discovery

Pass an explicit `providers` list (maximum 8) to search several eligible
providers in one bounded request. Existing single-provider requests (`provider`
only) keep their response shape. Multi-provider search returns `candidates`
(eligible/local results), separate `reference_candidates` (YouTube), per-provider
`diagnostics`, `filter_report`, `providers_succeeded`/`providers_failed`,
`warnings`, `queries_used`, `unsupported_filters` and `duplicates_suppressed`.

```json
{
  "action": "search",
  "query": "cinematic aerial city skyline at night",
  "providers": ["local_library", "pexels", "pixabay", "wikimedia", "nasa"],
  "project_id": "demo_1234abcd",
  "media_type": "video",
  "filters": {
    "orientation": "landscape",
    "min_width": 1920,
    "min_duration_sec": 5,
    "max_duration_sec": 30,
    "commercial_use": true
  },
  "limit": 12
}
```

- Partial failure is normal: a missing key (`PROVIDER_NOT_CONFIGURED`), timeout
  or unavailable provider (`PROVIDER_UNAVAILABLE`), rate limit (`RATE_LIMITED`)
  or quota error (`QUOTA_EXCEEDED`) is reported in `diagnostics`/`warnings`; other
  providers still return usable results.
- Concurrency is bounded (default 4 workers, `filters.provider_timeout_sec`
  default 20s; both capped/configurable per request).
- `filters` supports `commercial_use`/`verified_rights_only`, `license_statuses`,
  `include_review_required=false`, `orientation`, `aspect_ratio`, `min_width`,
  `min_height`, `min_duration_sec`, `max_duration_sec`, `min_frame_rate`,
  `max_frame_rate`, `audio_required`, `tags`, `use_variants`, `expand_intent`
  and provider-specific controls (for example `channel_id`, `language`,
  `definition`, `embeddable_only`, `published_after`, `page_token` for YouTube;
  `nasa_center`, `year_start`, `year_end` for NASA; `scope=project|workspace`,
  `semantic=true`, `verify_files` for `local_library`).
- Filters are distinguished from provider-native parameters: hard constraints
  never silently pass unknown metadata (for example unknown frame rate is
  excluded when `min_frame_rate` is requested; unknown audio presence is kept
  only with an explicit candidate warning). Unknown filter keys are returned
  in `unsupported_filters`.
- Ranking is deterministic and explainable: candidate `ranking_signals` carries
  `score` plus component signals, and candidates include `reasons`/`warnings`.
  Signals use token overlap, orientation, resolution, duration, media type and
  license status; multi-provider results add a small diversity adjustment for
  repeated provider/creator. Missing metadata never receives a positive score.
- Deduplication uses provider identity + asset id, normalized source page URL
  (tracking parameters stripped), and verified SHA-256 pins only. It never
  downloads candidates to hash them and never merges visually similar assets
  with different provenance. Existing local assets can satisfy a request and
  suppress the same external source URL.
- YouTube reference-only results are never cross-ranked or deduplicated with
  eligible media and never enter acquisition.

## Local footage finder (`local_library`)

`asset_provider(action="search", provider="local_library", project_id="...")`
searches existing project asset manifests and cached transcript cues; use
`filters.scope="workspace"` to explicitly include other registered projects in
the approved workspace. It never crawls arbitrary directories or copies media.

- **Level 1 (no AI model):** filename, title, description, tags, transcript
  cues, media type, duration, resolution, orientation, aspect ratio, frame rate
  and audio presence. Matching is case-insensitive and Unicode/Vietnamese
  diacritic-aware (`thành phố` and `thanh pho` both match).
- **Level 2 (optional):** set `filters.semantic=true` to reuse the existing
  local OpenCLIP visual index and multilingual MiniLM transcript index when
  installed/configured. Missing optional extras/models return typed diagnostics
  (`NEEDS_EXTRA`/`NEEDS_MODEL`) while lightweight metadata results still work;
  models are never downloaded implicitly.
- Timestamped hits include `start_ms`/`end_ms` and project-timebase rational
  `start_frame`/`end_frame`, `match_type` (`metadata`, `transcript`, `semantic`,
  `transcript_semantic`), `relevance`, `reason`, `snippets` and source/project
  identity. Metadata-only hits have no invented timestamp.
- Indexing reuses project manifests plus a bounded in-process cache keyed by
  manifest and transcript file identity; edits invalidate automatically.
  Missing/stale source files are excluded with `ASSET_OFFLINE`/`STALE_INDEX`
  diagnostics (use `verify_files=false` only for metadata-only planning).
- Simple MCP exposes the lightweight finder through the existing
  `video_analyze(action="search", search_mode="local")` action (tool count
  stays 10). External acquisition remains in Full Mode `asset_provider`.

## YouTube reference discovery (`youtube`)

Official API only: `https://www.googleapis.com/youtube/v3/search` plus one
bounded `videos.list` enrichment call using the key configured for `youtube` in
local Settings (`SecretsStore`; keys never cross MCP). Requires a real key;
missing keys keep single-provider `POLICY` compatibility and appear as
`PROVIDER_NOT_CONFIGURED` diagnostics in multi-provider search.

- Query controls: keyword, channel (`channel_id`), language (`language`),
  region (`region`), publication date (`published_after`/`published_before`),
  duration category derived from duration range, `definition`, embeddability,
  Creative Commons search filter (`youtube_license=creativeCommon`), safe search
  and `page_token` pagination (`next_page_token`). Quotas map to
  `QUOTA_EXCEEDED`; rate limits to `RATE_LIMITED`.
- Results carry `reference_only=true`, `acquisition_eligible=false`, empty
  `download_options`, no preview/thumbnail URLs, `license_status="UNKNOWN"` and
  the official watch URL/channel identity. Provider order is preserved; no
  cross-provider ranking or cache persistence is performed.
- `acquire` returns typed `REFERENCE_ONLY`; `approve` returns
  `approved=false, reason="reference_only"`. VidCraft does not scrape YouTube,
  download streams/audio/thumbnails, or depend on `yt-dlp`. Creative Commons
  search filtering is not treated as acquisition authorization; ingest an
  authorized local file separately if you own the rights.

## NASA Image and Video Library (`nasa`)

Keyless official API: `https://images-api.nasa.gov/search`, item lookup
`search?nasa_id=...` and asset manifest `/asset/<id>`. Downloads are restricted
to the exact host `images-assets.nasa.gov`; arbitrary/subdomain hosts are
rejected before acquisition.

- Supports image and video search, pagination, optional `nasa_center`/`year_*`
  filters, metadata (`nasa_id`, title, description, date, center, photographer,
  keywords) and alternative variants (`~orig`, `~large`, `~medium`, `~small`,
  `~thumb`) sorted with originals first.
- Rights are conservative: default `REVIEW_REQUIRED` with required attribution
  and NASA Media Usage Guidelines; third-party/copyright metadata remains
  `REVIEW_REQUIRED` with `NASA-THIRD-PARTY-REVIEW`; explicit public-domain/CC0
  metadata without restrictions becomes `ALLOWED`; restricted CC terms become
  `DENIED`. NASA endorsement, logos/insignia, identifiable people and
  trademark/publicity rights require review.
- Acquisition requires `allow_review_required=true` for review-required items
  and still verifies actual downloaded media bytes/type/size before manifest
  ingestion. Provider metadata does not include dimensions/duration; those stay
  unknown (`0`) until verified rather than guessed.
- Verification status: **VERIFIED_OFFLINE** via mocked API/adapter tests and a
  mocked search→timeline E2E; live metadata smoke tests are opt-in
  (`VIDCRAFT_LIVE_ASSET_TESTS=1`, `pytest tests/test_live_asset_providers.py`).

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

## Credentials, caching and provenance

- Keys live in the OS credential store (or restricted local fallback) and are
  read server-side by provider name; tools return only `configured: bool` and
  never echo key material. Provider errors are scrubbed of URLs/keys.
- Search results and per-item metadata use bounded TTL caches under the
  workspace cache directory. Reference-only YouTube results are never cached;
  expired item caches are removed rather than retained. Cache keys include
  provider, query, filters and relevant parameters, never raw secrets.
- Acquired assets keep provider, asset id, source page, creator, license
  name/URL, attribution, intended use, acquisition timestamps, SHA-256, bytes,
  MIME, asset role and selected variant in manifest provenance and export
  credits. Temporary signed URLs and credentials are never stored.
- Public accessibility or the presence of a download button is never treated
  as ownership; unknown/restricted rights stay review-required or denied.

## Add another provider

Implement typed `search` and `resolve` in an adapter under
`src/vidcraft/providers/`. Register supported media, provider ID format,
download hosts, auth policy, category/capabilities and any default routing in
`registry.py`. Normalize asset-level rights before allowing a download; mark
reference-only adapters `reference_only=True` and keep `DOWNLOAD_HOSTS` empty.
Keep quota, redirect validation, MIME/checksum checks, immutable ingest and
provenance in the shared service. Add mocked cases covering normalization,
incompatible licenses, disallowed hosts and retries where applicable.
[Architecture](architecture/README.md) · [Live acquisition evidence](engineering/WAVE10_KEYLESS_ASSETS.md)
