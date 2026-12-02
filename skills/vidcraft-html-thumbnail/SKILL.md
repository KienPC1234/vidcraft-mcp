---
name: vidcraft-html-thumbnail
description: YouTube thumbnail stills with VIDCraft - compose, bind footage frames, export PNG/JPEG/WebP variants.
---

# VIDCraft HTML Thumbnail

Use when the user wants a video thumbnail, cover image, or still variant set.
Static compositions render offline via the Pillow still pipeline
(`render/thumbnail.py` + `render/design_tokens.py`); animated/HTML captures
need a browser host (see `vidcraft-code-video`).

## Trigger conditions

- "Make a thumbnail / cover / 1280x720 still for this video".

## Tool map

| Goal | Tool | Notes |
|---|---|---|
| Grab a footage frame | `footage_storyboard`, `footage_inspect` | Frame by source timestamp |
| Project context | `project_open`, `asset_inspect` | Find the source asset + hash |
| Validate output | `qa_inspect` | Decodability, dimensions |

Composition itself is a `ThumbnailSpec` (canvas, background, layers) rendered
by the still pipeline — no MCP tool renders stills directly; the agent builds
the spec, exports PNG/JPEG/WebP, and keeps the spec JSON as the editable
source. Canonical canvas: 1280x720 (`youtube_thumbnail` preset).

## Rules

1. Design tokens only: canvas presets, safe margins, `TextStyle` ranges from
   the shared token module — no ad-hoc palettes per thumbnail.
2. Text stays inside the title-safe box; the renderer warns
   (`OUTSIDE_SAFE_AREA`) — fix the layout, do not ship crossed-out text.
3. Vietnamese diacritics must render with a face that covers them (DejaVu Sans
   default stack); verify glyphs visually, never assume.
4. No CTR claims: A/B variants are creative alternatives, not predictions.
5. Never upscale a tiny frame and call it HD; report the source resolution.
6. Deterministic re-render: same spec + same frame = identical bytes (PNG).

## Workflow

1. Extract frame (`footage_storyboard`), note timestamp + asset hash.
2. Compose spec: background (footage `cover`/`fit` + grade, or solid),
   rect backplate, headline `TextLayer` with outline/shadow/gradient.
3. Export PNG (+JPEG/WebP), preview at 100%, check safe area + glyphs.
4. Save the spec JSON next to the export as the editable source.
5. Variants: change headline/crop/palette/emphasis, keep the same canvas.

## Quality check

- 1280x720 (or declared size), correct format, readable at small size,
  glyphs intact, source frame credited by asset id + timestamp.
