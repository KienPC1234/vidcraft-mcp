# Podcast to Shorts and Auto Reframe (P07)

Flagship Workflow A: long-form transcript → sentence-bounded highlight
candidates → smooth editable reframe → non-destructive vertical child variants
with captions → resumable batch preview/export.

## Core module

`src/vidcraft/app/podcast_shorts.py`

### Candidate planning

- `extract_sentences` + `snap_to_sentence_boundary` keep every cut on complete
  sentence boundaries (clamped to min/max duration without mid-sentence cuts).
- `segment_topics` groups sentences deterministically along pause gaps,
  language changes, and lexical shifts.
- `score_candidate` exposes transparent structural/hook signals (`duration_fit`,
  `hook_signal`, `question_count`, `number_count`, `direct_address`,
  `completeness`, `speech_density_fit`, etc.), a human-readable `reason`, and
  hook metadata. Candidate scores are **not** a guaranteed-viral claim
  (`viral_guarantee: false`).
- `extract_short_candidates` suppresses overlapping (`overlap_ratio`) and
  near-duplicate (`duplicate_jaccard`) windows and records `suppressed_reason`.

### Smooth auto-reframe

`generate_reframe_keyframes` returns editable standard `motion_add` x/y
keyframes (`interp: "smooth"`, canvas-pixel crop offsets bounded to the fill
crop pan range):

- optional YOLO/speaker tracks or frame detections;
- active-speaker preference from `speaker_activity` ranges;
- lost-subject hold then smooth decay toward center;
- scene-change reset;
- split-screen fallback metadata (`mode: "split_screen"`, regions/layouts)
  when two speakers are simultaneously visible far apart with no active-speaker
  data;
- classical camera tracking fallback and center-weighted fallback when YOLO
  weights/extra are absent;
- manual framing override (`x_keys`/`y_keys` or per-frame `{x, y}`).

`media/detect.py:reframe_windows` now sanitizes malformed/out-of-range boxes and
supports optional temporal `smooth=True` without changing default output.

### Non-destructive variants and batch jobs

- `create_short_variants` creates one separate child project per short with
  link-ingested source media, editable reframe keyframes, and automatic
  Unicode VI/EN captions via standard `add_text` / `caption_words` ops. The
  original project timeline/revision/assets manifest are never mutated.
- `create_batch_state`, `start_short_batch`, `resume_short_batch`,
  `load_batch_state`, `next_pending_items` persist resumable state outside the
  project timeline and submit work through `storage/jobs.py`. Artifacts render
  to temporary files, are ffprobe/post-export verified, then atomically
  published; failures/cancellations never mark partial outputs as done, and
  resume skips already-completed verified items.
- `load_transcript_for_shorts` reuses attached transcripts or resumable chunked
  STT (`stt_chunks`) when explicitly requested.

## Surfaces

- MCP Full Mode: `director(action="podcast_shorts", brief={"mode": ...})` with
  modes `plan`, `create`, `create_and_preview`, `create_and_export`,
  `batch_preview`, `batch_export`, `resume_batch`, `status`, and `reframe`.
- MCP Simple Mode: `video_analyze(action="shorts", asset_id=...)`.
- CLI: `vidcraft shorts PROJECT_ID --mode plan|create|create_and_export|...`.

## Verification

```bash
PYTHONPATH=src uv run --no-sync pytest tests/test_p07_podcast_shorts.py -q
PYTHONPATH=src uv run --no-sync ruff check src tests
PYTHONPATH=src uv run --no-sync mypy src
```

## Limitations

- YOLO detection is optional/local-only (`--extra vision` + explicit model
  fetch); without it use supplied tracks, classical camera tracking, or the
  center-weighted fallback.
- Split-screen fallback exposes regions/metadata for review; automatic
  two-region compositor layouts are not force-applied.
- Candidate scores are structural signals for human/agent review, never a
  promise of performance.
