<img src="assets/logo.svg" alt="VIDCraft logo" width="96">

# VIDCraft-MCP

AI-native video editing engine. MCP-first, local-first, open source (AGPL-3.0).

VIDCraft lets an AI agent assemble finished videos from footage, photos, audio, and titles. The agent edits a validated timeline, previews cheap storyboards, and exports broadcast-ready files. **Agents never write raw FFmpeg commands — the backend owns every filter graph.**

> Demo (20s): prompt in Claude Desktop → `timeline_patch` → `render_storyboard` → `.mp4` with Vietnamese subtitles + PiP.
> Add `assets/demo.mp4` / GIF here once recorded.

## Why VIDCraft

- **Atomic timeline:** every patch is validated, dry-runnable, revisioned, branchable, and revertible. ≤200 ops per patch with per-op errors.
- **Frame-accurate:** integer frames in rational timebase `{fps_num, fps_den}`, including `30000/1001` NTSC. No float seconds as source of truth.
- **Honest effects:** `effect_catalog` lists only what the backend really renders on this host. Anything else returns `unavailable | experimental | requires_gpu` — never faked.
- **Sandboxed code-video:** `.vcm` validated, plain copy-build with lockfile, offline pinned TS/TSX+Tailwind worker, SHA-256 trust (`vidcraft codevideo trust <sha256>`), managed Playwright Chromium only, OS sandbox (`bubblewrap`/`nsjail` where available) + unprivileged UID.
- **Preview before export:** storyboard → 360p preview → preflight QA → export. A single FFmpeg process is capped at `VIDCRAFT_FFMPEG_MAXRSS_MB` (default `8192`, `0` disables).

## Quickstart

```powershell
$env:VIDCRAFT_WORKSPACE = "D:\Videos\VIDCraft"
uv sync --extra dev
uv run vidcraft-doctor
uv run vidcraft demo
```

Without `VIDCRAFT_WORKSPACE`, a `VIDCraft` folder in your home directory is used, so footage never lands in the source repo. `vidcraft demo` builds a small slideshow and prints the project id and output path.

Full check: `uv run pytest -q` + `uv run ruff check src tests`.

## MCP client setup

If installed from PyPI (recommended for trial):

```json
{
  "mcpServers": {
    "vidcraft": {
      "command": "uvx",
      "args": ["vidcraft-mcp"]
    }
  }
}
```

From source:

```json
{
  "mcpServers": {
    "vidcraft": {
      "command": "uv",
      "args": ["run", "python", "-m", "vidcraft.mcp.server"],
      "cwd": "D:/Dev/VIDCraft-MCP"
    }
  }
}
```

## What it does

- **Timeline:** inserts, gaps, ripple/slip/slide/roll, `jcut` J/L cuts, `mount_sequence` nested projects, `multicam_group`/`multicam_cut`, `remove_silence`, SRT import, karaoke words, text move/fade/scale (`\move \fad \t \fs`), markers, edge/marker snapping, motion keyframes + `set_speed_curve` ramps, per-clip transform, fades, LUTs (`look.lut` as `asset:<id>`), HDR tonemap + 10-bit passthrough.
- **Audio:** per-clip gain/fades, pitch-safe speed, EQ/denoise/compressor, echo/reverb/room SFX, sidechain ducking, loudnorm, peak limiter, `audio_only` `.m4a`/`.wav` export.
- **Speech cleanup:** `set_audio_clean` on audio clips — RNNoise (`arnndn`, bundled local model, CPU, no torch), GTCRN (bundled ONNX via optional `onnxruntime`, modern quality, still no torch, stereo image preserved) or spectral `afftdn`, with dry/wet strength and a pre-denoise high-pass. v1-only; v2 refuses it explicitly (see `docs/AUDIO_CLEAN.md`).
- **Render:** `render_storyboard` (instant), `render_preview` / `render_export` (single background worker, immediate job handle + coalescing, `job_get` poll, `job_cancel` kill). Delivery overrides: codec, rate control, fps (`24/25/30/50/60` or `30000/1001`), resolution, audio bitrate/channels, `hwaccel`, `ten_bit`. NVENC/QSV only when probed usable, otherwise reported software fallback.
- **Interactive preview (Wave 9):** `preview` evaluates any rendered-timeline frame through the v2 single-frame compositor, with a content-addressed v1 reference fallback for captions/VCM/grades. Frames carry backend, cache hit, stale status, limitations and a bounded PNG. A priority scheduler (latest-request-wins, coalescing, sessions) and an optional loopback-only token-protected transport (`vidcraft preview-serve`) serve scrubbing without one full render per edit. `render_export(strict=true)` refuses named silent-loss cases (no-op effect, hard-cut transition including short handles/gaps, invalid LUT, ignored mask/font, approximate ramp, unapproved license under commercial intent) with recoverable PREFLIGHT errors; `allow_fallbacks`/`commercial` are explicit.
- **Stock assets (Wave 9/10):** `asset_provider` supports Pexels/Pixabay (keyed) and keyless Wikimedia Commons, Internet Archive and Openverse (image/audio; Wikimedia/IA also video). It separates read-only search, resolve, license approval, bounded acquisition and provenance ingest. Only provider-returned HTTPS URLs on allow-listed hosts are fetched; SSRF/DNS-rebind/redirect/size checks, SHA-256, a per-project quota and manifest provenance are enforced. No arbitrary URL/fetch tool. YouTube ripping is deliberately not implemented. See `docs/engineering/WAVE9_ASSET_POLICY.md` and `WAVE10_KEYLESS_ASSETS.md`.
- **Director asset workflow:** `director` (`plan_assets` / `acquire_assets`) derives requirements from a brief, searches approved providers, and after explicit selection acquires/ingests assets and returns a brief with real manifest asset ids. `edit_plan` then compiles the EDL; `timeline_patch` applies it. No automatic creative selection.
- **Thumbnails:** first-class `thumbnail` tool (`compile` dry-run, `render` offline Pillow still, `preview` Chromium HTML/TSX capture, `package` parameterized variants + editable manifest). Real footage frames, Tailwind/SVG/gradients, Vietnamese typography; compositions persist under `<project>/thumbnails/<id>/`.
- **Code-video:** trusted `.vcm` timeline clips, auto pre-render QTRLE overlay composited over raw footage, `video_slot`/`image_slot` media bindings decoded by FFmpeg into the page (see `docs/VCM_MEDIA_SLOTS.md`). Effect/transition roles, TTS, and 3D remain gated — see `docs/STATUS.md`.
- **Media + AI (explicit opt-in, never auto-download):** `media_scan` (silence/black/freeze/loudness suggestions), `footage_analyze`/`storyboard`/`inspect`/`select`/`track` (classical CV only), `transcript_transcribe` (local faster-whisper / whisper.cpp), `footage_search` (keyword + optional CLIP semantic), `footage_detect` (YOLOv8n, `requires_review`). Fetch is only via `vidcraft models fetch`. See `docs/GPU_SETUP.md`.
- **Workspace:** portable projects (`.vidcraft/project.json` is truth, `projects.sqlite` is index), copy/link ingest with SHA-256, relink, packaging, cache cleanup, health/retarget, collage, `subtitles=true` SRT sidecar.
- **QA:** `qa_inspect` static preflight + optional post-export verification (black/frozen/clipping) + `scopes=true` waveform/RGB-parade/vectorscope measurements. Measurements only, never verdicts.
- **Languages:** no hardcoded locale. English `message` canonical + `locale` map, BCP-47 `lang` on transcripts/captions, script-agnostic search and renderers (libass/Pillow pass any Unicode through).
- **Settings & secrets:** Dear PyGui app (separate process, fixed argv), OS credential store with 0600 fallback, `settings_status`/`settings_capabilities` return `configured: bool` only — keys never cross MCP.

## How it works

```text
agent op → timeline_patch (validate + dry-run) → atomic transaction → revision
  → RenderIR compile → storyboard / preview / export → qa_inspect
```

```text
<workspace>/
  projects.sqlite   index only
  cache/            shared, deletable, rebuildable
  <project_id>/
    .vidcraft/      project.json, timeline.json, history, asset manifest
    source/         copy-mode originals (immutable)
    renders/        storyboards, previews, segment cache
    exports/        final deliverables
```

## Honest limits

No inflated claims. The shipping gate is `docs/STATUS.md` (evidence-based, 2026-12-03). Still missing / gated:

- RenderIR v2: still-stage executor plus the opt-in plan→slice bridge
  (`render/plan_to_slice.py`): cuts/crossfade (`p=k/d` frame clock),
  constant speed, gain/mute, static image overlays, constant duck, single/
  two-pass loudness, static caption burn, VCM frame ingest and exact VFR
  PTS frame selection. Rendering is streaming (one composed frame at a
  time; bounded memory) with a pooled reusable decoder. v1 remains the
  delivery path for every MCP/CLI render; speed curves, masks, motion,
  blend>normal, HDR, karaoke/partial captions and audible VCM sides raise
  `UNSUPPORTED` in v2 rather than rendering wrong.
- VCM `effect`/`transition` *roles* run through the H3 frame-input pipeline
  (manual bindings or an overlay marker covering one silent timeline
  overlap). Audible/styled sides and shared-clip overlaps stay
  `UNSUPPORTED`, never faked. CPU `fx.*`/`tx.*` code-effects execute on
  real frames.
- Sandbox verified on Linux (`bwrap` + UID); Windows/macOS paths exist but need platform runs.
- Video slots play from bound asset start (`src_in` trim not applied — bind a pre-trimmed asset).
- Benchmarks: decode/streaming/GTCRN/1080p numbers in
  `docs/engineering/WAVE8_BENCHMARKS.md`; same-host comparisons only, no
  GPU/4K/cross-machine claims.
- Crossfades: V1 `xfade` uses `offset=0` inside the trimmed overlap windows
  (frame `k` shows progress `k/d`); chained `A>B>C` transitions fold. VFR
  sources use exact per-frame PTS tables in the v2 slice; v1 keeps its
  honest `VFR_REMAP_UNSUPPORTED` guard for speed/reverse remaps.
- Browser thumbnail/TSX paths need Playwright Chromium + node/esbuild;
  without them `thumbnail` returns `NEEDS_EXTRA` and the Pillow path works.

## Capability notes

The expansion milestone (thumbnail engine, RenderIR v2 still executor,
composition/nesting, CPU effects, image verbs) landed in Wave 4 and is
folded into the current tree. Authoritative state lives in
`docs/STATUS.md`; a one-page engineering history (waves A–7, SHAs and
evidence pointers) is in `docs/engineering/HISTORY.md`.

## Docs

- `docs/STATUS.md` — what is tested vs gated
- `docs/engineering/HISTORY.md` — one-page wave A–7 record (SHAs, evidence)
- `docs/engineering/WAVE7_*.md` — current capability matrix, parity report,
  release gates, task ledger
- `docs/AUDIO_CLEAN.md` — speech cleanup (RNNoise model provenance, limits)
- `docs/GPU_SETUP.md` — CUDA/CLIP/STT setup
- `docs/VCM_MEDIA_SLOTS.md` — code-video media contract
- `docs/ERROR_CODES.md` — error envelope
- `docs/BENCHMARKS.md` — reproducible numbers
- `docs/architecture/` — master plans v3.3 / v3.4 / v3.6 (design history)
- `docs/COMMIT_POLICY.md` — commit hygiene

## Repository layout

```text
src/vidcraft/
  settings.py        workspace, ffmpeg discovery, approved roots
  domain/            timebase, timeline models, typed operations, errors
  timeline/          atomic transactions
  storage/           manifests, revision store, sqlite index, jobs
  media/             probing, proxies, thumbnails
  render/            IR compiler, ffmpeg backend, sampling, QA
  effects/           versioned registry + adapters
  config/            user config, secrets, diagnostics
  gui/               settings app (separate process)
  mcp/server.py      typed MCP tools
  cli.py             human-friendly CLI
presets/             output profiles + effect catalog
tests/               unit, golden render, workspace tests
```

## License & Commercial Use

VIDCraft-MCP is dual-licensed:

1. **Open Source (`AGPL-3.0-only`):** free for personal use, local AI agent workflows, academic research, and AGPL-compatible open source. If you run a modified or unmodified version over a network (including hosted MCP HTTP/SSE servers or SaaS backends), Section 13 requires you to offer the complete Corresponding Source under AGPL-3.0. See [LICENSE](LICENSE).
2. **Commercial:** to embed VIDCraft-MCP in a proprietary product, closed-source SaaS, or commercial app without AGPL source-disclosure duties, you need a commercial license. See [COMMERCIAL.md](COMMERCIAL.md) or contact **hatrikien@acmc.vn**.

Notes: FFmpeg is invoked as an external subprocess (not statically linked). Optional AI backends (`faster-whisper`, `open-clip-torch`, `ultralytics`/YOLOv8n) remain explicit opt-in via `vidcraft models fetch` and keep their upstream licenses.

Contributions require a signed CLA — see [CONTRIBUTING.md](CONTRIBUTING.md) and [CLA.md](CLA.md).
