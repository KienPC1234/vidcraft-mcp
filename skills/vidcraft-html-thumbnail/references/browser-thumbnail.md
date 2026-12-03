# Browser thumbnail contract (for `vidcraft-html-thumbnail` users)

Source of truth: `src/vidcraft/render/browser_thumbnail.py`
(`RENDERER_VERSION = "vidcraft-browser-thumbnail/1"`).
Executable proof: `tests/test_wave5_thumbnail_browser.py` (4 passed, real
Chromium: PNG/JPEG/WebP, frame selection, headline isolation, device_scale,
byte-identical re-render). This file is a summary; on conflict the code wins.

## Entry point

`render_browser_thumbnail(BrowserThumbnailSpec) -> BrowserThumbnailResult`

- `source`: `{"kind": "html" | "tsx", "document": str, "css": str,
  "use_tailwind": bool}`. HTML is staged verbatim (+ seek-contract stub);
  TSX compiles via the fixed-argv esbuild step to `app.js`; CSS stages as
  `author.css`, or compiles via the Tailwind CLI first when
  `use_tailwind=True` (`@import "tailwindcss"` + utilities).
- `width`/`height`: integer canvas px (<= 4096). `device_scale` 1..3 renders
  at an integer multiple, downsamples once via LANCZOS; output size always
  equals `width` x `height`.
- `frame`: composition-local animation frame captured by the executor.
  `seed`, `props` (forwarded to `window.__VCM_PROPS__` and the optional
  `window.VidCraftThumbnail.onFrame(frame, props)` hook).
- `footage_png`: caller-extracted PNG bytes (e.g. from
  `render.frames.grab_frames`), bound to
  `<img data-vc-slot="footage">`. `None` = no footage layer.
- `output_format`: PNG | JPEG | WEBP; `quality` 1..100. JPEG composites
  over white (no alpha); WebP keeps alpha.
- Caps: source <= 512 KiB chars, footage <= 20 MiB, timeout <= 300 s.

## Guarantees

- Determinism: same spec on the same host = byte-identical PNG; JPEG/WebP
  byte-stable for a fixed quality on one Pillow build.
- Security: `allow_network=False` always; source staged under `tempfile` and
  removed after the render; toolchain via fixed-argv compiler (no shell).
- Typed failures: `NEEDS_EXTRA` (no browser/toolchain), `SCHEMA` (bad dims
  or undecodable footage), `VCM_BUILD_FAILED` (TSX/CSS), `BROWSER_*`
  (executor faults). The conversion round-trips and is size-checked before
  return — corrupt bytes are never returned.

## Result

`{image, output_format, width, height, frame, seed, renderer_version,
source_sha256, footage_sha256, staged_entry}` — `staged_entry` is the
editable source (the HTML actually rendered).
