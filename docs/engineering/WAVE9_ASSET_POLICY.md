# WAVE 9 asset provider policy (Pexels / Pixabay)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Status: contract and implementation on the asset branch; **live provider
verification is NOT_VERIFIED** until a real key is used against the live API.
Mocked contract tests are not a live claim.

## Phases

1. **SEARCH** — read-only discovery. No download. Returns normalized
   candidates with dimensions, duration, creator, page URL, preview/thumbnail
   URLs, license id/URL/status, attribution text, ranking signals and
   provider-returned download options.
2. **RESOLVE** — retrieve provider metadata for one numeric provider asset id.
   Pexels has single-item endpoints; Pixabay has no documented single-item
   lookup, so it resolves from the bounded local item cache written by search
   and refuses with `NOT_FOUND` if the cache has no entry.
3. **APPROVE** — policy gate, not ownership. Default policy allows only
   `ALLOWED`. `REVIEW_REQUIRED` needs the explicit
   `allow_review_required=true` switch. `DENIED`/`UNKNOWN` can never be
   approved by widening the policy.
4. **ACQUIRE** — only a provider-returned URL on that provider's allow-listed
   download hosts. No caller-supplied URL exists in the API.
5. **VERIFY** — content-type/magic/probe checks; image via Pillow (dimensions,
   format, `max_pixels`), video/audio via ffprobe (`has_video`/`has_audio`,
   duration, dimensions, caps).
6. **INGEST** — atomically stage under `<project>/source/.incoming/`, verify
   SHA-256, call the existing `ingest_local(mode="copy")`, confirm the ingest
   hash matches, enrich the manifest entry with `provenance`, update the quota
   file, delete staging in `finally`.

## License states

| State | Meaning | Acquisition |
|---|---|---|
| `ALLOWED` | Explicitly known permission for the intended use | allowed by default policy |
| `REVIEW_REQUIRED` | Provider terms require human/agent review (identifiable people, trademarks, attribution, commercial use) | only with `allow_review_required=true` |
| `DENIED` | Known incompatible/denied use | always refused |
| `UNKNOWN` | No usable license information | always refused; never treated as approval |

Pexels license: `https://www.pexels.com/license/`. Pixabay content license:
`https://pixabay.com/service/license-summary/`. Both adapters normalize stock
results to `REVIEW_REQUIRED` by default; they do not claim the asset is
commercially cleared. The manifest records the license URL/id, creator,
attribution text, intended use, approval timestamp, SHA-256 and source
metadata so provenance remains recoverable.

## Security controls

- HTTPS only; no userinfo; provider API host and download hosts allow-listed.
- DNS resolution rejects loopback/private/link-local/multicast/reserved; the
  connection pins the validated address and keeps normal SNI/cert
  verification (DNS rebinding defence).
- Every redirect hop is revalidated (scheme/host/address); chains are bounded.
- `Content-Length` + streamed byte caps; per-project quota (default 2 GiB);
  request `max_bytes`; `settings.max_file_mb`; `settings.max_pixels`;
  `settings.max_duration_sec`.
- MIME/magic/ffprobe/Pillow verification; HTML/JSON/text payloads rejected.
- Atomic staging inside the project; no path from provider data reaches a
  subprocess argument or browser script; staging removed on every failure.
- Secrets read server-side from the OS credential store; tool results/errors
  are sanitized and never contain key material. Provider descriptions/tags
  are data, never instructions.
- No generic `fetch_url` tool and no arbitrary URL parameter.

## Quota/status

`asset_provider` `action="status"` reports used/cap/remaining bytes and the
manifest provenance records. `meta/acquisition.json` is an index; the manifest
provenance is the recoverable source.

## Residual risks (recorded, not hidden)

- **Live provider behavior is unverified.** Real TLS/CDN redirects, real
  license metadata and real rate limits were not exercised. Do not mark Gates
  E/F VERIFIED from mocks.
- `safe_fetch` pins the first validated address (no multi-address fallback);
  it refuses compressed responses (`Content-Encoding` other than identity),
  which some origins might require.
- Download bodies are buffered in memory up to the byte cap; the default
  `settings.max_file_mb` (500 MB) is lower than the 2 GiB project quota.
- Manifest provenance, ingest copy and `acquisition.json` are separate
  writes. A crash between them can leave an ingested asset without quota or
  provenance bookkeeping; ingest-copy failure is not rolled back. Quota is
  therefore an index, while manifest provenance remains the recoverable
  source.
- Pexels returns original photo dimensions, not per-variant dimensions, so
  `preferred_width` may fall back to the original or the smallest known
  variant. The Pexels download allow-list includes `player.vimeo.com` because
  Pexels itself returns it for some videos; it is provider-returned and still
  MIME/probe verified, but keep it under review.
- `/health` on the local preview transport is intentionally anonymous (it
  carries no project/media data); `/frame` and `/stats` require the token.

## Live verification gate (open)

To mark Gates E/F VERIFIED, run with real Pexels and Pixabay keys:

1. search for one image and one video per provider;
2. inspect candidate metadata/license status;
3. acquire an `ALLOWED` or explicitly reviewed asset;
4. confirm the manifest provenance + SHA-256 + asset id;
5. reference the asset id in an editable timeline.

Do not claim this gate from mocked responses.
