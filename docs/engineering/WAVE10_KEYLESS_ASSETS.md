# WAVE 10 — keyless licensed asset providers

> Historical verification. [Current provider guide](../ASSET_PROVIDERS.md)

Scope: add **Wikimedia Commons**, **Internet Archive** and **Openverse** to the
existing asset-provider contract. No API keys. No YouTube ripping (AGENTS.md
§0.5 remains in force). The engine still separates SEARCH → RESOLVE → APPROVE
→ ACQUIRE → VERIFY → INGEST and never accepts a caller-supplied URL.

## Providers

| Provider | Endpoint | Media | Auth | Acquisition policy |
|---|---|---|---|---|
| Wikimedia Commons | `https://commons.wikimedia.org/w/api.php` | image, audio, video | none | License per file (`extmetadata`); only clear PD/CC0/CC-BY options are `ALLOWED`; CC-BY-SA/GFDL `REVIEW_REQUIRED`; fair-use `DENIED`; SVG searchable but not acquired (raster pipeline) |
| Internet Archive | `https://archive.org/advancedsearch.php`, `/metadata/<id>` | image, audio, video | none | Licence from `licenseurl`/`rights`; PD/CC0/CC-BY `ALLOWED`; CC-BY-SA/GFDL/copyright/ambiguous `REVIEW_REQUIRED`/`UNKNOWN`; files resolved from item metadata |
| Openverse | `https://api.openverse.org/v1/images/`, `/v1/audio/` | image, audio | none | Licence mapping `cc0/pdm → ALLOWED`, `by → ALLOWED`, `by-sa → REVIEW_REQUIRED`, `by-nc/by-nd → DENIED`; acquisition only when the source host is on the bounded allow-list (`upload.wikimedia.org`, `*.staticflickr.com`); other sources are discovery-only |

Wikimedia, Internet Archive and Openverse are keyless. Pexels and Pixabay use
keys for image and video. Unspecified audio searches use Internet Archive
even when a keyed visual provider is configured. Keyless image searches use
Openverse, and keyless video searches use Internet Archive.

## Production Library

Use `asset_provider` with `asset_role` set to `sound_effect`, `music`,
`video_effect`, or `font`. An empty query browses the category. An explicit
provider still selects that adapter and constrains the media type. Search of
the production catalog runs locally and downloads only the selected asset
through the existing acquire action.

| Role | Asset ID | Source |
| --- | --- | --- |
| Sound effect | `clicker` | [Maddy, Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Clicker_sound.ogg) |
| Music | `bright-bgm` | [WinAAA, Internet Archive](https://archive.org/details/winaaa-bgm-cc0) |
| Video effect | `light-speckles` | [Jacopo Bertolotti, Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Incoherent_sum_of_speckles.webm) |
| Video effect | `particle-sphere` | [PantheraLeo1359531, Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Particle_emitting_sphere_4500p60_20220611.webm) |
| Font | `noto-sans`, `open-sans` | [Google Fonts open-source catalog](https://googlefonts.github.io/gf-guide/googlefonts.html) |

The catalog pins each downloadable variant by SHA-256, with CC0 for the
listed audiovisual assets and OFL 1.1 for both fonts. Font imports record the
actual FreeType family and keep the upstream copyright and license notice in
`licenses/`. Project ZIP exports carry those notices with the font files.
Use `set_caption_font` with the family reported in the project manifest.
Video effects are media clips and can be placed, cropped, keyed or blended
using the existing timeline operations.

All six catalog files were acquired live on Linux. The local production demo
passed strict export QA with the music, click, both videos and Noto Sans,
and produced a separate RenderIR v2 export using the same timed caption
and attached font. Open Sans was imported and packaged with its license.

## Security / provenance

- Same `safe_fetch` path: HTTPS, exact host allow-list + explicit leading-dot
  suffix for IA's own `*.archive.org` CDN nodes, public-IP DNS validation,
  IP-pinned connection, redirect revalidation, byte caps, identity encoding.
- Openverse media URLs are **not** an arbitrary-URL bypass: only the two
  explicit source-host patterns above yield download options; every other
  result is searchable metadata with `acquisition_eligible=false`.
- SVG is searchable but never acquired (Pillow/FFmpeg raster pipeline).
- Acquisition still stages under the project, verifies MIME/magic with
  Pillow/ffprobe, SHA-256s the download, reuses `ingest_local`, records the
  provider/license/creator/page URL in manifest provenance, enforces the
  project quota, and deletes staging in `finally`.
- No YouTube rip, no `yt-dlp`, no scraping, no generic `fetch_url` tool.

## Tests

`tests/test_wave10_keyless_providers.py` — 11 offline tests:
- Wikimedia JSON normalization, HTML stripping, CC0/CC-BY/CC-BY-SA/fair-use
  mapping, media filtering, resolve, SVG not acquirable.
- Internet Archive search/docs, metadata/file selection, duration parsing,
  `*.archive.org` suffix allow-list, unknown-license refusal.
- Openverse image/audio normalization, license mapping, duration ms → seconds,
  source-host acquisition eligibility, item-cache resolve.
- Service: keyless search does not read secrets; default provider selection;
  acquire resolves missing search options and writes provenance; license
  policy for keyless candidates.

## Live verification (outside CI)

On 2026-12-04, real keyless **search** succeeded:
- Wikimedia: query `cat`, image → 2 candidates.
- Internet Archive: query `piano`, audio → 2 candidates, `total 119138`.
- Openverse: query `cat`, image → 2 candidates, `total 240`.

Real keyless **acquisition** succeeded once:
- Wikimedia file `112449964` (JPEG, 379,331 B), license `ALLOWED`, SHA-256
  prefix `923bcabb21cd0a72`, provenance provider `wikimedia`, ingested into a
  real temporary project (`/tmp/vidcraft-keyless-live2`).

On 2026-12-07, the production acquisition adapter also recorded these examples
in temporary project manifests:

| Provider | Kind | Provider asset ID | Bytes |
| --- | --- | --- | ---: |
| Internet Archive | Video | `BigBuckBunny_328` | 43,315,070 |
| Internet Archive | Audio | `winaaa-bgm-cc0` | 12,820,136 |
| Openverse | Image | `14463e0e-cff5-4872-9085-7b8d9a251344` | 572,195 |
| Openverse | Audio | `e4b55467-beaa-4173-8c8d-99945172367e` | 1,612,064 |

The Openverse audio request uses the `/v1/audio/` collection. Acquisition
filters known oversize variants before selecting a download and still
enforces the byte cap on the actual transfer. CC BY-NC and CC BY-ND are
refused, including older cached records that expose the restricted license URL.
Discovery outside the Openverse download allow-list stays available.

## Residual risks

- Keyless APIs are rate-limited and their schemas/terms can change.
- Internet Archive licence metadata is inconsistent; many items remain
  `UNKNOWN`/`REVIEW_REQUIRED` and cannot be acquired without explicit review.
- Openverse acquisition coverage is intentionally narrow (Wikimedia/Flickr
  hosts) to avoid arbitrary-host fetching; other sources need a provider-
  specific adapter.
- The Wikimedia live acquisition stored the generic Commons licensing URL
  because the file's specific `LicenseUrl` was absent; the file's short license
  name is still in provenance. Reviewers should verify the file page.
- No YouTube rip; use `asset_ingest` for content you own/have rights to.
