# Phase 7B.1 — HyperFrames technical validation (determinism, offline runtime, media parity)

**Status:** research/validation only — **no production adapter, no mandatory dependency**
**Date:** 2026-12-29
**Branch:** `research/phase7b-hyperframes-validation`
**Evaluated version (pinned to Phase 7A):** HyperFrames `0.10.81` (Apache-2.0), Node `24.21.0`,
Playwright `chrome-headless-shell` build `1260`, FFmpeg `8.0.1-3ubuntu2`, GSAP `3.15.0` (vendored locally)
**Baseline:** `master` at `5605536` (Phase 7A merged)
**Evidence root (host-local):** `/data/phase7b-evidence/hyperframes/`
**Scripts:** `research/phase7b/hyperframes_experiment.py`, `research/phase7b/aggregate_determinism.py`
**Phase 7A baseline:** `docs/engineering/PHASE7A_RENDERER_EVALUATION.md`, `docs/engineering/PHASE7A_RENDERER_ARCHITECTURE_DECISION.md`

All numbers below are local, single-host Linux measurements from this validation
and are not cross-machine benchmarks. Items not executed are labelled
`NOT_VERIFIED`. This record does **not** approve licensing, does not add a
production adapter and does not close `RENDERER-G4`–`RENDERER-G6`.

## 1. Objective and scope

Determine whether HyperFrames `0.10.81` is suitable for a lightweight, optional
and reproducible VidCraft creative workflow, and resolve or bound the Phase 7A
determinism open question (`RENDERER-G2`). The Phase 7A compositions, fixtures,
versions, browser and encoding settings were reused unchanged as the reference
baseline. No newer release was evaluated.

## 2. Determinism root-cause investigation

### 2.1 Method — layer separation

Each repeated render pair was compared at the decoded-frame layer (ffmpeg
`framemd5`, RGB PSNR/SSIM per frame). To locate the earliest diverging layer:

| Layer | Probe | Result |
|---|---|---|
| L1 composition/scene state | static-caption variant vs animated variants | static text is identical across repeats |
| L2 browser layout/animation state | animated `scale` on text vs `opacity`+`y` only | animated **scale on text** is the divergence trigger |
| L3 captured pre-encode frames | `--format png-sequence` slice (W2 1–3 s, 60 PNG frames, workers=1, software) | 60/60 PNG frames identical in that probe; slice MP4 at workers=4 showed 1/90 PNG frame differing |
| L4 encoded video | slice MP4 comparison (W2 0–3 s, workers=4 software) | decoded frames identical in that slice; full-length runs differ at the same layers as L3 |
| L5 decoded frames | full-length ffmpeg `framemd5` / PSNR | differences are confined to caption glyph pixels (bbox y≈1568–1638 for worst W2 frame) |
| L6 container metadata | ffprobe stream/frame counts | identical frame counts, fps, resolution, audio stream layout |

Isolation experiments changed one variable at a time: worker count (1 vs 4),
raster backend (`--no-browser-gpu` software vs default hardware GPU), source
video extraction format (`auto` vs `png`), presence of `<video>`, presence of
captions, text-shadow, and the `scale` property in the GSAP tween.

### 2.2 Results (measured, `/data/phase7b-evidence/hyperframes/determinism_summary.csv`)

| Workload | Config | Repeats | Differing frames | PSNR min / avg (dB) | SSIM min/mean | Result |
|---|---|---:|---:|---|---|---|
| W2 (15 s, 450 f) | workers=4, default (hardware GPU) | 2 | 349/450 | 34.22 / 47.01 | 0.9923 / 0.9999 | not identical |
| W2 | workers=4, `--no-browser-gpu` | 2 | 374/450 | 34.27 / 46.79 | 0.9916 / 0.9999 | not identical |
| W2 | workers=1, `--no-browser-gpu` | 2 | 238/450 | 34.40 / 50.19 | 0.9951 / 0.9999 | not identical |
| W2 | workers=4, software, `--video-frame-format png` | 2 | 311/450 | 34.26 / 48.11 | 0.9946 / 0.9999 | not identical |
| W2 video-only variant (captions removed) | workers=4, software | 2 | 0/450 | — | 1.0 | **identical** |
| W2 captions-only variant (no `<video>`) | workers=4, software | 2 | 330/450 | 34.65 / 54.36 | 0.9998 / 1.0 | not identical |
| W2 static captions (no tween) | workers=4, software | 2 | 0/450 | — | 1.0 | **identical** |
| W2 animated scale, text-shadow removed | workers=4, software | 2 | 186/450 | 34.21 / 52.83 | 0.99997 / 1.0 | not identical |
| W2 animated opacity+translate, **no scale**, software | workers=4 | 3 | 0/450 | — | 1.0 | **identical (3/3)** |
| W2 animated opacity+translate, **no scale**, hardware GPU | workers=4 | 3 | 0/450 | — | 1.0 | **identical (3/3)** |
| W2 static `scale(0.97)` text (7–8 s slice) | workers=4, software | 3 | 0/30 | — | 1.0 | **identical (3/3)** |
| W7 (10 s, 300 f) | workers=1, default (hardware GPU) | 2 | 208/300 | 60.02 / 69.29 | 0.99996 / 1.0 | not identical |
| W7 | workers=4, `--no-browser-gpu` | **5** | 0/300 | — | 1.0 | **identical (5/5)** |
| W7 | workers=1, `--no-browser-gpu` | 2 | 0/300 | — | 1.0 | **identical (2/2)** |
| W7 Phase 7A baseline | workers=4, default (hardware GPU) | 2 | 56/300 | 84.71 / 96.95 | — | not identical |

Representative amplified difference images:
`/data/phase7b-evidence/hyperframes/frame-differences/`
(`W2_w4_swrast_worst_diff.png`, `W2_scale_text_worst_diff.png`, plus the
corresponding a/b frames).

### 2.3 Findings

1. **W7 (pure DOM/SVG shape animation, `scaleY` on bars) is fixed by software
   rasterization.** `--no-browser-gpu` produced bit-identical decoded frames in
   5/5 repeats at workers=4 (and 2/2 at workers=1). The Phase 7A variation was
   hardware-GPU raster jitter on fractional transforms, not GSAP timing or
   encoding. Cost: ~12.1 s vs 8.4 s wall (~1.4×) at workers=4; workers=1
   software was ~35 s.
2. **W2 (video + animated Vietnamese captions) has a second, independent
   source: animated CSS `scale` on text.** It persists with software raster,
   single worker and PNG source-frame extraction, so it is not the hardware
   raster path, worker scheduling or video decoding. It disappears when the
   captions are static, when the animated `scale` property is removed (keeping
   opacity + translate), or when the text is statically pre-scaled (fractional
   `scale(0.97)` static text is deterministic). `<video>`-only is deterministic.
3. **The visual difference is localized to caption glyph rasterization**
   (thin outlines on glyph edges inside the caption box; no layout shift, no
   timing/frame-count change, no missing content, no audio change). Worst-frame
   PSNR ~34 dB is a high-contrast glyph-edge effect, not a frame-time offset.
4. **The video-only path is deterministic**, so HTML `<video>` capture is not
   the Phase 7A W2 cause.
5. **Remaining uncertainty:** the exact Chrome internal mechanism for animated
   text-scale glyph rasterization is not proven (glyph-cache/rasterization
   state under fractional transform is the working hypothesis). A deterministic
   configuration was demonstrated empirically, which is sufficient for the
   quality policy below.

### 2.4 Rendering quality policy

| Class | Definition | HyperFrames 0.10.81 status |
|---|---|---|
| **A — Exact deterministic output** | Repeated runs give identical decoded frames, frame count and timing; audio consistent | Achieved for W7 with `--no-browser-gpu` (5/5); achieved for W2 with software raster **and** animated text without `scale` (3/3); achieved for W2 video-only and static captions |
| **B — Bounded visual variation** | Root cause understood; variation limited to documented perceptual differences; no timing/layout/missing-content/alpha changes; representative frames inspected; tolerances justified | W2 with animated text `scale` (any raster/worker config tested): root cause localized to glyph rasterization under animated scale; 34–54 dB PSNR, SSIM ≥0.99, confined to caption glyph edges. Allowed only for exploratory/preview workflows, **excluded** from final delivery/QA baselines unless the authoring rule below is applied |
| **C — Uncontrolled variation** | Unknown cause, timing/layout/animation/missing-frame failures | Not observed in any tested configuration |

**Authoring rule (for a future optional workflow):** animate text with opacity
and translate, not `scale`; animate scale only on shapes/SVG; pass
`--no-browser-gpu` for reproducible runs. Pre-rendered text (PNG/SVG image) is
a deterministic alternative if scale motion on text is required.

## 3. Repeatability test matrix — summary

| Workload | Version | Browser | Workers | Render mode | Repeats | Differing frames | Max error | Min PSNR | SSIM | Timing | Peak memory |
|---|---|---|---:|---|---:|---:|---|---:|---|---|---|
| W2 | 0.10.81 | headless-shell 1260 | 4 | default GPU | 2 | 349/450 | 255 (glyph edge) | 34.22 dB | 0.9923 | 17.8 s / 17.4 s | 4.1 GB (Phase 7A) |
| W2 | 0.10.81 | headless-shell 1260 | 4 | software | 2 | 374/450 | 255 | 34.27 dB | 0.9916 | 25.4 s / 25.0 s | not re-measured |
| W2 | 0.10.81 | headless-shell 1260 | 1 | software | 2 | 238/450 | 255 | 34.40 dB | 0.9951 | 87.7 s / 87.6 s | not re-measured |
| W2 (no text scale) | 0.10.81 | headless-shell 1260 | 4 | software | 3 | 0/450 | 0 | — | 1.0 | ~25 s | not re-measured |
| W2 (no text scale) | 0.10.81 | headless-shell 1260 | 4 | default GPU | 3 | 0/450 | 0 | — | 1.0 | ~18 s | not re-measured |
| W7 | 0.10.81 | headless-shell 1260 | 4 | software | 5 | 0/300 | 0 | — | 1.0 | 12.2 s / 11.7 s | not re-measured |
| W7 | 0.10.81 | headless-shell 1260 | 1 | software | 2 | 0/300 | 0 | — | 1.0 | 34.9 s / 35.2 s | not re-measured |
| W7 | 0.10.81 | headless-shell 1260 | 1 | default GPU | 2 | 208/300 | 255 | 60.02 dB | 0.99996 | 14.3 s / 14.1 s | not re-measured |

Peak memory was measured in Phase 7A at workers=4 (~4.1–4.4 GB tree RSS); the
Phase 7B probes did not re-run the process-tree sampler, so memory numbers
here are **not re-measured**.

## 4. Offline execution and runtime validation

Status vocabulary: `OFFLINE_ASSETS_ONLY`, `VERIFIED_OFFLINE_RUNTIME`,
`VERIFIED_NETWORK_ISOLATION`, `NETWORK_REQUIRED`, `NOT_VERIFIED`.

- **VERIFIED_NETWORK_ISOLATION** for W7 and W2: renders succeeded inside
  `bwrap --dev-bind / / --unshare-net --die-with-parent` (no network
  namespace), with `HYPERFRAMES_NO_TELEMETRY=1`,
  `HYPERFRAMES_NO_UPDATE_CHECK=1`, `HYPERFRAMES_NO_AUTO_INSTALL=1`, vendored
  GSAP and local assets. W7 offline output was bit-identical to the online
  software-raster output (`fcfa3b1b11908112…`). W2 offline output was valid
  (450 frames, 15.0 s, H.264 + AAC 48 kHz stereo).
- **Clean-cache offline render verified:** the frame extraction cache
  (`/tmp/hyperframes-extract-cache-<uid>`) was moved aside and W2 rendered
  again under `--unshare-net`; it succeeded and rebuilt the cache locally.
- **OFFLINE_ASSETS_ONLY → VERIFIED_OFFLINE_RUNTIME** for these workloads: no
  CDN, no runtime download, no network requirement observed for render.
- **NOT_VERIFIED / NETWORK_REQUIRED (optional features):** HyperFrames ships
  optional cloud/AI features with env vars (`HYPERFRAMES_API_KEY`,
  `HYPERFRAMES_AUDIO_API_URL`, Gemini/OpenRouter/Vision variables) and
  auto-update/auto-install behavior; these are not needed for render and must
  stay disabled in any future workflow. TTS/Whisper/onnxruntime are optional
  and install on first use — out of scope here.
- **Runtime requirements:** Node `>=22.19.0` (package `engines`), Puppeteer
  `chrome-headless-shell` (external browser path via
  `HYPERFRAMES_BROWSER_PATH`), system `ffmpeg`/`ffprobe` on `PATH`. No Docker
  needed for normal renders; `--docker` exists for deterministic renders but
  was not evaluated (image not present locally).
- **Cross-platform:** Linux only (`x86_64`). Windows and macOS were **not
  executed** in this validation (`NOT_VERIFIED`); the Phase 7A limitation
  stands.

## 5. Audio, FFmpeg and output parity

- **FFmpeg 8.1.2 question resolved:** the string `8.1.2` is a `doctor`-only
  informational constant (`TESTED_FFMPEG_VERSION`): the doctor message says
  *"loudness numbers are only comparable on 8.1.2"*. It does **not** gate
  rendering and no `loudnorm` filter is used by the render/audio path
  (audio assembly uses `amix`/`aresample`/`apad` and per-clip volume gain;
  `ebur128` appears only for measurement). Rendering on FFmpeg `8.0.1` works;
  cross-tool loudness numbers are simply not guaranteed comparable.
- **Measured output properties (HyperFrames W2 offline vs FFmpeg baseline W2):**

| Property | FFmpeg W2 | HyperFrames W2 | Match |
|---|---|---|---|
| Container duration | 15.000 s | 15.000 s | yes |
| Video frames / fps | 450 / 30 | 450 / 30 | yes |
| Pixel format | yuv420p | yuv420p | yes |
| Audio | AAC 48 kHz stereo, 705 frames, start 0 | AAC 48 kHz stereo, 705 frames, start 0 | yes |
| Integrated loudness (ebur128) | −19.5 LUFS | −19.4 LUFS | ±0.1 LU |
| True peak | −3.1 dBFS | −2.9 dBFS | ±0.2 dB |

  For W5/W7 music-bed workloads the HyperFrames POC audio is authored at lower
  volume (0.65/0.55) by design: measured −49.6 vs −45.9 LUFS (W5) and −51.1 vs
  −46.1 LUFS (W7); this is POC authoring, not normalization, and HyperFrames
  does not apply loudness normalization.
- **A/V sync:** both streams start at 0.000; audio and video durations are
  exactly equal in all measured outputs; no drift observed.
- **Audio sample-rate/mono/stereo/fade/normalization matrices** beyond these
  workloads were **not** executed (`NOT_VERIFIED`); Workflow B (HyperFrames
  renders visual media, VidCraft/FFmpeg owns audio on the canonical timeline)
  is recommended because it keeps one audio engine, one loudness policy and
  one QA gate, and the measured video-only path is deterministic.

## 6. Licensing and dependency assessment (engineering, not legal approval)

| Component | Version | Official source (captured locally) | License | Commercial use | Redistribution | Remaining uncertainty |
|---|---|---|---|---|---|---|
| HyperFrames | 0.10.81 | `node_modules/hyperframes/package.json` (`license: Apache-2.0`; repo `github.com/heygen-com/hyperframes`) | Apache-2.0 | Permitted under Apache-2.0 terms | No LICENSE file in the npm package; notice/attribution must be preserved | No formal legal review; trademark/notice obligations to confirm |
| GSAP | 3.15.0 | `node_modules/gsap/package.json` (`Standard 'no charge' license: https://gsap.com/standard-license`) | GSAP Standard license | Free for most uses; some plugin/use cases require a Business license | Bundling/redistribution terms need review | Not reviewed by counsel; confirm for target commercial use and plugins |
| Remotion / @remotion/* | 4.0.551 | `remotion/node_modules/remotion/LICENSE.md` | Source-available; free for individuals, non-profits, evaluation, for-profit ≤3 employees; paid company license above that | Restricted by org size | Not bundled by VidCraft | License terms change in Remotion 5.0 (noted in LICENSE.md); review before adoption |
| FFmpeg (Ubuntu build) | 8.0.1-3ubuntu2 | `ffmpeg -version` / `-buildconf` | Ubuntu build enables GPL + libx264 | GPL obligations apply to distributed build; H.264/AAC patent licensing is separate | Do not redistribute binary with VidCraft | Codec patent review outstanding |
| Chromium headless shell | Playwright build 1260 | host Playwright cache | BSD-style Chromium licenses | Permitted | Do not bundle in VidCraft | None for evaluation |

Distribution-model distinction: the evaluated mode is *user installs an
external CLI and browser independently; VidCraft documentation references it
and invokes an installed CLI*. That is different from embedding or
redistributing a runtime, and the latter is not authorized. **`RENDERER-G4`
remains OPEN** — no legal sign-off is claimed.

## 7. Gate status after Phase 7B.1

| Gate | Phase 7A | Phase 7B.1 status | Evidence / remaining requirement |
|---|---|---|---|
| RENDERER-G0 Evidence | MET | MET (this validation + Phase 7A archives) | `/data/phase7b-evidence/hyperframes/`, `/data/phase7a-evaluation/` |
| RENDERER-G1 Direction | ACCEPTED (owner) | ACCEPTED (unchanged) | FFmpeg primary; HyperFrames experimental pilot candidate; no production adapter |
| RENDERER-G2 HyperFrames determinism | OPEN | **OPEN — root cause isolated; deterministic recipe demonstrated** | W7 software raster 5/5 identical; W2 deterministic when animated text avoids `scale` (3/3); default W2 animated-scale remains Class B (bounded, root-caused). Remaining: decide whether Class B tolerance is acceptable for any workflow and verify on Windows |
| RENDERER-G3 Runtime/audio parity | OPEN / NOT_VERIFIED | **PARTIALLY_MET** | Offline enforced (`bwrap --unshare-net`) incl. clean cache for W2/W7; FFmpeg 8.1.2 is doctor-only, no loudnorm; audio duration/loudness parity measured for W2/W5/W7; full audio matrix and Windows/macOS not verified |
| RENDERER-G4 Licensing | OPEN | OPEN | Engineering table above only; no legal approval; GSAP/HyperFrames notice and patent review outstanding |
| RENDERER-G5 Adapter contract | NOT_STARTED | NOT_STARTED (not authorized) | No production adapter in this PR |
| RENDERER-G6 Cross-platform CI | NOT_VERIFIED | NOT_VERIFIED (Linux only) | Windows/macOS not executed |

## 8. Conclusion

HyperFrames `0.10.81` can be made **reproducible (Class A)** for the tested
workloads with pinned software rasterization and an authoring rule that avoids
animated `scale` on text. With default settings and animated text scale it is
**Class B** (root cause localized to browser glyph rasterization under animated
transform; no timing/layout/missing-content defects). Offline rendering with
enforced network isolation works for the tested compositions, including a
clean cache. The FFmpeg 8.1.2 note is informational only. Licensing remains an
open gate.

Technology status: **EXTERNAL_EXPERIMENTAL_ONLY** — no production adapter, no
mandatory dependency, no change to the FFmpeg-primary architecture.
