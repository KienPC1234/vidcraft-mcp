# WAVE 9 security review (preview + strict preflight)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Status: preview, strict and asset-provider surfaces reviewed and tested on
2026-12-04 (Linux). Asset branch is merged; live provider behavior remains
NOT_VERIFIED. Independent-review findings were fixed before this checkpoint.

## Reviewed surfaces

### 1. Local preview transport (`preview/transport.py`)

Threats tested in `tests/test_wave9_preview_scheduler.py`:

| Threat | Control | Evidence |
|---|---|---|
| Public-network exposure | Bind is hard-rejected unless `127.0.0.1`/`localhost`; never `0.0.0.0`; opt-in only | `test_transport_refuses_non_loopback_bind` |
| Unauthorized client | Per-start `secrets.token_urlsafe(32)`, constant-time `compare_digest` on a header | 401 on missing token |
| Unrestricted file browsing / path traversal | Only `/health`, `/stats`, `/frame`; no path/URL/file parameters; unknown routes 404 | `/../../etc/passwd` -> 404 |
| Query smuggling | Closed query allow-list, single occurrence, integer/length validation | unknown param -> 400 |
| Resource exhaustion | `BoundedSemaphore(2)` frame renders; 503 when busy; response cap 32 MiB; no access logs | `test_transport_busy_oversize_and_stale_headers` (503 + cap) |
| Error/traceback leakage | Typed JSON envelope only; unexpected errors return a generic `INTERNAL` | provider DomainError -> 422 |
| Stale frame presented as current | Response headers carry revision, current-revision, backend, cache, stale | `test_transport_busy_oversize_and_stale_headers` asserts `X-VidCraft-Stale` |
| Secret in logs | Request lines are not logged; token only in the header | `log_message` no-op |

Residual risk: the token is printed to the local console by the CLI client;
anyone who can read that terminal already has local access. The server does
not persist the token.

### 2. Preview cache (`preview/cache.py`)

| Threat | Control | Evidence |
|---|---|---|
| Stale/corrupt payload served | Sidecar byte count + SHA-256 + PNG format + expected dimensions; invalid entry quarantined | `test_corrupt_payload_and_sidecar_are_misses` |
| Partial publish after crash/cancel | Unique tmp + fsync + `os.replace`; no partial under the final key | `test_eviction_is_bounded_and_atomic` |
| Unbounded disk growth | Byte/entry caps with oldest-first eviction (default 512 MiB / 4000 entries) | `test_eviction_is_bounded_and_atomic` |
| Cross-project contamination | Entry carries project id; callers pass expected project/signature/quality; explicit project invalidation | `test_invalidate_project_only_removes_that_project` |
| Revision-only identity | Content signature excludes audio-only fields and includes asset SHA-256, transition endpoints, nested projects and VCM bindings; revision is metadata; VCM trust checked before hit | `test_signature_is_content_identity_not_revision_number`, `test_transition_incoming_edit_invalidates_frame_cache`, `test_nested_sequence_edit_changes_parent_signature`, `test_vcm_trust_is_checked_before_any_cache_hit` |
| Non-image payload | Only PNG accepted; decode-verified | `test_rejects_non_png_and_empty` |

### 3. Strict preflight (`render/preflight_strict.py`)

- Pure policy layer: no project mutation, no shell, no network.
- Default export behavior is unchanged (`strict=False`).
- Every block is recoverable and names the warning code; user-approved
  fallbacks are explicit and recorded in the report.
- License gating never treats `UNKNOWN`/`REVIEW_REQUIRED` as approval; a
  commercial override is explicit (`commercial=true`), inferred from
  commercial project policy or commercial `intended_use` provenance, and
  includes nested mounted projects.
- Tested: no-op effect, transition hard-cut variants, LUT/font codes,
  denied/review license (including nested + commercial intent), strict export
  refusal before queueing, `qa_inspect` strict surface.
- Preview v1 fallback surfaces QA warnings and blocks as
  warnings/limitations instead of silently rendering them.

## Reviewed surfaces (asset branch, offline)

### 4. Provider HTTP (`providers/http.py`)

| Threat | Control | Evidence |
|---|---|---|
| SSRF / non-HTTPS / userinfo / non-443 | Scheme/userinfo/port validation; exact host allow-list | `test_http_rejects_non_https_and_userinfo`, `test_http_rejects_non_allowlisted_host` |
| Private/loopback/link-local/reserved DNS | `getaddrinfo` for every address; `is_global` + private/loopback/link-local/multicast/reserved/unspecified rejection | `test_http_rejects_private_dns` (parametrized) |
| DNS rebinding between check and connect | `_PinnedHTTPSConnection` connects to the validated IP; TLS still verifies cert + SNI | implementation + SSRF tests |
| Redirect-based bypass | Manual redirect loop revalidates every Location (scheme/host/public DNS); bounded chain | `test_http_redirect_revalidates_each_hop` |
| Credential leak across redirect | Cross-host redirect strips credentials | `test_http_redirect_strips_credentials_across_hosts` |
| Oversized/decompression bomb | `Accept-Encoding: identity`, non-identity `Content-Encoding` refused, streamed byte cap, declared length checked | `test_http_aborts_oversize_body_and_declared_length`, `test_http_rejects_compressed_response` |
| Rate-limit handling | 429 returned as structured data (no exception), `Retry-After` | `test_http_returns_429_without_raising` |
| Key in errors/logs | Error URLs omit query/userinfo; service sanitizes results; Pixabay key never echoed | `test_pixabay_errors_never_echo_api_key`, MCP test asserts no key |

### 5. Acquisition/ingest (`providers/service.py`)

- Only provider-returned download options on the provider's allow-list; no
  caller URL parameter exists.
- MIME/magic/Pillow/ffprobe verification; HTML/JSON/text rejected; image pixel
  cap; video/audio stream and duration caps.
- Atomic staging under the project (`source/.incoming/`), SHA-256, ingest hash
  match, manifest `provenance`, per-project quota under `project_lock`, staging
  removed in `finally`.
- Tests: 17 acquisition tests incl. localhost/private-IP literals, redirect to
  private/non-HTTPS, quota-before-download, request max bytes, HTML rejection,
  too-small payload, preferred width, non-allowlisted host, missing project.

### Residual / live-only risks

- Live provider behavior (real TLS/CDN redirects, real license metadata,
  real rate limits) was not exercised. Do not mark Gates E/F VERIFIED until a
  real-key run is recorded.
- Provider terms can change; the adapter normalizes to `REVIEW_REQUIRED` and
  records the license URL, so a reviewer must still confirm the intended use.
- Windows/macOS execution not run.

## Non-goals enforced

No `run_shell`, `fetch_url`, raw FFmpeg, arbitrary file-write or SQL MCP tool
was added. The preview transport exposes frames, not files or commands.
