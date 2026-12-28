# External media interoperability

VidCraft is a local-first video editor with a small core. External creative
tools (3D modeling, animation, generative media, speech, design) stay outside
the runtime and hand off standard media files into the existing project asset
manifest and timeline. This guide covers the shared handoff contracts, linked
external sources, safe artifact replacement and image sequences.

Video, audio, still-image, font, LUT and GLB asset operations are unchanged
from [Capabilities](CAPABILITIES.md). This phase installs, launches or embeds
no new external creative application, dependency or MCP discovery; existing
optional integrations (FFmpeg, browser runtime, Remotion adapter, whisper.cpp
STT) are unchanged, and linked source files are treated as data only.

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

The report shape depends on the request:

- `asset_id` only: returns normalized `technical` fields, a `technical_verdict`
  object (`{"verdict": "supported_direct"|"supported_with_conversion"|
  "requires_review"|"unsupported", "checks": [...]}`) and a
  `project_compatibility` object (including `.verdict`) comparing dimensions,
  aspect ratio, project timebase and audio layout.
- `asset_id` + `replacement_path`: delegates to the `replace_asset` dry-run
  report (`status`, `compatible`, `would_apply`, `usages`, `technical`,
  `compatibility` containing `project_compatibility`).
- `replacement_path` only: returns `technical` and `project_compatibility`.

Checks never transcode automatically; conversion decisions stay with existing
render/QA rules.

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

- `source_reference` is a relative path confined to the project folder or an
  absolute path inside `VIDCRAFT_ALLOWED_ROOTS`; symlinked references are
  rejected. Relative paths stay portable; the stored form is project-relative
  when possible.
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
`source.editing_available`. A missing external application or source never
blocks preview/export of a valid rendered artifact.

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
pinned, derived thumbnails/waveforms are regenerated (failures remove the stale
derivative and are reported in `cache_invalidation.derived_failed`), and
content-addressed render/preview caches pick up the new sha256.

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
without creating a revision. An identical replacement also repairs a missing or
corrupt current artifact as a new revision (`repair=true`).

## Project portability

`project_maintain(action="package", include_sources=true|false)` keeps the
existing portable ZIP/handoff format. Project-relative source files already
inside the project folder are part of the project archive (with their sha256
verified against `source_sha256`; a changed source fails packaging instead of
shipping stale bytes). With `include_sources=false`, external source files
outside the project folder are not bundled; references remain in
`vidcraft-handoff.json` under each project's `external_sources` with status
fields. With `include_sources=true`, each single referenced external source
file that is authorized and within the 128 MiB cap is copied to
`sources/<asset_id>/<sanitized-filename>`. Paths under `node_modules`, virtual
environments, `__pycache__`, VCS directories, `.env*`, credentials/keys and
model-weight suffixes are never bundled; symlinked source references and
external directories are never copied. Handoff external-source entries are
validated by `package_validation` (member presence and sha256). Project-relative
source files travel with the project archive (subject to those exclusions)
regardless of the 128 MiB cap, which bounds external source inclusion only;
sha256 is verified when a fingerprint was recorded (`fingerprint=true`,
default). Archive validation rejects unsafe/Windows-reserved member names,
archives with more than 20,000 entries or more than 2 GiB uncompressed,
directory entries are accepted, and symlinked variant/snapshot references are
rejected. Project-relative
source files travel with the project archive (subject to those exclusions)
regardless of the 128 MiB cap, which bounds external source inclusion only.
Archive validation rejects unsafe/Windows-reserved member names, archives with
more than 20,000 entries or more than 2 GiB uncompressed, and symlinked
variant/snapshot references.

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

## External creative tool catalog

All tools below stay **external and optional**: this phase adds zero new tool
integrations or dependencies, and runs no installation or MCP configuration.
Existing optional integrations (FFmpeg, browser runtime, Remotion adapter,
whisper.cpp STT) are unchanged. Integration methods use these labels:
`EXTERNAL_MCP`/`EXTERNAL_CLI` = host- or operator-invoked external server/CLI
(levels 3–4), `FILE_ONLY`/`SKILL_ONLY` = handoff levels 1–2, `EXISTING_ADAPTER`
= unchanged optional adapter, `EVALUATION_ONLY`/`RESEARCH_ONLY`/`DEFER` = no
production integration. "New production LOC" is VidCraft runtime code
attributable to the tool in this phase (Phase 5A shared handoff code is listed
in the Phase 5 PR, not duplicated per tool).

| Tool | Integration method | New production LOC | Dependencies | Installation | Verification |
|---|---|---|---:|---|---|---|
| **Sculta** (procedural 3D) | `EXTERNAL_MCP` + `EXTERNAL_CLI` + file handoff; source `.sculta`, outputs `.glb` + `.png` | 0 | None in VidCraft; external binary or `npx sculta-3d` | Operator installs Rust CLI/MCP or Node ≥18 WASM; isolated prebuilt v0.5.1 verified in `/tmp` (SHA-256 checked) | `VERIFIED_CLI` (`eval` incl. `--render`/`--out`, `inspect`; `render` exists but was not separately exercised; no CLI `export` subcommand) + `VERIFIED_MCP` separately via local stdio JSON-RPC smoke, not a commercial MCP host (`initialize`, `tools/list` = eval/inspect/tx/export, `eval`→GLB, `export`→PNG + inline image) + `VERIFIED_FILE_HANDOFF` (GLB ingest, Product Orbit timeline/export) |
| **Blender + official Blender Lab MCP** | `EXTERNAL_MCP`/`EXTERNAL_CLI`; render PNG sequence or MP4/MOV, ingest as file | 0 | None in VidCraft; Blender 5.1+ and `blender-mcp` installed by operator | User installs Blender add-on + Python MCP server; default bridge localhost:9876; background via `blender --background` | `NOT_INSTALLED` (no Blender on build host); `VERIFIED_FILE_HANDOFF` for transparent PNG-sequence overlay via generic fixture; MCP not run |
| **VoxCPM2** (voice) | `EXTERNAL_CLI`/file handoff; 48 kHz WAV narration ingest | 0 | None in VidCraft; external PyTorch/CUDA runtime (~8 GB VRAM guidance; Apache-2.0) | Operator installs `voxcpm` in its own environment; `voxcpm design|clone ... --output out.wav` | `NOT_INSTALLED` / `NOT_CONFIGURED`; generic WAV handoff + revision/duration conflict `VERIFIED_FILE_HANDOFF` (local speech fixture, not VoxCPM2 audio) |
| **ComfyUI** | `FILE_ONLY`/`SKILL_ONLY` (file-first); optional future `OPTIONAL_API` only if a concrete gap appears | 0 | None in VidCraft; external ComfyUI/PyTorch/CUDA | Operator installs ComfyUI Desktop/portable/`comfy-cli`; API JSON kept as source reference | `NOT_INSTALLED`; generic generated PNG fixture file handoff `VERIFIED_FILE_HANDOFF` (fixture is not ComfyUI output); no API adapter added |
| **Remotion** (existing adapter + external projects) | `EXISTING_ADAPTER` unchanged for optional `.vcm`; external TSX project uses `FILE_ONLY` handoff (render MP4 externally) | 0 (adapter untouched) | Existing optional `codevideo-render`; external project needs its own Node/toolchain | External project installed by user; VidCraft never runs `npm install`/`npx` | Existing adapter tests pass; external TSX retained as source reference only, not executed (`VERIFIED_FILE_HANDOFF`) |
| **Manim Community** | `EXTERNAL_CLI` + file handoff | 0 | None in VidCraft | Operator installs Manim (Python/LaTeX/FFmpeg); renders MP4/PNG sequence | Research + skill workflow; not installed (`NOT_INSTALLED`) |
| **Inkscape** | `EXTERNAL_CLI` + file handoff | 0 | None in VidCraft | Operator installs Inkscape; `--export-filename=out.png in.svg` | Research + skill workflow; not installed (`NOT_INSTALLED`); SVG kept as source, PNG ingested |
| **Playwright MCP** | `EXTERNAL_MCP` (host-coordinated browser capture) | 0 | None in VidCraft; Node 20+ external MCP | Operator configures a pinned `@playwright/mcp@<version>` in host; only authorized pages | Research/docs; not configured (`NOT_CONFIGURED`); existing internal browser isolation unchanged |
| **Figma MCP** | `EXTERNAL_MCP` (design context/authorized exports) | 0 | None in VidCraft; remote hosted MCP + Figma account | Operator signs in and configures host MCP; no private-account automation | Research/docs only (`NOT_CONFIGURED`); no production code |
| **Whisper.cpp** | `EXTERNAL_CLI` (alternative to existing STT); SRT/TXT/JSON handoff | 0 | None new; existing `stt` extra / `WHISPER_CPP_BIN` support unchanged | Operator installs whisper.cpp + model; 16 kHz WAV input | Existing STT code untouched; external CLI not installed (`NOT_INSTALLED`) |
| **OpenTimelineIO** | `EVALUATION_ONLY`: isolated export POC, no VidCraft production code | 0 | Optional existing `interop` extra (`opentimelineio>=0.16`); not installed by default | Isolated venv `opentimelineio==0.18.1` for POC | `VERIFIED_CLI` POC (evidence in Phase 5B PR/report): 3 tracks, 1 clip, 1 text marker round-tripped; effects/transforms/mattes/VCM metadata-only; recommendation: keep `timeline.json` canonical, no round-trip import |
| **Poly Haven / ambientCG** | Discovery-only `RESEARCH_ONLY`/`DEFER` | 0 | None | n/a | No integration; CC0 asset sources may be revisited with the existing provider/asset policy if needed |

### Sculta workflow (highest-priority POC)

Verified locally with the official v0.5.1 prebuilt Linux binary in an isolated
temporary directory (SHA-256 verified, never added to VidCraft):

```bash
# External authoring (CLI); the source remains the editable artifact.
sculta eval --strict --out product_v1.glb --render product_v1.png \
  --view iso --size 512 product.sculta
sculta inspect --json product_v1.glb
# Same operations through official Sculta MCP (stdio JSON-RPC):
#   initialize -> tools/list -> tools/call eval {code, strict, out} -> export {path, size, view}
```

Then in VidCraft (Full Mode):

```json
{"tool": "asset_ingest", "args": {"project_id": "<pid>", "path": "/approved/.../product_v1.glb", "mode": "copy"}}
{"tool": "project_maintain", "args": {"action": "link_source", "project_id": "<pid>", "asset_id": "<glb_asset_id>", "source_reference": "/approved/.../product.sculta", "application": "sculta", "source_kind": "model_source"}}
{"tool": "codevideo", "args": {"action": "model_scene", "project_id": "<pid>", "asset_id": "<glb_asset_id>", "duration_frames": 90, "props": {"orbit_degrees": 120}}}
```

After editing `product.sculta`, re-export `product_v2.glb` externally, check
`source_status` (`SOURCE_CHANGED`) and run `replace_asset` dry-run then commit;
the existing Product Orbit binding keeps pointing at the same asset id. GLB
inspection validates mesh/triangle counts, embedded textures and the 16 MiB
bound; `sculta inspect --json` supplies bbox/unit/watertight details for
review. The demo runs the full pipeline from Sculta source to MP4 and reopens
the project.

### Blender workflow

Use the official Blender Lab MCP add-on (Blender 5.1+, `blender-mcp` stdio
server bridging to the add-on TCP port 9876) or `blender --background` for
batch renders. Author scene, camera animation, lighting and transparent
renders inside Blender; export a PNG sequence or MOV/MP4 into an approved
folder and ingest it. Keep Blender process management, add-on installation and
`execute_blender_code` approval outside VidCraft: the official server executes
LLM-generated Python with full Blender/user privileges and is not a sandbox.
A transparent PNG sequence is verified through the same file handoff as any
external animation (alpha overlay composite/export test); actual Blender
execution was not performed on this host (`NOT_INSTALLED`). Source `.blend`
files can be linked as `application="blender"`; a `.blend` is never opened by
VidCraft.

### VoxCPM2 and speech handoff

Run VoxCPM2 in its own environment (`voxcpm design --text ... --control ... --output out.wav`
or `clone` with an authorized reference clip); it is Apache-2.0 code/weights
with ~8 GB VRAM guidance and is not embedded, downloaded or made mandatory.
VidCraft accepts any authorized 48 kHz/16-bit WAV from VoxCPM2, VieNeu,
espeak-ng or a recording through the same ingest/audio path: audio validation,
waveform preview, timeline placement, trimming, gain/ducking, existing
alignment/caption timing, mixing and export. A revised WAV with equal/greater
duration replaces the old narration without moving audio clips or captions; a
shorter WAV returns `ASSET_TOO_SHORT` instead of silently shifting/cutting
timeline content. The demo uses locally generated speech (`espeak-ng`) as a
generic narration fixture; VoxCPM2 itself is `NOT_INSTALLED`, so VoxCPM2
output is not claimed as verified here.

### ComfyUI and generative media

Prefer file-first handoff: keep the ComfyUI API-format workflow JSON as an
editable external source reference, run generation in the user's ComfyUI
instance (or host MCP/CLI), and ingest only the approved output PNG/WebP/MP4
into VidCraft with provenance and replacement history. If an API adapter is
ever needed, the documented local routes are `POST /prompt` (returns
`prompt_id`), `GET /history/{prompt_id}`, `GET /view`,
`POST /interrupt`, `GET /queue` and WebSocket progress; they were not wrapped
in VidCraft because file handoff already satisfies image/video revision
workflows and avoids new network/credential/allowlist surface. No ComfyUI
model weights, custom nodes or workflows are downloaded or executed by
VidCraft (`NOT_INSTALLED` on this host).

### External Remotion and code-video comparison

The embedded optional Remotion adapter (`integrations/remotion/`, `.vcm`
extension with retained TSX and exact-hash trust) remains feature-frozen and
unchanged. An external Remotion project can instead render MP4/PNG externally
and hand off standard media; its TSX/source stays in the user's repo and can be
linked via `link_source`. External file handoff adds no VidCraft code and keeps
the project editable/exportable without Node; its tradeoff is that text/style
changes require an external re-render before `replace_asset`, whereas the
embedded adapter can preview/render inside the project after explicit trust.
External handoff latency is the external render time plus ingest/replace; the
embedded adapter has higher installation and trust complexity. Do not expand
the adapter for external projects.

### Secondary lightweight tools

- **Manim / Inkscape:** external CLI renders → standard MP4/PNG file handoff;
  keep `.py`/`.svg` as linked sources (`application="manim"`/`"inkscape"`).
  Inkscape exports SVG→PNG with `--export-filename`; VidCraft does not add SVG
  as a media asset kind.
- **Playwright MCP / Figma MCP:** host-coordinated external MCP servers for
  authorized screenshots/design context. VidCraft does not discover or call
  other MCP servers, does not automate private accounts and adds no code.
- **Whisper.cpp:** external CLI can emit TXT/SRT; feed SRT via existing
  `import_srt`/`transcript_attach`. Existing optional STT support is unchanged.
- **OpenTimelineIO POC:** an isolated script exported a 3-track sample project
  (one clip, one text marker) to `.otio` and read it back with exact rational
  project-time mapping. Effects, transforms, mattes and VCM exist only as
  metadata; text maps to markers; media `target_url` uses asset ids requiring
  relink; transitions and nested sequences were not exported. Adoption
  recommendation: keep `timeline.json` canonical and do not add a production
  interchange subsystem in this phase; revisit an optional export-only helper
  only if a concrete editorial-exchange requirement appears.
- **Poly Haven / ambientCG:** discovery-only CC0 HDRI/material sources; no
  integration was built (not a media asset provider in this phase).

## Phase 5B verification states

| State | Meaning |
|---|---|
| `VERIFIED_CLI` | The named external CLI was actually executed on this host |
| `VERIFIED_MCP` | The named external MCP server was actually exercised (here: direct local stdio JSON-RPC smoke, not host-orchestrated) |
| `VERIFIED_FILE_HANDOFF` | The VidCraft handoff path was executed with a file produced by the named/generic source |
| `VERIFIED_GENERIC_FIXTURE` | Media came from a generic synthetic fixture (Pillow/FFmpeg/`espeak-ng`), not from the target external tool |
| `RESEARCH_ONLY` | Researched/documented only; no execution and no code |
| `NOT_INSTALLED` | External runtime absent on this host; not executed |
| `NOT_CONFIGURED` | Runtime/account/MCP configuration absent; not executed |
| `NOT_TESTED` | Available or documented but not exercised here |
| `MOCKED_ONLY` / `UNSUPPORTED` | Only mocked coverage / not supported by VidCraft |

| Demonstration | Actual tool | State |
|---|---|---|
| A — Sculta technical product | Sculta CLI (v0.5.1) for the demo; official Sculta MCP verified separately via local stdio smoke (`initialize`, `tools/list`, `eval`→GLB, `export`→PNG) | `VERIFIED_CLI` + `VERIFIED_FILE_HANDOFF` (Product Orbit export/revise/reopen); MCP `VERIFIED_MCP` separately (not host-orchestrated) |
| B — External narration | `espeak-ng` speech WAV fixture; VoxCPM2 absent | `VERIFIED_FILE_HANDOFF` + `VERIFIED_GENERIC_FIXTURE`; VoxCPM2 `NOT_INSTALLED` |
| C — External animation | Generic transparent PNG-sequence fixture (FFmpeg); Blender absent | `VERIFIED_FILE_HANDOFF` + `VERIFIED_GENERIC_FIXTURE`; Blender `NOT_INSTALLED` |
| D — External image revision | Generated PNG fixture + linked `workflow.json` metadata; `.tsx` file-only path covered by automated test; ComfyUI absent | `VERIFIED_FILE_HANDOFF` + `VERIFIED_GENERIC_FIXTURE`; ComfyUI `NOT_INSTALLED` |
| E — Missing tool recovery | Copied rendered asset + missing source/app + real export/relink | `VERIFIED_FILE_HANDOFF` |
| F — Combined showcase | Sculta CLI GLB + local speech WAV (`espeak-ng`) + local footage + captions + FFmpeg export | Mixed: Sculta part `VERIFIED_CLI`; rest `VERIFIED_FILE_HANDOFF`/`VERIFIED_GENERIC_FIXTURE` |

No external application is required for the automated test suite; live Sculta
tests are opt-in (`VIDCRAFT_LIVE_INTEROP_TESTS=1`, `VIDCRAFT_SCULTA_BIN=...`).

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
- Sequence ingest enforces `VIDCRAFT_MAX_FILE_MB` on both the total input
  frame bytes and the encoded lossless `.mov`; long sequences may need a higher
  `VIDCRAFT_MAX_FILE_MB`.

## Verification boundaries

Offline automated tests cover probe/compatibility reports, sequence validation
and encoding, linked-source status, replacement conflicts/warnings, revert,
packaging and sanitization, MCP envelopes and legacy manifests; Phase 5B adds
generic external-workflow tests for animation overlay export, narration
revision, external image revision, missing-tool recovery and MCP health/package.
Optional live external tool runs are reported separately in
[Current status](STATUS.md); no provider or external application is required
for the core workflow.

See [Error codes](ERROR_CODES.md) for envelope codes and detail `reason` values.
