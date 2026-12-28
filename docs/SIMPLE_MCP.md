# VidCraft Simple MCP Mode Reference

Simple Mode reduces MCP discovery payload by ~69% (`10` tools, under `20 KB`) while preserving rational frame timing, revision locks, atomic transactions, durable idempotency, strict preflight QA, and commercial rights checks.

## Tool Surface (`10` Tools)

| Tool | Purpose |
|---|---|
| `video_project` | `create`, `open`, `list`, `inspect`, `close_session` (optional batch `media_paths` on `create`) |
| `video_media` | `ingest` (batch local media), `list`, `inspect` with pagination and readiness checks |
| `video_edit` | Batch typed edits (`propose` dry-run -> `apply` atomic commit) with rational timing and `proposal_id` |
| `video_analyze` | `scan` (DSP silence/black/loudness/beats), `transcribe`, `search`, `footage`, `detect`, `capabilities` |
| `video_caption` | `add`, `import_srt`, `from_transcript`, `update`, `export_srt`, `list` (Unicode + Vietnamese) |
| `video_preview` | Render `frame` PNG (fastest), `storyboard` sheet, or low-res `video` preview |
| `video_export` | Strict QA preflight + rights policy + MP4 / `audio_only` export + post-export verification |
| `video_history` | `list` revisions, `inspect` snapshot, `undo` own last edit, or explicit `revert` |
| `video_status` | Session/project summary, bounded `wait_ms` job status, and `include_capabilities` check |
| `video_cancel` | Cancel running/queued background render or analysis jobs cleanly |

`video_caption(action="update")` treats omitted `style`, `lang`, and
`font_family` as "unchanged" (pass `font_family=""` to clear an override).
Queued `video_preview(kind="video")` and `video_export` responses include
`poll_interval_ms`, `progress`, and ETA fields when available; a failed or
cancelled job returns a structured error instead of `ok: true`.
`video_analyze(action="capabilities")` also reports optional `remotion`
readiness (`configured`, versions, missing prerequisites) without host paths.
`video_analyze(action="search", search_mode="local")` runs the offline local
footage finder over project metadata/transcripts (Unicode/Vietnamese aware;
no AI model required). Optional semantic search reuses existing models when
configured. External provider discovery/acquisition remains in Full Mode
`asset_provider`, so the Simple tool count stays at 10.

## Session & Proposal Lifecycle

1. Call `video_project(action="create", name="Demo", media_paths=[...])` or `video_project(action="open", project_id="...")`.
2. Pass the returned `session_id` to subsequent calls. The server tracks `project_id` and `last_revision` automatically inside process memory while `.vidcraft/timeline.json` remains the single source of truth on disk.
3. Call `video_edit(mode="propose", ...)` to validate typed edits via `dry_run=True` and obtain a TTL-bounded `proposal_id`.
4. Commit with `video_edit(mode="apply", proposal_id="...")`. Replaying the same `proposal_id` + `request_id` is idempotent.
5. If another session or external client updates the project in between, `CONFLICT` is returned with `current_revision` without silently rebasing stale edits.
6. If the MCP server restarts or a session expires, reopen the project with `video_project(action="open", project_id="...")`; all saved revisions and assets on disk remain intact.

## Supported Typed Operations in `video_edit`

Every edit converts `*_sec` using exact `Fraction` math to the project timebase (`fps_num / fps_den`). Passing both seconds and frames for the same field is rejected as ambiguous (`SCHEMA`).

- `append` / `insert` (`track`: `video`, `audio`, `overlay`, optional `clip_id`)
- `trim` (`start_sec`/`start_frames`, `duration_sec`/`duration_frames`, `in_sec`, `out_sec`)
- `split` (`at_sec` or `at_frames`)
- `move` (`to_track_id`, `to_sec` or `to_frames`)
- `remove` (`ripple=true` closes gaps)
- `reorder` (`track_id`, `clip_ids`)
- `transition` (`left_clip_id`, `right_clip_id`, `effect`: `crossfade|cut|dip_to_black|wipe_left|wipe_right|wipe_up`)
- `audio_gain` (`clip_id`, `gain_db`) and `track_mute` (`track_id`, `muted`)
- `add_title` (`text`, `start_sec`, `duration_sec`, `style`, `lang`)
- `motion` (`scale`, `x`, `y`, `opacity`, `gain`, `brightness`, `contrast`, `saturation` start/end keyframes)
- `speed` (`rate` `0.25..4.0`)
- `remove_silence` (`clip_id`, `ranges_sec` or `ranges_frames`)

Inside one `edits` batch, use explicit `clip_id` values or `"$prev"` to link consecutive steps (such as appending an audio bed and setting its `audio_gain`).

## End-to-End Example (English & Vietnamese)

- **English prompt**: "Create a vertical video project with these two clips, join them with a 0.4s crossfade, add a Vietnamese greeting caption, preview a frame, and export MP4."
- **Vietnamese prompt**: "Tạo dự án video dọc từ hai clip này, ghép nối kèm chuyển cảnh mờ chéo 0.4s, thêm phụ đề tiếng Việt, xem trước một khung hình rồi xuất MP4."

Tool sequence:

1. `video_project(action="create", name="Launch", profile="short_vertical", media_paths=["clip1.mp4", "clip2.mp4"])`
2. `video_edit(session_id="...", mode="propose", edits=[{"type": "append", "asset_id": "a1", "clip_id": "v1"}, {"type": "append", "asset_id": "a2", "clip_id": "v2"}, {"type": "transition", "left_clip_id": "v1", "right_clip_id": "v2", "effect": "crossfade", "duration_sec": 0.4}])`
3. `video_edit(session_id="...", mode="apply", proposal_id="prop_...")`
4. `video_caption(session_id="...", action="add", text="Xin chào VidCraft!", start_sec=0.5, duration_sec=2.0, lang="vi")`
5. `video_preview(session_id="...", kind="frame", timestamp_sec=1.0)`
6. `video_export(session_id="...", format="mp4")`

See [Agent Workflows](AGENT_WORKFLOWS.md) and [MCP Modes](MCP_MODES.md).
