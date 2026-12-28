---
name: vidcraft
description: Local-first AI video editing with VidCraft MCP. Route creator requests across Simple Mode (10 curated tools) or Full Mode (42 engine tools) and load specialist workflows only when needed.
---

# VIDCraft Primary Skill

1. Inspect exposed MCP tools (`tools/list`) to detect the active server mode:
   - **Simple Mode** (`10` tools: `video_project`, `video_media`, `video_edit`, `video_analyze`, `video_caption`, `video_preview`, `video_export`, `video_history`, `video_status`, `video_cancel`): prefer this for common editing, captions, previews, undo, and MP4 export with minimal context overhead.
   - **Full Mode** (`42` tools: `project_create`, `timeline_patch`, `render_export`, `director`, `codevideo`, etc.): use for specialist operations not in Simple Mode, or load a specialist skill below on demand.
2. In **Simple Mode**, follow the safe session loop:
   - Start with `video_project(action="create")` or `video_project(action="open")` (with optional `media_paths`) to obtain a `session_id` and `revision`. Add more clips with `video_media(action="ingest")`.
   - Pass `mode="propose"` to `video_edit` first to dry-run typed edits and get a `proposal_id`, then summarize the planned change and commit with `video_edit(mode="apply")` using `proposal_id` (and `request_id` for retry safety).
   - Add or update Unicode/Vietnamese captions with `video_caption` (keeps existing words synced; never invents ML word timing).
   - Inspect frames before final export using `video_preview(kind="frame")` (fastest) or `video_preview(kind="video")`, then run `video_export` (enforces strict QA preflight, commercial rights checks, and post-export verification).
   - Undo the session's last revision safely with `video_history(action="undo")`, track background renders with `video_status`, and stop queued/running jobs cleanly with `video_cancel`.
   - Discover and apply P04 creator templates with `video_project(action="template_list")` / `video_project(action="apply_template")`; save reusable brand colors, fonts, logo and watermark tokens once with `video_project(action="brand_kit_set")`. Re-applying a template replaces its tagged layers idempotently without duplicate tracks.
   - Search existing local footage by metadata/transcript with `video_analyze(action="search", search_mode="local")` before importing or acquiring new media. External discovery/acquisition uses Full Mode `asset_provider` (see the Asset Finder skill).
   - For human review, mention the opt-in local browser Studio: `vidcraft studio` (loopback-only, token-authenticated). Frame comments and approvals written there are returned by `director` reviews and `video_status`.
   - For externally generated 3D, animation, generative media or narration, hand off standard files and use the [external tool handoff reference](../vidcraft-project-workflow/references/external-tools.md) (linked sources, dry-run replacement, missing-tool recovery).
3. Recovery:
   - On `CONFLICT`, reload current state with `video_history(action="list")` or `video_project(action="open")` and re-propose edits — never silently rebase.
   - On expired/restarted session (`NOT_FOUND`), reopen the project via `video_project(action="open")` with `project_id`; timeline and assets on disk remain preserved.
   - On `PREFLIGHT`, `MEDIA`, or `POLICY`, surface the structured error code and suggested fix from `error.suggestions`.

## Specialist Skills (Load Conditionally in Full Mode)

Read only the specialist package matching the request when Simple Mode is insufficient:

| Request scope | Specialist skill |
|---|---|
| Direct 53-op framing/masks/tracks/multicam in Full Mode | [Core Editing](../vidcraft-core-editing/SKILL.md) |
| Brief -> EDL compilation or stock candidate planning | [Video Director](../vidcraft-video-director/SKILL.md) |
| Discover local/licensed footage, rights and attribution | [Asset Finder](../vidcraft-asset-finder/SKILL.md) |
| End-to-end Full Mode project packaging | [Project Workflow](../vidcraft-project-workflow/SKILL.md) |
| Custom `.vcm` motion packages / HTML scenes / optional Remotion TSX | [Code Video](../vidcraft-code-video/SKILL.md) |
| Keyframe PiP, motion ramps, and transitions | [Motion Design](../vidcraft-motion-design/SKILL.md) |
| Pillow / HTML / TSX thumbnails | [HTML Thumbnail](../vidcraft-html-thumbnail/SKILL.md) |
| Non-destructive still photo stacks | [Image Editing](../vidcraft-image-editing/SKILL.md) |
| Color grading, RNNoise cleanup, ducking, LUFS loudness | [Color & Audio](../vidcraft-color-audio/SKILL.md) |
| Technical QA and multimodal review evidence | [Quality Review](../vidcraft-quality-review/SKILL.md) |
