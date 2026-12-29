# Phase 6.5A — Preview routing and caption performance

## Routing audit (before -> after)

Single-frame `preview` never carries audio. Before Phase 6.5A the V2 compile
graph included audio tracks, so audio-only features forced a full-timeline V1
reference render (tens of seconds to minutes) even though the requested frame
is silent.

| Feature / condition | Before | After | Reason |
|---|---|---|---|
| Audio bed under video crossfade | `v1-preview` (full reference) | `v2-slice` | Audio tracks stripped from the single-frame V2 graph when they do not define timeline length |
| Audio fades / EQ / space / clean / gain / ducking / loudness | `v1-preview` | `v2-slice` | Same; audio is not rendered on a frame request |
| Audio-only transition params (`audio_crossfade`, `audio_crossfade_tracks`) | `v1-preview` (parameterized transition refusal) | `v2-slice` for otherwise-supported visuals | Audio-only params stripped from the silent V2 compile copy |
| Project `audio_duck` / `audio_loudness` policy (with or without audio tracks) | `v1-preview` | `v2-slice` | Cleared on the silent V2 compile copy; cannot affect pixels |
| Static captions (incl. Vietnamese) | `v2-slice` + single-frame ASS burn | unchanged | Captions are burned after compose |
| Static image overlays / mattes | `v2-slice`/`v2-vcm-overlay` | unchanged | Direct overlay compose; half-open end boundary (pre-existing in base `9c787fa`, verified here) |
| Dynamic motion, blend != normal, adjustment grades, VFR+VCM, transitions+VCM, >6 VCM layers | `v1-preview` | unchanged (correct fallback) | V2 cannot yet evaluate these without changing pixels |
| Audio track longer than visual content | `v1-preview` | `v1-preview` (explicit V2 refusal) | V1 repeats the last video frame (`tpad` clone) while V2 lowering pads the tail with black, so V2 is refused when audio extends the visual timeline |

The visual project duration is still checked against the full project; audio
tracks are only dropped when removing them leaves the rendered duration
identical. When audio tracks extend beyond the visual content, V2 is refused
explicitly and the preview uses the V1 reference/export last-frame clone
semantics instead of V2's black tail. Project audio policies (`audio_duck`,
`audio_loudness`) are cleared on the visual-only compile copy so lowering
emits no audio-refusal diagnostics; the real export/preview reference paths are
untouched.

Not changed in this PR: V2 direct overlay windows are already half-open
(`start <= frame < end`), matching V1's frame-accurate `gte/lt` enable window.
This behavior was verified against base `9c787fa` and is covered by a
regression test; it is not a Phase 6.5A fix.

## Benchmarks (same host, deterministic synthetic fixtures)

Host: Linux 28 logical CPUs, ~30 GiB RAM, Python 3.14.6, FFmpeg 8.0.1,
software x264, `quality=standard`. Workload S: 1080x1920 30 fps, 3 cuts, 2
crossfades, 3 overlays, 4 Vietnamese captions, narration with fade/EQ/gain/
loudness (~23 s). Workload L: 1920x1080 30 fps, 32 clips, 31 crossfades,
6 overlays, 15 captions, narration (~5 min). Baseline is the merged Phase 6
master; after is this branch. Actual backend/fallback telemetry is recorded
per sample in the JSON evidence.

| Workload / metric | Baseline | After | Improvement | Actual path |
|---|---:|---:|---:|---|
| S cold preview frame 120 | 29,292 ms | 537 ms | ~54x | `v1-preview` -> `v2-slice` |
| S warm cached frame | 25.6 ms | 6.2 ms | ~4.1x | `v1-preview` -> `v2-slice` |
| S random seek median (5) | 427 ms | 263 ms | ~1.6x | V1 frame extract -> V2 compose |
| S sequential median (5) | 427 ms | 74 ms | ~5.8x | V2 compose |
| L cold preview frame 4500 | >600,000 ms (V1 timeout at 600 s) | 313 ms | >1,900x | `v1-preview` timeout -> `v2-slice` |
| L warm cached frame | — | 10.3 ms | target 10-30 ms met | `v2-slice` |
| L random seek median (5) | — | 196 ms | — | `v2-slice` |
| L sequential median (5) | — | 94 ms | — | `v2-slice` |
| Active 1080p caption burn | 143-178 ms | 143-178 ms | none (unchanged) | single-frame ASS |

Evidence files (all after/baseline JSON record the exact commit):
`/data/phase65-evidence/preview/{baseline_s,after_s,after_l}.json` plus
`baseline_l_timeout_600s.log`. Baseline S/L ran on merged Phase 6 master
`9c787fa`; after S/L ran on Phase 6.5A commit `a864187`. Cold/warm samples
record `render_backend`, `telemetry.fallback_reason`, `cache_hit`, and the
request frame; random/sequential blocks record wall-time medians and the set of
actual backends/cache hits (all baseline samples `v1-preview`; all after
samples `v2-slice`). The earlier Phase 6B acceptance B 5-minute V1 cold
reference (~197 s, project B fixture) is context only and is NOT used as the
same-fixture baseline above. The same fixture L baseline render exceeded the
600 s preview wait budget on this host, so its baseline row is a lower bound
(`>600,000 ms`).

## Caption performance investigation

Profiled stages of `_apply_ass_captions_single_frame` at 1920x1080:

- `write_ass` (ASS generation/layout): ~0.7-1 ms warm (first call ~30 ms due to
  imports/font discovery).
- FFmpeg process startup + `ass`/libass burn + raw RGBA pipe in/out: ~140-170
  ms median (measured 135-151 ms for rgB/rgba variants; raw RGBA already
  avoids the Phase 6B PNG round-trip).
- Frames without an active caption skip all of this (no tempfile/FFmpeg).

No persistent subtitle daemon, custom typography engine or static-caption
raster cache was introduced: libass on a transparent canvas does not return a
usable straight-alpha overlay, and caching a full composited frame would only
help when the base frame is identical (already covered by the frame cache).
The <50 ms target for active 1080p caption burn is therefore NOT met; the
dominant cost is the per-frame FFmpeg/libass process and full-frame raw RGBA
transfer. The smallest next step, if justified later, is an isolated bounded
batching worker for sequential caption frames (keeping libass and exact ASS
semantics), not a custom rasterizer.

## Limitations and known fallbacks

- V1 full reference render still applies to visual features V2 cannot prove
  (dynamic motion, non-normal blend modes, adjustment grades, VCM transitions
  / >6 VCM layers, nested sequences). Bounded-window V1 was evaluated but not
  implemented because trimming a timeline changes absolute animation,
  transition-handle and caption semantics; an unsafe partial render was
  rejected in favour of keeping the correct fallback.
- Audio tracks longer than the visual timeline explicitly force the V1
  reference preview: V1 repeats the last video frame whereas V2 lowering pads a
  black tail, so refusing V2 preserves V1/export parity.
- Caption-heavy 1080p single-frame processing remains ~140-180 ms per new
  frame; repeated frames are served from the warm frame cache (~5-10 ms).
