---
name: vidcraft-core-editing
description: Apply explicit clip edits to a VIDCraft timeline, including cuts, trims, arrangement, revision history and local ingest.
---

# VIDCraft Core Editing

1. Open or create the project with `project_open` or `project_create`. Import
   approved local media through `asset_ingest`. Use `asset_inspect` for asset
   handles and `timeline_get` for current clip IDs, track IDs and revision.
   For long tracks use the track's `next_clip_offset` with the same
   `revision`. Pass `clip_id` to read the full state of one clip.
2. Resolve operation parameters through `op_inspect` and effect requirements
   through `effect_inspect`. Use integer frames in the project timebase. Pass
   a unique `clip_id` on new asset, caption, and Code Video clips to refer to
   them from later operations in the same patch. Correct captions in place with
   `set_text` (batch many edits in one patch; do not remove/re-add clips; empty
   text clears the visible caption; karaoke clips with `words` require
   `caption_words`). Opt into audio fades across a crossfade with
   `set_transition` `params={"audio_crossfade": true}`; default keeps video-only
   crossfade behavior. Caption overlap/boundary warnings from preflight and
   `creative_qa` are advisory and never require auto-editing.
3. Preview the intended ops with `timeline_patch`, `dry_run=true` and the current
   `base_revision`. Review the impact, then submit the same ops and revision
   with `dry_run=false` and a request ID for this commit.
4. On an uncertain commit retry the same request ID and payload. On
   `CONFLICT`, reload and rebase the edit before another dry run. On
   `IDEMPOTENCY_CONFLICT`, reconcile the existing request before making any new
   commit. Use `timeline_history` to branch or revert with the current
   `base_revision`. Revert creates a new revision.
5. Inspect a storyboard and preview before export. Pass the accepted
   `revision` to preview, `qa_inspect`, and export. Respect named preflight
   blocks. A storyboard may queue a preview job.
   Prefer `job_get(wait_ms=30000)` instead of a tight poll loop: it blocks up
   to 30 s and returns early on completion (repeat until terminal for longer
   jobs). With `wait_ms=0`, poll no faster than the returned `poll_interval_ms`.

Make changes through typed patches. Preserve asset files and keep revision
checks in place. For plan-driven assembly use the Video Director workflow.
