# Current architecture

The [repository rules](../../AGENTS.md) define contributor invariants. The
[current status matrix](../STATUS.md) records verified behavior. The design
plans below preserve past proposals and rationale.

| Responsibility | Code |
|---|---|
| MCP tool discovery, input schemas, and response envelopes | [MCP](../../src/vidcraft/mcp/) |
| Application workflows for projects, assets, and Code Video | [Application](../../src/vidcraft/app/) |
| Integer frame clock, timeline models, typed ops, and errors | [Domain](../../src/vidcraft/domain/) |
| Atomic timeline updates, revisions, idempotent commits, and jobs | [Timeline](../../src/vidcraft/timeline/) and [Storage](../../src/vidcraft/storage/) |
| Source probes, optional local analysis, and asset attribution | [Media](../../src/vidcraft/media/) and [Providers](../../src/vidcraft/providers/) |
| Code Video manifest, package, trust, authoring, and build | [Code Video](../../src/vidcraft/codevideo/) |
| Frame preview, render graphs, subprocesses, delivery and QA | [Preview](../../src/vidcraft/preview/) and [Render](../../src/vidcraft/render/) |
| Native paths, locks, and process integration | [Platforms](../../src/vidcraft/platforms/) |

## Runtime boundaries

The MCP layer turns input into typed operations. The timeline transaction
owns validation and atomic persistence. The render layer consumes a revision
and sends fixed, allow-listed arguments to the host tools. The workspace keeps
assets, project state, rebuildable cache, and exports apart from the source repo.

MCP preview video and incremental/production export jobs use the production v1
renderer (`render/incremental.py` partitions post-xfade timelines into
content-addressed chunks concatenated with `-c:v copy` when safe, falling back
to full V1 graph execution on unsupported profiles or stubbed runners).
Interactive `preview` can compose supported frames directly through v2 (`v2-slice`
and pooled Chromium `v2-vcm-overlay`, including image/luma-video track mattes,
static and karaoke ASS captions, and up to 6 simultaneous VCM layers), or fall
back explicitly to `v1-preview` for unsupported combinations (`blend != "normal"`,
`transitions + VCM`, dynamic `motion`, RGBA non-VCM video overlays, video `alpha`
mattes, VFR+VCM, adjustment layers, `>6` VCM layers).
VCM validation and build are separate from approval (`codevideo/build.py` and
`codevideo/primitives.py` provide `codevideo(action="scaffold")` and skip lazy
Tailwind probing when no `.css` files exist). Executing a package requires
approval of its exact built hash (`TrustStore` checked before pooled session
reuse) and managed Chromium under the isolation policy
(`resolve_browser_sandbox` / `enforce_browser_sandbox` with
`VIDCRAFT_BROWSER_ISOLATION`, plus `VIDCRAFT_UNTRUSTED_ISOLATION` when invoked
with `trust_tier="draft"|"external"`; production callers currently pass
`approved`).
Background jobs (`storage/jobs.py`) support bounded condition-variable waiting
(`wait_job`), MCP progress notifications, and process-tree cancellation.
Creative execution is split into shared composition infrastructure
(`codevideo/manifest.py`, `package.py`, `trust.py`, `authoring.py`, `build.py`,
timeline `VcmRef`, cache and FFmpeg replacement), a frozen browser-html VCM
runtime (`render/codevideo_render.py` plus its overlay/frame-fx helpers), and
an optional experimental Remotion adapter (`remotion/` and
`integrations/remotion/`) that is absent from basic installs. FFmpeg remains
the default delivery backend; see [optional Remotion](../REMOTION_OPTIONAL.md).
Optional speech synthesis (`ai/tts_vieneu.py`) reuses a hardened persistent
isolated worker lifecycle with `_PipeLineReader` and `TtsDiskCache`, and
optional forced alignment (`media/align.py`) maps canonical scripts to local
Faster Whisper word timings with 1..8-gram repetition suppression. Director
workflows (`app/director_revision.py` and `app/review_evidence.py`) provide
`inspect_evidence`, projected post-edit preflight, `post_edit_qa`, and separated
subjective creative reviews.

A new provider registers its media capabilities and IDs in the provider registry.
The shared acquisition service owns HTTPS policy, download validation, ingest,
quota, and provenance. Platform branching belongs at native integration points.

## Creative engine policy (Phase 3)

FFmpeg remains the default media processing and delivery backend. Browser-html
VCM remains supported for its verified workflows and is feature-frozen: bug,
reliability, security and necessary compatibility fixes are allowed, while new
general animation APIs or custom creative primitives require a separate
architecture decision. Remotion is optional and experimental, absent from
basic installs, and frozen at its current verified scope: no new component
collection, no mandatory dependency for basic editing, no promotion to primary
renderer and no additional UI expansion in this phase. Shared composition
infrastructure (`.vcm` manifest/package/trust/authoring/build, timeline
`VcmRef`, transactions, cache keys, preview/signature and FFmpeg overlay
integration) remains supported and engine-agnostic. Adopting another renderer
requires a separate evidence-based evaluation; no automatic removal dates are
set and existing projects remain compatible.

## Design plans

- [v3.3 Effect Packs](VIDCraft-MCP_MASTER_PLAN_v3.3_Effect_Packs.md)
- [v3.4 Editor First](VIDCraft-MCP_MASTER_PLAN_v3.4_Editor_First.md)
- [v3.6 Code Video](VIDCraft-MCP_MASTER_PLAN_v3.6_Code_Video.md)
