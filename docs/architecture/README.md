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
| Code Video manifest, build, trust, and HTML scene staging | [Code Video](../../src/vidcraft/codevideo/) |
| Frame preview, render graphs, subprocesses, delivery and QA | [Preview](../../src/vidcraft/preview/) and [Render](../../src/vidcraft/render/) |
| Native paths, locks, and process integration | [Platforms](../../src/vidcraft/platforms/) |

## Runtime boundaries

The MCP layer turns input into typed operations. The timeline transaction
owns validation and atomic persistence. The render layer consumes a revision
and sends fixed, allow-listed arguments to the host tools. The workspace keeps
assets, project state, rebuildable cache, and exports apart from the source repo.

MCP preview video and export jobs use the production v1 renderer. Interactive
`preview` can compose supported frames directly through v2, or generate a
reference through v1 (routing alpha/luma mattes and complex VCM compositions
to v1). The opt-in v2 slice adapter has its own tested subset.
VCM validation and build are separate from approval. Executing a package
requires approval of its exact built hash and the managed browser under the
unified isolation policy (`resolve_browser_sandbox` / `enforce_browser_sandbox`).
Background jobs (`storage/jobs.py`) support bounded condition-variable waiting
(`wait_job`), MCP progress notifications, and process-tree cancellation.
Optional speech synthesis (`ai/tts_vieneu.py`) reuses a persistent isolated
worker lifecycle, and optional forced alignment (`media/align.py`) maps
canonical scripts to local Faster Whisper word timings for narration-driven
captions and VCM cues. Director workflows (`app/director_revision.py`)
evaluate projected post-edit preflight, `post_edit_qa`, and separated
subjective creative reviews.

A new provider registers its media capabilities and IDs in the provider registry.
The shared acquisition service owns HTTPS policy, download validation, ingest,
quota, and provenance. Platform branching belongs at native integration points.

## Design plans

- [v3.3 Effect Packs](VIDCraft-MCP_MASTER_PLAN_v3.3_Effect_Packs.md)
- [v3.4 Editor First](VIDCraft-MCP_MASTER_PLAN_v3.4_Editor_First.md)
- [v3.6 Code Video](VIDCraft-MCP_MASTER_PLAN_v3.6_Code_Video.md)
