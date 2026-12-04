# WAVE 10 — keyless licensed asset providers

Status: merged locally to `master`; not pushed. Full suite on the branch passed
(`exit 0`, environment skips only). Live keyless search verified for all three;
one Wikimedia live acquisition verified; IA/Openverse acquisition not yet live.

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

Wikimedia/Internet Archive/Openverse are **keyless**; Pexels/Pixabay remain
keyed and unchanged. If no keyed provider is configured, search defaults to
Openverse for image/audio and Internet Archive for video.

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

Not yet live-tested: IA and Openverse acquisition; audio/video acquisition;
Openverse non-Wikimedia/Flickr sources (policy is discovery-only).
These are **PARTIALLY_VERIFIED**, not a blanket live claim.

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
