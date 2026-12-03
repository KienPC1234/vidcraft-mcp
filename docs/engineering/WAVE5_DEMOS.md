# Wave 5 demonstrations (W5-07) — reproducible recipes

Three production demonstrations as REPRODUCIBLE RECIPES: commands, inputs,
expected outputs. No binary artifacts are committed to the repo — every demo
references `tmp` outputs and the test file that is the executable proof.
Run from the repo root (`/data/vidcraft-mcp`); all fixtures are generated
locally with the pinned ffmpeg, no network.

Ledger: `docs/engineering/WAVE5_TASK_LEDGER.md`. Skill narrative:
`skills/vidcraft-{html-thumbnail,code-video,motion-design}/SKILL.md` +
`docs/engineering/WAVE5_SKILL_EVALS.md`.

## Demo 1 — real HTML thumbnail (browser path)

Executable proof: `tests/test_wave5_thumbnail_browser.py` (4 passed, real
Chromium: PNG/JPEG/WebP, frame selection, headline isolation, device_scale,
byte-identical re-render).

### Inputs

- Fixture: 4 s time-varying MP4, generated locally —
  `ffmpeg -y -f lavfi -i testsrc2=size=320x180:rate=30:duration=4
  -pix_fmt yuv420p -c:v libx264 -preset ultrafast fixture.mp4`
  (see `_make_fixture_mp4` in the test).
- Source frames: two frames extracted at t=0.5 s and t=3.0 s via
  `render.frames.grab_frames` (asserted different — honest time variance).
- Author source: TSX document (builds DOM: `<img data-vc-slot="footage">`,
  scrim, SVG deco, gradient canvas, headline) + CSS compiled by the
  Tailwind CLI (`@import "tailwindcss"` + utilities).
- Headline: `BẢN TIN TỐI NAY — ơ ư đ ă â ê ô` (Vietnamese diacritics via
  DejaVu Sans stack).

### Commands

```bash
uv run pytest tests/test_wave5_thumbnail_browser.py -q
uv run python - <<'EOF'
from vidcraft.render.browser_thumbnail import (
    BrowserThumbnailSource, BrowserThumbnailSpec, render_browser_thumbnail)
# spec = BrowserThumbnailSource(kind="tsx", document=TSX_DOC,
#                               css=CSS_DOC, use_tailwind=True)
# result = render_browser_thumbnail(BrowserThumbnailSpec(
#     source=spec, width=640, height=360, footage_png=<grabbed PNG>,
#     props={"title": HEADLINE}, output_format="PNG"))
# open("/tmp/wave5-demo1.png", "wb").write(result.image)
EOF
```

### Expected outputs (asserted in the test, `/tmp` on manual runs)

- PNG + JPEG + WebP conversions of the same capture, all decodable at the
  declared canvas size (JPEG flattened over white, WebP keeps alpha).
- Source-frame selection is real: captures from the early vs late footage
  frame differ beyond tolerance; headline-only prop change isolates to the
  text band (mean-abs-diff < 12 elsewhere).
- `device_scale=2` keeps output dimensions; same-spec PNG re-render is
  byte-identical (`source_sha256` stable).

### Render logs location

Test stdout (pytest `-q`); manual runs print nothing — inspect
`result.source_sha256` / `result.footage_sha256` for reproducibility.

### QA checklist

- [ ] Dimensions equal the spec; format correct (PNG/JPEG/WebP).
- [ ] Glyphs intact (ơ ư đ ă â ê ô), readable at small size.
- [ ] Source frame credited by asset id + timestamp.
- [ ] No CTR claims attached to variants.

## Demo 2 — code-generated video (multi-scene runtime → v2 ingest)

Executable proof: `tests/test_wave5_scene_runtime.py` (5 passed, real
Chromium) + `test_vcm_ingest_from_scene_runtime` in
`tests/test_wave5_v2video.py` (scene pixels composited into a real mp4).

### Inputs

- Composition `wave5-demo` (320x180): scene 1 kinetic `TitleCard` headline
  `MỞ ĐẦU — ơ ư đ` with `motion: {translate_x_px_per_frame: 4.0}`; scene 2
  animated SVG infographic (`ShapeBackground` + `StatCard`, motion
  `rotate_deg_per_frame: 6.0`); scene 3 product card (`LowerThird`
  `SẢN PHẨM`) over a real footage slot (MP4 frame extracted at t=1.0 s).
- Timing authority: `codevideo/composition.py` (`flatten` / scene windows);
  the runtime only evaluates pixels.

### Commands

```bash
uv run pytest tests/test_wave5_scene_runtime.py tests/test_wave5_v2video.py -q
uv run python - <<'EOF'
from vidcraft.codevideo.composition import Composition  # + Layer, Scene
from vidcraft.render.scene_runtime import (
    CompositionSession, SceneRenderContext)
# with CompositionSession(comp, SceneRenderContext(
#         media_frames={"footage": <PNG bytes>})) as session:
#     for i in (0, 23, 12, 35, 0):  # non-sequential, repeated
#         r = session.render_frame(i)  # -> (scene_id, local_frame) + PNG
EOF
```

### Expected outputs

- Non-sequential evaluation through ONE session: frames 0/12/23/35 report
  the correct `(scene_id, local_frame)` addresses (`total_frames` = 36).
- Frame-driven motion: translating/rotating layers differ across local
  frames as a pure function of frame (no timers); footage slot shows real
  decoded pixels.
- Cache: second render of the same frame served from `cache_dir`
  (invalidation on any composition/media/param change via
  `composition_cache_key`); out-of-range frames and stateful compositions
  raise `SCHEMA`/`UNSUPPORTED`.
- v2 ingest: per-frame PNGs fed as `SliceSource.vcm_frames` render to a
  10-frame decodable mp4 with exact duration (`test_vcm_ingest_…`).

### Render logs location

Test stdout; `CompositionSession.cache_key` identifies the cached frame
set under the caller-supplied `cache_dir`.

### QA checklist

- [ ] Scene addresses correct for every sampled frame, including repeats.
- [ ] Motion is frame-pure (re-render same frame = same bytes).
- [ ] Non-ASCII headlines (`MỞ ĐẦU`, `SẢN PHẨM`) render, not tofu.
- [ ] Stateful/cyclic compositions refused, never rendered wrong.

## Demo 3 — hybrid editing (footage + VCM overlay → v1 export)

Executable proof: `tests/test_wave5_hybrid_export.py` (4 passed:
468-frame/15.6 s export, qtrle alpha, audio RMS, prop-flow + seek-parity
pixel proofs).

### Inputs

- Footage: 16 s `testsrc2` 640x360 MP4 + 16 s sine bed, both lavfi-generated
  with the pinned ffmpeg (`_lavfi` in the test); ingested via
  `asset_ingest` semantics (`ingest_local`).
- VCM package: locally built + trusted `overlay`-role module (HTML box +
  headline driven by `window.__VCM_PROPS__` + `seek`), `module_hash`
  approved in a `TrustStore`.
- Timeline ops only: `insert_clip` x2 footage, `transition.crossfade`
  (12 frames), `add_track` O1 (overlay), `add_vcm_clip`
  (`at_frame=0`, `duration_frames=60`, props `{headline, box_color}`),
  `set_layout` `pip_bottom_right`.

### Commands

```bash
uv run pytest tests/test_wave5_hybrid_export.py -q
# Manual production equivalent (Python API; MCP agents use
# render_preview/render_export on the same path):
#   QA.preflight(...) -> codevideo_render.prepare_codevideo_project(...)
#   -> ffmpeg_backend.render_project(..., crf=30, preset="ultrafast")
```

### Expected outputs (all asserted; manual runs land under `/tmp`)

- `prepare` report: `rendered == 1`, `frames == 60`; the VCM clip is
  swapped for a `vcm_*.mov` (`qtrle`/`argb` alpha movie) asset.
- Final mp4: 468 frames / 15.6 s, 640x360, video + audio streams; audio bed
  audible (RMS gate); overlay box red ONLY via merged `box_color` prop at
  the PiP site (x 160..240 / y 90..170 on odd frames, mirrored on even —
  seek parity proves animation, not a frozen frame); clean alpha outside
  the footprint (corner diff < 8); green headline text in its band.
- Honest blocks asserted alongside: `transition`-role entrypoint →
  `UNSUPPORTED`; effects/speed on VCM clips → preflight block; nonzero
  VCM start offsets NOT promised (nonzero-start proof covers plain video
  overlays after the W5-03b `setpts` fix).

### Render logs location

Worker job record (`job_get` with the returned handle; `poll_interval_ms`
honored); test stdout for the direct-call path.

### QA checklist

- [ ] `qa.preflight` green (blocks empty; expected transition warns only).
- [ ] Frame count + duration exact; streams video + audio, decodable.
- [ ] Overlay pixels at the PiP site; no black box/halo elsewhere.
- [ ] Props flow into the page; animation parity across frames.
- [ ] Unsupported attempts (`transition` role, VCM effects/speed) refused,
      never rendered wrong.

## Performance numbers (bench/bench_expansion.py)

Run 2026-12-03 on this host (same hardware + fixture comparisons only —
not portable claims):

```bash
uv run python bench/bench_expansion.py
```

```json
{
  "thumbnail_cold_ms": 19.32,
  "thumbnail_warm": {
    "rounds": 5,
    "ms_min": 17.9,
    "ms_median": 18.55,
    "ms_max": 27.27
  },
  "executor_still": {
    "rounds": 5,
    "ms_min": 0.4,
    "ms_median": 0.41,
    "ms_max": 0.53
  },
  "effect_pixelate": {
    "rounds": 5,
    "ms_min": 1.33,
    "ms_median": 1.34,
    "ms_max": 1.35
  },
  "blend_screen": {
    "rounds": 5,
    "ms_min": 26.61,
    "ms_median": 26.85,
    "ms_max": 31.78
  },
  "peak_rss_mb": 79.9
}
```

Scope note: this bench covers the Pillow still path, the still-stage
executor, and CPU effect/compositing throughput. Browser captures
(Demos 1–2) and full exports (Demo 3) are timed by their test suites, not
by this bench — compare those only run-to-run on one host.
