# Editing and delivery through MCP

[Start the server](../README.md#mcp-client-setup) and open or create a project.
The examples use names from the MCP server. Clients that show a single
`inp` parameter expect the fields for that input model nested inside it.

## Edit a revision

1. Use `project_list` to discover workspace folders and available profiles.
   `project_open` returns the current revision, canvas, timebase, track state,
   and missing assets. Use `timeline_get` to read clip placement and source
   ranges. Pass `track_id`, `clip_limit`, and the returned `next_clip_offset`
   to page through long tracks. Keep the first response's `revision` on
   subsequent reads. Pass `clip_id` to inspect one full clip and use
   `asset_inspect` with `asset_ids` for its sources.
2. Use `asset_ingest` for an approved local file. For external media,
   `asset_provider` offers search, resolution, license decisions, and acquisition.
   Each acquired asset carries provenance. [Asset provider guide](ASSET_PROVIDERS.md)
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
`linked_asset_ids`. Supply those linked originals and any mounted project
folders separately.

## Preview, verify, and export

- Pass the accepted `revision` to storyboard, preview, QA and export. A stale
  request returns `CONFLICT` with the current revision. Queued jobs use the
  timeline captured at submission. Parent revision pins cover parent edits,
  while mounted sequences also have their own revisions.
- Use `render_storyboard` for a contact sheet. It can return a preview job on
  a cache miss. Poll it, then request the sheet again.
- Use `preview(action="frame")` to inspect one output frame. Check `revision`,
  `stale`, `render_backend`, and `limitations`. Native crossfades fold the
  timeline, so an output frame can differ from its authored frame address.
- Use `render_preview` for motion and audio. For queued jobs use `job_get`
  at the returned `poll_interval_ms`. Read artifacts from completed jobs.
- Run `qa_inspect` before final export. `strict=true` promotes named silent-loss
  warnings to blocks. Pass a named `allow_fallbacks` entry only after the
  user accepts that specific change. Asset rights checks apply to exports
  even when strict effect checks are disabled.
- Use `render_export` for final video or `audio_only=true` for the mix.
  Use `subtitles=true` for an SRT sidecar in the completed job's
  `artifacts.subtitles`. The SRT uses authored caption times. Review delivery
  timing when the picture has folded transitions. Check delivery QA and run
  `qa_inspect` with the returned artifact when post-export review is needed.
  Completed exports include `asset_provenance` and `credits`.

## Plan from a brief

For missing footage, `director(action="plan_assets")` searches candidates.
Supply reviewed selections to `director(action="acquire_assets")` and use the
returned brief with project asset IDs. Run `edit_plan(action="compile")` for
the plan and EDL. Dry-run and commit the layout first. Read the resulting clip
IDs before applying transition pairs in a second dry-run and commit. The brief
compiler is offline. The provider step uses the selected source over HTTPS.

See [current capabilities](STATUS.md) for backend and platform boundaries and
[error envelopes](ERROR_CODES.md) for recovery.
