---
name: vidcraft-image-editing
description: Still image editing in VIDCraft - non-destructive adjustments, retouch, text overlays, batch work.
---

# VIDCraft Image Editing

Use for enhancing stills: exposure/color stacks, curves, HSL, white balance,
sharpen/denoise, crops, overlays, reference matching.

## Tool map (real MCP tools only)

| Goal | Tool | Notes |
|---|---|---|
| Adjust a project image | `timeline_patch` (adjustment/effect ops) | Non-destructive stack; revert keeps assets |
| Match a reference look | `timeline_patch` (reference match op) | P1 stack, tested |
| Check the op schema | `op_catalog`, `op_inspect` | Never guess adjustment params |
| Export a still | `render_preview`, `render_export` | Stills via preview/compile path |
| Check result | `qa_inspect`, `footage_inspect` | Scopes + histograms, never taste |

## Rules

1. Non-destructive only: ops append to the adjustment stack; originals in
   `source/` are immutable (copy mode) or hash-pinned (link mode).
2. Prefer small parameterized ops over regenerating pixels; every op needs
   typed params + ranges + undo behavior.
3. Masks are manual/classical-assist; the engine never auto-deletes or
   invents labels. Report measurements (blur/exposure/duplicates), not taste.
4. Batch edits share one reference + one stack; verify per-image, not by faith.
5. Frame-input code effects (`render/vcm_frame_fx.py`) are a standalone
   Python backend, not timeline ops: never promise them inside an image
   adjustment stack — `effect`-role VCM stays `UNSUPPORTED`.

## Quality check

- Before/after scopes, no clipped detail introduced silently, faces/labels
  intact, export profile correct.
