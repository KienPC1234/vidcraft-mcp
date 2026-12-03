---
name: vidcraft-html-thumbnail
description: YouTube thumbnail stills with VIDCraft - compose, bind footage frames, export PNG/JPEG/WebP variants.
---

# VIDCraft HTML Thumbnail

Use when the user wants a video thumbnail, cover image, or still variant set.
Two render paths: Pillow offline stills (fast, no browser) and real
browser captures of editable HTML/TSX (production path, needs Chromium).

## Trigger conditions

- "Make a thumbnail / cover / 1280x720 still for this video".

## Tool map (real MCP tools only)

| Goal | Tool | Notes |
|---|---|---|
| Grab a footage frame | `footage_storyboard`, `footage_inspect` | Frame by source timestamp |
| Project context | `project_open`, `asset_inspect` | Find the source asset + hash |
| Browser readiness | `settings_capabilities` | `codevideo.render.configured` must be true for the browser path |
| Compose + validate (dry run) | `thumbnail` | Optional: Pillow spec warnings or browser configured probe; no files |
| Offline still | `thumbnail` | Pillow spec + footage bind → PNG/JPEG/WebP |
| Production capture | `thumbnail` | Chromium HTML/TSX capture + staged source |
| Variant set | `thumbnail` | 1..8 variants + editable manifest |
| Validate output | `qa_inspect` | Decodability, dimensions |

The `thumbnail` tool is the only writer: Pillow specs validate as
`ThumbnailSpec` in the tool, browser sources stage through the
controlled toolchain (see `references/browser-thumbnail.md`). The agent
never shells out to a browser or ffmpeg, never writes files directly.
Actions live in the tool schema: `compile` (dry run), `render` (Pillow),
`preview` (browser), `package` (variants).

## Rules

1. Design tokens only: canvas presets, safe margins, `TextStyle` ranges from
   the shared token module — no ad-hoc palettes per thumbnail.
2. Text stays inside the title-safe box. The Pillow renderer warns
   (`OUTSIDE_SAFE_AREA`); the browser path has no safe-area gate, so check
   the capture visually — fix the layout, do not ship crossed-out text.
3. Vietnamese diacritics must render with a face that covers them (DejaVu Sans
   default stack); verify glyphs visually, never assume.
4. No CTR claims: A/B variants are creative alternatives, not predictions.
5. Never upscale a tiny frame and call it HD; report the source resolution.
6. Deterministic re-render: same spec + same frame = identical bytes (PNG).
7. Browser path: inline source only, no network (`allow_network=False`);
   footage binds via `<img data-vc-slot="footage">` with caller-extracted
   PNG bytes. Do not promise TSX/Tailwind output when
   `settings_capabilities` reports `render=false` — report NEEDS_EXTRA.

## Workflow

1. Extract frame (`footage_storyboard`), note timestamp + asset hash.
2. Pillow: `thumbnail` action `compile` with a spec (background footage
   `cover`/`fit` + grade, or solid), rect backplate, headline `TextLayer`.
   Browser: `compile` with HTML (staged verbatim) or TSX (esbuild-compiled)
   + optional CSS (plain, or Tailwind-compiled); bind the footage PNG; pick
   frame/seed/props, `device_scale`, and PNG/JPEG/WebP output.
3. `thumbnail` action `render` (Pillow) or `preview` (browser) to export;
   preview at 100%, check safe area + glyphs.
4. The tool persists the editable source next to the export (spec JSON or
   staged entry source) under `<project>/thumbnails/<composition_id>/`.
5. Variants: `thumbnail` action `package` (Pillow: headline overrides;
   browser: props overrides), keep the same canvas.

## Recovery

- `NEEDS_EXTRA` (no Chromium/toolchain): fall back to the Pillow offline
  path and say which features were dropped (animation frame, TSX, Tailwind).
- `SCHEMA` (bad footage bytes, dims): re-extract with `footage_storyboard`.
- `VCM_BUILD_FAILED` (TSX/CSS): fix the author source; nothing was staged.

## Quality check

- 1280x720 (or declared size), correct format, readable at small size,
  glyphs intact, source frame credited by asset id + timestamp.
