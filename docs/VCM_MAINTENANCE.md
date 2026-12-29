# VCM maintenance assessment (Phase 6.5B)

> **Current policy classification (Phase 6.5): `DEPRECATION_CANDIDATE`.**
> VCM remains feature-frozen: security, trust, reliability and documentation
> fixes only. The Phase 6.5B `FEATURE_FREEZE` recommendation below is
> preserved as historical evidence; the formal deprecation readiness
> assessment, refined ownership map, removal scenarios and gates are in
> [`docs/engineering/VCM_DEPRECATION_ASSESSMENT.md`](engineering/VCM_DEPRECATION_ASSESSMENT.md).
> No VCM removal or public deprecation warning is included in Phase 6.5.

VCM (Video Composition Modules, `.vcm` browser-html packages) is the
browser-rendered code-video subsystem. This assessment records its measured
footprint, its shared infrastructure and overlap with FFmpeg/Remotion, the
projects that depend on it, and a maintenance recommendation. Measurements
are repository line counts (`wc -l`) on the Phase 6.5B branch after the
long-render reliability fix, excluding blank/generated media and evidence
outside Git.

## Measured footprint

### VCM-specific production code

| Area | Files | LOC |
|---|---|---:|
| Package/build/trust/manifest/drafts/model scene/worker compiler (`src/vidcraft/codevideo/*.py`, `worker/*.py`) | 13 | 5,098 |
| VCM runtime and hybrid render pipeline (`render/codevideo_{contract,fx,prepare,render}.py`, `render/vcm_frame_fx.py`, `render/model_slots.py`, `render/videoslot.py`) | 7 | 4,521 |
| Code Video app service and MCP tool (`app/codevideo.py`, `mcp/tools/codevideo.py`) | 2 | 931 |
| Product Orbit first-party template (`resources/model_scene/orbit.js`, `entry.html`) | 2 | 119 |
| **Total VCM-specific production** (excludes 3,840-line vendored `three-gltf.min.js`) | **24** | **10,669** |

The render pipeline includes the Phase 6.5B budget-scaling helper
(`scale_sandbox_for_frames` in `render/browser_executor.py`), which is shared
browser infrastructure.

### Shared infrastructure (not VCM-only)

- `src/vidcraft/render/browser_executor.py` (2,105 LOC) and
  `src/vidcraft/platforms/chromium_linux.py` (493 LOC): managed Chromium
  lifecycle, deterministic shims, request guard, bwrap/prlimit/cgroup
  sandbox, process-group cleanup. Used by VCM rendering, VCM preview frames,
  thumbnails and browser tests.
- `src/vidcraft/codevideo/runtime.py` and the diagnostics/security capability
  probes report managed-browser and sandbox availability.
- `src/vidcraft/render/codevideo_prepare.py` reuses `TrustStore`, FFmpeg
  encode helpers and preview-frame staging; `preview/evaluator.py` (1,178
  LOC) calls VCM prepare/capture when a timeline has VCM clips.
- FFmpeg delivery (`ffmpeg_backend`, incremental cache, QA/preflight) is not
  duplicated by VCM: VCM pre-renders a clip into an ordinary video asset and
  hands it to the existing FFmpeg path.
- `src/vidcraft/remotion/*` (about 2.65k production LOC) is a parallel
  optional backend behind the same `.vcm` trust/manifest/asset-replacement
  contract; it has its own Node worker and tests and does not use the
  Chromium frame loop.

### Test footprint

| Suite | Files | LOC |
|---|---:|---:|
| Dedicated VCM / Code Video / model-3D regression tests (including `test_vcm_*`, `test_codevideo_*`, `test_model_3d.py`, `test_hybrid_vcm_render.py`, `test_wave5_hybrid_export.py`, `test_wave6_fx_roles.py`, `test_wave7_vcm_neighbor.py`, `test_wave8_vcm_*.py`, `test_phase65b_browser_budget.py`) | 18 | 8,230 |
| Shared browser/sandbox/isolation/security tests (`test_browser_executor.py`, `test_sandbox.py`, `test_wave12_isolation.py`, `test_wave13_security.py`) | 4 | 1,949 |
| Remotion adapter tests (separate backend) | 2 | 1,468 |

Browser-dependent VCM tests skip when Playwright's managed Chromium is not
configured; trust, manifest, preflight, budget and cleanup tests are pure and
always run. The 900-frame acceptance render is documented evidence outside the
normal test suite, not a CI test.

## Overlap with FFmpeg and Remotion

- **FFmpeg:** overlap is at the asset boundary, not renderer logic. H1/H2
  produce QTRLE alpha movies; H3 produces opaque H.264; both are composited
  and delivered by the existing FFmpeg pipeline. FFmpeg stays the delivery
  default and no VCM-specific compositor exists. Long VCM loops do consume
  the shared browser sandbox and FFmpeg encode budget, which is why the
  Chromium `prlimit --cpu`/wall budget had to scale with frame count.
- **Remotion:** overlap is the `.vcm` package/trust contract and the
  `prepare_codevideo_project` replacement branch. Remotion has a separate
  Node worker/worker sandbox and separate tests; the Chromium sandbox budget
  fix does not apply to it. Maintaining two optional code-video runtimes is
  the main long-term duplication cost.
- **Interactive preview:** `v2-vcm-overlay` uses the shared
  `capture_overlay_frame`/browser pool; FFmpeg v1 remains the fallback
  reference.

## Affected projects and features

- **Phase 6 acceptance:** only Project C (technical product showcase) uses
  VCM: the bundled Product Orbit `org.vidcraft.product-orbit` scene on a
  1920x1080 30 fps timeline with a GLB model binding. Projects A, B and D use
  only ordinary FFmpeg workflows. Phase 6.5B verified the full 900-frame
  Product Orbit export that previously failed around frame 398/510.
- **MCP/features:** `codevideo` actions (`model_scene`, build/inspect/trust
  request, preview), `timeline_patch add_vcm_clip`, VCM H1/H2 overlays and
  media slots, H3 `effect`/`transition` frame-fx roles, `v2-vcm-overlay`
  preview and the optional Remotion backend.
- **External tools:** the Product Orbit template is the only bundled
  first-party `.vcm`; Sculta output enters as ordinary GLB/PNG assets.

## Decision

| Option | Meaning | Fit with current evidence | Verdict |
|---|---|---|---|
| **KEEP** | Continue investing in new VCM features and expansion | Weak: VCM is ~10.7k production LOC plus ~10.1k dedicated test LOC, is security-sensitive (browser execution + exact-hash trust), and only one acceptance project uses it. | Reject for now |
| **FEATURE_FREEZE** | Keep existing capabilities; accept only security, trust, reliability and documentation fixes; no new VCM feature scope | Strong: the 900-frame failure was a bounded budget bug, now fixed and covered by deterministic tests; current feature set meets the acceptance use case; preserving trust/isolation avoids regression risk. | **Historical Phase 6.5B recommendation** (now folded into `DEPRECATION_CANDIDATE` / feature-freeze policy) |
| **ISOLATE** | Split VCM into an optional installable extra/subpackage with separate release cadence | Plausible later: `codevideo/` and `render/codevideo*.py` are already mostly separated, but packaging/skill/CLI churn is not justified while the module is still used by the default Product Orbit workflow. | Defer; revisit if optional-extra packaging becomes a goal |
| **FUTURE_DEPRECATION_EVALUATION** | Plan removal/replacement (FFmpeg/Remotion/external handoff) | Premature: Product Orbit 900-frame export is a working differentiator and Remotion is not a drop-in replacement for the accepted workflow. | Keep as a formal review trigger, not a decision |

**Historical recommendation (Phase 6.5B): FEATURE_FREEZE.** Keep the exact-hash trust gate, sandbox
isolation and long-render reliability fixes; do not add new VCM roles, media
slot types or renderers. Re-open the decision if (a) no production or
acceptance workflow uses VCM for two consecutive phases, (b) the managed
Chromium/Playwright or sandbox stack cannot be kept working on a supported
host, or (c) maintenance of the shared browser + two code-video backends
exceeds the value of the Product Orbit workflow. In that case run a
FUTURE_DEPRECATION_EVALUATION with a concrete migration path (Remotion or
pre-rendered external handoff).

**Current classification (Phase 6.5): `DEPRECATION_CANDIDATE`.** The
FUTURE_DEPRECATION_EVALUATION has been performed in
[`docs/engineering/VCM_DEPRECATION_ASSESSMENT.md`](engineering/VCM_DEPRECATION_ASSESSMENT.md);
feature freeze continues and removal is gated on replacement and migration
evidence.
