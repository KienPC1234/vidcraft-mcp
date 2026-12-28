# External media interoperability

VidCraft is a local-first video editor with a small core. External creative
tools (3D modeling, animation, generative media, speech, design) stay outside
the runtime and hand off standard media files into the existing project asset
manifest and timeline. This guide covers the shared handoff contracts, linked
external sources, safe artifact replacement and image sequences.

Video, audio, still-image, font, LUT and GLB asset operations are unchanged
from [Capabilities](CAPABILITIES.md). No external application is installed,
launched or embedded by VidCraft, and source files are treated as data only.

## Handoff model

Use the least expensive integration that meets the need:

| Level | Mechanism | Example |
|---|---|---|
| 1 | Standard file handoff (`asset_ingest`) | Any tool renders MP4/MOV/PNG/WAV/GLB into an approved folder |
| 2 | Agent workflow reference (skill) | [Project Workflow skill](../skills/vidcraft-project-workflow/SKILL.md) coordinates tools |
| 3 | Existing external MCP server | Host connects another MCP server; VidCraft receives output files |
| 4 | External CLI/API adapter | Only when file handoff cannot express required behavior |
| 5 | Optional embedded dependency | Not used for creative tools in this phase |
| 6 | Native implementation | Only VidCraft core responsibilities |

The usual exchange loop is:

1. The external tool writes an artifact inside an approved workspace root.
2. The agent ingests it with `asset_ingest` (copy mode for portability, link
   mode for references) and inspects the returned metadata.
3. Optional: associate the editable source with
   `project_maintain(action="link_source")`.
4. Edit on the canonical timeline with typed ops, preview and QA.
5. When the external source changes, render a new artifact and replace it with
   `project_maintain(action="replace_asset", ...)` after a dry run.
6. The project stays playable and exportable without the external application
   or source file when a valid rendered artifact is present.

Supported asset kinds and extensions are defined in `app/assets.py`:
video `mp4/mov/mkv/webm/avi/m4v`, audio `mp3/wav/m4a/flac/aac/ogg/opus`, image
`png/jpg/jpeg/webp/bmp/gif/tif/tiff`, font `ttf/otf/ttc`, LUT `.cube`, model
`.glb` (self-contained glTF 2.0). SRT cues are imported through the existing
`import_srt` op; `.vtt`/`.ass` are not new asset kinds. EXR image sequences
are intentionally deferred (no new colour pipeline).

## Image sequences

A numbered PNG/JPEG/WebP sequence directory can be ingested into the existing
video asset kind. It is validated frame-by-frame without keeping decoded
frames in memory and encoded once to a lossless FFmpeg QTRLE `.mov` (ARGB when
any frame has alpha, RGB24 otherwise), stored as a portable copy-mode asset.

```json
{
  "tool": "asset_ingest",
  "args": {
    "project_id": "<project_id>",
    "path": "/approved/workspace/render/frames",
    "fps": "24/1",
    "start_frame": 1
  }
}
```

Rules:

- Explicit `fps` (`"24"`, `"24/1"`, `"30000/1001"`) and `start_frame` are
  required for a sequence directory.
- Frame filenames need a shared prefix, one supported extension and contiguous
  trailing frame numbers (matching zero padding); ordering is numeric, never
  lexicographic.
- Missing frames, duplicate frame numbers, mixed extensions, inconsistent
  dimensions, padding/prefix mismatches, animated single-file images, symlink
  frames and over-budget sequences (`max_frames=10000`, side `8192`) are
  rejected with structured detail. Missing frames are never duplicated.
- Alpha is preserved for transparent frames; opaque sequences encode RGB24.
  Mixed alpha frames keep alpha for the sequence.
- `ingest_local(..., is_cancelled=...)` supports cooperative cancellation and
  removes partial output; MCP calls are synchronous and bounded.
- Manifest metadata records `origin="local_sequence"` and `source_sequence`
  (`start_frame`, `end_frame`, `frame_count`, `fps_num/fps_den`, dimensions,
  alpha flags, source directory) on the resulting video asset.

## Media compatibility report

`asset_ingest` and probe metadata now include container/codec, pixel format,
alpha, color range/space/transfer/primaries, rotation, rational FPS, variable
frame rate signal, frame count and audio stream details (codec, sample rate,
channels). Use `project_maintain(action="compatibility")` to inspect an asset
or a candidate replacement before changing a project:

```json
{"action": "compatibility", "project_id": "<project_id>", "asset_id": "<asset_id>"}
{"action": "compatibility", "project_id": "<project_id>", "asset_id": "<asset_id>", "replacement_path": "/approved/.../v2.mov"}
```

The report returns normalized `technical` fields, a `technical_verdict`
(`supported_direct`, `supported_with_conversion`, `requires_review`,
`unsupported`) and a `project_compatibility` block comparing dimensions,
aspect ratio, project timebase and audio layout. Checks never transcode
automatically; conversion decisions stay with existing render/QA rules.

## Linked external sources

An existing rendered artifact (video, image, audio or GLB) can reference one
editable external source file. The association lives in the existing
`.vidcraft/assets.json` record under `external_source`; there is no second
asset database or identity.

```json
{
  "action": "link_source",
  "project_id": "<project_id>",
  "asset_id": "<asset_id>",
  "source_reference": "sources/product.sculta",
  "application": "sculta",
  "source_kind": "external_project",
  "source_revision": 1
}
```

- `source_reference` is a relative path inside the project folder or an
  absolute path inside `VIDCRAFT_ALLOWED_ROOTS`. Relative paths stay portable;
  the stored form is project-relative when possible.
- `application` and `source_kind` are validated identifiers/tokens, not
  commands. Supported `source_kind` values: `external_project`, `model_source`,
  `image_sequence`, `audio_script`, `workflow`, `design_project`,
  `animation_source`, `other`.
- `fingerprint=true` (default) stores `source_sha256`, size and mtime; set
  `fingerprint=false` to skip hashing (change detection then uses size only).
- Re-linking a moved or changed source replaces the reference and increments
  `source_revision`; an identical re-link is a no-op. `source_revision` can be
  set explicitly for an upstream revision number.
- Nothing here launches the application, reads MCP configuration, installs
  packages or executes an embedded script.

`project_maintain(action="source_status")` reports each linked artifact without
mutating it (use `verify_hash=true` to hash file bytes; otherwise size/mtime
and small-file checks apply):

| Status | Meaning | Artifact still usable |
|---|---|---|
| `CURRENT` | Artifact and source match recorded state | Yes |
| `SOURCE_CHANGED` | Source bytes/metadata changed since linking | Yes |
| `SOURCE_MISSING` | Editable source moved or was deleted | Yes |
| `ARTIFACT_CHANGED` | Rendered artifact no longer matches manifest sha256/size | Not trusted; relink/replace |
| `ARTIFACT_MISSING` | Rendered artifact file is missing | No; relink/replace |
| `RELINK_REQUIRED` | Source outside current approved roots or invalid reference | Yes |
| `UNLINKED` | Asset has no external source association | Yes |

Each item separately reports `artifact` availability and
`source.application_detected` (`true`/`false` for known local executables,
`null` for unknown/MCP-only tools; local `PATH` check only) plus
`editing_available`. A missing external application or source never blocks
preview/export of a valid rendered artifact.

To relink a moved source, call `link_source` again with the new
`source_reference`; the artifact and timeline stay untouched. Existing
`project_maintain(action="relink")` remains the hash-verified relink path for
missing rendered media itself.

## Safe artifact replacement

`project_maintain(action="replace_asset")` swaps the rendered bytes behind the
same `asset_id`, so clips, VCM bindings, transforms, transitions and audio
offsets keep pointing at the asset without timeline shifts. The original is
never overwritten: copy-mode revisions live under `source/revisions/<asset_id>/`,
and previous manifest snapshots stay in `asset_history`.

Always dry-run first:

```json
{
  "action": "replace_asset",
  "project_id": "<project_id>",
  "asset_id": "<asset_id>",
  "replacement_path": "/approved/.../product_v2.mov",
  "dry_run": true,
  "base_revision": 4
}
```

The dry run validates the candidate, reports technical differences, checks every
timeline usage (source clips, mattes, VCM bindings), and returns `status`,
`compatible`, `would_apply`, `requires_review`, `usages` and compatibility
conflicts/warnings. Commit with `dry_run=false` and the same `base_revision`
(pass `allow_review_required=true` only after reviewing a
`review_required` report).

Hard conflicts (no commit; returns `CONFLICT` with details):

- kind mismatch (replacement kind must equal the existing asset kind);
- `ASSET_TOO_SHORT` / `ASSET_DURATION_UNVERIFIED`: the replacement cannot cover
  the source range used by existing clips (video frames or audio seconds);
  timeline placement is never shifted or truncated automatically;
- `FPS_MISMATCH`: frame rate changed while video/audio clips use the asset;
- `ALPHA_REQUIRED_FOR_MATTE`: alpha removed while used as an alpha matte
  (`alpha`/`alpha_inv` modes; luma mattes do not require alpha);
- `AUDIO_REQUIRED_FOR_CLIP`: audio removed while audio-track clips use this
  video asset's audio;
- `REPLACEMENT_UNSUPPORTED`: unreadable/unsupported candidate media.

Warnings that require explicit review (`review_required`):

- aspect-ratio change, alpha removal/addition, audio stream removal, variable
  frame rate detection or color metadata changes.

Informational warnings (commit allowed) include resolution change with the same
aspect ratio, shorter-but-sufficient media, extra unused frames, added audio or
preserved image edit stacks. Identical bytes return `changed=false` without
creating a revision.

On commit the project revision advances, a new `assets.vN.json` snapshot is
pinned, derived thumbnails/waveforms are regenerated, and content-addressed
render/preview caches pick up the new sha256.

`project_maintain(action="revert_asset")` restores a previous `asset_revision`
as a **new** asset revision and project revision (for example
`r1 -> r2 -> r3(revert r1)`), never deleting stored versions and preserving
current source associations. Revert runs the same compatibility validation as
replacement against the **current** timeline usages: a historical artifact that
can no longer cover current clips (or that lacks required alpha/audio, changes
FPS, aspect ratio, etc.) is reported with the same conflict / `review_required`
rules and rejected before any mutation. Use `dry_run=true` to preview, pass
`base_revision` to guard against concurrent edits, and pass
`allow_review_required=true` only after reviewing a `review_required` report.
Reverting to bytes identical to the current artifact returns `changed=false`
without creating a revision.

## Project portability

`project_maintain(action="package", include_sources=true|false)` keeps the
existing portable ZIP/handoff format. With `include_sources=false` external
source files outside the project folder are not bundled; references remain in
`vidcraft-handoff.json` under each project's `external_sources` with status
fields. With `include_sources=true`, each single referenced source file that
is authorized and within the 128 MiB cap is copied to `sources/<asset_id>/<filename>`
(or recorded as its existing project-relative archive path when already inside
the project folder). Paths containing `node_modules`, virtual environments,
`__pycache__`, `.git`, `.env*`, credentials/keys and model-weight suffixes are
never bundled; external directories are never copied. Project-relative source
files travel with the project archive (subject to those exclusions) regardless
of the 128 MiB cap, which bounds external source inclusion only; sha256 is
verified when a fingerprint was recorded (`fingerprint=true`, default). Archive
validation accepts standard directory entries, rejects unsafe/Windows-reserved
member names or characters and case-colliding paths, skips decompression of
archives with more than 20,000 entries or more than 2 GiB uncompressed, and
fails packaging for non-portable project paths.

Portability expectations:

- Source missing but copied artifact present: project reopens, validates and
  exports; `source_status` reports `SOURCE_MISSING` or `RELINK_REQUIRED`.
- Source absent, external app not installed: same as above; editing source is
  reported unavailable, rendered media remains usable.
- Link-mode artifact outside the project: package records it as linked; after
  import it shows `ARTIFACT_MISSING` and can be relinked with
  `project_maintain(action="relink")`.
- Moving the project folder with a project-relative source preserves the link;
  moving an absolute external source requires `link_source` again.
- `revert_asset` works offline from stored revision files.

## Operational limitations

- Replace/revert roll back manifest and revision-pinned snapshots on Python
  exceptions. A hard process kill precisely between manifest publication and
  revision publication can leave the live manifest one asset revision ahead of
  the committed project revision until the next successful commit; the next
  commit pins a consistent snapshot. This crash window is documented, not
  silently repaired.
- Link-mode replacement re-verifies the candidate hash before commit, but the
  external file remains mutable afterwards; `source_status`/render guards detect
  later changes (`ARTIFACT_CHANGED`).
- `revert_asset` restores artifact bytes under the current `edit_stack`,
  external source association and media mode; it does not resurrect historical
  source metadata.
- VCM clip bindings are reported and preserved by replace/revert and count as
  video consumers for FPS checks, but port-specific VCM slot constraints are
  not inspected during replacement.
- `asset_history` grows by one snapshot per replace/revert cycle; there is no
  automatic pruning policy yet.

## Verification boundaries

Offline automated tests cover probe/compatibility reports, sequence validation
and encoding, linked-source status, replacement conflicts/warnings, revert,
packaging and sanitization, MCP envelopes and legacy manifests. Optional live
external tool runs are reported separately in [Current status](STATUS.md); no
provider or external application is required for the core workflow.

See [Error codes](ERROR_CODES.md) for envelope codes and detail `reason` values.
