# Phase 7A — Renderer research & evaluation (evidence report)

**Status:** research/evaluation complete; **no production renderer integration**
**Date:** 2026-12-29
**Baseline:** `master` at `69a3826` (Phase 6.5 merged: #20 `91731c4`, #21 `63e67a2`, #22 `69a3826`)
**Evidence root (host-local):** `/data/phase7a-evaluation/`
**Companion decision record:** [PHASE7A_RENDERER_ARCHITECTURE_DECISION.md](PHASE7A_RENDERER_ARCHITECTURE_DECISION.md)

All measurements below are **local, single-host Linux measurements** from this
evaluation. They are not cross-machine benchmarks, not human-creative quality
ratings and not a claim that the POC compositions are production-ready. Items
that were only researched (not executed) are labelled **docs/research**;
items that could not be executed on this host are labelled **N/A** or
**NOT_VERIFIED**.

## 1. Constraints and scope

- Preserve the lightweight architecture: no new mandatory Python/Node
  dependency in the shipped product, FFmpeg remains the primary renderer,
  `timeline.json` remains canonical.
- VCM stays feature-frozen as `DEPRECATION_CANDIDATE`; no VCM removal, no
  runtime deprecation warning.
- Remotion stays optional/experimental (source-available license; paid company
  license above 3 employees).
- Phase 7A must not add production renderer integration or Phase 7B code.
  All POCs live outside the repository under `/data/phase7a-evaluation/`.
- All fixtures are original and generated locally (FFmpeg `lavfi`, Pillow,
  espeak-ng, Python-generated JSON); no network/CDN access is required at
  render time. HyperFrames templates normally reference the GSAP CDN; the POC
  vendors `gsap.min.js` (3.15.0) locally. HyperFrames telemetry is disabled
  with `HYPERFRAMES_NO_TELEMETRY=1`. **Network isolation was not enforced
  around the Node/browser POCs** (no `no_net`/`bwrap` wrapper was applied);
  offline sandbox isolation is therefore **NOT_VERIFIED** here.

## 2. Host and tool versions (measured)

| Item | Value |
|---|---|
| Host | Linux 7.0.0-48-generic x86_64, 28 logical CPUs, 30 GiB RAM |
| GPU | NVIDIA GeForce RTX 4070 SUPER 12 GiB (present; not used explicitly by these runs) |
| Python | 3.14.6 (`/data/vidcraft-mcp/.venv/bin/python`) |
| Node | 24.21.0 |
| FFmpeg | 8.0.1-3ubuntu2 (`--enable-gpl --enable-libass --enable-libx264`) |
| HyperFrames | 0.10.81 (Apache-2.0), local `node_modules` install, CLI binary invoked directly |
| Remotion | 4.0.551 (`@remotion/bundler`, `@remotion/renderer`), React 19.3.1 |
| GSAP | 3.15.0, Standard "no charge" license, vendored locally for offline POCs |
| Browser | HyperFrames/Remotion POCs: Playwright Chromium headless shell build 1260; VCM W6: sandbox Chromium build 1255 (Phase 6.5B default) |
| Fonts | DejaVu Sans / DejaVu Sans Mono / Noto Sans (system fontconfig) |

## 3. Candidate research summary (docs/research, not benchmarked here)

| Candidate | License / cost | Architecture | Assessment for VidCraft |
|---|---|---|---|
| **FFmpeg 8.0.1 + libass** | LGPL/GPL build (this Ubuntu build enables GPL + libx264); codec patent licensing is separate from software license | Native filter graph, timeline compositing, xfade, libass, audio mix | **Retain as primary.** Fastest, deterministic, already shipped, strongest for cut/overlay/caption/crossfade/audio. Weak for DOM/UI/3D authoring. |
| **VCM (internal)** | First-party | Sandboxed browser (Three.js/R3F/GLB) scene renderer | **Keep feature-frozen (`DEPRECATION_CANDIDATE`).** Only evaluated path for GLB 3D scenes (W6); 300f output was bit-identical to Phase 6.5 evidence. |
| **HyperFrames 0.10.81** | Apache-2.0 (per `package.json`); GSAP has its own license | HTML/CSS/SVG compositions + GSAP paused timelines (`window.__timelines`), Puppeteer + chrome-headless-shell + system FFmpeg, streaming encode | **Strongest bounded HTML/kinetic/data/motion pilot.** Offline-capable after vendoring GSAP/assets; fast; clean CLI; but **not bit-deterministic** in repeated runs (see §7) and requires adapter/determinism controls before production. |
| **Remotion 4.0.551** | Source-available; free for individuals / organizations ≤3 employees / non-profits / evaluation; company license required above that | React components rendered frame-by-frame in Chromium, bundled by `@remotion/bundler`, encoded by `@remotion/renderer` | **Keep optional/experimental.** Rich React authoring and decoded-frame bit-identical in W2/W7 repeats (container hash not compared), but 1.17–3.10× slower than HyperFrames across shared workloads (1.3–17× slower than FFmpeg here, especially with bundling) and highest memory; license gate required for commercial adoption. |
| vawe / bloodmotion / Cetus / havi / Revideo / Motion Canvas | Mixed OSS / early-stage (research notes) | Various motion-graphics / programmatic video frameworks | Weaker fit or higher integration/license risk than HyperFrames/Remotion; not benchmarked in this phase. |
| Native DOM/canvas/GPU capture as primary engine | In-house | — | Rejected as engine replacement: duplicates FFmpeg/Chromium stack and maintenance cost; keep as implementation detail inside a browser adapter, not a new engine. |

Patent licensing for H.264/AAC is independent of open-source licenses and must
be reviewed separately before commercial distribution.

## 4. Workload matrix (deterministic local fixtures)

Fixtures live in `/data/phase7a-evaluation/fixtures/` (manifest with FFprobe
data in `fixtures/manifest.json`). All clips are 30 fps H.264/yuv420p; audio is
48 kHz stereo PCM WAV (espeak-ng Vietnamese narration or deterministic layered
tone bed).

| ID | Name | Canvas | Duration / frames | Audio | Description | FFmpeg | HyperFrames | Remotion | VCM |
|---|---|---|---|---|---|---|---|---|---|
| W0 | startup_micro | 640×360 | 1 s / 30 f | no | Micro render for startup/encode overhead | yes | yes | yes | — |
| W1 | cut_overlay | 1920×1080 | 10 s / 300 f | no | 3 clips, cuts, logo overlay, title/subtitle | yes | yes | yes | — |
| W2 | vertical_vi_captions | 1080×1920 | 15 s / 450 f | narration | Vertical video, Vietnamese burn-in captions, logo | native libass/ASS | DOM captions + `<audio>` | React captions + `<Audio>` | — |
| W3 | code_explainer | 1920×1080 | 12 s / 360 f | no | Timed code lines, highlights, Vietnamese step labels | scripted drawtext/drawbox | HTML/GSAP | React | — |
| W4 | product_2_5d | 1920×1080 | 12 s / 360 f | music bed | Rotating 2.5D product card, callouts | rotate+overlay | CSS 3D + GSAP | React CSS 3D | — |
| W5 | longform_crossfades | 1920×1080 | 29 s / 870 f | music bed | 7 clips, six 1 s crossfades, title | `xfade` chain | overlapping `<video>` + GSAP opacity | overlapping `OffthreadVideo` + interpolate | — |
| W6 | product_3d_glb | 1920×1080 | 10 s / 300 f | no (fixture) | Trusted `product-orbit` GLB scene, 180° orbit | **N/A** (no native GLB/3D engine) | **N/A** (no bundled Three.js/GLB loader in offline install) | **N/A** (no bundled Three.js/GLB loader in offline install) | **yes** (reused Product Orbit assets + real MCP stdio) |
| W7 | data_motion_graphics | 1920×1080 | 10 s / 300 f | music bed | Animated 4-bar chart, Vietnamese title/labels | scripted `scale eval=frame` + overlay | HTML/GSAP | React/SVG | — |
| W8 | html_dashboard_capture | 1920×1080 | 10 s / 300 f | no | Rich animated dashboard UI (KPI cards, SVG chart, table) | **N/A** (cannot author live DOM) | HTML/GSAP | React/SVG | — |

W6 is deliberately **not faked** for non-VCM engines with pre-rendered assets
from another engine. For W4/W7, FFmpeg graphs are hand-scripted approximations
that demonstrate authoring friction as well as performance.

## 5. Method

- **Config (fixed for comparability):** 30 fps; browser engines `workers=4`
  (`--workers 4` for HyperFrames; `concurrency=4` for Remotion); HyperFrames
  default quality (`looks`), H.264 output; Remotion codec `h264`, Chromium
  `gl=angle`; FFmpeg explicit `libx264 -preset veryfast -crf 20 -pix_fmt
  yuv420p -r 30` + AAC 160 kbps 48 kHz stereo. Remotion bundles per
  invocation (real CLI-style cold entry; bundling is ~3.2 s warm webpack cache,
  ~14 s on the very first manual run).
- **Timing:** external wall-clock wrapper (`run_measured`) around the full
  engine CLI/process, including startup, compilation/bundling, capture,
  encoding and container assembly. HyperFrames also self-reports stage times;
  Remotion logs `bundle/select/render` timings.
- **Memory:** 50 ms `/proc` sampler summing RSS of the launcher process and all
  descendants (browser workers included); reports **peak process-tree RSS**,
  not a single-process figure.
- **Output analysis:** FFprobe (codec, canvas, frame count, duration, audio
  stream, bitrate, size), decoded-frame `framemd5` SHA-256 of all frames,
  6-frame contact sheet per output, dark-fraction / mean-luma sanity checks,
  and `volumedetect` audio levels. Contact sheets:
  `/data/phase7a-evaluation/frames/contact_sheets/<engine>_<W>_contact.jpg`.
- **Determinism:** FFmpeg W2/W7, HyperFrames W2/W7 and Remotion W2/W7 were
  rendered twice and decoded-frame hashes compared. VCM W6 container SHA-256
  was compared with the Phase 6.5B 300f evidence.
- **No fabrication:** raw logs, JSON summaries, traces and MP4s are under
  `/data/phase7a-evaluation/` and archived in the evidence bundles (see §10).

## 6. Primary measurements (single run, wall-clock and peak tree RSS)

`RTF = video duration / wall seconds` (higher is faster); `fps_eff = frames /
wall seconds`. Peak RSS includes all browser child processes for browser
engines. Full precision is in
`/data/phase7a-evaluation/reports/phase7a_summary.json`.

VCM W6 provenance note: the VCM run used the combined Phase 6.5 verification
tree `9b4d847`, which differs from merged master `69a3826` only in
`docs/STATUS.md` and a one-line comment change in `preview/signature.py` (no VCM
code changes), and the sandbox Chromium build 1255 rather than the Playwright
headless shell 1260 used by the HyperFrames/Remotion POCs.

| Workload | Engine | Wall (s) | RTF | eff. fps | Peak tree RSS (MB) | Size (KB) | Frames | Audio | Non-blank samples |
|---|---|---:|---:|---:|---:|---:|---:|---|---|
| W0 micro | FFmpeg | 0.21 | 4.74 | 142.2 | 62.5 | 5.0 | 30 | no | 6/6 |
| W0 micro | HyperFrames | 4.51 | 0.22 | 6.7 | 2320.7 | 11.6 | 30 | no | 6/6 |
| W0 micro | Remotion | 5.28 | 0.19 | 5.7 | 1657.7 | 13.7 | 30 | no | 6/6 |
| W1 cut/overlay | FFmpeg | 1.79 | 5.59 | 167.8 | 1468.8 | 2799 | 300 | no | 6/6 |
| W1 cut/overlay | HyperFrames | 11.17 | 0.90 | 26.9 | 4065.1 | 5250 | 300 | no | 6/6 |
| W1 cut/overlay | Remotion | 27.54 | 0.36 | 10.9 | 5662.8 | 4609 | 300 | no | 6/6 |
| W2 vertical VI captions | FFmpeg | 4.18 | 3.59 | 107.6 | 1335.0 | 13340 | 450 | AAC 48k st | 6/6 |
| W2 vertical VI captions | HyperFrames | 15.71 | 0.96 | 28.7 | 4126.7 | 18786 | 450 | AAC 48k st | 6/6 |
| W2 vertical VI captions | Remotion | 43.18 | 0.35 | 10.4 | 6692.1 | 16193 | 450 | AAC 48k st | 6/6 |
| W3 code explainer | FFmpeg | 13.34 | 0.90 | 27.0 | 951.9 | 166 | 360 | no | 6/6 |
| W3 code explainer | HyperFrames | 8.42 | 1.43 | 42.8 | 3788.4 | 466 | 360 | no | 6/6 |
| W3 code explainer | Remotion | 17.01 | 0.71 | 21.2 | 3219.0 | 452 | 360 | no | 6/6 |
| W4 product 2.5D | FFmpeg | 2.04 | 5.89 | 176.8 | 1139.1 | 808 | 360 | AAC 48k st | 6/6 |
| W4 product 2.5D | HyperFrames | 15.74 | 0.76 | 22.9 | 4134.6 | 4445 | 360 | AAC 48k st | 6/6 |
| W4 product 2.5D | Remotion | 34.82 | 0.35 | 10.3 | 6009.8 | 3367 | 360 | AAC 48k st | 6/6 |
| W5 crossfades | FFmpeg | 6.42 | 4.52 | 135.6 | 3090.8 | 9088 | 870 | AAC 48k st | 6/6 |
| W5 crossfades | HyperFrames | 25.24 | 1.15 | 34.5 | 4369.0 | 16990 | 870 | AAC 48k st | 6/6 |
| W5 crossfades | Remotion | 78.17 | 0.37 | 11.1 | 7738.6 | 15426 | 870 | AAC 48k st | 6/6 |
| W6 GLB 3D orbit | VCM (fresh MCP) | 99.03 | 0.10 | 3.0 | 1907.6 | 408 | 300 | no | 6/6 |
| W7 data/motion | FFmpeg | 3.04 | 3.29 | 98.7 | 1090.6 | 276 | 300 | AAC 48k st | 6/6 |
| W7 data/motion | HyperFrames | 8.44 | 1.18 | 35.5 | 3445.9 | 353 | 300 | AAC 48k st | 6/6 |
| W7 data/motion | Remotion | 13.80 | 0.73 | 21.7 | 3086.9 | 520 | 300 | AAC 48k st | 6/6 |
| W8 HTML dashboard | HyperFrames | 9.85 | 1.02 | 30.5 | 3837.7 | 560 | 300 | no | 6/6 |
| W8 HTML dashboard | Remotion | 14.75 | 0.68 | 20.3 | 3172.5 | 628 | 300 | no | 6/6 |

VCM W6 notes (measured): fresh Phase 7A real-MCP run took **99.03 s** wall
(94.92 s export job time; 1,907.6 MB peak tree RSS, 17 peak processes);
the container SHA-256 `3df9f8bb...51b0021` is **identical** to the Phase 6.5B
300f artifact (`/data/phase65-evidence/rendered-videos/phase65b_product_orbit_300f.mp4`),
and its decoded-frame hash matched the reanalysis. Phase 6.5B's historical
300f run was 84.24 s export / 87.66 s total in its own window; the difference
between windows is treated as host-load variance, not a regression (same
deterministic output). 900f Phase 6.5B evidence remains 241.5–250.4 s for 3/3
attempts.

Additional measured details:

- **HyperFrames self-reported stages** (CLI, seconds): W0 compile 0.1 /
  setup 0.6 / capture 1.4; W2 compile 0.7 / audio 2.0 / capture 11.4 /
  encode 11.4 / assemble 0.3; W5 compile 0.9 / audio 1.9 / capture 20.7 /
  encode 20.6; W8 compile 0.2 / capture 6.5. CLI-reported render time was
  2.4 s (W0), 13.3 s (W2), 22.8 s (W5), 7.6 s (W8); external wall time adds
  ~2–3 s process/browser/probe overhead.
- **Remotion stage timings** (ms): bundle ≈3.2–3.3 s per invocation after
  warm webpack cache (first cold run ≈14 s); `selectComposition` ≈0.4 s;
  render W5 ≈73.8 s, W2 ≈38.8 s, W8 ≈10.7 s. Bundling per CLI invocation is a
  real startup cost for short clips; a persistent worker/bundle cache would
  amortize it (not implemented in Phase 7A).
- **Output integrity:** every successful output had the expected frame count
  (30/300/450/360/870/300) and resolution/fps; all 6 sampled frames per output
  were non-blank (max dark fraction ≤0.131, limited to black title bars or
  crossfade frames). Remotion MP4 container durations with audio report
  +0.005–0.019 s AAC priming/duration rounding (e.g., W2 15.019 s for 450
  video frames); video stream frame count is exact. This must be normalized or
  tolerated by a future adapter's QA contract.
- **Audio levels** (`volumedetect`): W2 narration mean -22.1 dB (FFmpeg) vs
  -22.0 dB (HyperFrames/Remotion); music-bed workloads reflect the POC volume
  settings (FFmpeg bed unattenuated ≈ -48.2…-48.6 dB mean, HTML/React POCs
  0.65/0.55 volume ≈ -51.9…-53.5 dB mean). No loudness normalization was applied in
  Phase 7A POCs, so these are not loudness-compliance tests. HyperFrames'
  `doctor` notes loudness parity is only claimed on FFmpeg 8.1.2; this host has
  8.0.1, so cross-tool loudness parity is **NOT_VERIFIED** here.
- **VCM W6 audio:** fixture scene exported video-only (no audio stream); that
  matches the Phase 6.5 acceptance fixture (the project includes a narration
  asset but the export path exercised was the VCM overlay visual case).
- **Visual inspection:** contact sheets were generated for every output and
  inspected for W2 (Vietnamese captions + logo), W7 (animated bars/labels),
  W8 (dashboard cards/SVG chart), and spot-checked across engines. FFmpeg's
  ASS caption for W2 with the POC style/font size clips the longest line at
  the frame edge (`WrapStyle: 2`, no auto-wrap); this is a POC style choice /
  authoring limitation, not a libass failure — Vietnamese diacritics rendered
  correctly and the HTML/React versions wrapped correctly. W3/W4/W5/W7/W8
  outputs matched expected scene structure.

## 7. Determinism (measured)

Decoded-frame `framemd5` SHA-256 comparisons across two independent runs:

| Engine | Workload | Run-1 vs run-2 decoded frames | Notes |
|---|---|---|---|
| FFmpeg | W2, W7 | **identical** (450/450 and 300/300 frames) | Same command/config; deterministic |
| VCM | W6 (300f) | **identical** container SHA-256 vs Phase 6.5B 300f evidence | `3df9f8bb…51b0021` |
| Remotion | W2, W7 | **identical** (450/450 and 300/300 frames) | Container hash not compared; decoded frames identical |
| HyperFrames | W2 | **differed in 362/450 frames** | PSNR min 37.42 dB, overall 46.77 dB (finite-frame mean 50.90 dB); first differing frame 88; visually indistinguishable in contact sheets |
| HyperFrames | W7 | **differed in 56/300 frames** | PSNR min 84.71 dB, overall 96.95 dB; first differing frame 218; sub-pixel raster-rounding-scale differences only |

**Finding:** HyperFrames 0.10.81 with `--workers 4` and default mode was **not
bit-deterministic** on this host for either a video+caption workload or a
pure DOM/GSAP workload. The W7 differences (PSNR >84 dB on 56 late frames) are
consistent with browser raster/rounding jitter; the larger W2 differences
(37–50 dB on video/caption frames) are consistent with HTML `<video>` frame
selection capture jitter, but the exact cause was **not** isolated in Phase
7A (would require single-worker/software-raster/`--docker` experiments).
Therefore any HyperFrames adoption requires determinism gates (single-worker
or deterministic capture/raster settings, QA pixel tolerance policy, or
pre-rendered frame capture) before production use. FFmpeg remains the
bit-exact reference path.

## 8. Per-workload findings (measured + judgment)

- **W0/W1 (startup, simple cut/overlay):** FFmpeg is 6–25× faster in wall time
  (W0 21–25×, W1 6–15×) and far lighter (63 MB vs 1.6–2.3 GB tree RSS for
  micro). Browser engines spend most of their cost on Chromium
  startup/bundling even for 30 frames;
  for simple editorial timelines FFmpeg is clearly the right default. HTML
  authoring is still convenient for overlays/titles when already using a
  browser engine.
- **W2 (vertical Vietnamese captions):** FFmpeg+libass is fastest (4.2 s) and
  rendered Vietnamese/Unicode correctly; HyperFrames (15.7 s) and Remotion
  (43.2 s) provide easy CSS typography/wrapping and per-word animation, at
  3.8×/10.3× wall time and 3.1×/5.0× peak RSS vs FFmpeg. For caption-heavy
  social clips, keep FFmpeg primary; use HTML engine only when rich kinetic
  typography/DOM layout is required.
- **W3 (code/explainer):** FFmpeg's scripted `drawtext`/`drawbox` graph was
  the slowest (13.3 s) and hardest to author; HyperFrames was fastest (8.4 s,
  1.4× realtime) and Remotion 17.0 s. This is the clearest workload class
  where a thin HTML adapter adds authoring/performance value over scripted
  FFmpeg filters (though FFmpeg could optimize with pre-rendered assets or
  fewer filters).
- **W4 (product 2.5D/3D-like motion):** FFmpeg rotate+overlay was very fast in
  this synthetic case (2.0 s), but authoring CSS 3D/lighting/spec callouts is
  far easier in HTML/React. True GLB 3D (W6) is only supported by VCM in this
  evaluation.
- **W5 (long-form crossfades, 29 s):** FFmpeg `xfade` chain is fastest (6.4 s)
  and deterministic; HyperFrames 25.2 s (1.15× realtime); Remotion 78.2 s
  (0.37× realtime) and 7.7 GB peak tree RSS. Browser engines scale with frame
  count and concurrent workers; for long-form timelines FFmpeg stays primary.
- **W6 (GLB 3D Product Orbit):** VCM rendered 300f in 99.0 s (~3.0 fps) with
  deterministic output identical to Phase 6.5 evidence; non-VCM engines have
  no bundled GLB/Three.js path (N/A). VCM remains feature-frozen and is the
  only tested path for this capability today; replacement requires an adapter
  or a separate Three.js/GLB pipeline (out of scope for Phase 7A).
- **W7 (data/motion graphics):** HyperFrames (8.4 s) was 1.6× faster than
  Remotion (13.8 s) and much easier than the FFmpeg scripted scale/overlay
  graph (3.0 s, which was fast but brittle to author and produced slightly
  different bar animation). HTML/React/SVG is the natural authoring model for
  chart/motion-graphics workloads; FFmpeg remains viable when graphics are
  simple and pre-designed.
- **W8 (HTML dashboard capture):** Only browser engines can author/capture
  live DOM; HyperFrames 9.85 s (30.5 fps effective) beat Remotion 14.75 s
  (20.3 fps effective). Both outputs matched expected dashboard structure.
  This is a capability class FFmpeg cannot replace without an extra
  browser/capture stack (and screen-capture approaches were rejected as
  non-deterministic and fragile).

## 9. Limitations and NOT_VERIFIED items

- **Single-host, Linux only.** Windows/macOS renderer behavior was not run in
  Phase 7A; macOS remains **NOT_VERIFIED** (no runner). Windows is covered only
  by the repository's Phase 6.5 CI (Python tests), not by these Node/browser
  POCs.
- **POC quality, not full parity.** The HTML/React compositions implement a
  bounded subset of timeline features (cuts, overlays, captions, crossfades,
  bars, dashboard). They do not implement VidCraft's V2 compile semantics,
  audio ducking/EQ/cleanup, motion keyframes, masks, VCM bindings, trust,
  sandboxing or QA contracts. No production adapter is included.
- **Remotion bundling penalty.** Measurements bundle per invocation; a
  persistent worker or prebuilt bundle would reduce startup and short-clip
  wall time (Phase 6 Remotion work already showed cached-bundle reuse), but
  that was not re-measured here. Remotion concurrency/worker settings were
  fixed at 4; default auto-concurrency may change speed/memory.
- **HyperFrames determinism cause not isolated.** Non-bit-determinism is
  measured and quantified (PSNR/frame counts) but the precise source (video
  capture timing vs GPU raster vs worker concurrency) is **NOT_VERIFIED**.
- **No GPU acceleration claims.** `hardware gpu` appeared in HyperFrames logs,
  but no GPU-vs-CPU ablation was run; peak RSS includes 4 Chromium workers and
  is configuration-dependent.
- **No loudness/audio parity certification.** FFmpeg 8.0.1 vs HyperFrames'
  FFmpeg 8.1.2 loudness claim is **NOT_VERIFIED**; POC volume settings differ
  by design.
- **Codec/patent licensing** is out of scope (software licenses recorded in
  §3; patent review separate).
- **First-run cold costs:** the very first Remotion manual invocation took
  15.9 s (14.0 s bundle) before webpack cache warmed; reported table values are
  warm-cache per-invocation bundles (~3.2 s). Node/npm installs themselves are
  outside render timing.
- **VCM W6** is a single fresh 300f run plus reused Phase 6.5B 300/450/600/900f
  evidence; no new 900f run was performed in Phase 7A.
- **VCM W6 duplicate run note:** an accidental duplicate background invocation
  against the same workdir failed at frame 199 (job `job_9b2b950d`); its log is
  preserved as `evidence/vcm/W6_duplicate_concurrent_failed.log` and its numbers
  are not used. The successful measured run is `job_e6c87ee7`.
- **Color range/VUI parity NOT_ANALYZED:** Remotion POC outputs report
  `yuvj420p` (full range) while FFmpeg, HyperFrames and VCM outputs report
  `yuv420p` (limited/tv range); no color-range/VUI parity test was run, so a
  production adapter must normalize pixel format/color tags.

## 10. Evidence layout and reproduction

Host-local tree under `/data/phase7a-evaluation/`:

```
fixtures/           synthetic videos, portrait clip, images, Vietnamese narration, music bed,
                    captions_vi.json, data.json, manifest.json, gsap.min.js
scripts/            make_fixtures.py, bench_common.py, reanalyze_contacts.py,
                    determinism_check.py
baseline/           run_ffmpeg.py + outputs/ffmpeg/, evidence/ffmpeg/
alternative/hyperframes/  build_compositions.py, run_hyperframes.py, workloads/W*/index.html,
                          outputs/hyperframes/, evidence/hyperframes/
alternative/remotion/     src/index.tsx, render_once.mjs, run_remotion.py,
                          outputs/remotion/, evidence/remotion/
vcm/                orbit_workflow.py, run_vcm.py, orbit_300_work/ (trace),
                    outputs/vcm/, evidence/vcm/
frames/contact_sheets/   <engine>_<W>_contact.jpg (FFmpeg, HyperFrames, Remotion, VCM)
reports/            environment.json, phase7a_summary.json, final_report_vi.md
evidence/determinism.json  repeat-run hashes + HyperFrames PSNR diff summary
licenses/           license/install notes for evaluated tools
```

Reproduction (from `/data/phase7a-evaluation`):

```bash
/data/vidcraft-mcp/.venv/bin/python scripts/make_fixtures.py
/data/vidcraft-mcp/.venv/bin/python baseline/run_ffmpeg.py
/data/vidcraft-mcp/.venv/bin/python alternative/hyperframes/build_compositions.py
HYPERFRAMES_NO_TELEMETRY=1 \
HYPERFRAMES_BROWSER_PATH=/home/kien/.cache/ms-playwright/chromium_headless_shell-1260/chrome-headless-shell-linux64/chrome-headless-shell \
  /data/vidcraft-mcp/.venv/bin/python alternative/hyperframes/run_hyperframes.py
/data/vidcraft-mcp/.venv/bin/python alternative/remotion/run_remotion.py
/data/vidcraft-mcp/.venv/bin/python scripts/reanalyze_contacts.py
/data/vidcraft-mcp/.venv/bin/python scripts/determinism_check.py
/data/vidcraft-mcp/.venv/bin/python vcm/run_vcm.py
```

Compact and full evidence archives are created beside the evidence root:
`/data/vidcraft-phase7a-evidence-compact.zip` and
`/data/vidcraft-phase7a-evidence-full.zip` (full contains rendered MP4s, raw
logs/JSON/contact sheets/scripts; node_modules and duplicate hardlinked assets
are excluded).

Archive verification (Phase 7A finalization audit): both archives are
host-local under `/data/` and were absent from the previously reported paths
until regenerated and integrity-checked during finalization. The compact
archive (3.4 MB, 63 files) holds reports, the consolidated summary JSON,
determinism evidence, license notes, 38 contact sheets, scripts and the
independent review — representative results, but **no MP4 videos**. The full
archive (690 MB, 906 files, 93 MP4s, `unzip -t` clean) holds the rendered
outputs and raw logs/evidence. Neither archive is committed to the repository;
they are not directly downloadable by a remote reader of the repository.

## 11. Conclusion

The measured evidence supports a **two-track decision**, recorded formally in
[PHASE7A_RENDERER_ARCHITECTURE_DECISION.md](PHASE7A_RENDERER_ARCHITECTURE_DECISION.md):

1. **FFmpeg 8.0.1 + libass + canonical `timeline.json` stays the primary,
   deterministic, low-memory renderer** for cuts, overlays, captions,
   crossfades, audio and long-form timelines. No new mandatory dependency is
   justified by these numbers.
2. **HyperFrames 0.10.81 is the strongest candidate for an optional, bounded
   HTML/kinetic/data/motion-graphics pilot** via a thin VCM→HyperFrames
   adapter, but only behind determinism/licensing/QA gates (it is Apache-2.0;
   GSAP licensing must be checked; non-bit-deterministic output must be
   resolved or accepted with QA tolerance).
3. **Remotion remains optional/experimental** (React ergonomics +
   decoded-frame bit-identical in W2/W7 repeats, container hash not compared;
   slower and much heavier; commercial company license required above 3
   employees).
4. **VCM stays feature-frozen (`DEPRECATION_CANDIDATE`)** and is not removed;
   it is still the only evaluated path for GLB 3D scenes. No Phase 7B
   implementation is included.
