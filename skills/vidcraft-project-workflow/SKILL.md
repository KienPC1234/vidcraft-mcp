---
name: vidcraft-project-workflow
description: Deliver a complete VIDCraft project from source assets through preview and QA to an editable handoff and finished media.
---

# VIDCraft Project Workflow

1. Identify the requested aspect ratio, duration, deliverables and rights.
   Use `project_list` for available projects and output profiles. Open or
   create the project and ingest into its workspace. Use copy mode
   when the recipient needs portable originals; link mode requires access
   to the referenced files. Use the Director workflow for a brief-driven
   shot plan and Code Video for authored browser graphics when needed.
2. Dry-run typed edits against the current revision before committing.
   Use `render_storyboard` for coverage and `render_preview` for motion and
   audio. Pass the accepted revision through preview, QA and export. Wait
   for completed jobs with `job_get(wait_ms=30000)` (blocks up to 30 s and
   returns early on completion; repeat until terminal for longer jobs, avoiding
   a tight poll loop and extra response payload).
3. Run `qa_inspect` before `render_export`. Use strict mode for deliverables
   that require named fallback checks. Confirm the returned artifact and
   delivery QA; include provenance and credits with requested deliverables.
4. For audio-only delivery use `audio_only=true`. For an SRT sidecar use
   `subtitles=true` and read `artifacts.subtitles` from the completed job.
   For an editable handoff use `project_maintain(action="health")` and
   `project_maintain(action="package")`. Include the reported
   `linked_asset_ids` when explaining which originals the recipient needs.
5. For externally generated media (3D, animation, generative images/video,
   narration, design exports), ingest standard files, link editable sources
   with `project_maintain(action="link_source")`, check
   `project_maintain(action="source_status")`, and update rendered artifacts
   only after `project_maintain(action="replace_asset", dry_run=true)`. Read
   [external tool handoffs](references/external-tools.md) before coordinating
   another MCP server or CLI; missing external tools must not block preview or
   export of existing rendered assets.

When using external or local discovered assets, preserve provenance and use
`asset_provider(action="attribution")` to collect required credits before
commercial delivery. Review-required or unknown rights block commercial export
until explicitly approved; reference-only videos cannot be acquired.

Deliver only completed artifacts. Use `settings_capabilities` to check the
host when the workflow depends on a browser, model, or encoder.
