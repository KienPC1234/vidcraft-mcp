---
name: vidcraft-quality-review
description: QA and release review for VIDCraft outputs - preflight, scopes, delivery verification, regression comparison.
---

# VIDCraft Quality Review

Use before any export leaves the station: preflight, storyboard/preview
review, post-export QA, and regression comparison against baselines.

## Tool map (real MCP tools only)

| Goal | Tool | Notes |
|---|---|---|
| Preflight | `render_compile` | Diagnostics before spending render time |
| Visual pass | `render_storyboard` | N-frame contact sheet, fast |
| Frame inspection | `preview` (`action="frame"`) | Any rendered-timeline frame (boundary/transition/caption); names backend, cache, stale, limitations |
| Motion pass | `render_preview` | 360p semantics = export semantics |
| Deep QA | `qa_inspect` | Severity `block`/`fail`/`warn`; `strict=true` promotes named silent-loss warnings |
| Strict release gate | `render_export` (`strict=true`) | Refuses no-op effects, hard cuts, ignored masks/fonts, approximate ramps, unapproved licenses before queueing |
| Delivery check | `render_export` | Codec/size/fps/pix-fmt/duration gates |
| Regressions | `timeline_history`, `project_maintain` | Health, relink hash verification |
| Anomalies | `media_scan`, `footage_detect` | Silence/black/freeze/loudness signals |
| Job state | `job_get`, `job_cancel` | Poll interval honored; partials never ship |

## Rules

1. Preview before export — export without preflight is a bug. Request the
   actual frames that matter (clip boundaries, transition interiors, caption
   windows), not only an evenly spaced contact sheet.
2. `block` failures stop the release; `warn` ships only with a written note.
   In strict mode, a named silent-loss warning is a block unless the user
   explicitly approved that fallback code.
3. Compare against the recorded baseline on the same fixture: frame count,
   duration, audio alignment, transition timing, alpha output, caption sync,
   source trims, output metadata. `preview` is frame scrubbing; it is not
   continuous playback, so never claim real-time A/V sync from PNGs.
4. Cancellation never presents partial files as done; verify decodability of
   the final artifact, not the job status alone.
5. Never weaken a gate to turn red green; never swap a golden fixture to
   match a regression.
6. Hybrid releases additionally assert: overlay pixel presence at the PiP
   site, clean alpha outside the footprint (no black box/halo), prop flow
   into the page, and audible audio bed (RMS gate) — run the hybrid
   workflows in `tests/test_hybrid_vcm_render.py` / the `vidcraft-code-video`
   skill recipe.

## Quality check

- Green gates + artifact probes + baseline diff = shippable.
