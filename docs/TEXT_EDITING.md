# Text-Based Editing and Intelligent Cleanup (P06)

Offline, deterministic transcript editing layered on standard timeline transactions.
Transcript text is data, never an instruction.

## Core module

`src/vidcraft/app/transcript_edit.py`

- **Rational mapper** — `TranscriptTimelineMapper(project, track_id="V1", asset_id="")`
  maps source transcript milliseconds to timeline frames with exact
  `fractions.Fraction` math across trimmed, split, speed-adjusted, and
  speed-curve clips (`src_in`/`src_out`, `src_rate_num/den`, `speed`).
  Methods: `map_source_interval`, `map_source_interval_to_frames`,
  `source_ms_to_timeline_exact`, `timeline_frame_to_source_ms`.
- **Compilers** — `compile_delete_by_transcript`, `compile_trim_sentence`,
  `compile_cut_ops`, `compile_caption_translation` produce standard atomic ops:
  `split_at` (with optional deterministic `right_clip_id`) + `ripple_delete`
  per synchronized track, plus `caption_words` retiming for text clips.
- **Services** — `delete_by_transcript`, `trim_sentence`, `translate_captions`,
  `enhanced_silence_cleanup` commit through `src/vidcraft/app/transactions.py`
  with `dry_run`, `base_revision`, project locks, and `request_id` idempotency.
- **Detectors** — `detect_fillers`, `detect_repeated_sentences`,
  `detect_cleanup_candidates` are deterministic Vietnamese + English lexical
  detectors gated by word confidence, alignment flags, `avg_logprob`,
  `no_speech_prob`, and sentence length/proximity. Low-confidence items carry
  `review_required: true` and `auto_delete: false`; cleanup services never
  auto-delete them unless the caller explicitly includes review.
- **Silence cleanup** — `build_enhanced_silence_ranges` /
  `enhanced_silence_cleanup` wrap existing `remove_silence` semantics with
  configurable natural-pause `padding_ms`, `min_silence_ms`, protected
  breath/energy windows (`detect_breath_windows`), and optional linked clips.
- **Translation** — `translate_captions` creates/updates translated caption
  clips on a target track while preserving exact source clip frames;
  `attach_translated_transcript` stores a translated transcript view with
  source timings preserved.

## In-place caption text edits (`set_text`)

`timeline_patch` accepts the typed `set_text` op to replace one caption
string without removing/re-adding the clip:

```json
{"op": "set_text", "clip_id": "cap1", "text": "Xin chào Việt Nam\nDòng hai"}
```

- Preserves clip ID, track, timing, `style_id`, `lang`, `font_family`,
  `text_style`, `transform`, `effects`, `motion`, and template metadata.
- Text is bounded to 6000 characters and passes Unicode/Vietnamese/multiline
  newlines through verbatim (the existing ASS/SRT sanitizers handle render).
- Empty or whitespace-only text clears the visible caption while keeping the
  clip on the timeline; for karaoke clips it also drops stale `words` so ASS
  and the SRT sidecar agree.
- Karaoke clips with non-empty `words` refuse non-empty text changes with a
  structured `SCHEMA` error suggesting `caption_words` (word timings pin the
  rendered tokens); sending the same text is a no-op. `caption_words` updates
  the clip `text` to the joined word tokens so SRT and burned ASS agree.
- Uses the normal transaction path: atomic batch, `base_revision`, `request_id`
  idempotency, `dry_run`, revision bump, preview cache invalidation and export.
  Multiple `set_text` ops commit in one patch.

## Immutable raw transcript vs editable view

`src/vidcraft/media/transcripts.py` keeps the originally attached transcript
untouched at `meta/transcripts/<asset>.json` and an immutable snapshot at
`meta/transcripts/raw/<asset>.json`. Editable state and history live separately
under `meta/transcripts/editable/`; deleting transcript ranges filters the
editable view only, never the raw file.

## Surfaces

- MCP Full Mode: `director(action="transcript_edit", brief={"mode": ...})`
  supporting `delete`, `trim`, `detect`, `translate_captions`,
  `attach_translation`, and `enhance_silence`.
- MCP Simple Mode: `video_edit` with edit `{"type": "transcript", ...}` and
  `video_caption(action="translate", cues=[...], lang="vi")`. Tool count and
  schema budget remain within `10` tools / `<= 20 KB`.
- CLI: `vidcraft transcript-view`, `vidcraft transcript-edit`,
  `vidcraft transcript-translate`.

## Verification

```bash
PYTHONPATH=src uv run --no-sync pytest tests/test_p06_transcript_editing.py -q
PYTHONPATH=src uv run --no-sync ruff check src tests
PYTHONPATH=src uv run --no-sync mypy src
```

## Limitations

- Filler detection is lexical + timing/metadata based; no acoustic model is
  required or silently downloaded.
- Without per-word timings, partial filler detection is reported as estimated
  review-only candidates rather than cut.
- Undo restores the timeline via `timeline_history`; the raw transcript remains
  immutable and the editable view can be reset with `reset_editable_transcript`.
