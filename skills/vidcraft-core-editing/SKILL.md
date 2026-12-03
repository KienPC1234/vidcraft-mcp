---
name: vidcraft-core-editing
description: Basic VIDCraft timeline editing - create projects, ingest media, patch timelines, manage revisions.
---

# VIDCraft Core Editing

Use when the user wants to create a project, add media, cut/arrange clips, or
manage timeline revisions. For code-generated video see `vidcraft-code-video`;
for thumbnails see `vidcraft-html-thumbnail`.

## Trigger conditions

- "Create a project / import footage / trim this clip / reorder scenes"
- Any request that ends with a playable timeline (not a still image).

## Tool map (real MCP tools only)

| Goal | Tool | Notes |
|---|---|---|
| New project | `project_create` | Seeds canvas from `resources/formats.yaml` profiles |
| List / resume work | `project_list`, `project_open` | `project_open` returns revision + summary |
| Add media | `asset_ingest` | Copy mode default; originals never modified |
| Inspect assets | `asset_inspect` | Check kind, hash, dimensions before use |
| Read timeline | `timeline_get` | `summary=true` first; full JSON only when needed |
| Edit | `timeline_patch` | Typed ops, `dry_run` first, `base_revision` required |
| VCM graphics clips | `timeline_patch` (add_vcm_clip, set_vcm_props, set_layout) | See `vidcraft-code-video` hybrid workflow |
| Undo / branch | `timeline_history` | Revert never deletes assets |
| Look up looks | `effect_catalog`, `effect_inspect` | Only `status: tested` effects are advertised |
| Look up op schema | `op_catalog`, `op_inspect` | Generated from the Pydantic schema; never guess params |

## Workflow

1. `project_create` (or `project_open`), then `asset_ingest` each source.
2. `timeline_get` to learn clip ids and the current revision.
3. `timeline_patch` with `dry_run=true`; read diagnostics; resend with
   `dry_run=false`, the same `base_revision`, and a fresh `request_id`.
4. On `CONFLICT`, re-read `timeline_get` and rebase the op. On
   `IDEMPOTENCY_CONFLICT`, reuse the original `request_id`, do not invent a
   new edit.
5. Preview before export: `render_storyboard` → `render_preview` → `qa_inspect`
   → `render_export`. Export without preflight is a bug.

## Error recovery

- `SCHEMA`: fix op params (integer frames, valid effect ids — check with
  `op_inspect`), retry dry-run.
- `PREFLIGHT`/`UNSUPPORTED`: the effect or role is not implemented; say so,
  never fake success with a substitute look. VCM clips take no effects,
  transitions, or speed curves; `effect`/`transition` VCM roles stay
  unsupported.
- Never write `timeline.json` directly; never expose shell/ffmpeg access.

## Quality check

- Durations, resolution, fps, audio presence verified via `qa_inspect`.
- Originals untouched (`asset_inspect` hashes unchanged).
