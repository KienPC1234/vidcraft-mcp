# Working with external creative tools

VidCraft does not install external creative applications or add new launch
paths. The AI host coordinates VidCraft MCP and any user-configured external
MCP servers or CLIs, and hands standard media files into the project (existing
optional FFmpeg/browser/Remotion/whisper.cpp integrations are unchanged). Read
the full contract and security boundaries in
[Interoperability](../../../docs/INTEROPERABILITY.md).

## Choose the lightest handoff

1. **File handoff (default):** any tool renders MP4, MOV, WebM, PNG, WAV,
   GLB or a numbered image sequence into an approved workspace folder.
   Ingest with `asset_ingest`; no adapter is needed.
2. **External MCP server:** if the host exposes another MCP server (for
   example Sculta MCP, Blender Lab MCP, Playwright MCP or Figma MCP), call it
   to author/render, then pass the output file to `asset_ingest`. Do not
   assume VidCraft can enumerate other servers; check `tools/list` in the host.
3. **External CLI/API:** use an operator-installed CLI outside VidCraft (for
   example Sculta CLI, `blender --background`, `voxcpm`, `comfy`/ComfyUI
   HTTP API, `manim`, `inkscape`, `whisper-cli`) when batch/repeatable
   execution is needed. Never pass arbitrary shell commands through project
   metadata.
4. **Dedicated adapter:** not justified for these tools in this phase; prefer
   files and skills. Existing Remotion `.vcm` support remains optional and
   experimental.

## Workspace and output contract

- Use one authorized shared folder visible to both tools (inside
  `VIDCRAFT_WORKSPACE` or `VIDCRAFT_ALLOWED_ROOTS`). Keep sources and renders
  separate, e.g. `<project>/sources/<tool>/` and `<project>/renders/external/`.
- Agree output specs before rendering: pixel dimensions, aspect ratio,
  rational FPS (`30000/1001`, `24/1`, `30/1`), frame count or duration, alpha
  requirement (transparent video or PNG sequence), audio format (48 kHz WAV
  for narration), and container/codec. Existing delivery formats live in
  `src/vidcraft/resources/formats.yaml`; ask `project_open`/`project_list` for
  the project profile.
- Keep editable sources outside the rendered artifact (`.blend`, `.sculta`,
  external `.tsx` project, Manim `.py`, ComfyUI API workflow JSON, narration
  script, Figma source node/export). The rendered artifact is what the
  timeline consumes.
- For image sequences, write contiguous zero-padded numbered frames
  (`frame_0001.png`) with identical dimensions. Ingest the folder with
  `asset_ingest` and explicit `fps` + `start_frame`; missing/duplicate frames
  are rejected, never padded.

## Recommended tool playbook

| Need | Tool (operator-installed) | Handoff |
|---|---|---|
| Procedural 3D model / product visual | Sculta CLI or Sculta MCP | Source `.sculta`; export `.glb` + PNG preview; `asset_ingest` GLB, place with existing 3D Product Orbit (`codevideo(action="model_scene")`) and timeline preview/export |
| Professional 3D, lighting, physics, camera animation | Blender + official Blender Lab MCP (Blender 5.1+) or `blender --background` | Render transparent PNG sequence or MP4/MOV; ingest/assemble in VidCraft. Blender MCP executes Python with full user privileges; isolate the Blender environment |
| Narration / voice | VoxCPM2 CLI/API (external Python/CUDA env), VieNeu, espeak-ng or any recorded WAV | 48 kHz WAV; ingest audio, place on `A1`, add captions and mix/duck in VidCraft |
| Generative image/video | ComfyUI (local UI/API, workflow JSON kept as source reference) | Generated PNG/MP4 in approved folder; ingest, edit timeline, revise via replacement. No model weights or custom nodes in the project |
| Code-driven motion graphics | Existing VidCraft Remotion `.vcm` adapter or an external Remotion project rendered to MP4 | File handoff keeps external TSX editable and removable; use `.vcm` only for in-editor composition |
| Math/education animation | Manim Community CLI | Render MP4/PNG sequence; ingest |
| Vector/logo/diagram | Inkscape CLI (`inkscape --export-filename=...`) | Export PNG/SVG; ingest PNG as image asset (SVG is not a media asset kind; keep SVG as source reference) |
| Authorized browser capture | Playwright MCP or existing browser runtime | Screenshot/video file; ingest only authorized content |
| Design context | Figma MCP (remote, account sign-in) | Export authorized images/SVG/design references; no private-account automation |
| Transcripts/subtitles | whisper.cpp CLI or existing VidCraft STT | TXT/SRT/JSON; use `project_maintain(action="transcript_attach")` or `timeline_patch` `import_srt` |
| Timeline exchange | OpenTimelineIO (optional `interop` extra) | Evaluation-only POC; VidCraft `timeline.json` remains canonical; effects/transitions do not round-trip losslessly |

## Link, revise and recover

- After ingesting a rendered artifact, optionally link its editable source:
  `project_maintain(action="link_source", project_id=..., asset_id=...,
  source_reference="sources/model.sculta", application="sculta")`.
  `source_reference` is a relative path confined to the project folder or an
  absolute path inside an approved root (symlinks are rejected); it is data,
  never executed. `application` is a label only.
- Check before editing or exporting:
  `project_maintain(action="source_status", project_id=...)`. `CURRENT` means
  artifact and source match; `SOURCE_CHANGED`/`SOURCE_MISSING` means the
  editable source moved or changed while the rendered artifact stays usable;
  `ARTIFACT_MISSING`/`ARTIFACT_CHANGED` needs relink or replacement; a missing
  external application reports `source.editing_available=false` plus an
  `APPLICATION_NOT_DETECTED` diagnostic, while the artifact stays playable.
- To update the timeline after the external tool exports a new version:
  1. `project_maintain(action="compatibility", project_id=..., asset_id=...,
     replacement_path="...")` for a report (with `asset_id` it returns the same
     dry-run shape as `replace_asset`; `asset_id` alone returns
     `technical_verdict` + `project_compatibility`).
  2. `project_maintain(action="replace_asset", project_id=..., asset_id=...,
     replacement_path="...", dry_run=true, base_revision=...)`.
  3. Read `status`, `compatibility.conflicts`, `usages` and `clips_preserved`.
     If `status="conflict"` (for example `ASSET_TOO_SHORT`, `FPS_MISMATCH`,
     `ASSET_KIND_MISMATCH`, `ALPHA_REQUIRED_FOR_MATTE`), do not force it:
     re-export with compatible specs or adjust clips explicitly.
     If `status="review_required"`, review warnings (aspect/alpha/audio/color/
     VFR) and commit with `dry_run=false` plus `allow_review_required=true`.
  4. Rerun `render_preview`/QA and `render_export`; to undo, call
     `project_maintain(action="revert_asset", project_id=..., asset_id=...,
     dry_run=true)` first. Revert revalidates against current timeline usages
     with the same conflict/review rules (including
     `allow_review_required=true` after review).
- Missing tool recovery: if the external application or source is gone, do
  not re-render or delete the artifact. The project reopens and exports from
  the rendered artifact. Relink a moved source with `link_source` (metadata
  only). Relink missing rendered media with `project_maintain(action="relink")`.
- Portable handoff: `project_maintain(action="package", include_sources=true)`
  can bundle single referenced external source files outside the project
  folder (up to 128 MiB each; never `node_modules`, virtual environments,
  `.env*`/credential paths, model weights, symlinks or external directories).
  Non-excluded source files already inside the project folder travel with the
  project archive (they are not subject to the 128 MiB external cap; sha256 is
  verified when a fingerprint was recorded). Without `include_sources`,
  external references are recorded and the recipient relinks them. Missing
  sources are warnings; a changed linked source fails packaging/package hash
  validation rather than shipping stale bytes (sha256 is checked when a
  fingerprint was recorded, `fingerprint=true` by default).

## Verification honesty

Report how a workflow was verified: `VERIFIED_CLI`/`VERIFIED_MCP` for an actual
external tool run (state the transport; a local stdio smoke is not a
host-orchestrated run), `VERIFIED_FILE_HANDOFF` for the handoff path,
`VERIFIED_GENERIC_FIXTURE` when media came from a generic synthetic fixture
rather than the target tool, `RESEARCH_ONLY` for docs-only work, `MOCKED_ONLY`,
`NOT_INSTALLED`, `NOT_CONFIGURED`, `NOT_TESTED` or `UNSUPPORTED`. Never claim
an external tool ran when only a generic fixture or documentation was used.
