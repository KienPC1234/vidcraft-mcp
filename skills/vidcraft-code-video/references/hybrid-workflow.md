# Hybrid footage + VCM workflow (for `vidcraft-code-video` users)

Source of truth: `src/vidcraft/render/codevideo_render.py`
(`prepare_codevideo_project`) + `src/vidcraft/render/ffmpeg_backend.py`
(the v1 delivery path). Executable proof:
`tests/test_wave5_hybrid_export.py` (4 passed: 468-frame/15.6 s export,
qtrle alpha, audio RMS, prop-flow + seek-parity pixel proofs).
Summary only; code wins.

## Shape

1. `asset_ingest` real footage (+ audio bed) into the project.
2. `codevideo` `action=build` a VCM `overlay` package; `trust_request` +
   CLI approve (`vidcraft codevideo trust <hash>`).
3. `timeline_patch`: `insert_clip` footage (+ a normal `transition.crossfade`
   if wanted), `add_track` (overlay track, e.g. `O1`), `add_vcm_clip`
   (`track_id`, `module_id`, `module_hash`, `entrypoint="overlay"`,
   `at_frame`, `duration_frames`, `props`, optional `bindings` — bindings
   stay `UNSUPPORTED` on this path), `set_vcm_props` for prop updates,
   `set_layout` for PiP (`pip_bottom_right`, `pip_bottom_left`,
   `pip_top_right`, `pip_top_left`, `split_left`, `split_right`, `center`).
4. `qa.preflight` (via `render_compile`/`qa_inspect` surface) →
   `prepare_codevideo_project` (server-side: renders the overlay to a
   `qtrle`/`argb` alpha `.mov`, swaps the VCM clip for a footage clip) →
   `ffmpeg_backend.render_project` (same functions `render_export` runs via
   the background worker).

## What is proven

- VCM overlay window `at_frame=0`, 60 frames, on a 2x240-frame timeline
  with a 12-frame crossfade: exact 468-frame / 15.6 s decodable mp4, audio
  bed audible (RMS gate), overlay pixels at the PiP site driven by merged
  props (`box_color`, `headline`), clean alpha elsewhere (no black box).
- Seek parity: the animated box moves across frames (not a frozen fallback).
- `transition`-role entrypoints: `UNSUPPORTED` at prepare time.
- Effects/speed on VCM clips: blocked at preflight.
- Nonzero-start video overlays animate (secondary-clock `setpts`
  regression test); VCM windows are proven from frame 0 — do not promise
  untested VCM start offsets.

## Limits (honest blocks, not bugs to route around)

- Full-plan overlays only; media bindings, partial windows, blend modes
  beyond `normal`, and overlap transitions on VCM clips are unsupported.
- The v2 video slice (`render/executor_v2_video.py`) is a separate minimal
  path with its own parity matrix — v1 stays the delivery path.
