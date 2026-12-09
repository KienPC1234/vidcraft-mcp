<p align="center">
  <img src="assets/logo.svg" alt="VIDCraft logo" width="112" height="112">
</p>

<h1 align="center">VIDCraft-MCP</h1>

<p align="center">
  <a href="https://github.com/KienPC1234/vidcraft-mcp/actions/workflows/ci.yml"><img src="https://github.com/KienPC1234/vidcraft-mcp/actions/workflows/ci.yml/badge.svg?branch=master&amp;event=push" alt="CI on master"></a>
  <a href="#quickstart"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11 or later"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0--only-7C3AED" alt="AGPL-3.0-only license"></a>
</p>

VIDCraft-MCP gives an MCP agent an editable video timeline on your machine.
Use it to cut footage, mix audio, place captions and graphics, and export a
video through FFmpeg. Edits are revisioned, so you can review a proposed
change, inspect the rendered frames, and reopen the project later.

## Quickstart

Install Python 3.11 or later, `uv`, and FFmpeg with `ffprobe`. Use an FFmpeg
build with libass to burn captions into video. Run these commands from the
checkout.

```bash
uv sync --frozen
uv run vidcraft-doctor
uv run vidcraft demo
```

The demo generates its own images and prints the path to a three-second
vertical MP4. Set `VIDCRAFT_WORKSPACE` to choose where projects and footage
live outside the checkout. For an example with captions, voice and music,
see the [vertical delivery demo](bench/demo_vertical_delivery.py).

## MCP client setup

Add VIDCraft to a client that supports local MCP servers over stdio.
Replace the example checkout path with the absolute path on your machine.

```json
{
  "mcpServers": {
    "vidcraft": {
      "command": "uv",
      "args": [
        "--directory", "/absolute/path/to/vidcraft-mcp",
        "run", "python", "-m", "vidcraft.mcp.server"
      ]
    }
  }
}
```

Set `VIDCRAFT_WORKSPACE` in the server's environment or the client's `env`
settings. For footage stored outside the workspace, add its parent
directory to `VIDCRAFT_ALLOWED_ROOTS`. Call `settings_capabilities` to check
what the server can run on that machine.

## Workflows

1. Create or open a project with `project_create` or `project_open`. Use
   `asset_ingest` for local media. Keep the project ID and current revision.
2. Send a typed `timeline_patch` with `base_revision` and `dry_run=true`.
   Review the proposed edit, then commit it against the same revision.
3. Use `preview(action="frame", debug=true)` for a screenshot and active clip
   diagnostics. Open the PNG through its `image_uri`. Use `render_preview`
   to review motion and audio.
4. Run `qa_inspect` or `director(action="post_edit_qa")` before
   `render_export`. Use `job_get(..., wait_ms=15000)` (or `wait_ms=0` for
   instant poll) to wait efficiently for queued jobs with MCP progress
   updates; verified cache hits complete synchronously. Export an MP4 with
   an optional SRT sidecar. For an editable handoff, use
   `project_maintain(action="package")` to create a project ZIP.
   [MCP workflow](docs/MCP_WORKFLOW.md)

Use `asset_provider` to find stock media and production assets such as
sound effects, music, video effects and fonts. The Google Fonts adapter
indexes a curated set of fonts locally. The Khronos catalog supplies GLBs
for 3D scenes. Acquired assets carry source and license records that the
export checks use to generate credits and enforce rights policy.
[Asset provider guide](docs/ASSET_PROVIDERS.md)

## Browser graphics and 3D

Install managed Chromium if you use browser thumbnails or Code Video.

```bash
uv sync --frozen --extra codevideo-render
uv run playwright install chromium
```

Code Video renders approved VCM packages under configurable isolation
(`VIDCRAFT_BROWSER_ISOLATION=ISOLATION_REQUIRED|ISOLATION_BEST_EFFORT|TRUSTED_LOCAL_ONLY`).
Product Orbit binds a GLB to a scene with editable camera and light
keyframes, and overlay clips support alpha/luma track mattes
(`set_clip_matte`) alongside H2 media slots. For covers, use the Pillow
renderer or capture HTML/TSX through Chromium. TypeScript and JSX builds
need Node and esbuild. Tailwind source needs its CLI.
[Product Orbit workflow](docs/engineering/VIDEO_3D.md#product-orbit-workflow) ·
[Choose a skill](docs/SKILLS.md)

## Local AI and footage review

Optional models can transcribe speech, find spoken passages across
languages, rank sampled footage with CLIP, and detect objects with YOLO.
Results point back to source cues or frames so the agent can review them
before editing. Check `ai_status` for available backends and cached weights.
Install the relevant dependency extra and fetch model weights explicitly
with `vidcraft models fetch`. [Source media review](docs/MCP_WORKFLOW.md#review-source-media) ·
[Model setup](docs/GPU_SETUP.md)

Use `speech_synthesize` with an installed local voice or a pinned voice
profile (with warm isolated VieNeu worker lifecycle when configured). Use
`job_get` for the verified WAV and `asset_ingest` to add the selected
narration to the timeline's source library. Optional local alignment
(`vidcraft.media.align`) and `director(action="narration_plan")` project
verified word timings into karaoke captions and VCM cues. Cancellation
terminates active worker processes and discards uncommitted results.

## Documentation

The [documentation index](docs/README.md) links to architecture, feature
guides and contribution checks. Use the
[current status matrix](docs/STATUS.md) for supported workflows, renderer
limits and Linux and Windows verification.

## License & commercial use

VIDCraft-MCP is available under `AGPL-3.0-only` and under a separate
commercial license. Section 13 of the AGPL covers source availability for
modified versions that users interact with over a network. For proprietary
licensing, contact **hatrikien@acmc.vn**.
[Open-source license](LICENSE) · [Commercial licensing](COMMERCIAL.md)

VIDCraft invokes FFmpeg as an external process. Optional models and acquired
media retain their own license terms.

Contributions require a signed CLA.
[Contributing](CONTRIBUTING.md) · [CLA](CLA.md)
