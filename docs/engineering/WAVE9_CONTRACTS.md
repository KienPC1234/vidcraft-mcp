# WAVE 9 frozen contracts (Batch 1)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base SHA: `d6255e7ea6cee8d08b2ff500e61ae4b265fc8ebe` (master after Wave 8).
This document freezes the interfaces the preview and asset branches build
against. Changes require a version bump in the named module and updated
differential tests; agents must not independently invent a different frame
clock, signature, license state, or download policy.

## 1. Frame clock (binding)

- **`frame_index` addresses the rendered/output timeline**, the same clock as
  `render_preview` / `render_export` and `render_storyboard`. Transitions fold
  overlaps, so it is **not** the authored `Clip.start_frame` clock.
- `authored_frame` is informational and `None` inside a transition blend where
  two authored frames are visible.
- Time is rational frames: a result carries `timestamp_num/timestamp_den`
  (`frame_index * fps_den / fps_num`, reduced at display only) plus a display
  float. No float seconds are a source of truth.
- `FrameResult` v1 fields (see `preview/contracts.py`): project/revision,
  current revision, frame index, rational + display timestamp, width/height,
  pixel format, colour profile, backend, cache hit/key, quality, content
  signature, warnings, limitations, render ms, stale, authored frame, bounded
  PNG bytes (excluded from serialization).
- Backends: `v2-slice` (RenderIR v2 per-frame compositor) and `v1-preview`
  (content-addressed full v1 reference preview). There is no third renderer.

## 2. Cache identity (binding)

`preview/signature.py` defines:

- `frame_dependency_signature(project, meta, frame, sequences=None)` — timing
  spans of visual clips + full transition list + canvas/timebase; full visual
  bodies of clips visible at the frame; **both endpoints of every transition**
  (an incoming clip is visible during an overlap before its authored start);
  nested project content + nested asset stamps; asset SHA-256/edit-stack for
  referenced assets, incl. VCM bindings. Audio-only clip fields are excluded.
  VCM trust is checked before any cache hit in the evaluator.
- `reference_preview_signature(project, assets, meta, delivery_tag, sequences)`
  — full graph + asset stamps + nested projects for the v1 fallback.
- `project_content_signature(project, meta, assets, sequences)` — compiled-spec
  cache key (content + resolved paths + nested projects).

Cache key = `sha256(content_signature | quality)`. A hit is verified against
its sidecar (bytes, SHA-256, PNG format/size); doubt means a miss. A revision
number alone is never an identity. Any timing edit invalidates all frames
(correctness over hit rate); a visible-body edit invalidates only frames where
that clip is visible; audio-only edits do not invalidate pictures.

## 3. Scheduler/session (binding)

`preview/scheduler.py` priorities: `interactive_preview` (0),
`thumbnail_render` (1), `background_preview` (2), `final_export` (3),
`media_analysis` (4), `asset_acquisition` (5). One preview worker, separate
from the delivery job manager. `stream_key` = latest-request-wins **per
explicit scrub session** (stateless MCP calls are not cancelled by unrelated
agents); `dedupe_key` = coalescing; queues are bounded; aging prevents
starvation.
`preview/session.py` sessions bind project/revision/quality, expire after idle,
and close cancels their stream. Preview never preempts a delivery export.

## 4. Asset provider contract (frozen shape)

`providers/contracts.py` (Wave 9E/F):

- `LicenseStatus = ALLOWED | REVIEW_REQUIRED | DENIED | UNKNOWN`. Absent
  license information is `UNKNOWN`, never `ALLOWED`.
- `SearchRequest`: query, media type, provider, orientation, min width/height,
  duration range, limit, page, intended use, license policy.
- `AssetCandidate`: provider id, provider asset id, title, media type, creator,
  page URL, preview/thumbnail URLs, dimensions, duration, license id/URL/status,
  attribution requirement/text, source metadata, acquisition eligibility,
  explicit ranking signals, cached-at, provider-returned download options.
- `SearchResult`: candidates, pagination, total, rate-limit data, cache flag,
  warnings.
- `AcquireRequest`: project id, provider + provider asset id, intended use,
  explicit review allowance, preferred width, max bytes.
- `AcquisitionRecord`: full provenance (provider, page, creator, license,
  intended use, approval, timestamp, bytes, MIME, SHA-256, resulting asset id,
  source metadata).

Phases are separate: **SEARCH → RESOLVE → APPROVE → ACQUIRE → VERIFY → INGEST**.
`APPROVE` is policy, not ownership. `REVIEW_REQUIRED` is the default for stock
providers until the user/agent explicitly accepts the review. `DENIED` and
`UNKNOWN` never acquire. No arbitrary URLs are accepted as input; only
provider-returned, allow-listed HTTPS URLs are fetched.

## 5. Download security invariants (binding)

- HTTPS only; no userinfo in URLs; no non-provider host.
- DNS resolution rejects loopback/private/link-local/multicast/reserved; the
  connection pins the validated IP and uses normal SNI/cert verification, so a
  DNS rebind cannot swap the target.
- Every redirect is revalidated (scheme, host, resolved address) before it is
  followed; redirect chains are bounded.
- Content-Length + streamed byte caps; project acquisition quota; MIME/magic
  verification via ffprobe/Pillow; atomic staging inside the project's
  `source/.incoming/`; SHA-256; cleanup in `finally`; no partial ingest.
- Secrets are read server-side from `config.secrets`; they never appear in
  arguments, results, logs or errors.

## 6. Strict preflight contract (binding)

`render/preflight_strict.py` is a policy layer over `qa.preflight`. Strict
mode promotes named silent-loss warnings to recoverable blocks: no-op effect,
hard-cut transition, ignored/skipped mask, ignored adjustment transform,
flattened nested text/transition, approximate ramp, unresolved font, and
license states that are not approval. `allow_fallbacks=[CODE]` is the explicit
user-approved escape hatch. Default export behavior is unchanged until
`strict=true` is requested.

## 7. MCP surface

- `preview` (new): action `frame | session_open | session_close | stats |
  cache`, bounded quality, optional inline base64, typed result envelope.
- `render_export` (additive): `strict`, `allow_fallbacks` (defaults false/[]).
- `qa_inspect` (additive): `strict`, `allow_fallbacks`.
- Asset discovery/acquisition: one `asset_provider` tool with actions
  `search | resolve | approve | acquire | status`. Search is read-only;
  approve is policy; acquire downloads only provider-returned allow-listed
  URLs; status reports quota/provenance. The tool accepts no URL and no key.
