# WAVE 8 benchmarks — same-host measurements (not portable claims)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Host for every number below: Linux 7.0.0-43-generic x86_64,
Intel Xeon Gold 5120T @ 2.20 GHz ×56, 61 GiB RAM, Python 3.14.6,
ffmpeg/ffprobe 8.0.1-3ubuntu2, OpenCV 5.1.0, numpy 2.5.5,
Playwright 1.65.2 + managed Chromium 1255, bwrap uid 994.

No GPU, no 4K, no cross-machine comparison is claimed. Each benchmark
writes a JSON report when `--out` is passed; all fixtures are local
(lavfi / generated audio) and reproducible.

## 1. Video decode: per-frame open vs pooled decoder

`bench/bench_decode.py` — 1920×1080 testsrc2, 300 sequential frames,
two runs each (best reported), `SourceDecoder(cache_size=0)` unless noted.

| Mode | Frames | Time | FPS |
|---|---:|---:|---:|
| naive (open+seek+read+release per frame, pre-Wave-8) | 300 | 21.510 s | 13.95 |
| pooled sequential (`read` only) | 300 | 2.277 s | 131.77 |
| pooled random + reverse (240 requests) | 240 | 10.298 s | 23.31 |
| pooled sequential + 8-frame LRU cache | 300 | 1.207 s | 248.58 |

Pooled sequential is **9.45×** the per-frame-open path on this fixture;
random/reverse access is still ~1.7× faster than reopening, and the cache
removes repeat decodes (still holds, speed ramps). Peak RSS for the whole
benchmark process: 278.8 MiB.

## 2. Streaming v2 render: peak RSS vs timeline length

`bench/bench_v2video_stream.py` — 1920×1080 solid-colour source, each
duration in its own subprocess (`ru_maxrss`), 30 fps, software libx264
ultrafast. Streaming means retained frame memory is O(1) in length; the
remaining growth is process baseline + encoder buffers.

| Duration | Frames | Render time | Peak RSS | Output |
|---:|---:|---:|---:|---:|
| 10 s | 300 | 4.84 s | 81.1 MiB | 29 KB |
| 30 s | 900 | 30.30 s | 81.0 MiB | 54 KB |
| 60 s | 1800 | 60.29 s | 81.0 MiB | 108 KB |

Peak RSS is flat (81.1 → 81.0 MiB) while the timeline grows 6×; the minor
growth is allocator noise, not retained frames. Wall time grows linearly
because composition + software x264 are the work, not memory. The 30 s
1080p acceptance render now succeeds; the old in-RAM list path refused it
(30 s × 8.3 MiB RGBA ≈ 7.5 GiB > 2 GiB cap). Output size is small because
the fixture is a solid colour; that is intentional (the benchmark measures
the pipeline, not encoder quality).

Pre-Wave-8 behaviour for comparison: the slice built a Python list of every
composed RGBA frame and refused slices whose list exceeded 2 GiB. At 1080p
that is 900 frames (30 s) ≈ 7.5 GiB, i.e. the old path could not render the
30 s acceptance case at all. The new path renders it (test
`test_1080p_30s_streaming_render`, gated by `VIDCRAFT_SLOW_TESTS=1`) and
`test_peak_rss_constant_in_timeline_length` pins <160 MiB growth between 5 s
and 30 s at 640×360.

## 3. GTCRN speech cleanup: blockwise inference

`bench/bench_gtcrn_stream.py` — bundled `gtcrn.onnx`, block 2048 STFT
frames, deterministic tone+AM-noise proxy at 16 kHz; each duration in its
own subprocess.

| Audio | Time | RTF | Peak RSS | Output length |
|---:|---:|---:|---:|---|
| 10 s | 6.05 s | 0.605 | 96.5 MiB | exact (160000) |
| 60 s | 35.73 s | 0.596 | 141.6 MiB | exact (960000) |
| 300 s | 171.57 s | 0.572 | 249.7 MiB | exact (4800000) |

RTF < 1 means faster than real time on this CPU (single-threaded ONNX).
The STFT frame index matrix and the enhanced-spectrogram list are now
block-bounded (the old path allocated ~0.9 GB of index matrix for a 1 h
16 kHz recording before any model work). Input/output arrays remain O(n)
because the API returns the full cleaned array; a fully piped decode→model→
encode path is the documented next step.

Correctness evidence, not just speed: `test_blockwise_equals_full_frames`
and `test_blockwise_stereo_equals_full_frames` compare block sizes 1, 3, 5,
17, 256 and 2048 against the full-frame reference on non-hop-aligned
signals and assert **bit-exact** arrays (max abs diff 0.0). That is the
mechanical proof of no seams/no duplicated/missing samples; listening
tests on real recordings remain a human step.

Quality measurement (different question) stays in `bench_audio_clean.py`:
synthetic SI-SNR GTCRN +7.98 dB vs RNNoise +5.00 dB, as recorded in the
Wave 7 docs. Synthetic numbers are not universal perceptual results.

## 4. Existing 1080p production bench (Batch D, unchanged)

`bench/bench_1080p.py`: 1920×1080p30 5 s, preview crf30/veryfast, export
crf18/medium, native `transition.crossfade` 15 frames. Reported on this
host: preview 4.6 s, export 1.6 s (shared segment cache), 135 frames /
4.5 s exact fold, h264/yuv420p decodable. `test_wave8_bench_1080p.py` pins
reproducibility at 320×180/10 fps/1 s (identical dims/duration/frames on
two runs, exact fold count).

## 5. Methodology / limitations

- Same host, same binary, same fixture per comparison; nothing is compared
  across machines.
- Wall times include process startup only where the script says so; the
  render/decode/RTF columns are measured inside the subprocess around the
  operation.
- No GPU, CUDA, 4K or HDR timing is claimed.
- The 30 s 1080p streaming test is opt-in (`VIDCRAFT_SLOW_TESTS=1`) to keep
  the default suite fast; the 5 s vs 30 s RSS test at 640×360 runs by
  default.
