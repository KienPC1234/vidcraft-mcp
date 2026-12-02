# VIDCraft-MCP: MASTER PLAN v3.4 Editor-First (revised)

Non-linear editor headless driven by an AI agent. Local-first, deterministic,
open-source. This revision replaces the v3.3 priority order: build a real
editing core for video, photo, and audio first; machine-learning models come
later as optional extras, never as default dependencies.

Date: 30/11/2026 — Status: living spec. M0/M1 core, P1 editor ops, Batch A (auto-deinterlace, transcript search, snapping, J/L), Batch B (nested sequences, manual multicam), background job queue, and the visual footage engine (footage.analyze/storyboard/inspect/select, no ML) are implemented and golden-tested; M3 providers and M4 packs remain planned.
Every claim about what exists is verified by the test suite in this repo.
Anything without a test is marked planned, not shipped.

## 0. Decisions carried over and closed

1. `timeline.json` is the canonical edit state. Agents send typed operations;
   the backend commits atomic transactions with revision locking. Done.
2. Rational time (integer frames, `{fps_num, fps_den}`). Done, tested for
   30000/1001.
3. Render engine is a compiler: timeline -> RenderPlan IR -> one ffmpeg-python
   graph -> pinned ffmpeg 7 binary. No raw filter strings from agents. Done.
4. Source files are immutable. Copy mode duplicates into `source/`; link mode
   stores a reference plus sha256 with relink support. Done.
5. Workspace is separate from source code (`VIDCRAFT_WORKSPACE`, manifest
   `.vidcraft/project.json`, sqlite registry as index only). Done.
6. Secrets never cross the MCP boundary (OS keychain first, restricted file
   fallback, status booleans only). Done.
7. License decided: AGPL-3.0-only for our code. FFmpeg stays an external
   GPL binary invoked as a separate process. See §13.
8. Package layout decided: `src/vidcraft/` (this repo). The `src/vidcraft_mcp/`
   layout in earlier drafts is not adopted; renaming would break the API
   without user value.
9. Tool inventory decided: small typed tools per concern (actual list in §9),
   not one mega-tool and not 17 renamed endpoints. Renaming stable tools is
   rejected as churn; convergence happens through shared operation schemas.

## 1. Product goal and non-goals

VIDCraft-MCP is a headless NLE: from local video, photos, and audio, an agent
can create and edit a multi-track timeline (trim, split, move, transform,
crop, color, text, transitions, keyframed motion, audio mix), preview cheaply,
and export. The user can undo, inspect before/after, and move the project to
another machine.

Not a ffmpeg wrapper: every operation is modeled, schema-typed, validated,
previewed, versioned, QA-gated, and documented with support limits.

Out of scope for the editor core: speech recognition, semantic understanding,
generative media, cloud inference, trend or virality claims.

## 2. Dependency policy (enforced, not aspirational)

Core (always installed, deterministic, no model weights):

| Purpose | Package | Why |
|---|---|---|
| MCP server | fastmcp | stdio/HTTP transport |
| Schemas | pydantic v2 | typed tool I/O, operation validation |
| Filter graphs | ffmpeg-python | typed graph construction, auto-escaping, list-args execution |
| Decode/encode | ffmpeg 7 binary (pinned, probed) | single render backend |
| Frame sampling, tiling, histograms, LAB transfer | opencv-python-headless, numpy | classical CV, no models |
| Photo executor, contact sheets, fixtures | Pillow | pure imaging |
| Audio DSP (peaks, silence, clipping, DC) | soundfile, numpy | libsndfile wheels, no models |
| Config files | tomli-w, pyyaml | user config, presets |
| CLI | click | human entry points |

Classical DSP explicitly allowed in core: silencedetect/blackdetect/
freezedetect (ffmpeg filters), RMS/waveform/spectrogram views (numpy),
Laplacian sharpness, pHash duplicates, Reinhard-style histogram transfer.
None of these understands content; all of them report measurements.

Optional extras (never default):

| Extra | Contains | Loads |
|---|---|---|
| `settings` | keyring | OS credential store; fallback file otherwise |
| `image-large` | pyvips | batch/large-photo backend after POC wins |
| `stt`, `vision`, `interop` | faster-whisper, open-clip, OTIO | P3 intelligence / interchange |

Banned from default install: torch, transformers, whisper weights, CLIP
weights, YOLO weights, diffusion models, cloud SDKs. A fresh `uv sync`
must work offline after the first fetch and must never download weights.

## 3. Architecture as built

```text
[MCP clients]
        |
[MCP facade: typed tools, no raw execution, no secrets]
        |
[app/services: projects | assets | maintain]   [config: manager, secrets, diagnostics]
        |                                                   [gui: Tkinter, separate process]
[domain: timing, models, operations, image_edits, errors]
[timeline: atomic transactions, diff, history]
        |
[compiler: normalize -> RenderPlan IR (video+gap | overlay | text | audio)]
        |
[ffmpeg backend (ffmpeg-python graph, pinned binary)]  [Pillow executor]  [libass]
[OpenCV sampler]  [numpy/soundfile audio DSP]  [signal scan (ffmpeg filters)]
        |
[storage: manifests, revisions, sqlite index, jobs, cache with hash keys]
        |
[user workspace, outside the repo]
```

Rules: backends own all filter construction; agents never see ffmpeg strings.
The compiler is the single place where editorial decisions become render
decisions. The Pillow executor and the ffmpeg path consume the same validated
image stack. Preview may compress more but must never differ in order,
timing, layout, or typography for supported backends.

## 4. Workspace and portability (built)

Layout per project: `.vidcraft/{project.json, timeline.json, timeline.vN.json,
assets.json, branches/}`, `source/` (copy mode), `renders/` (rebuildable),
`exports/` (deliverables). Registry `projects.sqlite` is an index; deleting it
only triggers a manifest rescan. Link mode stores absolute references plus
sha256; `relink` finds moved files by name and size. `package` zips without
caches; `cleanup` deletes rebuildable files; `health` reports offline assets,
dangling refs, and revision counts. `retarget` switches canvas within the same
frame rate. Save path is temp-file plus atomic replace on the same filesystem.

Media modes: copy (portable), link (reference), mixed per asset. Cache is
content-hashed and LRU-deletable; changing a caption never re-renders audio,
changing music never re-renders picture (segment cache keys include effect,
transform, speed, and stack hashes).

## 5. Timeline operations (status)

P0 shipped and tested: add/remove/replace/duplicate clip, trim in/out, split,
move, insert/overwrite with gap policy, enable/disable, lock/mute with
enforcement, markers, speed 0.25-4 constant, fades, transform
(fit/fill/position/zoom/rotate/flip), add/import text (SRT import expands to
cues server-side), set/validate transitions, branch/revert/history, dry-run
with diff, conflict and idempotency handling.

P1 next: ripple insert/delete with locked-track and sync protection, slip,
slide, roll (all shipped, tested), J/L audio overlap editing via atomic
`jcut` (video/audio split at different frames, shipped, tested), edge/marker
snapping via `snap_frames` on insert/move/duplicate (shipped, tested),
nested sequences by reference via `mount_sequence` (compile-time inline,
cycle/depth-gated, shipped, tested), manual multicam via `multicam_group` /
`multicam_cut` on one video track (shipped, tested), tracked masks via
`mask_track_add` / `mask_track_clear` with classical `footage_track` assist
(camera/box, shipped, tested), per-clip caption faces via `set_caption_font`
(shipped, tested), video motion pan (x/y crop offsets, fill
mode) and opacity fades (shipped, tested), HDR-to-SDR tonemap delivery via
`transform.tonemap` (shipped, tested; no HDR output claimed), aspect retarget
with layout pass (retarget exists for canvas; overlay re-layout is P1).

P2 later: variable speed curves, freeze beyond hold, tracked masks, optical
flow, chroma key, frei0r adapter only if the linked build is proven.

Invariants enforced today: no zero-length clips, no overlap outside audio
(audio overlaps mix on one bus), locked tracks refuse mutation, transitions
reference existing clips, time is integers, float conversion happens once at
the render boundary.

## 6. Image, color, compositing, text, motion (status)

Image stack (non-destructive, asset-level, versioned): crop_rect, rotate,
flip, exposure, brightness, contrast, saturation, warm (normalized UI delta,
explicitly not Kelvin), grayscale. Validated ranges, geometry-before-tone
ordering, shared by the ffmpeg path and the Pillow exporter (`export_images`
writes new files; originals are never overwritten). Batch apply and
before/after review included. Masks, curves, HSL-selective, and pyvips batch
are P1 after the POC in §12.

Color: per-clip brightness/contrast/saturation, monochrome, user-supplied
LUT_3D `.cube` under approved roots (path validated, never bundled),
vignette-class looks via presets, HDR-to-SDR tonemap delivery via
`transform.tonemap` (tonemap+zscale chain, tagged sources linearize;
no HDR output claimed; OCIO stays out until a linked build is proven).
Match-reference is a non-ML Reinhard mean/std transfer in LAB with an explicit
no-skin-tone-guarantee; manual lock regions are P1. frei0r ships as a
capability-gated adapter (allow-listed single-double plugins, experimental
until a golden render on a linked build).

Compositing: z-ordered overlay track, image PiP (first overlay in M1; full
multi-overlay compositing is P2), blend via ffmpeg `overlay`, alpha PNG/WebP,
adjustment semantics deferred to effect scopes. SVG import stays out until
the sanitizer (no scripts, no remotes, no entities) lands with tests.

Text: libass burn-in, any Unicode script, per-clip faces from ingested
project fonts (`font_attach` declares the family, fc-scan-verified when
available, staged to ASS `fontsdir`) or the global stack (`VIDCRAFT_FONTS`
override) with fontconfig QA, safe-area and overflow QA, SRT import with
skip reporting, sidecar-friendly cue model. Kinetic typography beyond
pop/fade/slide is P2; ASS is never claimed to be a motion-graphics engine.

Motion: keyframed motion renders today — overlay x/y/scale/opacity (absolute
timeline), video x/y pan as crop-window offsets (fill mode; fit mode warns
and ignores) plus opacity fades from black, Ken Burns zoompan for stills.
Video scale keyframes stay ignored with a QA warning (P2 speed-ramp scope);
nested video inherits per-clip motion through the inline compiler.

Transitions today: cut plus real crossfade and dip-to-black with overlap
semantics (output shrinks by the overlap, handles validated, gaps break
adjacency back to cuts with a warning). Audio bed does not crossfade yet;
the QA warning says so explicitly.

## 7. Audio (status, no ML)

Track clips with source ranges, per-clip gain, fades, speed with pitch-safe
atempo chains, mute/solo flags; dialogue/music/sfx/ambient mixed on one bus
with a peak-safety limiter; overlapping audio clips mix (no silent drops).
Waveform PNGs render on ingest. Silence/black/freeze scanning is classical
DSP with suggestion-only output (`media.scan`); nothing auto-cuts.
Per-bus routing, 3/10-band EQ, sidechain ducking under voice, loudness
normalization with true-peak verification, and reverb/delay are P1. No target
is claimed as a platform standard; measurement is reported, taste is not.

## 8. QA gates (status)

Preflight blocks: empty project/timeline/clip, missing assets, dangling
transition refs, impossible source ranges at speed, unresolved LUT paths.
Preflight warns: experimental effects, TEXT overflow, transition cut-fallbacks
with reasons, multi-clip audio mixing, probe gaps. Post-export verification
(duration, decodability) runs in golden tests today; black/frozen sampling
via OpenCV and loudness measurement are P1. QA never invents failures:
intentional freeze frames and creative black are warnings with context, and
auto-correction only runs under explicit user recipes.

## 9. MCP tool inventory (actual, stable)

Project: `project_create`, `project_list`, `project_open`,
`project_maintain` (relink, package, cleanup, health, retarget,
export_images, collage, transcript_attach). Asset: `asset_ingest`
(copy/link), `asset_inspect`, `media_scan` (silence/black/freeze/loudness).
Timeline: `timeline_get` (summary carries clip ids + spans, truncated past
200), `timeline_patch` (atomic, validated, dry-run, ≤200 ops, SRT/import,
image-stack, ripple/slip/slide/roll, jcut, mounts, multicam, mask tracks,
motion, tonemap), `timeline_history`. Effects: `effect_catalog` (tested
only), `effect_inspect`. Render: `render_storyboard`, `render_preview`,
`render_export`, `job_get`, `job_cancel`. Footage: `footage_analyze`,
`footage_storyboard`, `footage_inspect`, `footage_select`, `footage_search`
(keyword/semantic), `footage_track`, `transcript_transcribe` (optional extras
gated, never downloaded, never default). Settings: `settings_open`,
`settings_status`, `settings_provider_test`, `settings_capabilities` (ffmpeg
filters/encoders incl. tonemap/zscale/frei0r/ocio, configured providers,
optional-AI readiness incl. CUDA).

Tools stay stable across P-releases; new capability arrives as typed
operations, effect ids, or maintain actions, not as new top-level tools
unless a new trust boundary is involved (transcribe/track/search-semantic
each cross one: optional heavy deps).

Tools stay stable across P-releases; new capability arrives as typed
operations, effect ids, or maintain actions, not as new top-level tools
unless a new trust boundary is involved.

## 10. Capability matrix (measured, Windows 11, FFmpeg 7.1 Gyan)

xfade filter present; libass present; tonemap + zscale present (HDR-to-SDR
delivery tested); frei0r and ocio absent (adapter gated, unavailable with
reason); encoders libx264/aac/nvenc/qsv present (probed, not assumed);
1080x1920 one-second encode ~0.3 s on the reference machine (a data point,
not an SLA). Unsupported or untested paths return explicit
`unavailable/experimental/requires_gpu` states; the catalog never advertises
what the backend cannot render.

## 11. Tests and demos (mapping)

Unit: rational fps incl. 30000/1001, trim/split/move/lock/speed/fade/
transform validation, image-stack ranges, SRT parse/skip math, audio DSP on
synthetic fixtures, registry honesty, history branch/revert, secrets
redaction (sentinel key never appears in responses).

Goldens: 20-image style slideshow path, two-clip overlay with Vietnamese
title, crossfade overlap shrinking output by exactly the overlap, speed +
LUT + transform render, multi-audio mix with fades, portable workspace move,
package/relint round-trips. Demos A-D from the v3.4 draft map to these
goldens; Demo C (design-heavy reel) and Demo D (precision suite) become
blocking acceptance tests for M4/M5, not marketing copy.

Property and fuzz tests (random op sequences with rollback identity,
malformed inputs, cache invalidation identities) and the benchmark suite
(p50/p95 open/ingest/preview/export, cold/warm, RAM bands) are P1
infrastructure, tracked as issues, not claimed as done.

## 12. Open POCs (decide by measurement, not by preference)

1. Pillow vs pyvips on 100x24MP crops with curves and masks on Windows
   packaging.
2. Pango/Cairo vs Skia for card/gradient typography with Vietnamese metrics.
3. SDR color pipeline reference (sRGB/JPEG/phone Rec.709/HDR tags) with
   golden neutrals before any HDR claim.
4. Keyframe executor shape: filter expressions with pinned seeds vs
   precomputed per-frame transforms.
5. MLT as alternate renderer only with parity, packaging, and cache proofs.
6. GPU encode end-to-end (upload/download included), never encoder-only.
7. Project durability: file atomicity plus journal vs per-project SQLite log.

## 13. License and distribution (decided)

Our code: AGPL-3.0-only (reciprocity chosen over adoption breadth).
FFmpeg: external GPL binary, separate process, no static linking. Fonts,
LUTs, SFX, shaders, and model weights each carry their own license;
only redistribution-permitted assets ship in `resources/`, with NOTICE
and THIRD_PARTY_LICENSES where required. Windows packaging is frozen
Python plus Tkinter plus discovered FFmpeg; macOS/Linux follow the test
matrix, never claims.

## 14. Roadmap (adjusted to this repo)

M0 foundation, workspace, Settings, keyring: done.
M1 timeline NLE plus reliable render: done (exit: goldens green, no source
mutations, offline usable).
M2 photo editing plus core color plus audio mix plus SRT plus scan: done
(P1 editor depth shipped with goldens: ripple/slip/slide/roll, J/L, mounts,
multicam, tracked masks, motion pan/fades, HDR-to-SDR tonemap).
M3 providers, license-aware stock, interchange export: planned (semantic
keyword search shipped; embedding search is an optional extra, providers
are not started).
M4 motion keyframes, compositing depth, effect registry growth with goldens,
asset packs with pinned versions: keyframes/compositing done; frei0r adapter
gated on a linked build; packs not started.
M5 pro operations (ripple/slip/roll), manual reframe, robustness, recovery,
documented codecs, benchmark suite: ops done; reframe assist (camera/box
tracking) done; codecs documented in the capability matrix; benchmark suite
open.
M6 beta polish: open. M7 optional ML: local STT + semantic search ship as
gated extras that stay fully disabled by default; the editor never depends
on them (no downloads, no weights in repo; CPU-first — no NVIDIA needed;
whisper.cpp user binaries cover Vulkan-capable GPUs).

Rule: no new feature area opens before its P0 goldens pass, no effect count
targets, no ML in default install, no Render IR semantic changes without a
version bump and regression run.
