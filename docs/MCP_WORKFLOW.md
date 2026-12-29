# Editing and delivery through MCP

[Start the server](../README.md#mcp-client-setup) and open or create a project.
This guide covers **Full Mode** (`42` engine tools, default). For common creator tasks with lower context overhead (`10` session-aware tools, `VIDCRAFT_MCP_MODE=simple`), see [MCP Modes](MCP_MODES.md), [Simple MCP](SIMPLE_MCP.md), and [Agent Workflows](AGENT_WORKFLOWS.md).
The examples below use names from the Full Mode MCP server. Clients that show a single
`inp` parameter expect the fields for that input model nested inside it.

## Edit a revision

1. Use `project_list` to discover workspace folders and available profiles.
   `project_open` returns the current revision, canvas, timebase, track state,
   and missing assets. Use `timeline_get` to read clip placement and source
   ranges. Pass `track_id`, `clip_limit`, and the returned `next_clip_offset`
   to page through long tracks. Keep the first response's `revision` on
   subsequent reads. Summary text clips carry a bounded `text` preview,
   `style_id` and `lang`, so caption audits usually need no per-clip reads;
   pass `clip_id` for the complete clip record. Use `asset_inspect` with
   `asset_ids` for its sources.
2. Use `asset_ingest` for an approved local file. For discovery, `asset_provider`
   searches local project assets (`local_library`), multi-provider eligible
   media, and reference-only videos (YouTube); `inspect` shows capabilities,
   acquisition eligibility and attribution, `approve` applies the license
   policy, and `acquire` downloads only allow-listed provider URLs. Each
   acquired asset carries provenance. [Asset provider guide](ASSET_PROVIDERS.md).
   For externally generated media (3D/animation/generative/voice), ingest the
   standard output file; numbered image-sequence directories take explicit
   `fps` and `start_frame`. Inspect compatibility with
   `project_maintain(action="compatibility")`, optionally associate an editable
   source with `project_maintain(action="link_source")`, and update rendered
   media only after a dry run with
   `project_maintain(action="replace_asset", dry_run=true, ...)`. See
   [Interoperability](INTEROPERABILITY.md).
3. Use `op_inspect` for typed op parameters and `effect_inspect` for effect
   requirements. Author timing in integer frames in the project's rational timebase.
   Give new asset, caption, or Code Video clips a unique `clip_id` when a later
   op in the same patch needs to refer to them. This lets an agent place both
   sides of a transition and apply it in one transaction.
4. Submit `timeline_patch` with `dry_run=true`, `base_revision`, and the intended
   ops. Inspect the impact and commit with `dry_run=false` on the same revision.
   Give each distinct commit a request ID. If the commit response is lost,
   retry the same payload and committed request ID. With `CONFLICT`, reload and
   rebase before a new dry run. With `IDEMPOTENCY_CONFLICT`, reconcile the existing
   request and use a fresh ID only for a genuinely new edit.

### Edit captions in place and opt into audio crossfades

Use `set_text` to correct a caption without removing/re-adding the clip. It
keeps the clip ID, track, timing, style, language, transform, effects, motion
and template metadata, works in atomic multi-op batches, and clears the visible
caption when the text is empty/whitespace-only, dropping stale karaoke word
timings (Unicode, Vietnamese and explicit newlines pass through; max 6000
characters). Non-empty karaoke clips with `words` refuse text changes with
`SCHEMA` and a `caption_words` suggestion. `caption_words` updates the clip
`text` to the joined word tokens so SRT and burned ASS agree.

```json
{
  "project_id": "my_project",
  "base_revision": 3,
  "request_id": "fix-caption-1",
  "dry_run": false,
  "ops": [
    {"op": "set_text", "clip_id": "cap_01", "text": "Xin chào Việt Nam\nBản sửa"},
    {"op": "set_text", "clip_id": "cap_02", "text": "Câu thứ hai"}
  ]
}
```

A single `timeline_patch` with ten `set_text` ops replaces ten
`remove_clip`+`add_text` pairs. In measured in-process MCP runs (7 repeats,
summary read + one commit) this reduced ten-caption update payload from
4,534 to 3,141 bytes (-30.7%, 20→10 ops); a single caption edit dropped from
2,542 to 2,396 bytes (-5.7%, 2→1 ops). Evidence:
`/data/phase65-evidence/mcp-workflows/phase65c_caption_edits.json`.
For caption audits, `timeline_get(summary=true)` already returns bounded text,
`style_id` and `lang`.

Audio crossfades are opt-in on the existing transition op and stored in
`transitions[].params`:

```json
{
  "op": "set_transition",
  "left_clip_id": "clip_a",
  "right_clip_id": "clip_b",
  "effect_id": "transition.crossfade",
  "duration_frames": 12,
  "params": {"audio_crossfade": true, "audio_crossfade_tracks": ["A1"]}
}
```

With the flag, the V1 render applies complementary fades over the folded video
overlap to source audio tied to the transition sides (embedded audio of the
two clips and explicit audio clips whose timeline windows match those sides);
unrelated narration is untouched and existing user fades combine by max (no
double application). Default `params={}` keeps byte-identical video-only
crossfade behavior and the `TRANSITION_XFADE` preflight warning; opt-in emits
`TRANSITION_AUDIO_XFADE`. The silent v2 single-frame preview strips these
audio-only transition parameters and serves `v2-slice` (video pixels are
unaffected); the v2 export lowering still refuses parameterized transitions
and falls back to v1 rather than silently dropping the audio crossfade.
Caption overlap/duplicate/boundary diagnostics are
advisory warnings (`CAPTION_OVERLAP` / `CAPTION_DUPLICATE` /
`CAPTION_BOUNDARY` in preflight and `caption_timing` findings in
`creative_qa`); they never block or edit clips.

Use `timeline_history` for named snapshots and revert. For branch and revert,
pass the current `base_revision`. Revert reads the target from `revision`,
creates a new revision, and restores revisioned image edits while preserving
the current asset inventory. A legacy snapshot without asset history leaves
the current image edits in place and reports that in its response.

To change the output shape, call
`project_maintain(action="retarget", profile="square_social", base_revision=..., dry_run=true)`.
Check the proposed canvas and commit using the same base revision and
`dry_run=false`. Retarget requires a profile with the same frame rate.
Review text placement and crops after changing the canvas. For handoff,
`project_maintain(action="package")` returns the packaged revision and
`linked_asset_ids`; pass `include_sources=true` only when you want single
referenced external source files bundled too (dependency trees, credentials
and external directories are never included). A nested handoff bundles the root and mounted project
folders for extraction into a workspace. Read `vidcraft-handoff.json`
for each project's revision, archived source checksums and linked media.
For one project, extract the ZIP into a folder named for its project ID.

Use `move_track` with `before_track_id` to reorder overlays or adjustments
within their track type. Use `set_track_mute` for audio, overlay and
adjustment tracks, and `remove_track` after clearing clips and references.
These operations go through the same dry-run and commit flow.

## Preview, verify, and export

- Pass the accepted `revision` to storyboard, preview, QA and export. A stale
  request returns `CONFLICT` with the current revision. Queued jobs use the
  timeline captured at submission. When QA succeeds, pass its `review_token`
  and the same `strict`, `commercial` and `allow_fallbacks` options to
  `render_export`. The token covers parent and mounted timelines, asset
  manifests and source availability. If any of those change, rerun QA.
- Use `render_storyboard` for a contact sheet. It can return a preview job on
  a cache miss. Poll it, then request the sheet again.
- Use `preview(action="frame")` to inspect one output frame. Check `revision`,
  `stale`, `render_backend`, and `limitations`. Native crossfades fold the
  timeline, so an output frame can differ from its authored frame address.
  Set `debug=true` for active clip IDs, source IDs and 3D bindings when the
  authored address is available. Read the returned `image_uri` as a PNG
  resource, or use `path` locally. `inline=true` includes bounded base64
  in the timeline response. A Code Video scene preview also returns an
  image URI when scoped to a project.
- `preview` waits up to 120 s by default (`timeout_ms`, max 600000) so a cold
  v1 reference render on a long/complex timeline can finish; Simple Mode
  `video_preview(kind="frame")` accepts the same `timeout_ms`.
- Use `render_preview` for motion and audio. For queued jobs pass
  `wait_ms` (max 30000): the call blocks up to that budget and returns early
  as soon as the job finishes; repeat until terminal for longer jobs. With
  `wait_ms=0`, poll no faster than the returned `poll_interval_ms`. Read
  artifacts from completed jobs.
- Run `qa_inspect` before final export. `strict=true` promotes named silent-loss
  warnings to blocks. Pass a named `allow_fallbacks` entry only after the
  user accepts that specific change. Asset rights checks apply to exports
  even when strict effect checks are disabled.
- Use `render_export` for final video or `audio_only=true` for the mix.
  Use `subtitles=true` for an SRT sidecar in the completed job's
  `artifacts.subtitles`. Video export uses the same caption windows for SRT
  and burn-in after applied overlaps. Audio-only SRT uses the authored
  audio timeline. Check delivery QA and run
  `qa_inspect` with the returned artifact when post-export review is needed.
  Completed exports include `asset_provenance` and `credits`.

## Review source media

- Call `ai_status` to see backend availability, named presets, and cached
  weights. Install the optional STT or vision dependencies and fetch the
  corresponding weights on the host with `vidcraft models fetch`. The tools
  use local weights. Configure a custom YOLO preset with
  `vidcraft models register` or a whisper.cpp executable with `WHISPER_CPP_BIN`.
- `transcript_transcribe`, `footage_analyze`, `footage_select`, `footage_track`,
  `footage_detect`, and both semantic modes of `footage_search` return a job handle.
  Call `job_get` with `wait_ms` (up to 30000; blocks up to the budget and returns
  early on completion; repeat until terminal) and read `data.job.artifacts` when
  complete. The shared worker also handles render jobs.
- Read timed speech with `footage_search(mode="transcript", asset_id=...)`.
  Follow `next_offset` to read more cues. The page carries the language,
  word timing when available, and faster-whisper's segment diagnostics when
  the model reports them. Repeated text, a low decode score, or a high
  no-speech score can flag a cue for review. Keyword search returns matching timed cues.
  Review the machine result before using it for captions or cuts. An existing
  transcript requires `replace_existing=true` to be replaced. A silent
  result has `attached=false`.
- For a focused review, pass `source_range={"start_ms":1500,"end_ms":6800}`
  to `transcript_transcribe`. The half-open range uses integer source
  milliseconds and may cover up to 60 seconds. The finished job returns
  cues and available word timings in `data.job.artifacts` on the original
  source clock, with `attached=false`. Review the result before using it for
  captions. Use whole-asset transcription when creating or replacing the
  searchable transcript.
- Pass a BCP-47 hint such as `fr-CA` or `ar-EG` for single-language
  audio. Use `mixed_language=true` with faster-whisper to detect language
  again per decode window. With VAD enabled, pauses can split short
  speech windows too. Mixed transcripts carry `mul`; cues inherit
  the transcript tag unless an individual tag is supplied. Pass
  `hotwords=["names", "places"]` to bias recognition. Use a multilingual
  Whisper model with translation support for `task="translate"` to English.
  Whisper Turbo supports transcription.
- To search by meaning across languages, install `uv sync --extra text-ai`
  and explicitly fetch the pinned Apache-2.0 model with
  `vidcraft models fetch --text`. Call
  `footage_search(mode="transcript_semantic", query=...)`. Its hits carry
  the original text, language and source `start_ms`/`end_ms`. An optional
  `language` filters the cue language and `asset_id` scopes to one asset.
  Repeat the search when `remaining_batches` is positive. Each call
  fills up to 192 uncached cues and also scores previously indexed cues.
  Edited text invalidates the affected batch. The encoder uses up to 128
  model tokens per cue.
- To attach translated or reviewed subtitles, use
  `project_maintain(action="transcript_attach")` with a UTF-8 SRT or
  WebVTT file, or pass `transcript_cues` with source millisecond ranges
  and optional per-cue `lang` tags. The source caption text travels
  through the same review and search tools.
- Use `footage_search(mode="semantic", query=...)` to look for visual
  matches. Each video hit includes `sample_ms`, `samples_scored`, and
  `inspect_request`. Pass that request to `footage_inspect` and open its
  `image_uri` through MCP `resources/read`. The score measures cosine
  similarity and `sample_ms` is an approximate source seek. Pick cut
  boundaries after looking at the source. A project-wide call indexes up
  to two uncached assets. Pass a specific `asset_id` to index a deferred
  asset or increase `frames_per_video` for a denser search within that asset.
- `footage_storyboard` opens a source contact sheet through the same PNG
  resource. It samples uniformly on the first call and uses shot
  representatives when the default footage analysis is cached.
- Model detections, motion, and transcript matches are source evidence.
  Commit edits through `timeline_patch` after a dry-run.

## Plan from a brief

For missing footage, `director(action="plan_assets")` searches candidates.
Supply reviewed selections to `director(action="acquire_assets")` and use the
returned brief with project asset IDs. Run `edit_plan(action="compile")` for
the plan and EDL. Dry-run and commit the layout first. Read the resulting clip
IDs before applying transition pairs in a second dry-run and commit. The brief
compiler is offline. The provider step uses the selected source over HTTPS.

See [current capabilities](STATUS.md) for backend and platform boundaries and
[error envelopes](ERROR_CODES.md) for recovery.
