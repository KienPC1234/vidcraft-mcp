# Nextgen Architecture Reset — Optional Remotion Evaluation

Date: 2026-12-27. Baseline: `master` at `6784b45`; working branch
`refactor/nextgen-architecture-remotion`. All measurements are same-host,
single-host Linux samples, not cross-machine or human-creative claims.

## 1. Environment

| Item | Value |
|---|---|
| Host | Linux 7.0.0-48-generic x86_64, glibc 2.43 |
| CPU / RAM | Intel Xeon E5-2690 v4, 28 logical CPUs, 30 GiB RAM |
| GPU | NVIDIA GeForce RTX 4070 SUPER 12 GiB (present; not used by these software renders) |
| Python / Node / npm | 3.14.6 (`uv` project venv) / 24.21.0 / 12.2.3 |
| FFmpeg | 8.0.1-3ubuntu2 (`libx264`, `libass`) |
| Remotion stack | `remotion`, `@remotion/bundler`, `@remotion/renderer`, `@remotion/player` = `4.0.551`; React/React DOM `19.3.1`; esbuild `0.28.1` |
| Browser | Playwright-managed Chromium 1260 / `Google Chrome for Testing 161.0.8219.4` binary supplied via `VIDCRAFT_REMOTION_BROWSER` |
| Remotion sandbox | Linux `bwrap` + `prlimit`; network namespace with loopback brought up by the worker; `best_effort` |

## 2. Implementation evaluated

- `src/vidcraft/remotion/`: contracts, read-only probe, fixed-argv worker
  bridge, packaging/still/media/player service, timeline pre-render helper.
- `integrations/remotion/`: pinned Node package/lockfile (no `node_modules` in
  git/wheel), `worker.mjs`, ten deterministic components, four examples,
  standalone render spike, self-contained Remotion Player prototype.
- VCM extension: `runtime.type = "remotion"` in the existing manifest and
  `.vcm` package, retained TSX source, exact-hash `TrustStore`.
- Timeline: `add_vcm_clip(backend="remotion")`; `set_vcm_props` edits props;
  project reopen and revisions use existing storage.

## 3. Remotion showcase measurements

Command:

```bash
VIDCRAFT_REMOTION_BROWSER=<chromium> uv run --no-sync python bench/remotion_showcase.py \
  --out /tmp/opencode/vidcraft-remotion-showcase --browser <chromium>
```

All four examples were rendered with real Remotion, trusted hashes, Linux
`bwrap`, cached bundles and FFmpeg timeline compositing. Outputs and contact
sheets are preserved outside the repository in the `--out` directory.

| Case | Canvas / frames | Cold still (bundle + browser) | Warm-bundle still (new frame/props) | Player HTML build | Full video (frames / wall time / rate) | Verified output |
|---|---|---:|---:|---:|---|---|
| Product launch | 1920×1080, 30 fps, 150 f | 16.28 s | 3.37–3.58 s (props change 2.13 s without bwrap) | 0.67 s, ~647 KB | 150 f / 41.67 s / 3.60 fps | H.264, 1920×1080, 30/1, 5.000 s, 150 frames |
| Motion explainer | 1920×1080, 30 fps, 180 f | 15.53 s | 2.92–3.46 s | 0.67 s, ~647 KB | 180 f / 43.48 s / 4.14 fps | H.264, 1920×1080, 30/1, 6.000 s, 180 frames |
| Vietnamese short | 1080×1920, 30 fps, 150 f | 15.68 s | 3.28–3.67 s | 0.66 s, ~647 KB | 150 f / 42.22 s / 3.55 fps | H.264, 1080×1920, 30/1, 5.000 s, 150 frames |
| Hybrid lower third | 1920×1080 overlay, 45 f over real FFmpeg footage | n/a (timeline path) | n/a | n/a | 45 f / 23.0 s first export; 10.1 s after prop edit (bundle reused, new cache key) | H.264, 1920×1080, 30/1, 1.500 s, 45 frames |

Observations:

- Replacing the heavy full-size CSS blur/backdrop/mask layers with a much
  smaller soft blur (2.2% of blob size instead of 6%) and cheaper gradient
  fills reduced the Product Launch 1080p export from **66.6 s to 41.7 s**
  (**1.60×**) while keeping the soft visual style; the first no-blur sample
  looked worse (hard-edged circles) and was rejected. Full showcase wall time
  was **258.95 s** for 4 cases / 7 render/video outputs.
- Even after that optimization, heavy CSS Remotion compositions are slower
  than real time in these Linux software-rendering samples (3.55–4.14 fps at
  1080p). The target "basic 1080p export faster than realtime where supported"
  is **not met** for this Remotion path; native FFmpeg and incremental VCM
  rendering remain faster for delivery.
- The cold still cost is dominated by the first Webpack bundle (~14 s) and
  browser startup. Bundle reuse saves most of it; repeated property changes
  still pay per-invocation browser/startup cost (~2.9–3.7 s with `bwrap`), so the
  `<1 s` editable-text target is met by the **Player prototype**, not by
  server-side `renderStill` invocations.
- Player prototype smoke (Playwright/Chromium): opening the generated HTML
  showed the initial title, editing the title input replaced it immediately,
  changing the primary color updated live, Play/Pause advanced the frame
  counter `0 → 32` with no page errors. No export or bundle rebuild occurs.
- Vietnamese diacritics rendered correctly in the vertical short and lower
  third (`Video AI dễ như viết chữ`, `Tạo video chuyên nghiệp`, `Nguyễn Minh
  Anh`, `Giám đốc sáng tạo`); contact sheets were inspected.
- First rendered contact sheet exposed a lower-third layout bug (it appeared
  top-right instead of bottom-left because `AbsoluteFill` uses a column flex
  direction). The component was fixed and the hybrid render re-run; the
  corrected frame shows the lower third bottom-left with the Vietnamese name
  and role intact.
- `renderMedia` output was reported by ffprobe as `yuvj420p` (full-range
  H.264 from Remotion's encoder), not the `yuv420p` delivery profile. This is
  recorded as a limitation, not silently treated as delivery-normalized.

Evidence directory (not committed): `/tmp/opencode/vidcraft-remotion-showcase-final4/`
(`report.json`, `videos/*.mp4`, `stills/`, `contact_sheets/*.png`,
`workspace/` with saved projects). Earlier audit samples are retained under
`/tmp/opencode/vidcraft-remotion-showcase*`; the final post-fix run is the
`final4` directory.

## 4. Preview / cache / probe / extraction measurements

### 4.1 Wave 9 preview fixture (640×360, 30 fps, 4 clips, 3 s each, 12 f xfade)

Same command shape as the historical report; current run:
`uv run --no-sync python bench/bench_wave9_preview.py --width 640 --height 360 --fps 30 --clips 4 --seconds-per-clip 3 --xfade 12 --quality standard`.

| Metric | Before (committed Wave 9 report) | After (this run) | Change |
|---|---:|---:|---|
| Cold seek median / p95 | 21.96 / 363.98 ms | 24.31 / 328.66 ms | p95 −9.7%; median within variance |
| Warm seek median / p95 | 2.43 / 2.47 ms | **0.55 / 0.64 ms** | **4.4× faster median** |
| Sequential scrub median / p95 | 10.81 / 11.63 ms | 10.71 / 11.13 ms | p95 −4.3% |
| Random scrub median / p95 | 18.46 / 55.39 ms | 17.88 / 53.55 ms | p95 −3.3% |
| Cache entries / bytes | 47 / 69,601 B | 47 / 69,601 B | unchanged |
| Peak RSS | 207.2 MB | 213.5 MB | +6.3 MB (host/browser variance) |

The warm-seek gain is from storing the validated `(entry, PNG bytes)` tuple in
the in-process LRU, so a memory hit no longer rereads the sidecar, re-hashes
the PNG or decodes it. Disk entries still get the full validation path.

### 4.2 Wave 13 complex preview (real Chromium + FFmpeg)

Command: `uv run --no-sync python bench/bench_wave13_preview.py --quality standard --out /tmp/opencode/w13-preview-after.json`.
Historical "before" values are from `docs/engineering/WAVE13_RENDER_BENCHMARK.md`.

| Scene | Backend | Cold first before → after (ms) | Cold P50 before → after (ms) | Warm P50 before → after (ms) | Warm cache hit |
|---|---|---:|---:|---:|---:|
| `matte_over_footage` | `v2-slice` | 271.75 → **226.23** | 33.20 → **24.64** | 2.55 → **0.49** | 1.0 |
| `ass_captions_over_vcm` | `v2-vcm-overlay` | 2245.89 → 2083.82 | 217.03 → 235.83 | 4.33 → **1.76** | 1.0 |
| `three_vcm_overlays` | `v2-vcm-overlay` | 213.55 → 330.74 | 193.96 → 283.47 | 3.81 → **3.40** | 1.0 |
| `glb_footage_matte_captions` | `v2-vcm-overlay` | 2425.27 → 2470.54 | 237.69 → 291.25 | 6.95 → **2.61** | 1.0 |
| `dynamic_motion_xfade` | `v1-preview` (honest fallback) | 3863.92 → 4351.22 | 249.27 → 136.32 | 4.80 → **2.68** | 1.0 |

Warm frame reads improved 1.4–5.2×. Cold browser/FFmpeg startup measurements
were noisy on this host (two scenes slower than the historical report); those
are reported as observed, not claimed as improvements. The V1 fallback still
renders a full reference before extracting the first frame, so long-form
`v1-preview` first-frame latency remains a known bottleneck.

### 4.3 Incremental production rendering

`uv run --no-sync python bench/bench_wave13_incremental.py --out /tmp/opencode/w13-incremental-after.json`
(60 s, 1440 frames, 640×360, 24 fps, 12 shots, peak RSS 95,252 KB):

| Scenario | Historical total (s) / speedup | This run total (s) / speedup | Chunk reuse |
|---|---|---|---:|
| Clean full baseline | 11.154 / 1.00× | 13.791 / 1.00× | 0 / 0 |
| Cold incremental | 7.839 / – | 7.145 / – | 4 / 18 |
| Edit 1 — single title | 1.982 / 3.45× | **1.505 / 4.61×** | 17 / 18 |
| Edit 2 — VCM prop | 6.280 / 3.55× | 8.017 / 4.75× | 17 / 18 |
| Edit 3 — footage replace | 2.278 / 3.00× | **1.902 / 3.65×** | 16 / 18 |
| Edit 4 — audio only | 5.710 / 1.20× | **4.850 / 1.43×** | 18 / 18 |
| Edit 5 — transition | 6.376 / 1.07× | 5.707 / 1.21× | 15 / 17 |
| Edit 6 — global CRF/res | 3.980 / – | 3.714 / – | 3 / 17 |

Chunk reuse and content-keyed cache behavior were preserved. The VCM-prop edit
was slower than the historical sample (browser/Chromium variance), while the
FFmpeg-dominated edits improved. No stale chunks were observed in the
benchmark's own verification.

### 4.4 Small targeted measurements

| Measurement | Before | After | Evidence |
|---|---:|---:|---|
| `media.probe.probe()` warm call | 67.94 ms cold ffprobe (per call) | **0.0263 ms** warm cached (50-call average) | same-host 12 s 1080p file; keyed by binary/path/size/mtime/ctime/timeout; errors not cached |
| V1 frame extraction, frame 350 of 12 s 1080p | 565.7 ms (decode from 0) | **315.3 ms** (exact input seek) | **1.79×**, byte-identical PNG; frame 180: 415.2 → 315.4 ms (1.32×); frame 10: ~315 ms (parity) |
| VCM package match per overlay frame | full ZIP SHA/validation scan | validated info cached by path+size+mtime, trust rechecked every frame | `tests/test_codevideo_preview.py` + `tests/test_wave13_fast_preview.py` pass |

## 5. Fair backend comparison

Workloads are not identical; these are capability-level comparisons with the
documented fixture differences, not a universal "fastest backend" claim.

| Dimension | Native FFmpeg (V1 + incremental) | Existing VCM | Remotion Renderer + Player | Browser Renderer (`@remotion/web-renderer`) |
|---|---|---|---|---|
| Delivery speed | **Fastest**: 60 s 640×360 12-shot clean 13.8 s; incremental title edit 1.5 s | Hybrid 45 s 640×360 timeline ~3.3 min in historical autonomous run; cached overlays fast | Slower than real time for heavy CSS: 150 f 1080p in 41.7 s (3.6 fps); warm still 2.9–3.7 s | Not tested; WebCodecs/Mediabunny limits documented upstream |
| Cold first frame | Full project encode; incremental cache helps | 0.21–2.47 s in Wave 13 complex previews | 15.5–16.3 s cold bundle + browser; ~2.9–3.7 s reused bundle | Unknown |
| Interactive preview | Frame extraction / preview job | 2–7 ms warm in direct VCM paths | Player HTML: immediate prop changes, playback/seek; no server round trip | Unknown |
| Visual quality | Exact delivery baseline; tested parity | Alpha QTRLE overlay, 2D/GLB/effects; tested | Rich React/CSS; Vietnamese verified; `yuvj420p` output caveat | Unknown |
| Agent experience | Stable typed ops; no browser | MCP ops + skills; manifest/trust overhead; 117-call historical autonomous run | TSX + typed props schema + Player; same trust/ops; new concepts | Not exposed |
| Complexity | Core dependency | Existing, large (3.2k LOC renderer), no new runtime | Optional Node runtime + pinned packages + license review + component library | Would add another render path |
| Recommended use | Default editing/delivery, captions, audio, compositing | Lightweight HTML/Canvas/GLB overlays, media slots, frame effects | Optional advanced React/TSX motion + interactive prop preview; experimental | Monitor / prototype only |
| License | GPL/AGPL-compatible tooling (FFmpeg system binary) | Repository code AGPL-3.0-only | Source-available Remotion License; Company License above free threshold | Same Remotion license + telemetry caveats |

## 6. Architecture decision: Option C — Hybrid Engine

**Selected: Option C (capability-based hybrid).**

- **FFmpeg** stays the primary delivery and media-processing backend.
- **VCM** stays the supported composition package format and lightweight /
  legacy creative engine; stop expanding generic React animation primitives
  inside VCM.
- **Remotion** is retained as a clean **optional experimental adapter** because
  it demonstrated real value for editable React/TSX props and instant local
  Player preview, while the same measurements show it is not a universal
  replacement for FFmpeg/VCM delivery.
- Not Option A (would leave editable TSX/Player gap and duplicate React
  infrastructure), not Option B (Remotion is slower for delivery, optional
  runtime and license burden make it unsuitable as default), not Option D
  (the working prototype is small and integrated; removing it would discard
  verified value).

Conditions to keep Remotion beyond the experiment: native Windows/macOS E2E or
explicit Linux-only support statement, persistent browser reuse to bring
repeated stills below 1 s, delivery pixel-format normalization, and an
operator-facing license acknowledgement. If those are not funded, keep the
adapter frozen experimental rather than expanding it into a Studio.

## 7. Unverified / open items

- Native Windows and macOS Remotion isolation/render parity (Linux only here).
- `ISOLATION_REQUIRED` failure path without `bwrap` was tested in unit logic
  only, not on a host missing bubblewrap.
- `@remotion/web-renderer`, WebGPU, WebCodecs, Mediabunny, Motion Canvas,
  PixiJS, Skia, GSAP/Motion were not installed or benchmarked; classifications
  are based on official documentation and overlap analysis.
- Human creative review was not performed; visual observations are the
  implementer's frame inspection of rendered contact sheets.
- The full P00–P12 roadmap features not touched by this reset (speech,
  podcast shorts, creative automation, Studio) were not re-benchmarked.
