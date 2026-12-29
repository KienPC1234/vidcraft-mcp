# Phase 7A — Renderer architecture decision record

**Status:** Proposed / research decision (no production integration in Phase 7A)
**Date:** 2026-12-29
**Baseline:** `master` at `69a3826`
**Evidence:** [PHASE7A_RENDERER_EVALUATION.md](PHASE7A_RENDERER_EVALUATION.md) and
`/data/phase7a-evaluation/reports/phase7a_summary.json`
**Scope:** decide evaluation outcome and guardrails; **do not** start Phase 7B
implementation, remove VCM, add a mandatory dependency or change the shipped
render path.

## 1. Decision

1. **Retain FFmpeg 8.0.1 + libass as the primary renderer.** `timeline.json`
   remains the single canonical timeline. FFmpeg is the default for
   cut/overlay/caption/crossfade/audio/long-form workloads and the bit-exact
   reference for QA.
2. **Do not add any new mandatory runtime dependency.** Optional integrations
   remain isolated behind explicit opt-in configuration and are not required
   for installation, tests or normal exports.
3. **Keep Remotion optional/experimental.** It produced decoded-frame
   bit-identical output in the W2/W7 repeats (container hash not compared) and
   offers the richest React authoring, but it was 0.19–0.73× realtime
   (1.17–3.10× slower than HyperFrames across shared workloads) with the
   highest peak tree RSS (up to 7.7 GB) and has a source-available license that
   requires a paid company license for for-profit organizations above 3
   employees. It must not be promoted to default or bundled into core.
4. **Select HyperFrames 0.10.81 as the bounded HTML/kinetic/data/motion
   pilot candidate** for a future optional adapter (thin VCM→HyperFrames
   translation of a documented timeline subset). It was the fastest browser
   engine on every shared workload, is Apache-2.0, required no CDN (GSAP
   vendored locally) and covered W8 (live HTML dashboard) natively. It was
   **not bit-deterministic** (see §5); network isolation around the Node/browser
   POCs was **not enforced (NOT_VERIFIED)**. This is a **pilot candidate only**
   and requires determinism, QA, security/offline and GSAP-license gates before
   any production enablement.
5. **Keep VCM feature-frozen as `DEPRECATION_CANDIDATE`.** No VCM removal and
   no runtime deprecation warning in Phase 6.5/7A. VCM remains the only
   evaluated GLB/Three.js scene path (W6); its 300f container SHA-256 was
   identical to Phase 6.5B evidence. The Phase 7A VCM run used combined tree
   `9b4d847` (only `docs/STATUS.md` + a one-line comment in
   `preview/signature.py` differ from merged `69a3826`; no VCM code changes)
   and sandbox Chromium 1255. Replacement/migration remains gated by the
   separate **VCM-G0–VCM-G6** gates (defined in the Phase 7B VCM assessment
   workstream, not by this record); they are distinct from the
   **RENDERER-G0–RENDERER-G6** gates in §7.
6. **No Phase 7B implementation in this change.** No renderer adapter, MCP
   tool, timeline schema change, packaging change or production route is
   added; only research/decision documentation and external POC evidence.

## 2. Decision matrix

Weights are for VidCraft's current product profile (lightweight local-first
MCP video pipeline with FFmpeg primary, canonical timeline, small-team
commercial licensing constraints). Scores are **expert judgments (0–5)** from
the Phase 7A evidence, not measured units; measured wall/RSS/determinism data
are given beside them. Higher is better; weight sum = 100.

| Criterion (weight) | FFmpeg (primary) | HyperFrames (pilot) | Remotion (optional) | VCM (frozen) |
|---|---:|---:|---:|---:|
| Core editorial coverage (25) | **5** — cuts/overlays/captions/xfade/audio | 4 — subset via HTML/GSAP; adapter needed | 4 — full React authoring; adapter needed | 3 — GLB/3D scenes/overlays |
| Speed on shared workloads (15) | **5** — 0.2–13.3 s; 0.9–5.9× RTF | 4 — 4.5–25.2 s; 0.22–1.43× RTF | 2 — 5.3–78.2 s; 0.19–0.73× RTF | 1 — W6 99 s for 300f (0.10× RTF) |
| Memory footprint (10) | **5** — 63–3091 MB tree peak | 3 — 2.3–4.4 GB | 2 — 1.7–7.7 GB | 4 — 1.9 GB |
| Determinism / reproducibility (15) | **5** — W2/W7 bit-identical | 2 — 362/450 & 56/300 frames varied | **5** — W2/W7 decoded frames identical (container hash not compared) | **5** — 300f SHA-256 identical to Phase 6.5 |
| Authoring expressiveness for DOM/data/3D (10) | 1 — filter scripting is brittle | **5** — HTML/CSS/SVG/GSAP | **5** — React/CSS/SVG | 3 — GLB/3D via VCM modules |
| Licensing / commercial fit (10) | 4 — GPL build + codec patents separate | **5** — Apache-2.0 (GSAP license review) | 2 — paid company license >3 employees | 5 — first-party |
| Maintenance / integration cost (10) | **5** — already shipped | 3 — needs adapter + browser isolation + determinism work | 3 — exists as optional integration, heavier stack | 2 — feature-frozen, large bespoke surface |
| Offline/local operation (5) | **5** — no network | 4 — local assets after vendoring GSAP; isolation NOT_VERIFIED | 4 — local browser/bundle; isolation NOT_VERIFIED | **5** — sandboxed local browser |
| **Weighted total / 500** | **450** | **370** | **345** | **330** |

Reading the matrix:

- FFmpeg wins on the weighted total (450/500); the decision does not replace
  it or introduce a new mandatory engine.
- HyperFrames leads the non-primary engines (370/500) because speed,
  expressiveness and license outweigh its determinism weakness; it is the
  preferred pilot candidate **if** determinism/QA gates are met.
- Remotion (345/500) remains optional/experimental: strong authoring and
  determinism, but speed, memory and license cost block default status.
- VCM (330/500) is retained for its unique GLB capability but remains
  feature-frozen/deprecation-candidate.

## 3. Per-workload recommendation

| Workload class | Recommended primary | Optional HTML/React | Notes |
|---|---|---|---|
| W0/W1 startup, cuts, overlays | **FFmpeg** | Not needed | FFmpeg 0.2–1.8 s vs 4.5–27.5 s browser |
| W2 vertical Vietnamese captions | **FFmpeg + libass** | HyperFrames for kinetic typography/rich wrapping | FFmpeg 4.2 s; watch ASS wrapping style; browser 15.7–43.2 s |
| W3 code/explainer animation | Optional HTML engine (HyperFrames first) / FFmpeg fallback | **HyperFrames** | Scripted FFmpeg was slow (13.3 s) and brittle; HyperFrames 8.4 s |
| W4 product 2.5D motion | FFmpeg for simple 2D; HTML for CSS 3D/layout | HyperFrames (or Remotion if React team) | True GLB 3D stays VCM |
| W5 long-form crossfades | **FFmpeg** | No | FFmpeg 6.4 s vs HyperFrames 25.2 s vs Remotion 78.2 s |
| W6 GLB 3D product scene | **VCM (frozen)** | N/A in this evaluation | Only evaluated path; replacement gated by separate VCM-G0–VCM-G6 gates (not defined here) |
| W7 data/motion graphics | HTML/SVG recommended; FFmpeg for simple charts | **HyperFrames** | HyperFrames 8.4 s, easy authoring; Remotion 13.8 s |
| W8 HTML dashboard capture | Browser HTML engine required | **HyperFrames** (Remotion if React needed) | FFmpeg N/A; HyperFrames 9.85 s vs Remotion 14.75 s |

## 4. Architecture boundary (future optional pilot, not implemented)

If Phase 7B is approved, preserve these boundaries:

- **Canonical timeline unchanged:** `timeline.json` remains the source of
  truth; a new optional clip/overlay authoring type or adapter input is
  additive, never a second timeline. No changes to existing FFmpeg render
  semantics or cache keys are required for non-users.
- **Thin adapter, explicit subset:** VCM→HyperFrames adapter translates only a
  documented subset (e.g., HTML/CSS/SVG/GSAP motion overlays or code/explainer
  scenes) into a deterministic composition; unsupported features must produce
  a typed refusal, not silent pixel drift.
- **Isolation and offline:** run the Node/browser CLI in a sandboxed subprocess
  with no network, pinned package/browser versions, vendored assets/GSAP, and
  telemetry disabled; mirror existing `SandboxProfile` / `no_net` discipline.
  Node/browser installs stay optional (not in core `pyproject.toml` or default
  install).
- **Determinism contract:** require either bit-exact decoded-frame output
  (preferred; FFmpeg/Remotion/VCM show it is achievable) or a documented,
  bounded QA pixel tolerance with explicit non-determinism warning. Never
  claim deterministic cache keys for an engine whose output is not
  reproducible.
- **QA/provenance:** reuse FFprobe/framemd5/contact-sheet/audio checks;
  container duration rounding (AAC priming seen in Remotion) must be
  normalized/accepted by explicit tolerance; record engine/browser versions,
  seed/config, input asset hashes and composition source hashes.
- **No silent dependency:** missing Node/browser/engine must fall back to the
  existing FFmpeg path with a clear typed reason and no data loss.
- **Licensing gates:** HyperFrames Apache-2.0 notice retention; GSAP license
  review; Remotion commercial-license confirmation for target users; FFmpeg
  GPL build/codec patent review for distribution.

## 5. Risks and mitigations

| Risk | Evidence / impact | Mitigation / gate |
|---|---|---|
| HyperFrames non-bit-determinism | 362/450 (W2) and 56/300 (W7) decoded frames differed across repeats; PSNR 37.4–96.9 dB | Gate RENDERER-G2: isolate cause (workers=1 / software raster / docker); require bit-exact or QA tolerance; keep FFmpeg as reference |
| Browser memory blow-up | HyperFrames 2.3–4.4 GB, Remotion 1.7–7.7 GB tree RSS at workers=4 | Fixed worker cap, process-tree isolation/monitoring, refuse large jobs or scale workers; document minimum RAM |
| Remotion license cost | Source-available; company license >3 employees | Keep optional/experimental; not bundled or default; user-provided install/license; no commercial deployment without review |
| GSAP license / CDN dependency | Templates reference jsDelivr CDN; GSAP Standard license terms | Vendor local file, record license, review commercial terms, forbid runtime CDN in offline mode |
| HyperFrames loudness/FFmpeg mismatch | `doctor` claims loudness parity only on FFmpeg 8.1.2; host has 8.0.1; NOT_VERIFIED | Gate RENDERER-G3: pin/verify FFmpeg in adapter runtime or disable loudness normalization; compare audio QA |
| VCM removal regression | VCM-only GLB path W6; 300f output bit-identical to Phase 6.5 | Keep VCM frozen and covered by trust/isolation tests; no removal until replacement + migration gates |
| Adapter drift/scope creep | Browser engines support only subset today | Typed refusals, documented subset, no second timeline, contract tests before enablement |
| Codec/patent licensing | H.264/AAC patents separate from OSS licenses | Legal review before distribution; not solved by software license choice |

## 6. Sensitivity analysis

Weighted totals are robust to reasonable weight changes (all totals / 500):

- **Baseline weights (above):** FFmpeg 450, HyperFrames 370, Remotion 345,
  VCM 330.
- **Speed+memory heavy (speed 30, memory 20, core 20; others scaled
  proportionally):** FFmpeg remains clearly first (~470); HyperFrames stays
  second (~368); Remotion narrows its margin over VCM (~297 vs ~290) under
  browser wall/RSS penalties and W6's slow 99 s, but remains below
  HyperFrames. Remotion does not drop below VCM in this scenario.
- **Expressiveness+determinism heavy (expressiveness 20, determinism 25,
  license 5; others scaled proportionally):** FFmpeg still first (~415);
  Remotion rises to second (~389); HyperFrames falls to third (~360) because of
  its determinism score; VCM fourth (~345). If HyperFrames determinism were
  fixed, it would gain ~75 points and overtake the non-primary engines
  (~435), reinforcing determinism as its key gate.
- **License-first for a large commercial team:** HyperFrames (Apache-2.0,
  GSAP review) becomes the clear non-primary winner; Remotion would require a
  paid license and stays optional.
- **If the product is React-centric with a small (≤3 employee) team:** Remotion
  becomes a reasonable optional authoring choice on ergonomics/determinism,
  but its 1.17–3.10× wall time vs HyperFrames (1.3–17× vs FFmpeg on shared
  workloads) and 7.7 GB peak RSS still exclude it from default long-form/caption
  workloads.
- **If HyperFrames determinism cannot be fixed cheaply:** it does not become
  default; keep FFmpeg primary, limit any pilot to previews/offline authoring
  or QA-tolerant non-critical overlays, and retain Remotion as the
  deterministic browser fallback (license permitting) or continue VCM for 3D.
- **If a GLB replacement is required:** no non-VCM engine in this evaluation
  can replace W6 without adding a Three.js/model pipeline; VCM stays until a
  dedicated replacement is proven.

## 7. Gates and next steps (Phase 7B prerequisites; not started)

| Gate | Condition | Status |
|---|---|---|
| **RENDERER-G0 — Evidence complete** | Fixtures, POCs, benchmarks, raw logs/JSON/MP4/contact sheets, compact+full evidence bundles, independent review recorded | **MET** for Phase 7A (this PR); archives verified in the Phase 7B evidence root |
| **RENDERER-G1 — Architecture direction accepted** | Owner accepts direction: FFmpeg primary, HyperFrames experimental pilot candidate, Remotion optional/experimental, VCM `DEPRECATION_CANDIDATE`; no licensing sign-off and no production integration implied | **ACCEPTED (owner direction)** — this does not close RENDERER-G2–G6 |
| **RENDERER-G2 — HyperFrames determinism** | Repeat run bit-identical, or documented bounded QA tolerance + root cause; workers/raster config pinned | **OPEN** — measured non-bit-deterministic in Phase 7A; investigated in Phase 7B.1 |
| **RENDERER-G3 — Runtime/audio parity** | Pin/verify FFmpeg 8.1.2+ (or disable loudness), offline vendored GSAP, sandbox/no-network, audio QA parity | **OPEN / NOT_VERIFIED** — investigated in Phase 7B.1 |
| **RENDERER-G4 — Licensing sign-off** | Apache-2.0/GSAP/Remotion/FFmpeg build + codec patent review recorded | **OPEN** — engineering assessment only, no legal approval |
| **RENDERER-G5 — Adapter contract** | Thin timeline subset adapter with typed refusals, provenance, QA fixtures, fallback to FFmpeg, no second timeline | **NOT_STARTED** (not authorized) |
| **RENDERER-G6 — Cross-platform CI** | Linux + Windows browser-engine smoke tests; macOS status explicitly documented | **NOT_VERIFIED** (Linux only in Phase 7A) |

Gate names carry the `RENDERER-` prefix to keep them distinct from the separate
`VCM-G0–VCM-G6` replacement/migration gates; neither set implies the other.

Phase 7B, if approved, should start only with RENDERER-G1–G4; any prototype must remain
opt-in and outside the default install. If gates are not met, the safe default
is to keep the current architecture unchanged (FFmpeg + frozen VCM) — a valid
outcome of Phase 7A.
