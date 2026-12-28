# Nextgen Architecture Reset — Optional Remotion Evaluation

Date: 2026-12-27. Baseline: `master` at `6784b45`; working branch
`refactor/nextgen-architecture-remotion`. All measurements are same-host,
single-host Linux samples, not cross-machine or human-creative claims.

## 1. Environment

| Item | Value |
|---|---|
| Host | Linux 7.0.0-48-generic x86_64, glibc 2.43 |
| CPU / RAM | Intel Xeon E5-2690 v4, 28 logical CPUs, 30 GiB RAM |
| GPU | NVIDIA GeForce RTX 4070 SUPER 12 GiB, driver 595.112.07, CUDA 13.2 (present; software renders in §§1–7, GPU experiments in §8.6; host GPU shared with other processes) |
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
| Product launch | 1920×1080, 30 fps, 150 f | 14.92 s (Phase 1: 16.28 s) | 1.18–1.36 s persistent (Phase 1: 3.37–3.58 s one-shot) | 0.43 s, ~647 KB | 150 f / 42.68 s / 3.51 fps | H.264, 1920×1080, 30/1, 5.000 s, 150 frames, yuv420p/tv/bt709, 1.31 MB |
| Motion explainer | 1920×1080, 30 fps, 180 f | 13.53 s (Phase 1: 15.53 s) | 1.17–1.40 s persistent (Phase 1: 2.92–3.46 s) | 0.43 s, ~647 KB | 180 f / 38.98 s / 4.62 fps | H.264, 1920×1080, 30/1, 6.000 s, 180 frames, yuv420p/tv/bt709, 0.95 MB |
| Vietnamese short | 1080×1920, 30 fps, 150 f | 14.22 s (Phase 1: 15.68 s) | 1.20–1.31 s persistent (Phase 1: 3.28–3.67 s) | 0.43 s, ~647 KB | 150 f / 45.60 s / 3.29 fps | H.264, 1080×1920, 30/1, 5.000 s, 150 frames, yuv420p/tv/bt709, 1.29 MB |
| Hybrid lower third | 1920×1080 overlay, 45 f over real FFmpeg footage | n/a (timeline path) | n/a | n/a | 45 f / 22.25 s first export; 8.60 s after prop edit (bundle reused, new cache key) | H.264, 1920×1080, 30/1, 1.500 s, 45 frames, yuv420p/tv/bt709 |

Observations (Phase 2 rerun in `/tmp/opencode/phase2/showcase/`; Phase 1
values in parentheses are from `/tmp/opencode/vidcraft-remotion-showcase-final4/`):

- Replacing the heavy full-size CSS blur/backdrop/mask layers with a much
  smaller soft blur (2.2% of blob size instead of 6%) and cheaper gradient
  fills reduced the Product Launch 1080p export from **66.6 s to 41.7 s**
  (**1.60×**) while keeping the soft visual style; the first no-blur sample
  looked worse (hard-edged circles) and was rejected. Full showcase wall time
  was **224.66 s** (Phase 1: 258.95 s) for 4 cases / 7 render/video outputs.
- Even after that optimization, heavy CSS Remotion compositions are slower
  than real time in these Linux software-rendering samples (3.29–4.62 fps at
  1080p; Phase 1 3.55–4.14 fps). The target "basic 1080p export faster than
  realtime where supported" is **not met** for this Remotion path with the
  default software Chromium; native FFmpeg and incremental VCM rendering
  remain faster for delivery. (Direct-host GPU raster `gl=angle-egl` reached
  ~20 s on Product Launch in §8.6, but is not enabled inside the sandbox.)
- The cold still cost is dominated by the first Webpack bundle (~12–13 s) and
  browser startup. Bundle reuse plus the Phase 2 persistent still session
  reduced warm 1080p stills to **1.17–1.40 s** (Phase 1: 2.92–3.67 s) and
  640×360 smoke stills to **0.58–0.62 s**; cold starts remain ~13–15 s.
- Player HTML build is ~0.43 s (Phase 1: 0.66–0.67 s) and prop edits in the
  Player remain immediate. Player prototype smoke (Playwright/Chromium):
  opening the generated HTML showed the initial title, editing the title input
  replaced it immediately, changing the primary color updated live,
  Play/Pause advanced the frame counter `0 → 32` with no page errors. No
  export or bundle rebuild occurs.
- Vietnamese diacritics rendered correctly in the vertical short and lower
  third (`Video AI dễ như viết chữ`, `Tạo video chuyên nghiệp`, `Nguyễn Minh
  Anh`, `Giám đốc sáng tạo`); contact sheets were inspected.
- First rendered contact sheet exposed a lower-third layout bug (it appeared
  top-right instead of bottom-left because `AbsoluteFill` uses a column flex
  direction). The component was fixed and the hybrid render re-run; the
  corrected frame shows the lower third bottom-left with the Vietnamese name
  and role intact.
- All Phase 2 showcase videos now probe as `yuv420p / tv / bt709`
  (`color_range=tv`, `color_space=bt709`, `color_transfer=bt709`,
  `color_primaries=bt709`), including timeline hybrid exports; Phase 1
  standalone Remotion MP4s were `yuvj420p / pc / bt470bg` and larger. Phase 2
  renderMedia used PNG capture + BT.709; output size dropped roughly 35–40%
  at the same CRF for the showcase compositions.

Evidence directory (not committed): `/tmp/opencode/phase2/showcase/`
(`report.json`, `videos/*.mp4`, `stills/`, `contact_sheets/*.png`,
`workspace/` with saved projects); Phase 1 evidence remains under
`/tmp/opencode/vidcraft-remotion-showcase-final4/`.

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
| Delivery speed | **Fastest**: 60 s 640×360 12-shot clean 13.7 s; incremental title edit 1.5 s | Hybrid 45 s 640×360 timeline ~3.3 min in historical autonomous run; cached overlays fast | Slower than real time for heavy CSS: 150 f 1080p in 42.7 s (3.5 fps); warm still 1.17–1.40 s (1080p) / 0.58–0.62 s (360p smoke) | Not tested; WebCodecs/Mediabunny limits documented upstream |
| Cold first frame | Full project encode; incremental cache helps | 0.21–2.47 s in Wave 13 complex previews | 13.5–14.9 s cold bundle + browser; ~1.2–1.4 s persistent warm | Unknown |
| Interactive preview | Frame extraction / preview job | 2–7 ms warm in direct VCM paths | Player HTML ~0.43 s; immediate prop changes, playback/seek; no server round trip | Unknown |
| Visual quality | Exact delivery baseline; tested parity | Alpha QTRLE overlay, 2D/GLB/effects; tested | Rich React/CSS; Vietnamese verified; `yuv420p / tv / bt709` normalized | Unknown |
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
- `ISOLATION_REQUIRED` failure paths (missing `bwrap`, and `bwrap` present
  but namespace/uid-map failure) are covered by unit fakes; a physical host
  without bubblewrap was not exercised in Phase 2.
- `@remotion/web-renderer`, WebGPU, WebCodecs, Mediabunny, Motion Canvas,
  PixiJS, Skia, GSAP/Motion were not installed or benchmarked; classifications
  are based on official documentation and overlap analysis (Strobe,
  HyperFrames, FFrames, Mercury Motion and `@remotion/web-renderer` were
  additionally reviewed read-only in Phase 2, §8.7).
- GPU experiments (§8.6) were direct-host only; GPU device passthrough inside
  the bwrap Remotion worker was deliberately not enabled. Native Windows/macOS
  Remotion and GPU parity remain unverified.
- Human creative review was not performed; visual observations are the
  implementer's frame inspection of rendered contact sheets.
- The full P00–P12 roadmap features not touched by this reset (speech,
  podcast shorts, creative automation, Studio) were not re-benchmarked.

## 8. Phase 2 stabilization (2026-12-27)

This section records the independent review of Phase 1 (`0245829..69cfdee`),
the fixes implemented afterwards, and the new measurements. Same host as
section 1. No new renderer framework was added.

### 8.1 Independent review of Phase 1 and fixes

| Finding | Severity | Disposition |
|---|---|---|
| Required Remotion isolation failed open to direct execution when `bwrap` existed but namespace creation failed (`attempts = [True, False]` also for `required`) | P0 | Fixed: `required` now attempts bwrap only and returns `SANDBOX_UNAVAILABLE` on failure; regression test covers both required and `best_effort` fallback. |
| MCP `codevideo(action="preview", path=<trusted .vcm>)` ignored the supplied package path | P1 | Fixed: `render_remotion_still(..., package_path=...)` accepts explicit `.vcm` paths inside allowed roots, verifies exact hash and live trust, and the preview handler forwards the path. |
| Still/movie cache hits did not verify payload bytes; non-object metadata could raise `AttributeError` | P2 | Fixed: still PNG and movie caches store and verify SHA-256 (same-size corruption is a miss); still metadata is written atomically; malformed metadata is a miss. |
| Preview memory cache returned the stored mutable entry on disk hits | P2 | Fixed: disk hits return a deep copy; test mutates the returned entry and checks the cached copy. |
| Player preview could not build allowed image/font/CSS imports; hex-pattern color control regex was malformed | P2 | Fixed: esbuild data-URL loaders for allowed assets, CSS imports injected as a boundary-checked `<style>`, color regex corrected. |
| Remotion bundle publication deleted the live directory before rename (concurrent workers could delete a bundle in use) | P2 | Fixed: runtime-hash-keyed bundle dirs, per-key lock directory, temp build → rename, old temp/bundle age GC; verified with 3 concurrent workers (1 build, 2 reuse, no leftovers). |
| Installed wheel could not discover the optional runtime; CLI still artifact wording was inaccurate | P2 | Fixed: probe checks checkout and CWD `integrations/remotion`; wheel operators set `VIDCRAFT_REMOTION_RUNTIME`; install hint and docs updated; CLI still documents cache PNG output (MCP publishes project artifact). |

After the Phase 2 implementation, a second independent integration review
caught two incremental-delivery regressions: BT.709 tags were applied only on
the non-incremental branch, and `include_audio=False` was ignored by the
incremental path. Both are fixed and covered end-to-end in
`tests/test_phase2_quality.py` (incremental HD output probes `yuv420p / tv /
bt709` with no audio stream when audio is disabled). The same review also
caught a session-reap race (a long active render could be reaped), a dead
cached browser after a worker-reported error, a chunk-purge TOCTOU, a preview
cache key/filename mismatch, and missing V1 reference SHA verification; all
were fixed and documented above.

Additional Phase 2 audit findings fixed: preview cache malformed sidecars could
break every maintenance pass; preview cache orphan sweep/quarantine could race
a concurrent publisher; memory cache had entry but no byte cap; incremental
chunk quota could delete a chunk another job was about to concatenate; VCM
movie cache accepted same-size corruption; preview signatures trusted manifest
SHA-256 even when bytes on disk were replaced; ffprobe cache key lacked binary
identity; `commit_ops` bypassed VCM trust, sequence closure, SRT expansion and
asset-manifest edits; `square_social` safe margins disagreed between
`formats.yaml` and `design_tokens`.

### 8.2 Timeline consolidation

`timeline_patch_impl` and app-layer `commit_ops` now share
`app.transactions.execute_timeline_transaction` (lock, optional revision
check, raw-ops idempotency with pending journal recovery, SRT expansion, op
cap, schema/effect/VCM/model trust, `apply_ops`, sequence closure, dry-run,
two-file manifest+timeline commit with snapshot rollback and journal warning).
The MCP wrapper only parses `PatchIn` and converts errors to the canonical
envelope. Intentional differences kept: MCP requires `base_revision`, caps
expanded ops at 200, returns `_REVIEW_ACTIONS`; app callers may omit
`base_revision` and have no op cap. `commit_ops` now has the same safety gates
(trusted VCM, valid nested sequences, persisted image edit stacks, SRT
import). Characterization/parity tests: `tests/test_phase2_timeline.py`.

### 8.3 Cache reliability and concurrency

- Preview cache: sidecars are validated through `FrameCacheEntry` and must
  match their filename; publication and corrupt-pair quarantine serialize on a
  cache lock and re-check the observed generation; returned entries are
  copies; memory cache is capped by entries and 64 MiB bytes by default;
  orphan PNGs are reaped only under the publish lock.
- Incremental chunks: a running job holds shared advisory leases on chunks it
  verifies/muxes; quota eviction and corrupt purges hold an exclusive
  non-blocking lease across the unlink and skip in-use files
  (`tests/test_phase2_cache.py`). Leases use POSIX `flock`; on non-POSIX
  platforms they are a no-op (documented limitation). Stale `.use.lock` files
  are zero-byte and harmless. `.test_phase2_quality.py` covers HD incremental
  BT.709 tags and `include_audio=False`.
- Remotion: bundle dirs are keyed by source hash + runtime hash (including
  installed package versions); still/movie caches verify SHA-256; source
  trees are restored once per package hash under a lock; persistent sessions
  are keyed by project + package hash + sandbox + runtime/browser fingerprint.
- Preview signatures now include live asset file identity (`size`, `mtime_ns`,
  `inode`) alongside manifest SHA-256, so replacing bytes without updating
  `assets.json` invalidates V2 frame and V1 reference previews. V1 reference
  preview sidecars also store and verify a SHA-256 of the rendered MP4.
- Known cache-trust assumption: the shared restored-source cache
  (`cache/remotion/sources/<package_sha>`) is keyed by the verified package
  hash but its extracted files are not re-hashed on every still (same class as
  the existing extracted composition cache). A hostile local writer to the
  workspace cache is out of the threat model; trust approval still gates all
  execution.

### 8.4 V1 preview and the historical cold-frame "regression"

Alternating 7 fresh runs of the `dynamic_motion_xfade` V1 preview scene on
`3f01462` vs `69cfdee` gave medians **4089 ms** (3811–4500) vs **4274 ms**
(4085–4593) — overlapping ranges and run-to-run Chromium/bwrap startup
variance, not a code regression. Phase 2 adds `include_audio=False` to V1
reference previews (preview only extracts a PNG): audio mixing/encoding is
skipped with unchanged picture. Full reference generation for V1 fallback
(synthetic 300 f/10 s: prepare 16.5 s, render 2.0 s) remains a known long-form
bottleneck; a bounded V1 window needs exact clock/handle mapping and is left
for a dedicated milestone (no approximate temporal effects accepted).

### 8.5 Output quality and safe margins

- HD SDR assembly explicitly converts to BT.709 (`out_color_matrix=bt709`)
  before tagging; chunk encodes receive the same tags so the default
  incremental path also delivers `yuv420p / tv / bt709` (verified).
- Remotion `renderMedia` now uses `imageFormat: "png"` and
  `colorSpace: "bt709"` with `pixelFormat: "yuv420p"`. Controlled fixture
  (gradient + bars + patches + Vietnamese text) probes as `yuv420p / tv /
  bt709` (range/matrix/transfer/primaries) vs the old `yuvj420p / pc /
  bt470bg`; black/white/gray levels and gradient remain uncut, and PNG capture
  removes JPEG ringing.
- HD SDR delivery assembly (>=720p) now writes BT.709 VUI tags (including
  x264/x265 params because stock ffmpeg dropped `-color_trc`/`-color_primaries`);
  QA probes expose `color_range/color_space/color_primaries/color_transfer`
  and can verify them when requested. Golden fixture:
  `tests/fixtures/golden/gradient_bars_320x180.png`,
  `tests/test_phase2_quality.py`.
- Safe margins: `resources/formats.yaml` is the single source;
  `design_tokens.SAFE_MARGINS`, `ASPECT_CANVAS_PRESETS` and
  `creative_qa.safe_margins_for` derive from it. `square_social` is now
  top 80 / bottom 120 / left 60 / right 60 (was 80/80/80/80 in tokens).

### 8.6 GPU and hardware acceleration (RTX 4070 SUPER, driver 595.112.07)

Probe: CUDA 13.2, `h264_nvenc`/`hevc_nvenc`/`av1_nvenc`/`h264_cuvid`/
`scale_cuda` present; `/dev/nvidia*` and `/dev/dri` accessible on host.

| Configuration (1080p, 30 fps, 150 f fixture) | Wall | GPU SM avg (peak) | NVENC avg (peak) | Result |
|---|---:|---:|---:|---|
| FFmpeg libx264 medium CRF18 (CPU) | 1916 ms | 0 | 0 | 6.13 MB, PSNR 49.83 dB vs source |
| `h264_nvenc` p5 vbr cq18 | 928 ms | 7% (13) | 45.8% (100) | 10.08 MB, PSNR 55.38 dB (quality not matched) |
| `h264_nvenc` p5 cq23 | 910 ms | 7% (14) | 44.9% (100) | 6.95 MB, PSNR 49.95 dB (≈ size/quality matched) |
| NVDEC + NVENC | 879 ms | 1% (4) | 46.0% (100) | identical bytes to NVENC |
| NVDEC + scale_cuda + NVENC | 856 ms | 1.4% (3) | 46.9% (100) | byte-identical, CPU cores 10.5→1.0 |
| NVDEC + libx264 | 2148 ms | 2.9% (14) | 0 | x264-bound, no wall gain |
| Decode only CPU vs NVDEC | 353 vs 555 ms | — | — | NVDEC slower for short clips |
| VidCraft `render_project` 135 f, hw off vs auto | 4.83/4.85 s vs 4.40/4.15 s | peak 17–18% | avg 8.5% (peak 100) | ~14% faster; only final assembly switched to NVENC; output 2.31→4.16 MB because cq mapping was uncalibrated |

Fixes/decisions:

- NVENC CRF mapping calibrated to `cq = crf + 5` for H.264 (clamped; HEVC/AV1
  keep the unverified direct mapping) so `hwaccel=auto` no longer inflates
  files ~64%; NVENC stays optional and probe-gated. NVENC/QSV/libx265 VUI tag
  propagation was not separately golden-tested (only libx264 software golden).
- Remotion with Chrome `gl=angle-egl` (direct, GPU raster) rendered Product
  Launch 42.1 s → **20.5 s** (2.05×) and MotionWebGL 33.6 s → **20.0 s**
  (1.68×), with GPU SM peak 59–63%; stills ~1.8–1.95 s (browser startup
  dominates). Remotion `hardwareAcceleration` only helps ~3–5% and forbids
  CRF (falls back to libx264 or throws).
- **Not adopted:** GPU device passthrough inside `bwrap`. VidCraft's bwrap
  deliberately uses `--dev /dev` with no GPU nodes; inside it `angle-egl`
  becomes Mesa llvmpipe. Binding `/dev/nvidia*` would expose the GPU driver
  ioctl surface and cross-tenant side channels/VRAM DoS to approved-but-
  untrusted compositions. Remotion remains sandbox-software by default;
  `VIDCRAFT_REMOTION_GL`/device binds were not exposed. Native Windows/macOS
  and GPU rendering remain `NOT_TESTED`/not enabled.

### 8.7 Alternative renderer research (read-only, not installed)

Candidates were evaluated from official docs/projects only: Strobe (macOS/
Windows only in 0.1.0, near-drop-in Remotion CLI, GPU-resident path; Linux
absent), HyperFrames (HTML authoring, rewrite, 0.x), FFrames (Rust/Skia, SVG
workloads, rewrite), Mercury Motion (very early 0.1.0), WebCodecs/Mediabunny
(`@remotion/web-renderer` still single-queue/CSS-subset, HTML-in-canvas
Chrome-only), bespoke Skia/WebGPU (months of engineering). Recommendation:
**do not add any new framework now** (zero candidates for immediate
integration). If a future experiment is funded, the only two worth isolating
are (1) Remotion's own web-renderer/WebCodecs spike for short clips only, and
(2) Strobe after Linux support exists; both must beat the current 0.6 s
persistent still / 20 s GPU-raster baseline on matched fixtures.

### 8.8 Matched Phase 2 benchmark re-run (same host)

Scripts and flags are identical to section 4; Phase 1 column is the
`69cfdee` run recorded above. Outputs: `/tmp/opencode/phase2/w9-preview-after.json`,
`w13-preview-after.json`, `w13-incremental-after.json`, `showcase/report.json`.

| Workload / metric | Phase 1 (`69cfdee`) | Phase 2 | Note |
|---|---:|---:|---|
| W9 warm seek P50 / P95 | 0.55 / 0.64 ms | 0.69 / 0.72 ms | run variance; still ~3.5× master 2.43 ms |
| W9 cold seek P95 | 328.66 ms | 326.71 ms | within variance |
| W9 sequential / random scrub P95 | 11.13 / 53.55 ms | 13.79 / 42.99 ms | mixed noise |
| W9 peak RSS | 213.5 MB | 212.1 MB | unchanged |
| W13 matte_over_footage cold first / warm P50 | 226.23 ms / 0.49 ms | 221.09 ms / 0.74 ms | v2-slice |
| W13 ass_captions_over_vcm cold first / warm P50 | 2083.82 ms / 1.76 ms | 2101.54 ms / 1.55 ms | v2-vcm-overlay |
| W13 three_vcm_overlays cold first / warm P50 | 330.74 ms / 3.40 ms | 304.35 ms / 3.63 ms | v2-vcm-overlay |
| W13 glb_footage_matte_captions cold first / warm P50 | 2470.54 ms / 2.61 ms | 2387.67 ms / 2.05 ms | v2-vcm-overlay |
| W13 dynamic_motion_xfade cold first / warm P50 | 4351.22 ms / 2.68 ms | 4356.48 ms / 3.90 ms | v1-preview fallback; cold unchanged as expected |
| Incremental clean baseline (60 s/1440 f/640×360) | 13.791 s | 13.735 s | 18 chunks |
| Incremental cold | 7.145 s (4/18) | 7.034 s (4/18) | reuse unchanged |
| Edit 1 single title | 1.505 s (17/18) | 1.507 s (17/18) | 4.56× vs clean |
| Edit 2 VCM prop | 8.017 s (17/18) | 8.311 s (17/18) | browser variance |
| Edit 3 footage replace | 1.902 s (16/18) | 1.786 s (16/18) | improved |
| Edit 4 audio only | 4.850 s (18/18) | 4.870 s (18/18) | stable |
| Edit 5 transition | 5.707 s (15/17) | 5.554 s (15/17) | improved |
| Edit 6 global CRF/res | 3.714 s (3/17) | 3.813 s (3/17) | noise |
| Peak RSS | 95.3 MB | 94.6 MB | unchanged |
| Remotion showcase total wall (4 cases) | 258.95 s | **224.66 s** | Phase 2 rerun `/tmp/opencode/phase2/showcase/report.json`; warm 1080p stills 1.17–1.40 s vs 2.92–3.67 s; all videos yuv420p/tv/bt709 |
| Hybrid lower-third first export / prop edit (45 f) | 23.0 s / 10.1 s | 22.25 s / 8.60 s | bundle reused; new cache key |

### 8.9 Remotion worker/Player performance breakdown (Phase 2)

Baseline one-shot warm still (`69cfdee`, 640×360 smoke, bwrap): 2.70–2.95 s
end-to-end, measured breakdown: fresh-tmpfs fontconfig rebuild ≈1.0 s
(inside first browser launch), Node startup + eager webpack/bundler/esbuild
imports ≈0.39 s, two browser launches ≈0.45–0.65 s, two page loads ≈0.55–0.85
s, Python duplicate probes + polling ≈0.15 s, screenshot/seek ≈0.17–0.22 s.

Stage 1 (one-shot path, still active for media/frames/player): lazy
`@remotion/bundler`/`esbuild` imports, one browser shared by
`selectComposition` + `renderStill` (`puppeteerInstance`), persistent
fontconfig cache bind-mounted inside bwrap, one `probe_remotion` per request.
Measured 640×360 warm one-shot still: **1.18–1.28 s** end-to-end (worker
elapsed 823–906 ms).

Stage 2 (persistent still session): `worker.mjs --serve` reuses one Node
process, one Chromium browser and the serve URL for the same project + exact
package hash + sandbox/runtime/browser fingerprint. Measured 640×360 warm
stills inside bwrap: **575–604 ms** end-to-end (worker 552–608 ms;
`tests`/smoke frame sequence 11–13), first still after session start 1.29 s,
still cache hit **7–13 ms** (probe version cache), cold bundle rebuild after
a runtime change **15.7 s** (bundle 13.8 s). Cancellation kills the bwrap
process tree and the next still respawns successfully in 0.95 s. Sessions are
capped at 2, reaped after 60 s idle, isolated per project/package, and fall
back to the one-shot worker on non-cancellation failure.

Repeated 1080p Product Launch prop edits (frame 60/80, persistent session
warm): text-only edits 1.19–1.20 s each (3 samples), color-only edits
1.20–1.28 s each (3 samples), all cache misses because props change; real
cancellation during an active persistent render returned `CANCELLED` in
166.5 ms. Cold first render after a runtime change was 14.13 s.

Media `renderMedia` smoke (30 f 640×360): 4.83 s including bundle reuse after
the Phase 2 changes (previous CLI smoke 7.30 s, different fixture timing/old
worker), output now `yuv420p / tv / bt709`. Three concurrent bundle requests
for a fresh hash produced one build + two reuses with no leftover lock/temp
directories.

Player HTML remains ~0.43–0.67 s to build (run variance) and edits props instantly; Player
builds now also support allowed image/font/CSS imports within the source
boundary.

### 8.10 Finalization review and fixes (2026-12-28)

Four independent read-only reviews (timeline/idempotency, cache/concurrency,
Remotion isolation/worker, rendering/color) found one confirmed P1 per scope
in two areas and no P0 blockers. Fixed before PR handoff:

- **Legacy `commit_ops` idempotency journals:** pre-Phase-2 records hashed
  validated typed ops (with defaults) while the shared engine hashes raw ops.
  Replay now accepts the legacy typed digest too, so old `request_id`s and
  pending journals keep working (`tests/test_phase2_timeline.py`).
- **`commit_ops` trust store + rollback order:** `commit_ops` accepts an
  explicit `trust_store`, and manifest/timeline rollback now completes before
  the pending journal and staged backup are cleared, so a crash mid-rollback
  leaves recovery state intact.
- **Delivery color QA was dead in production:** the backend now records the
  exact HD SDR color tags it applied (`delivery_color`), `queue_render`
  forwards them into `post_export` expectations, and missing required color
  tags block instead of warning (`tests/test_phase2_quality.py`).
- **Remotion worker hardening:** persistent session cap 2 is enforced under
  concurrency (a busy pool falls back to one-shot instead of opening a third
  session); `best_effort` fallback keeps the requested mode/key and reports
  `isolation_requested` accurately while reusing the direct session; typed
  `REMOTION_*` worker codes (including `REMOTION_COMPOSITION_MISMATCH`) are
  preserved; malformed worker error payloads yield a typed error instead of
  `AttributeError`; the bundle marker mtime is refreshed on reuse so a bundle
  in continuous use is not age-GC'd; preview hex-color schema detection is
  fixed.
- **Cache robustness:** corrupt incremental chunks are now purged by
  releasing only the job's own shared lease (no self-block), malformed
  nested `adapter` metadata and malformed V1 reference sidecars are misses
  instead of crashes, `put()` returns a copy, and a single PNG larger than
  the whole memory budget is not retained.

Remaining P2 items accepted and not fixed in this finalization (documented,
none affect default FFmpeg/VCM delivery): POSIX-only chunk leases (Windows
falls back to previous unguarded behaviour; lock acquisition failure still
fails open), Windows rename-retry helper not applied to every new atomic
publish, TrustStore write path can overwrite a corrupt store with empty state
(fail-closed for execution, data-loss risk), restored-source cache is not
re-hashed per still, NVENC/QSV/libx265 VUI propagation not golden-tested,
safe-margin resource-missing fallbacks still differ, some persistent worker
edge cases (process-group kill after leader exit, 6-minute bundle-lock
heartbeat, unused `run_worker_in_tempdir` helper), and V1 long-form preview
still renders full reference before the first frame.

### 8.11 Manual Windows integration workflow (2026-12-28)

The `workflow_dispatch` run of `.github/workflows/ci.yml` on `dbd04c8`
executed `tests/core` (pass) plus all four Windows integration shards. It
surfaced 16 Windows-only failures not covered by the default Linux integration
matrix. Ten had targeted portability fixes: path-colon temp dirs in template
tests, POSIX-only `/proc` helpers in soak/trace benchmarks, `fc-list`/`bwrap`
host assumptions in two tests, Windows sharing-violation cleanup for VieNeu
request WAVs and concurrent resource extraction, Win32 fake K32 RSS
precedence, POSIX-only browser-pool default-sandbox assumption, and an
fc-list-dependent isolation assertion.

Controlled comparison on `master` (`6784b45`, run `52208095039`) reproduced
the same four failures on Windows: three caption-font strict-QA tests and the
VCM background-export timeout. They were therefore pre-existing, not Phase 2
regressions, but the earlier "runner-load variance" attribution was wrong.

Phase 2.5 fixes (`87e2e87`, `b8dd908`):

- **Strict font verification without `fc-list`:** `_check_fonts` now falls
  back to reading installed font families via PIL from `system_font_dirs()`
  (Windows/macOS), still returning `FONT_UNVERIFIED` when no verifier is
  available; exact family matching. The three strict caption tests pass on
  Windows without weakening QA.
- **FFmpeg 9.1 AAC hang:** the VCM timeout was not a VCM/Chromium stall. The
  last dumped argv was the audio-bed AAC encode; FFmpeg 9.1 changed the native
  AAC default coder to `nmr`, which spins forever on near-silent onsets
  (upstream #25580, fixed after 9.1). `-aac_coder twoloop` (the pre-9.1
  default) is now applied to AAC output on ffmpeg 9.x, replacing the earlier
  50 ms edge-fade mitigation that only masked some cases.
- **Failure cleanup:** FFmpeg timeout/cancel now uses the process-tree kill
  (so a Chocolatey shim cannot orphan the real encoder), and the narration
  test cancels its job on timeout so one failure cannot block later shard
  tests in the single-worker queue.

Final Windows manual run `52215084080` on `b8dd908`: **all green** — Windows
core, Windows integration shards 0–3, Linux core and Linux shards 0–3, plus
green push/PR runs `52215084636`/`52215089555`. Native Windows/macOS Remotion
isolation remains `NOT_TESTED`.

### 8.12 Phase 2.5 architecture and merge-readiness assessment (2026-12-28)

Read-only audit on `b6341a2`/`b8dd908` (no VCM/Remotion implementation was
removed or migrated):

- **Complexity:** PR #12 is 115 files, +14,158/-1,508; Python production
  87,135→90,559 lines (+3.9%). Core changes are targeted simplifications
  (shared transaction engine, single resource source, dead bytecode/deps
  removed), while Remotion adds ~2.5k Python, ~3.1k JS/TS and a 505 MB
  operator-installed `node_modules`. ~1,041 lines are production-dead/test-only
  (`render/scene_runtime.py`, `codevideo/{composition,components,scene_staging}.py`,
  `render/frame_ports.py`; one helper in `scene_staging` must move first).
- **Shared infrastructure:** `.vcm` manifest/package/trust/authoring/build,
  canonical timeline `VcmRef`, transactions, cache keys and preview/signature
  are shared by browser-html VCM and Remotion and must not be deleted as
  "VCM". Remotion still lacks project media binding, GLB/3D, waveform-input
  frame effects, audio, timeline transitions/mattes, cross-platform isolation
  and in-clip incremental rendering; its license is source-available (free
  ≤3 people).
- **Matched performance (640×360, 3 s, 30 fps, software Chromium):** native
  FFmpeg 0.13–0.28 s full export; VCM 8.4–8.8 s cold (warm still 68–82 ms);
  Remotion 20.1–24.4 s cold (bundle 12–15 s; warm cache-hit still 11.7 ms,
  new frame ~0.88 s; warm prop-edit export ~10.5 s vs VCM ~8.3 s). Both browser
  engines are far slower than native FFmpeg for simple titles; performance is
  not decisive between them.
- **Decision inputs:** VCM remains the only engine with the differentiated
  live features and has published workflows; no external user projects or
  issues are tracked, so compatibility risk is uncertain rather than zero.
  Recommendation: keep FFmpeg as the default delivery engine, freeze browser
  VCM feature growth, remove production-dead code and split the 3,345-line
  `render/codevideo_render.py`; keep Remotion optional/experimental and
  frozen behind exact-hash trust with an explicit owner/expiry decision, not
  as primary. Do not retire browser VCM or promote Remotion without a funded
  parity/migration plan.

> **Phase 3 follow-up:** the dead modules above were removed, the renderer was
> split, and the freeze policy was recorded in
> [architecture/README.md](../architecture/README.md#creative-engine-policy-phase-3);
> see [STATUS.md](../../STATUS.md).
