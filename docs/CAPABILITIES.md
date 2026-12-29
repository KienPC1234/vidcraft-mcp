# VidCraft Capabilities Matrix

This matrix summarizes what works out of the box, what requires optional dependencies or external tools, what is deferred, and what has been verified per operating system.

## Core Capabilities (No API Keys, No AI Models, No Browser Required)

| Capability | Status | Included Tools / CLI | Notes |
|---|---|---|---|
| Onboarding, setup & unified doctor | Ready | `vidcraft setup`, `vidcraft doctor [--json]` | Profiles (`basic`, `creator`, `studio`, `custom`), `--dry-run`, `--json`, safe MCP merge (`opencode`, `codex`, `claude-code`, `cursor`, `vscode`, `claude-desktop`), stdio `--verify`, `--repair` |
| Project workspace & portable storage | Ready | `project_create`, `project_open`, `project_list`, `vidcraft projects` | Self-contained folders under `VIDCRAFT_WORKSPACE` |
| Media ingest & verification | Ready | `asset_ingest`, `asset_inspect` | Verifies video/audio (`ffprobe`), images (Pillow), LUTs (`.cube`), fonts, GLBs; rejects empty/corrupt files at MCP boundary; validates numbered image sequences and reports media compatibility (alpha/color/audio/fps) |
| Frame-accurate timeline editing | Ready | `timeline_patch`, `timeline_get`, `op_catalog`, `op_inspect` | `54` typed ops (`insert`, `trim`, `split`, `ripple_delete`, `slip`, `slide`, `roll`, `jcut`, `remove_silence`, `mount_sequence`, plus in-place `set_text`) |
| Atomic revisions & undo | Ready | `timeline_history` | `dry_run`, optimistic locking, idempotency keys, monotonic revert |
| Transitions & Ken Burns motion | Ready | `set_transition`, `motion_add`, `set_transform`, `set_layout` | Crossfade, dip to black, wipes, slides, 2D pan/scale/opacity keyframes; optional `params={"audio_crossfade": true}` adds complementary source-audio fades on the V1 render path |
| Audio mixing & cleanup | Ready | `set_gain`, `set_fade`, `set_eq`, `set_ducking`, `set_loudness`, `set_audio_space`, `set_audio_clean` | Sidechain ducking, two-pass loudnorm, RNNoise/spectral cleanup (GTCRN needs `--extra audio-ai`) |
| Captions & subtitles (Unicode / Vietnamese) | Ready | `add_text`, `set_text`, `import_srt`, `caption_words`, `set_caption_font` | Requires FFmpeg with `libass`; supports UTF-8 Vietnamese, Arabic, Japanese, etc.; `set_text` edits in place without remove/re-add; caption timing diagnostics are advisory |
| Interactive preview & export | Ready | `preview`, `render_storyboard`, `render_preview`, `render_export`, `qa_inspect` | V2 direct frame cache for supported scenes + V1 FFmpeg incremental export + SRT sidecar + strict QA |
| Portable ZIP handoff & relink | Ready | `project_maintain`, `vidcraft package`, `vidcraft relink` | Checksum-verified ZIP export, optional single-file source inclusion, hash-verified media relink, linked external source status/relink and safe artifact replacement/revert ([guide](INTEROPERABILITY.md)) |

## Optional Capabilities (Require Explicit Extras or Host Tools)

| Capability | Extra / Dependency | Notes |
|---|---|---|
| Local Speech-to-Text & forced alignment | `--extra stt` + `vidcraft models fetch` (or `WHISPER_CPP_BIN`) | Faster Whisper CPU/CUDA; never downloads weights silently |
| Cross-language transcript search | `--extra text-ai` + `vidcraft models fetch --text` | ONNX local multilingual cue embeddings |
| Semantic footage search & object detection | `--extra vision` + `vidcraft models fetch` | OpenCLIP frame ranking and YOLOv8 bounding boxes |
| Local neural TTS narration | Optional VieNeu Turbo runtime / `espeak-ng` | Runs in isolated worker; human listening quality evaluation remains open |
| Browser graphics, Code Video & HTML thumbnails | `--extra codevideo-render` + Chromium (+ Node/esbuild/Tailwind for TSX) | Runs under `VIDCRAFT_BROWSER_ISOLATION`; requires human hash approval (`vidcraft codevideo trust`) |
| Stock media, Google Fonts & 3D GLBs | HTTPS network (keyed Pexels/Pixabay need local API keys) | Production Library & Google Fonts index work locally; license policy enforced at export |
| Local Settings GUI | `--extra gui` (DearPyGui) | Separate local process (`vidcraft settings`) so secrets never cross MCP |
| External creative tools (3D, animation, generative media, voice, design, transcripts) | No VidCraft dependency; operator-installed tools/host MCP servers | File-first handoff + linked sources + safe replacement + dry-run compatibility reports; see [Interoperability guide](INTEROPERABILITY.md) and [external-tool skill reference](../skills/vidcraft-project-workflow/references/external-tools.md) |

## Platform Verification Status

| Platform | Core & FFmpeg Render | Browser Isolation | Status |
|---|---|---|---|
| Linux (`x86_64`) | Verified | Verified (`bwrap` + `prlimit` + cgroup/RSS watchdog) | Primary verified platform (Wave 12, Wave 13, and P00/P00.1 checks) |
| Windows (`win32`) | Wave 12 CI verified; Wave 13+ pending native CI run | Partial (`WindowsJobObject` + temp ACL; AppContainer not implemented) | Wave 13+ requires native Windows CI verification |
| macOS | Not verified | Not verified | Experimental / unverified |

## Current Boundaries (Not Yet Shipped)

- Simple MCP Mode (`10` curated creator tools under `VIDCRAFT_MCP_MODE=simple`) is available alongside Full Mode (`42` engine tools).
- No browser Studio Web UI player/comment studio yet (scheduled for Phase `P05`).
- No versioned Template Registry / 10 Brand Kit templates yet (scheduled for Phase `P04`).
- Text-based editing (rational transcript-to-timeline cuts, VI/EN filler & repeat detection, enhanced silence cleanup, translation) is available via `director(action="transcript_edit")`, `video_edit`/`video_caption` in Simple Mode, CLI, and `src/vidcraft/app/transcript_edit.py` (see [TEXT_EDITING.md](TEXT_EDITING.md)).
- Podcast-to-Shorts (sentence-bounded candidates + rationale, smooth auto-reframe keyframes, non-destructive vertical variants with VI/EN captions, resumable batch preview/export) is available via `director(action="podcast_shorts")`, `video_analyze(action="shorts")`, CLI `vidcraft shorts`, and `src/vidcraft/app/podcast_shorts.py` (see [PODCAST_SHORTS.md](PODCAST_SHORTS.md)).
- For detailed engineering release gates, see [Current status](STATUS.md) and [Creator Baseline Audit](engineering/CREATOR_BASELINE_AUDIT.md).
