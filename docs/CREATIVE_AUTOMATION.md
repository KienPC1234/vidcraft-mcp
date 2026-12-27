# Creative Automation (P08)

`src/vidcraft/app/creative_auto.py` connects existing VidCraft primitives into
offline-first plans for **Flagship Workflow B** (raw footage to finished video)
and **Flagship Workflow C** (prompt to editable motion graphics). Everything is
advisory: plans compile into standard `timeline_patch` ops and the caller keeps
the normal `dry_run` → commit → preview → QA → export loop.

## Surfaces

Existing `director` MCP tool action `creative_auto` (no new MCP tool; Full Mode
stays at 42 tools and Simple Mode stays at 10 tools). `brief` carries the
payload; `project_id` pins project context and optional `base_revision` guards
against stale edits.

| `brief.action` | Purpose |
|---|---|
| `match_broll` | Rank local project footage metadata first, then Production Library metadata suggestions. |
| `beat_align` / `beat_sync` | Snap cut frames to a beat grid from supplied beats, `media_scan(kinds=["beats"])`, or plan beat-aligned shots. |
| `ducking` / `ducking_plan` | Emit the existing `set_ducking` op plus a deterministic speech-aware gain envelope. |
| `suggest_sfx` | Suggest local or catalog SFX cues (metadata only; nothing downloads). |
| `place_sfx` | Place selected/local SFX with explicit `add_track` + `insert_clip(at_frame=...)`. |
| `motion_preset` | Compile a preset into editable standard ops/components. |
| `render_preset` | Render a preset to MP4 with Pillow frames + pinned FFmpeg (no Chromium). |

Python callers can import `vidcraft.app.creative_auto` directly.

## B-roll and rights/approval gates

* `local_footage_library(settings, project_id)` builds metadata from the asset
  manifest (`kind` video/image, title/original name, tags).
* `match_broll(...)` deterministically scores token/tag overlap and title
  substring; local entries receive a small source boost and external entries
  sort after local matches.
* Every external suggestion sets `requires_approval=True`,
  `eligible_for_timeline=False` and an opaque `approval_key` until the caller
  explicitly approves it. Matching never fetches or downloads.
* `acquire_external_asset(...)` is the only bridge to provider acquisition. It
  refuses with `POLICY` when `approved` is false, when a candidate is not
  `acquisition_eligible`, or when the existing license policy refuses it
  (`DENIED`, `UNKNOWN`, `REVIEW_REQUIRED` without the explicit opt-in). No
  resolve/fetch runs before those checks. Accepted candidates are delegated to
  `providers.service.acquire` (allow-listed HTTPS host, checksum, quota and
  manifest provenance checks still apply).

## Beat-synchronized cuts

* `beat_frames(beats, fps_num, fps_den)` converts `media_scan` beat times
  (seconds) to integer project frames using exact rational arithmetic with one
  boundary rounding.
* `snap_frame_to_beat(...)` supports `nearest`, `before`, `after` and an
  optional maximum shift.
* `align_cuts_to_beats(...)` preserves origin frame 0 and enforces a positive
  `min_gap_frames`, so a dense beat grid can never collapse a shot.
* `plan_beat_sync_shots(...)` emits ordered shot boundaries/shots; with no
  beats it returns uniform boundaries plus an explicit warning rather than
  inventing a tempo.

## Speech-aware music ducking

`compile_ducking_plan(...)` emits a standard `set_ducking` op and, when
`total_frames > 0`, a deterministic per-frame envelope (`attack_ms`,
`release_ms`, `duck_gain_db`). Speech windows can come from transcript cues
(`speech_ranges_from_transcript`) or by inverting classical silence detection
(`speech_ranges_from_audio`). The envelope is advisory measurement; FFmpeg
sidechain compression remains the render behavior driven by `set_ducking`.

## SFX suggestions and placement

`suggest_sfx` ranks local audio assets first and Production Library SFX second
(metadata only). `plan_sfx_placement` emits an explicit audio track creation and
`insert_clip(at_frame=...)` per placed cue (optional beat snapping); it never
appends/ripples. External assets selected without approval/ingestion raise
`POLICY`; top suggestions without an approved local asset are reported in
`blocked` rather than placed.

## Editable motion-graphics presets

Presets: `animated_title`, `lower_third`, `callout`, `progress_bar`,
`kinetic_typography`, `logo_animation`, `animated_chart`, `intro_outro`
(aliases: `title`, `lower-third`, `progress`, `kinetic`, `logo`, `chart`,
`intro`, `outro`).

`compile_motion_preset(...)` returns:

* `ops`: standard editable `timeline_patch` operations (`add_track`,
  `add_text`, `insert_clip`, `set_transform`, `motion_add`, `caption_words`).
  Every placement uses explicit integer frames — no append/ripple op — so
  unrelated clips never move.
* `components`: clip ids, roles and editable fields for Studio/agents.
* `offline_fallback`: Pillow + pinned FFmpeg; Chromium is not required.
* `vcm_enhancement`: optional metadata only (not required for rendering).

`render_preset_frame(...)` is a pure deterministic Pillow renderer (same frame
and params → byte-identical pixels). `render_preset_offline(...)` writes
numbered Pillow frames in a temporary directory, encodes through
`render/ffmpeg_backend.encode_opaque_png_sequence`, publishes atomically and
always removes the temporary directory. All eight presets have offline frame
and MP4 coverage in `tests/test_p08_creative_automation.py`.

## Limitations

* Matching is lexical/metadata based (no CLIP dependency); optional semantic
  search remains a separate opt-in feature.
* Preset timeline components are text/overlay clips with motion/transform;
  shape decoration in the standalone Pillow renderer is not a separate
  timeline asset. Logo animation accepts an ingested project logo asset or
  falls back to an editable text badge.
* The optional VCM/Chromium preset path is represented as metadata only; the
  offline Pillow/FFmpeg renderer is the shipped fallback.
* Verified on Linux; other platforms follow the repository's general
  cross-platform status.
