---
name: vidcraft-color-audio
description: Color grading and audio finishing in VIDCraft - correction, matching, EQ, ducking, loudness.
---

# VIDCraft Color & Audio

Use for shot-to-shot matching, grading, dialogue cleanup, music beds,
ducking, and delivery loudness.

## Tool map (real MCP tools only)

| Goal | Tool | Notes |
|---|---|---|
| Grade / match shots | `timeline_patch`, `effect_catalog` | Tested color ops only |
| EQ / denoise / dynamics | `timeline_patch` | Per-clip EQ, compressor, layout |
| Dialogue cleanup (noise) | `timeline_patch` (op set_audio_clean) | rnnoise (default), gtcrn (extra `audio-ai`, still no torch), or spectral; v1 only |
| Voice-over-music | `timeline_patch` (ducking policy) | Sidechain semantics in v2 `duck` node |
| Delivery loudness | `timeline_patch` + `render_export` | Single/two-pass loudnorm |
| Transcribe / align | `transcript_transcribe` | Local weights only, never implicit downloads |
| Verify | `qa_inspect`, `media_scan` | Loudness, silence, black/freeze gates |

## Rules

1. Color: define the working intent (tonemap HDR→SDR vs 10-bit passthrough
   with tags preserved); never mix them silently across shots.
2. Audio: keep the voice/music bus structure; ducking params are typed
   (threshold/ratio/attack/release) — no magic numbers.
3. ML extras (STT/CLIP) are optional, local-weights, CPU-first; explicit
   opt-in only (`vidcraft models fetch` equivalent flow).
4. Measure, do not promise: report LUFS/RMS/scopes; no "broadcast-ready"
   claim without numbers.
5. v1 stays the delivery path for ducking, loudnorm, and audio beds. The v2
   video slice supports `audio-passthrough` only — `audio-duck` and
   `audio-loudness` there are `UNSUPPORTED`, so finish audio in v1 and say
   so when asked.

## Quality check

- Shot match vectors, loudness numbers, no clipping, stems intact.
