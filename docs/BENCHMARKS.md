# Benchmarks — reproducible inputs, real hardware

> Phase 6A preview/rendering measurements, before/after tables and correctness
> parity are in [Phase 6 preview performance](engineering/PHASE6_PREVIEW_PERFORMANCE.md).
> Wave 8 adds decoder, streaming-render and GTCRN measurements plus scripts:
> see [Wave 8 benchmarks](engineering/WAVE8_BENCHMARKS.md). For interactive
> latency see [preview benchmarks](engineering/WAVE9_PREVIEW_BENCHMARKS.md).
> For the 2026-12-27 architecture-reset and Phase 2 measurements (preview
> cache/probe/seek, incremental rendering, the optional Remotion adapter,
> persistent stills and GPU/acceleration experiments), see
> [Nextgen & Remotion evaluation](engineering/REMOTION_EVALUATION.md). Numbers
> below are the earlier Wave 1/M1 production run, kept as history.

The historical measurements used a local harness. Reproduce its input and workflow below.
Inputs are synthetic and reproducible: `testsrc=rate=30:size=1280x720:duration=6`
bars (libx264 ultrafast) + one 640x360 PNG. Timeline: 180f video + 30f image
on V1, canvas 1920x1080 (`youtube_landscape`, upscale), default delivery
(libx264 crf 18 medium + aac 192k). Cold = first export incl. encode.
Warm = immediate `render_export` resubmit (content-signature shortcut).

## 2026-12-02 — 56c/61GB Linux, ffmpeg 8.0.1, libx264 software

| Stage | Time |
|---|---|
| project_create | 0.01 s |
| ingest (video+image, copy+probe) | 0.30 s |
| timeline_patch (2 inserts, stamped) | 0.011 s |
| render_export submit (returns immediately) | 0.003 s |
| export cold (7 s 1080p, x264 medium) | 4.0 s |
| export resubmit warm (signature hit, no re-encode) | 0.002 s |

Warm shortcut proof: `output already existed for this content signature;
no re-encode` — relinked/edited inputs change the signature and re-render.

## Reproduce

```bash
ffmpeg -y -v error -f lavfi -i testsrc=rate=30:size=1280x720:duration=6 \
  -c:v libx264 -preset ultrafast -pix_fmt yuv420p bars.mp4
# then: create project (youtube_landscape), ingest bars.mp4 + png,
# insert 180f + 30f, render_export; poll job_get; resubmit render_export.
```

Caveats: single machine, single run (not averaged); software x264 only
(no NVENC/QSV on this box); VCM/Chromium frames are not in this path.
Publish your hardware + inputs with every number you quote.

## Audio cleanup quality

`uv run python bench/bench_audio_clean.py` measures delay-aligned SI-SNR on
espeak-ng speech plus deterministic non-stationary noise. Current reference
run (6 s, 5 dB input, this host): GTCRN 12.98 dB (+7.98), RNNoise 10.00 dB
(+5.00), spectral 5.15 dB (+0.15). Synthetic — see `docs/AUDIO_CLEAN.md`.
