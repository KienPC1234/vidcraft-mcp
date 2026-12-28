# AI Agent Video Editing Workflows

This guide documents deterministic workflows for AI agents using **Simple Mode** (`skills/vidcraft/SKILL.md`) and knowing when to switch or escalate to **Full Mode**.

## 1. Standard Creation Loop (Simple Mode)

1. `video_project(action="create", ...)` -> capture `session_id` and initial `asset_id`s.
2. `video_edit(session_id=..., mode="propose", edits=[...])` -> inspect summary and `created_clip_ids` (non-mutating dry-run).
3. Confirm with user if destructive/major, then commit via `video_edit(session_id=..., mode="apply", proposal_id=...)`.
4. `video_preview(session_id=..., kind="frame")` -> check visual output via the returned file path or `vidcraft://frames/...` resource before queuing longer video renders.
5. `video_export(session_id=..., format="mp4", strict_qa=True)` -> validates preflight, license provenance, renders MP4, and runs post-export checks automatically.

## 2. Vietnamese Captioning

- Direct cues / titles: `video_caption(action="add", cues=[...], lang="vi", style="caption.punchy_vi")`.
- Subtitle file import: `video_caption(action="import_srt", srt_path="...", lang="vi")`.
- From existing attached transcript: `video_caption(action="from_transcript", asset_id="...", lang="vi")`. (Requires a timed transcript; never invents timestamps.)
- Edit text without losing clip identity or timing: `video_caption(action="update", clip_id="...", text="...")`.

## 3. Undo & Revision Conflict Recovery

- **Undo**: `video_history(session_id=..., action="undo")` creates a monotonic revert revision forward without destroying snapshot history.
- **Session isolation guard**: If another session or external Full Mode tool committed a newer revision (`CONFLICT`), inspect `video_history(action="list")` and explicitly call `video_project(action="open", project_id=...)` to obtain an up-to-date session before re-proposing edits.
- **Server restart**: Volatile session IDs reset when the MCP process restarts, while `.vidcraft/` project state remains intact on disk. Reopen via `video_project(action="open", project_id=...)`.

## 4. Job Progress & Cancellation

- `video_preview(kind="video")` and `video_export` block up to `wait_ms` (`0..30000`) and emit MCP progress notifications automatically.
- If a job returns `status="queued"` or `"running"`, wait on completion via `video_status(session_id=..., job_id=..., wait_ms=15000)`.
- Stop long renders cleanly via `video_cancel(session_id=..., job_id=...)`; partial files never replace verified artifacts and the timeline revision remains unchanged.

## 5. Escalating to Full Mode

Use **Full Mode** (`VIDCRAFT_MCP_MODE=full`) and the specialized skills in [Agent Skills](SKILLS.md) when a user asks for:
- Code-driven HTML/Canvas/Tailwind motion graphics (`.vcm`) via `codevideo`
- Brief -> EDL compilation (`edit_plan`) or rights-aware asset discovery (`asset_provider` / `vidcraft-asset-finder`)
- Custom Pillow / Chromium thumbnail packaging (`thumbnail`)
- Multi-band EQ, RNNoise/GTCRN audio clean, sidechain ducking, LUT grading, track mattes, or multicam groups via `timeline_patch`

See also: [Simple MCP Reference](SIMPLE_MCP.md), [MCP Modes](MCP_MODES.md), [MCP Workflow](MCP_WORKFLOW.md).

## 5. Asset Discovery Workflow

Full Mode `asset_provider` supports `catalog`/`capabilities`, `search`
(single or `providers=[...]` multi-provider), `inspect`, `resolve`, `approve`,
`acquire`, `attribution` and `status`. Local project assets are searched with
`provider="local_library"` (or Simple Mode `video_analyze(action="search",
search_mode="local")`). NASA is keyless scientific media; YouTube is
reference-only and cannot be acquired. Partial provider failures appear in
`diagnostics` while eligible results remain usable. Acquired assets keep
provenance and credits; reference-only or review-required media never bypass
approval. See [Asset providers](ASSET_PROVIDERS.md) and
[Asset Finder skill](../skills/vidcraft-asset-finder/SKILL.md).
