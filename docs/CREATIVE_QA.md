# Creative QA and Render Performance (P09)

Creative QA is deterministic, advisory measurement **separate** from Technical
QA (`render/qa.py`). Technical preflight keeps its `block`/`fail`/`warn` gates;
Creative QA findings are always `advisory` or `warn`, include an integer frame,
timestamp, evidence text and measurement dict, and never delete media, mutate
the timeline or emit taste verdicts.

## Module and surfaces

* `src/vidcraft/render/creative_qa.py` — detectors, report models and unified
  evidence mapping.
* `director` MCP tool action `creative_qa` (no new tool; 42 Full / 10 Simple
  preserved) calls `app.review_evidence.run_project_creative_qa(...)`.
* `findings_as_evidence(report, revision=...)` maps findings into the existing
  `inspect_evidence` finding schema (`category="creative"`, creative `warn` →
  evidence `warn`, creative `advisory` → evidence `info`, deterministic
  confidence, `needs_human_review=true`).

## Detectors and documented thresholds

| Code | Category | Measurement | Thresholds |
|---|---|---|---|
| `CREATIVE_CAPTION_OVERFLOW` | `caption_overflow` | Pillow text width/height vs safe box | overflow > 2 px; `warn` > 15% overflow else `advisory` |
| `CREATIVE_CAPTION_CONTRAST` | `caption_readability` | WCAG contrast ratio from supplied background RGB samples | `< 4.5:1` advisory, `< 3.0:1` warn; no sample = no finding |
| `CREATIVE_CAPTION_OVERLAP` / `CREATIVE_CAPTION_DUPLICATE` / `CREATIVE_CAPTION_BOUNDARY` | `caption_timing` | sweep-line over enabled non-empty text clips: same-track overlaps, duplicate simultaneous identical captions, captions outside enabled visual bounds | always `advisory` (never block/edit); different-language tracks and independently styled title layers are not duplicates |
| `CREATIVE_SAFE_ZONE` | `safe_zone` | bbox outside project safe box (formats.yaml margins or 5%/5%/5%/10% default) | any overflow; `warn` when outside ratio ≥ 0.15 |
| `CREATIVE_FACE_OBSTRUCTION` | `face_obstruction` | intersection area / face box area using supplied face + element boxes | ≥ 0.25 advisory, ≥ 0.50 warn; no boxes = no finding |
| `CREATIVE_SHORT_SHOT` / `CREATIVE_LONG_SHOT` | `shot_pacing` | per-shot duration on V1 | short `< 0.50s` advisory, `< 0.35s` warn; long `> 12.0s` advisory |
| `CREATIVE_TRANSITION_DENSITY` | `transition_density` | transitions per minute + transition coverage | `> 12/min` or coverage `> 0.30` advisory; `> 24/min` or `> 0.50` warn |
| `CREATIVE_AUDIO_CLIPPING` | `audio_clipping` | supplied `clipped_samples`, `peak_dbfs`, `true_peak_dbtp` | any clip or peak ≥ 0 dBFS warn; peak ≥ -0.5 dBFS advisory |
| `CREATIVE_AUDIO_BALANCE` | `audio_balance` | supplied voice/music RMS dBFS or clip `gain_db` estimate fallback | difference `> 3 dB` advisory, `> 6 dB` warn |

Face and element boxes are accepted as pixel `[x0,y0,x1,y1]` boxes or detector
`{x,y,w,h}` boxes (normalized 0..1 or pixels); nothing is sent to an external
service and no face detector runs implicitly.

## Caption timing diagnostics

`detect_caption_timing(project)` (also run by `run_creative_qa` and mapped to
`CAPTION_OVERLAP` / `CAPTION_DUPLICATE` / `CAPTION_BOUNDARY` advisory warnings
in `render.qa.preflight`) uses an O(n log n) start-sorted sweep per text track
plus grouped duplicate checks:

- **same-track overlap**: enabled, non-empty text clips on the same unmuted
  text track sharing any frame; adjacent half-open ranges `[start, end)` do not
  overlap. Findings include `clip_ids`, `track_ids`, `frame_range`,
  `overlap_frames`, `reason` and a suggested trim/move/`set_text` correction.
- **duplicate simultaneous identical captions**: same normalized text, same
  `lang`, and same style identity (`style_id`, `font_family`, `text_style`)
  active at the same time on different tracks. Different-language tracks and
  independently styled/positioned title layers are treated as intentional and
  are not flagged.
- **caption boundary**: caption extends past (or starts before) the enabled
  video/overlay content range. Findings include the clip/track IDs, overflow
  frame interval and `visual_range`.

All findings are advisory and never auto-reject, move or delete clips. Empty
and whitespace-only or disabled text clips are ignored.

## Cache invalidation hardening

Additive helpers in `render/cache_keys.py`:
`font_attachment_key`, `matte_key`, `nested_sequence_key`, `brand_kit_key`,
`template_key`, `creative_preset_key`. Preview signatures include font
attachments, matte asset stamps, nested project content/assets, and additive
`Project.brand_kit` / `Project.template_id` identity fields. The invalidation
matrix in `tests/test_p09_qa_and_perf.py` covers timeline edits, font byte/family
mutations, matte bytes/mode/feather changes, nested sequence edits,
brand-kit/template mutations, incremental chunk font/caption/matte changes, and
audio bed duck/loudness changes.

## Renderer/fallback telemetry

* `ProjectFrameResult.telemetry` (and MCP `renderer_telemetry`) records
  `renderer` (`v2-slice` / `v2-vcm-overlay` / `v1-preview`), `path`
  (`v2`/`v1`), `cache_hit`, `fallback_reason` and `v2_refusal_code`.
* `render_compile` output includes `renderer_telemetry` with
  `plan_renderer="v2-ir"`, `export_renderer="v1-ffmpeg-reference"`,
  `preview_renderer_policy="v2-when-supported-v1-fallback"`, executable state
  and blocking/fallback codes.
* Preview/export render job artifacts include `renderer_telemetry` plus the
  existing incremental render record (`used`, `fallback_reason`, chunk reuse).

## Performance, parity, cancellation

* `bench/bench_creator_baseline.py::compare_reports(baseline, candidate)`
  compares recorded medians/schema/failure rates against a P00 report without
  inventing missing numbers.
* Parity test: small golden fixture (solid-color clip + caption) compares v2
  preview frame against the v1 FFmpeg export frame and records the actual MAE
  bound in `tests/test_p09_qa_and_perf.py`.
* Cancellation test: direct render cancellation kills/reaps the FFmpeg child,
  publishes no partial output and leaves no temp sibling; background job
  cancellation invokes `JobContext.on_abort` cleanup and records `cancelled`.
* Existing Wave 13 soak/FD/memory tests remain the load-level checks.

## Limitations

* Contrast/audio/face detectors rely on supplied measurements/boxes when the
  timeline alone does not carry them; absent data produces silence, not guesses.
* V2 preview still falls back to the v1 reference for complex stacks
  (motion/transforms beyond the verified subset, VCM non-overlay stacks, >6
  overlapping VCM layers, nested sequences, etc.); telemetry names the reason.
* Verified on Linux; Windows/macOS follow repository-wide `P11` status.


Caption duplicate identity includes `style_id`, `font_family`, `text_style`, `transform`, `template_role` and `template_instance_id`; caption timing diagnostics remap windows across applied crossfade folds to match rendered output.
