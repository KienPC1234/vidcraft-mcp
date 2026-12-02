# EXPANSION capability matrix — evidence-based (Wave 0, EXP-01)

Base SHA: `206991a7295e717ec3d99ea46f474de48b7f7e9d` (master, clean tree).
Host for this audit: Linux, Python 3.14.6, ffmpeg 8.0.1, node v24.21.0,
esbuild 0.21.0, tailwind 4.3.5, `uv run vidcraft-doctor` = GREEN with
`codevideo render=no` (Playwright Python package NOT installed on this host).

Legend: IMPLEMENTED = code + test executes on this host. PARTIALLY_IMPLEMENTED =
code exists, gaps documented. MISSING = no execution path (honest refusal).
BLOCKED_BY_DEPENDENCY = needs something not present. NEEDS_VERIFICATION = code
exists but was not executed here (other OS, missing optional dep).

## 1. VCM composition system (Wave 2 scope)

| Area | Status | Evidence |
|---|---|---|
| `.vcm` package build/validate/trust | IMPLEMENTED | `codevideo/build.py`, `manifest.py`, `trust.py`; `test_vcm_build.py`, `test_codevideo_trust.py` green |
| Controlled TS/TSX + Tailwind worker (offline, pinned) | IMPLEMENTED | `codevideo/worker/*`; STATUS.md "tested" |
| Roles scene/overlay/title/generator/composition/audio_visualizer | IMPLEMENTED | `codevideo_render.ROLE_EXECUTORS` maps them to `"browser"`; `supported_roles()` |
| Roles `effect` / `transition` | MISSING (honest) | `ROLE_EXECUTORS` maps both to `None`; `role_capability()` returns `advertised: False` with reason; never faked |
| Multi-scene composition (typed scene graph, scene ordering, durations) | MISSING | No `Composition`/`Scene` model in `codevideo/`; manifest has single-entrypoint `composition` role only |
| Nested compositions / precompositions | MISSING | No nesting model; `_inline_mount` exists for timeline nested sequences only (different concern) |
| Deterministic `render_frame(composition, frame_index)` | MISSING | Browser path renders overlay video/files, not random-access frame evaluation |
| Reusable component library (titles, lower-thirds, charts) | MISSING | No shared component set; `presets/effects.yaml` covers filter effects, not code components |
| VCM media slots (image+video bound into HTML) | PARTIALLY_IMPLEMENTED | Paint path tested on Linux CI host per STATUS.md; `_unsupported_bindings` still rejects bindings on the hybrid path; `src_in` trim of bound source NOT applied (STATUS.md known limitation) |

## 2. RenderIR v2 execution (Wave 3 scope)

| Area | Status | Evidence |
|---|---|---|
| Typed DAG models + validation + toposort | IMPLEMENTED | `render/ir_v2.py` (455 lines); `test_render_ir_v2.py` green |
| Timeline lowering timeline→v2 plan | PARTIALLY_IMPLEMENTED | `render/lowering.py` (1249 lines); emits source/concat/blend/audio/caption/adjustment/effect/transition/duck/loudness nodes but marks effects/masks/motion/speed/transform/speed_curve as `UNSUPPORTED_FEATURE` block diagnostics |
| Segment planner + content-addressed cache keys | IMPLEMENTED | `render/planner.py`, `cache_keys.py`, `cache_store.py`; `test_planner.py` green |
| V1-vs-V2 parity harness | IMPLEMENTED (tests only) | `test_render_parity.py` — semantics comparison, no executor |
| V2 executor (consumes plan, produces media) | MISSING | No `executor_v2` module; export path runs v1 `compiler` + `ffmpeg_backend` |
| Typed backend interfaces (frame/audio buffer contracts) | MISSING | `ir_v2.py` declares port types as strings (`PortType` literal), no buffer-ownership/lifetime contracts yet |

## 3. Thumbnail engine (Wave 1 scope)

| Area | Status | Evidence |
|---|---|---|
| Dedicated thumbnail composition schema | MISSING | No `thumbnail` module; closest is `frames.contact_sheet` (footage analysis aid, not a composition) |
| Static HTML→PNG still capture path | NEEDS_VERIFICATION | `browser_executor.py` (1104 lines) exists, but `probe_render().configured` is False here (no Playwright) — cannot execute on this host |
| Pillow still-image pipeline (offline, deterministic) | IMPLEMENTED (as library) | `render/image_dsp.py` (`apply_stack`, `match_reference`, `export_image` JPEG/PNG/WEBP); `test_image_color.py` green |
| Footage frame extraction at timestamp | IMPLEMENTED (as library) | `render/frames.grab_frames`; `media` scan/storyboard tools; `test_footage.py` green |
| Typography tokens / brand kits / safe areas | PARTIALLY_IMPLEMENTED | `resources/formats.yaml` has canvas profiles + `safe` margins; ASS subtitle path has font stack + fallbacks (`subtitle_ass.py`); no shared design-token module |
| Vietnamese/multilingual glyph rendering | IMPLEMENTED (ASS path) | `test_ass_unicode.py` covers đ ơ ư ă â ê ô; Pillow path needs per-font verification (DejaVu Sans present) |
| Reusable thumbnail templates / variants | MISSING | No template set |

## 4. Hybrid HTML + raw video effects (Wave 4 scope)

| Area | Status | Evidence |
|---|---|---|
| Typed video frame input ports (A/B) | MISSING | VCM manifest `PortType` enum exists as *declared* values, but `effect`/`transition` roles have no executor and `_unsupported_bindings` rejects media bindings on the hybrid path |
| VCM source-frame effect (A→A) | MISSING | `role_capability("effect")` → `advertised: False`, executor None |
| VCM two-input transition (A+B→output) | MISSING | Same as above for `"transition"` |
| Alpha/color compositing contracts | PARTIALLY_IMPLEMENTED | `AlphaMode`/`ColorSpace` literals on `IRNodeV2`; `blend` node declared; no straight/premultiplied execution contract, no gamma documented |
| Overlay compositing (code over video) | IMPLEMENTED | `_render_alpha_overlay` in `codevideo_render.py`; overlay tests green (where browser available) |

## 5. Advanced editing (Wave 5 scope)

P1 editor scope is IMPLEMENTED and tested (AGENTS.md §6: ripple/slip/slide/roll,
EQ/denoise/compressor, sidechain ducking, loudnorm, freeze/reverse, chroma key,
wipe/slide, blend modes, Ken Burns, motion keyframes, HDR tonemap/passthrough,
speed ramps, volume envelopes, ASS karaoke, LUT assets, Pillow image stack,
tracked masks, SRT import, media.scan, post-export QA, collage, J/L cuts,
nested sequences, multicam). Wave 5 must EXTEND `effects/registry.py`,
`image_dsp.py`, `domain/operations.py` — never a second editor.

## 6. Agent Skills (Wave 6 scope)

| Area | Status |
|---|---|
| `skills/` directory | MISSING (no directory) |
| SKILL.md packages (8 planned) | MISSING |
| Skill evaluation fixtures | MISSING |
| MCP tools referenced by skills | IMPLEMENTED (36 `@mcp.tool` handlers in `mcp/server.py`, all typed via `mcp/contracts.py`) |

## 7. Public MCP contracts (must stay stable)

`project_create/list/open/maintain`, `codevideo`, `asset_ingest/inspect`,
`timeline_get/patch`, `effect_catalog/inspect`, `timeline_history`,
`job_get/cancel`, `settings_open/status/provider_test/capabilities`,
`render_compile/storyboard/preview/export`, `media_scan`,
`footage_analyze/storyboard/inspect/select/track/detect/search`,
`transcript_transcribe`, `qa_inspect`, `ai_status/model`.
Rule: no new MCP tool without Lead approval; prefer typed ops / effect_ids.

## 8. What this host cannot verify

- Browser/Chromium rendering (no Playwright package) → any browser-dependent
  acceptance gate is NOT_VERIFIED here and must pass on a host with
  `playwright install chromium`.
- Windows/macOS behavior → NOT_VERIFIED (Linux only here).
- GPU/WebGL paths → BLOCKED_BY_DEPENDENCY (no GPU here) → stay `experimental`.
