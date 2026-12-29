# VCM deprecation readiness assessment

**Status:** assessment complete for Phase 6.5  
**Date:** 2026-12-29  
**Policy classification:** `DEPRECATION_CANDIDATE` (feature-frozen)  
**Decision:** do **not** remove VCM now; keep it working, feature-frozen and
covered by trust/isolation tests while a migration path is prepared. No
runtime deprecation warning, no removal PR and no user-facing breakage are
included in Phase 6.5.

This document is the formal readiness assessment requested before the VCM
reliability PR merges. It preserves the earlier Phase 6.5B `FEATURE_FREEZE`
recommendation as historical evidence in
[`docs/VCM_MAINTENANCE.md`](../VCM_MAINTENANCE.md), then reclassifies the
subsystem under the current policy: feature-frozen **and** a deprecation
candidate, pending replacement and migration gates.

## 1. Scope and method

- **Tree audited:** combined Phase 6.5 candidate `d97df28` over base
  `9c787fa` (source tree) plus the Phase 6.5B reliability changes.
- **Method:** file-by-file inventory of `src/vidcraft`, `tests`, `docs`,
  `integrations/remotion`, `pyproject.toml` and packaging metadata; import
  and call-site tracing; LOC is newline count (`wc -l` equivalent). Binary
  fixtures/models count as 0 LOC and are recorded separately by bytes. Each
  non-test file has one primary ownership category so group totals do not
  double-count; secondary roles are recorded as tags.
- **Confidence:** high for file ownership, full-file removability, import
  edges and measured LOC; **medium** for line ranges embedded inside mixed
  core/render files (the partial-removal figures below are estimates, not
  measured patches).
- **Out of scope:** executing a removal, changing VCM behaviour, public
  deprecation warnings, Phase 7A production renderer integration, or legal
  review of third-party authoring tools.

## 2. Current policy and classification

| Field | Value |
|---|---|
| Historical decision (Phase 6.5B) | `FEATURE_FREEZE` — preserved verbatim in `docs/VCM_MAINTENANCE.md` |
| Current classification | `DEPRECATION_CANDIDATE` |
| Runtime status | Fully functional; exact-hash trust gate, sandbox isolation, H1/H2/H3 render paths and preview remain enabled |
| Change policy | Security, trust, reliability and documentation fixes only; no new VCM roles, media slot types, authoring features or renderers |
| Removal status | Not scheduled; blocked on replacement/migration gates in §7 |
| Public warning | Not emitted in Phase 6.5 (avoids breaking existing projects while replacement is unproven) |
| Canonical timeline | `timeline.json` remains canonical; VCM is an optional clip backend, not a second timeline |

The `FEATURE_FREEZE` recommendation was correct for Phase 6.5B: the 900-frame
Product Orbit failure was a bounded browser CPU/wall budget bug, now fixed and
covered by deterministic tests. Moving from `FEATURE_FREEZE` to
`DEPRECATION_CANDIDATE` does not assert a defect in VCM. It records that the
subsystem is large, security-sensitive, has one first-party acceptance
consumer, and therefore should not grow while Phase 7A evaluates external
renderer replacements.

## 3. Measured footprint and refined ownership

### 3.1 Group totals (one primary category per file)

| Group | Prod files/LOC | Test files/LOC | Docs LOC | Integration LOC | Config LOC | Total files/LOC |
|---|---:|---:|---:|---:|---:|---:|
| `VCM_EXCLUSIVE` | 11 / 4,782 | 22 / 10,316 | 2,082 | 0 | 0 | 37 / 17,180 |
| `REMOTION_EXCLUSIVE` | 6 / 2,651 | 2 / 1,468 | 882 | 6,836 (32 files) | 0 | 42 / 11,837 |
| `SHARED_RENDERING` | 18 / 18,993 | 4 / 2,108 | 0 | 0 | 0 | 22 / 21,101 |
| `SHARED_CODEVIDEO` | 10 / 3,651 | 8 / 2,718 | 0 | 0 | 0 | 18 / 6,369 |
| `SHARED_SECURITY` | 2 / 847 | 7 / 2,657 | 0 | 0 | 0 | 9 / 3,504 |
| `CORE_EDITORIAL` | 191 / 66,526 | 170 / 48,871 | 13,047 | 0 | 69 | 449 / 128,513 |
| `PROJECT_COMPATIBILITY` | 7 / 3,567 | 3 / 2,217 | 0 | 0 | 0 | 10 / 5,784 |
| `VENDORED_THIRD_PARTY` | 23 / 5,475 | 0 | 0 | 0 | 0 | 23 / 5,475 |
| **Total** | **268 / 106,492** | **216 / 70,355** | **16,011** | **6,836** | **69** | **610 / 199,763** |

Notes:

- No production file is `LEGACY_ONLY`. `LEGACY_ONLY` applies at component
  level to 90 LOC of test-only VCM cache-key builders in
  `src/vidcraft/render/cache_keys.py` (zero production callers for
  `vcm_bundle_key`, `scene_frame_key`, `raw_frame_key`, `composite_key`,
  `output_segment_key`).
- The 5,475 vendored LOC includes unrelated font notices/models; VCM-linked
  vendored code is 3,861 LOC (`three-gltf.min.js` 3,840 +
  `THREE_LICENSE.txt` 21).
- **Reconciliation with the earlier 10,669 LOC headline:** the Phase 6.5B
  maintenance table grouped files touched by VCM and therefore counted
  `codevideo` package/worker files and the whole of `codevideo_render.py`
  as VCM-specific. This ownership audit separates files that are exclusively
  VCM (4,782 LOC) from shared codevideo packaging/build code (3,651 LOC)
  that Remotion also imports, and from VCM branches embedded in shared
  rendering files. The 10,669 figure remains a useful "VCM-involved surface"
  upper bound, not the removable amount.

### 3.2 VCM-exclusive production files (4,782 LOC)

| File | LOC | Role |
|---|---:|---|
| `src/vidcraft/render/codevideo_fx.py` | 831 | H3 frame-fx prepare/cache/encode |
| `src/vidcraft/codevideo/primitives.py` | 718 | VCM authoring primitives |
| `src/vidcraft/render/codevideo_contract.py` | 698 | VCM manifest/slot contracts |
| `src/vidcraft/app/codevideo.py` | 675 | Trust/install/build/preview service |
| `src/vidcraft/render/vcm_frame_fx.py` | 653 | H3 managed-Chromium frame loop |
| `src/vidcraft/codevideo/drafts.py` | 440 | Code-video draft workflow |
| `src/vidcraft/render/videoslot.py` | 382 | Video-slot binding/geometry helpers |
| `src/vidcraft/codevideo/model_scene.py` | 191 | Bundled model-scene loader |
| `src/vidcraft/resources/model_scene/orbit.js` | 103 | Product Orbit template |
| `src/vidcraft/render/model_slots.py` | 75 | GLB model-slot loading |
| `src/vidcraft/resources/model_scene/entry.html` | 16 | Model-scene HTML entry |

### 3.3 Shared code that **must not** be deleted with VCM

| Shared dependency | Why it must remain while Remotion/browser features remain |
|---|---|
| `codevideo/{authoring,build,manifest,package,runtime,trust}.py`, `codevideo/worker/{compiler,toolchain}.py` | Imported by `remotion.service`, `probe`, `worker`; `browser_executor` and `browser_thumbnail` use compiler/toolchain/runtime helpers |
| `render/browser_executor.py` (2,105 LOC), `platforms/chromium_linux.py` | Browser executor/sandbox used by VCM, preview, thumbnails and browser tests; `scale_sandbox_for_frames` is shared |
| `codevideo/trust.py` | `TrustStore` is threaded through preview, export, review, director APIs and tests |
| `render/codevideo_render.py` / `codevideo_prepare.py` | Mixed dispatcher: also hosts the Remotion branch, verified-module/isolation flow and generic asset replacement |
| `preview/evaluator.py`, `preview/signature.py`, `render/qa.py`, `render/cache_keys.py` | Shared preview/QA/cache keys; contain both VCM and non-VCM paths (cache keys hash allocator shared by production) |
| `domain/models.py`, `domain/operations.py`, timeline handlers (`structure`, `context`, `coordinator`), `app/interop.py` | `VcmRef`/`Clip.vcm`, `AddVcmClip`/`SetVcm*`, asset replace/revert compatibility. Remotion uses the same model with `backend="remotion"` |
| `cli.py`, `mcp/tools/codevideo.py`, `mcp/server.py` | Mixed command groups/actions: trim VCM sections only, keep generic CLI and `remotion_*` MCP actions |
| `pyproject.toml` extra `codevideo-render = ["playwright>=1.50"]` | Shared by `browser_rendering`, `codevideo`, `thumbnail`, `3d` features |

### 3.4 Dependency and ownership diagram

```mermaid
flowchart LR
  TL[timeline.json / Project model] --> CORE[Core FFmpeg + libass editorial]
  TL --> VCMREF[VcmRef + VCM timeline ops]
  TL --> REMREF[Remotion clip reference]

  subgraph VCM["VCM exclusive: 4,782 prod LOC"]
    H1[H1/H2 overlays + media slots]
    H3[H3 frame-fx loop]
    TRUSTUI[codevideo app / drafts / model scene]
    ORBIT[Product Orbit template + three-gltf vendored]
  end

  subgraph SHAREDCV["Shared codevideo package/build: 3,651 LOC - MUST KEEP"]
    PKG[authoring / build / manifest / package / runtime / worker]
  end

  subgraph SHAREDR["Shared rendering/browser: 18,993 LOC"]
    DISPATCH[codevideo_render / codevideo_prepare dispatcher]
    BROWSER[browser_executor + chromium_linux]
    PREVIEW[preview evaluator / signature]
    QA[qa / preflight / incremental / lowering]
  end

  subgraph SEC["Shared security: 847 LOC"]
    TRUST[TrustStore]
    CHROMIUM[chromium_linux probes]
  end

  subgraph REM["Remotion backend: 2,651 prod + 6,836 integration"]
    REMSVC[remotion service / worker / timeline]
    REMJS[integrations/remotion Node worker]
  end

  VCMREF --> DISPATCH
  VCMREF --> H1
  VCMREF --> H3
  H1 --> BROWSER
  H3 --> BROWSER
  H1 --> PKG
  H3 --> PKG
  TRUSTUI --> PKG
  TRUSTUI --> TRUST
  H1 --> QA
  H3 --> QA
  ORBIT --> H3
  PKG --> TRUST
  BROWSER --> CHROMIUM
  DISPATCH --> PREVIEW
  DISPATCH --> QA
  REMSVC --> PKG
  REMSVC --> TRUST
  REMSVC --> REMJS
  REMSVC --> DISPATCH
  CORE --> QA
  CORE --> PREVIEW
  DISPATCH --> CORE
  REMSVC --> CORE
```

Key edge findings verified by import/call-site tracing:

- Remotion uses `codevideo.authoring`, `build`, `package`, `trust`, `runtime`,
  `worker.compiler.scrubbed_env` and `worker.toolchain.NODE_MIN_MAJOR`
  (`remotion/service.py`, `probe.py`, `worker.py`).
- `render/codevideo_render.py` is not VCM-only: `prepare_codevideo_project`
  imports `remotion.timeline.prepare_remotion_clip_asset` and uses shared
  `_verified_module`, isolation and `_replace_vcm_clip`; direct callers also
  include `preview/evaluator.py`, `mcp/tools/common.py`, `render/qa.py` and
  `model_slots.py`.
- `browser_executor.py` serves nine production modules plus thumbnails; the
  shared `scale_sandbox_for_frames` budget helper is used by H3.
- In `render/cache_keys.py` only `hash_key` has production callers (9
  modules); the five VCM key builders are test-only legacy.

## 4. Feature surface and affected consumers

| Surface | Dependency on VCM | Migration impact if VCM removed |
|---|---|---|
| Package/build/trust/manifest/runtime (`codevideo/*`) | Shared with Remotion; VCM-specific primitives/drafts/model scene | Keep shared modules; remove only VCM wrappers/primitives, or refactor if both backends go |
| Timeline clips and ops (`AddVcmClip`, `SetVcm*`, `VcmRef`, bindings) | VCM-only usage; same schema also carries Remotion backend | Existing `timeline.json` with `.vcm` clips must be pre-rendered and stripped or rejected with a clear migration error; keep schema reader until migration window closes |
| H1/H2 alpha overlays, media slots (model/image/video) | VCM-only | Replace by pre-rendered overlay assets or Remotion/external renderer |
| H3 `effect`/`transition` frame-fx roles | VCM-only | Replace by FFmpeg filters/transitions or Remotion compositions |
| `v2-vcm-overlay` preview and preview browser pool | VCM + Remotion preview fallback share preview code | Keep fallback/preview infrastructure for Remotion; remove only VCM branch after migration |
| Product Orbit first-party template (`org.vidcraft.product-orbit`) | Only bundled first-party `.vcm`; used by acceptance Project C | Must be replaced/migrated before removing VCM |
| MCP `codevideo` actions and CLI `codevideo` / `codevideo draft` groups | Mixed with Remotion actions/groups | Trim only VCM actions/commands; preserve shared tool registration and Remotion commands |
| `codevideo-render` optional extra / `3d` capability | Shared with browser rendering, thumbnail and Remotion | Keep extra or rename; don't delete Playwright until all browser features drop it |
| Asset replace/revert (`app/interop.py`) | Generic compatibility code with small VCM binding roles | Preserve compatibility; remove VCM binding role handling only with schema migration |

**Acceptance consumers:** of Phase 6 projects, only Project C (technical product
showcase, Product Orbit on 1920x1080 30 fps with a GLB binding) uses VCM.
Projects A, B and D use only FFmpeg workflows. Phase 6.5B verified the full
900-frame Product Orbit export (3/3 identical MP4 SHA-256, all frame analyses
clean), so the current acceptance workflow is working but isolated.

## 5. Removal scenarios (estimates, no removal performed)

| Scenario | Fully removable production | Partial embedded removal (estimate) | Production total (estimate) | Tests | Docs / integration | Must keep / blockers |
|---|---:|---:|---:|---:|---:|---|
| **A. Remove VCM, keep Remotion** | 8,643 LOC: 11 exclusive files (4,782) + VCM vendored `three-gltf.min.js`/license (3,861) | ~2,735 LOC net across 18 mixed files (e.g. `codevideo_render` ~900, `codevideo_prepare` ~420, `preview/evaluator` ~220, `cli` ~360, `mcp/tools/codevideo` ~140, `qa` ~130, other ~565 minus ~40 retained contract helpers) | **~11,378 LOC** | 22 files / 10,316 LOC | 2,082 docs LOC | Keep shared codevideo (3,651), security (847), rendering (18,993, partially prunable), compatibility (3,567), Remotion (2,651 + 6,836 integration). Refactor dispatcher to retain verified-module/isolation/replacement + Remotion branch (~270 LOC). Product Orbit must be migrated first. |
| **B. Remove Remotion, keep VCM** | 2,651 Python + 6,836 integration = 9,487 LOC | ~410 LOC embedded in `codevideo_render`, `qa`, `cli`, `mcp/tools/codevideo`, `codevideo_prepare` (production total 3,061 LOC incl. embedded) | **3,061 production; 9,897 production+integration** | 2 files / 1,468 LOC | 882 docs LOC | Keep all VCM/codevideo/render/browser/security/core files. Removes the duplicate Node runtime; retains Product Orbit. |
| **C. Remove both, keep core editor + FFmpeg + thumbnails/browser preview** | 7,433 LOC: VCM exclusive (4,782) + Remotion (2,651) + 6,836 integration + VCM vendored (3,861) | Large refactor of shared dispatcher/preview/QA/CLI/MCP and VCM branches (not separately estimated) | **>17,000 LOC plus refactors** | VCM + Remotion suites (12,784+ LOC) plus shared cleanup | VCM + Remotion docs | Browser stack still needed if browser thumbnails/preview remain; `TrustStore` is threaded through preview/export/review/director APIs and 60 tests, so removing trust requires a deliberate API migration. Shared codevideo package remains unless compiler/toolchain is also refactored out of browser/thumbnail. Highest risk. |

**Interpretation of scenario A (most plausible deprecation path):**

- Roughly half of the "VCM-involved" surface is exclusive and removable; the
  rest is shared packaging/rendering and must be retained for Remotion and
  browser features.
- The removal is mostly deletion plus trimming mixed branches, but two parts
  require real migration work: (1) pre-rendering/migrating persisted projects
  containing VCM clips, and (2) replacing the Product Orbit acceptance scene.
- Estimated engineering effort (engineering judgment, not measured): medium
  for deletion/refactor once migration tooling exists; medium-high for the
  compatibility/migration layer and Product Orbit replacement. No calendar
  estimate is asserted here.

## 6. Deprecation risks and mitigations

| Risk | Impact | Mitigation / current posture |
|---|---|---|
| Existing projects with `.vcm` clips break after removal | Data/interchange regression | Keep `.vcm` reader/schema until migration tool exports clips to ordinary assets; surface clear typed migration error instead of silent failure |
| Product Orbit acceptance regression | Acceptance Project C fails | Replace/migrate Project C before removal; keep golden 900-frame evidence until then |
| Deleting shared codevideo/browser/trust code with VCM | Remotion, thumbnails, preview and API tests break | Treat §3.3 list as protected; require import/call-site audit and full affected suites in any removal PR |
| Security posture regression during refactor | Sandbox/trust bypass | Keep exact-hash trust, `browser_executor` sandbox, `scale_sandbox_for_frames` and policy materialization tests; security review gate for any trust/browser diff |
| Public deprecation warning too early | Noisy warnings/errors for working projects | Do not emit runtime warning in Phase 6.5; add only with a documented migration window after Phase 7A decision |
| Hidden callers of "legacy" cache keys | Cache incompatibility or dead code | Already identified: only `hash_key` has production callers; remove five VCM key builders only with `tests/core/test_cache_keys.py` update |
| Packaging drift | Wheel omits shared modules or ships unused model assets | Verify wheel contents after any split/removal; `vidcraft/codevideo` (13 files), `vidcraft/remotion` (6), `model_scene/*` are currently packaged; `integrations/remotion` is not packaged |

## 7. Deprecation readiness gates

VCM moves from `DEPRECATION_CANDIDATE` toward removal only when **all** gates
below have recorded evidence in the repo. Gates are ordered; no removal PR
may merge with an open earlier gate.

| Gate | Requirement | Evidence / status as of 2026-12-29 |
|---|---|---|
| **G0 — Assessment** | Ownership map, dependencies, removal scenarios, risks and classification documented; historical `FEATURE_FREEZE` preserved | **PASS** — this document + `docs/VCM_MAINTENANCE.md` |
| **G1 — Replacement decision** | Phase 7A evaluation selects an approved replacement/handoff for code-video workloads (or explicitly keeps VCM feature-frozen as a long-term supported island) | **OPEN** — Phase 7A research/evaluation in progress; no production integration decided |
| **G2 — Migration path** | An offline migration command/tool is implemented and verified: render existing `.vcm` clips to ordinary assets, rewrite `timeline.json` to remove VCM refs, preserve asset provenance/trust metadata, and report unmigratable modules/roles | **OPEN** — not implemented in Phase 6.5; design required |
| **G3 — Acceptance migration** | Project C / Product Orbit uses the replacement or pre-rendered asset path; 900-frame/golden evidence updated; Projects A/B/D unaffected | **OPEN** — Project C still uses bundled `.vcm`; 900-frame VCM evidence is the current baseline |
| **G4 — Compatibility window** | `.vcm` reader/schema and CLI/MCP error paths remain available for at least one documented deprecation window; public warning policy announced in release notes | **OPEN** — no runtime warning emitted in Phase 6.5 by policy |
| **G5 — Removal readiness review** | Fresh import/call-site audit matches §3.3 protected list; VCM tests docs/pruning plan; shared browser/trust/Remotion/CLI/MCP tests and wheel packaging verified; security review signed off | **NOT STARTED** — only after G1–G4 |
| **G6 — Removal PR** | Separate PR deletes exclusive files/branches, keeps protected shared code, removes test-only legacy keys, updates docs/STATUS/CAPABILITIES and records LOC delta + test results | **NOT STARTED** |

### Entry/exit conditions for the next phase

- **Keep `DEPRECATION_CANDIDATE` while:** VCM remains feature-frozen and
  functional; only security, trust, reliability and documentation fixes are
  accepted; no new roles/slots/renderers.
- **Move to `DEPRECATED` (with warning/migration window):** G1 replacement
  decision and G2 migration tool are approved and verified; a release note and
  runtime warning point to the migration command.
- **Remove VCM:** G0–G6 all pass; any failure or missing migration coverage
  keeps VCM in place. Re-open to `FEATURE_FREEZE`/active support if the
  replacement proves unworkable or a supported acceptance workflow still
  requires bundled VCM without a migration path.

## 8. Decision and next actions

**Decision:** classify VCM as **`DEPRECATION_CANDIDATE`** with the existing
feature freeze, preserve the earlier `FEATURE_FREEZE` recommendation as
historical evidence, and make **no removal changes** in Phase 6.5.

**Recommended next actions (outside Phase 6.5 merge):**

1. Complete Phase 7A renderer research/evaluation (isolated POCs/benchmarks,
   no production integration) and use its result to resolve Gate G1.
2. When a replacement is chosen, design Gate G2 migration (`.vcm` clips →
   pre-rendered ordinary assets + timeline rewrite) before any public
   deprecation warning.
3. Migrate Project C / Product Orbit and preserve golden evidence (Gate G3).
4. Keep §3.3 protected shared modules untouched by any VCM cleanup PR, and
   re-run the ownership audit immediately before a removal PR (Gate G5).

## 9. Open questions / unverified items

- Actual runtime/quality parity of any replacement on real VCM scenes is
  unverified until Phase 7A POCs run; this assessment does not assume a
  particular renderer wins.
- Migration of persisted trust records and absolute/relative module paths in
  user projects is a design issue not yet specified (G2).
- Cross-platform removal impact on Windows/macOS browser/sandbox packaging is
  not independently verified in this audit (Linux worktree evidence only;
  macOS runtime is `NOT_VERIFIED`).
- Effort estimates in §5 are engineering estimates, not measured patches;
  line ranges inside mixed files must be re-checked when G5 runs.

---

## 10. Phase 7B.2 addendum — isolation record and updated gate status

**Date:** 2026-12-29 · **Baseline:** `master` at `5605536` (Phase 7A merged)
**Branch:** `refactor/phase7b-vcm-runtime-isolation`
**Gate naming:** the gates in §7 are referenced as **VCM-G0–VCM-G6** to keep
them distinct from the renderer gates `RENDERER-G0–RENDERER-G6` in
`PHASE7A_RENDERER_ARCHITECTURE_DECISION.md`.

### 10.1 Confirmed coupling and change

A subprocess that blocks the optional execution modules
(`sys.modules[name] = None`) and then runs ordinary editing showed two eager
import edges on `5605536`:

| Coupling | Chain | Change |
|---|---|---|
| `app.service` imported the VCM browser executor | `app/service.py` → `app/maintain.py` → `app/codevideo.py` → `render/browser_executor.py` | `app/codevideo.py` now imports `BrowserExecutor`/`Rational`/`resolve_browser_sandbox` inside `_render_package_preview` (its only user) |
| Ordinary preview imported the VCM browser executor | `preview/service.py` → `preview/evaluator.py` → `render/browser_executor.py` | `render/frame_contract.py` now owns `FRAME_CONTEXT_VERSION` (re-exported by `browser_executor`); `preview/evaluator.py` imports it from there, uses a `TYPE_CHECKING` import for `SandboxProfile`, and imports `resolve_browser_sandbox` only inside the VCM-only branches |

Verified independent (no change needed): Playwright is lazy; MCP server
startup loads 70 vidcraft modules and no VCM/Remotion/browser modules;
`vidcraft.remotion.{timeline,service,worker}` import successfully with
`browser_executor`, `codevideo_render`, `codevideo_prepare`, `codevideo_fx`
and `vcm_frame_fx` blocked; Remotion imports only shared `codevideo`
infrastructure.

No VCM renderer, template, trust rule, MCP schema or dependency changed.

### 10.2 Before/after (single-run, fresh interpreters, warm cache)

| Metric | Before | After |
|---|---:|---:|
| `import vidcraft.preview.service` | 0.495 s / 49 vidcraft modules | 0.389 s / 44 modules |
| `browser_executor` loaded by preview service | yes | **no** |
| `import vidcraft.app.service` | 0.347 s | 0.303 s |
| `browser_executor` loaded by app service | yes | **no** |
| Production LOC | 98,898 | 98,904 (+6 net: the change is isolation, not deletion) |
| Mandatory deps / optional groups | 13 / 9 | 13 / 9 |
| MCP tools (full / simple) | 42 / 10 | 42 / 10 |

### 10.3 Tests

`tests/core/test_core_runtime_independence.py` (new):
- Scenario A — Playwright/torch/open_clip/faster_whisper/onnxruntime blocked:
  MCP server boots (full 42, simple 10 tools).
- Scenario B — VCM execution modules + all `remotion.*` + Playwright blocked:
  project create, ingest, clip insert, Vietnamese text add, preview frame,
  strict preflight, FFmpeg export, reopen, package + validate all pass.
- Scenario C — Remotion timeline/service/worker import without VCM execution.

Scenario B fails on `5605536` (reproduction of the coupling).

### 10.4 Updated VCM gates

| Gate | Requirement | Status |
|---|---|---|
| **VCM-G0 — Assessment** | Ownership map, dependencies, removal scenarios, risks, classification | **PASS** — §1–§9 above |
| **VCM-G1 — Replacement decision** | Approved replacement/handoff for code-video workloads, or explicit long-term frozen island | **OPEN** — Phase 7B.1 validation does not select a production replacement |
| **VCM-G2 — Migration path** | Verified offline migration tool/path with source preservation and unmigratable reporting | **OPEN** — Phase 7B.3 feasibility POC only; no production migration tool |
| **VCM-G3 — Acceptance migration** | Project C / Product Orbit migrated with updated evidence | **OPEN** — Phase 7B.3 POC classification only |
| **VCM-G4 — Compatibility window** | `.vcm` schema/reader/CLI/MCP error paths kept for a documented deprecation window; warning policy announced | **OPEN** — no runtime warning emitted (policy) |
| **VCM-G5 — Removal readiness review** | Fresh audit vs §3.3 protected list; tests/docs/wheel/security review | **NOT STARTED** |
| **VCM-G6 — Removal PR** | Separate PR deletes exclusive files/branches, keeps shared code, updates docs/STATUS/CAPABILITIES | **NOT STARTED** |

Additional core-independence verification recorded for this addendum
(complements the gates): ordinary editing, preview, export and packaging work
with VCM execution unavailable (Scenario B). Live Remotion runtime verification
is **NOT_TESTED** on this host (no operator-approved Remotion runtime
installed); contract-level Remotion and shared `.vcm` tests pass.

Remaining coupling: `preview/evaluator.py` and `app/codevideo.py` still import
`browser_executor` lazily when VCM content is actually present (that is the
execution path); `render/model_slots.py`, `render/vcm_frame_fx.py`,
`render/codevideo_*` and `render/browser_thumbnail.py` remain VCM/browser
modules. Future removable surface is unchanged from §3.2.
