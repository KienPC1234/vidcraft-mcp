<p align="center">
  <img src="assets/logo.svg" alt="VidCraft logo" width="112" height="112">
</p>

<h1 align="center">VidCraft</h1>

<p align="center">
  <strong>Edit videos by talking to your AI.</strong><br>
  A local-first, editable video creation and editing engine for AI agents via MCP.
</p>

<p align="center">
  <a href="https://github.com/KienPC1234/vidcraft-mcp/actions/workflows/ci.yml"><img src="https://github.com/KienPC1234/vidcraft-mcp/actions/workflows/ci.yml/badge.svg?branch=master&amp;event=push" alt="CI on master"></a>
  <a href="#quickstart"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11 or later"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0--only-7C3AED" alt="AGPL-3.0-only license"></a>
</p>

VidCraft gives your AI assistant a real, revisioned video timeline on your own machine. Import footage, describe cuts, transitions, audio mixes, and captions in plain language, inspect rendered frames before exporting, and undo or reopen any project later.

---

## Hero Demo

Run `uv run vidcraft demo` offline (no API keys, no AI model downloads, no browser required) to build a real 18-second `1080x1920` showcase project with 5 scenes, Ken Burns motion, crossfade/dip transitions, burned-in multilingual captions, and a procedural stereo audio bed:

<p align="center">
  <img src="assets/showcase/demo_contact_sheet.jpg" alt="6-frame contact sheet from uv run vidcraft demo" width="760">
</p>

*Contact sheet generated directly from `uv run vidcraft demo` (`1080x1920`, `30 fps`, `18.0s`, `libass` UTF-8 captions, FFmpeg local render).*

---

## Example Prompt and Actual Output

Once connected over MCP, ask your AI agent to edit the demo project you just created:

> **Prompt**: *"Open the demo project, change the first caption to 'My First VidCraft Video', shorten scene 2 by 0.5 seconds, preview a frame, and export a 1080p MP4."*

VidCraft translates that request into validated timeline operations (`dry_run` first), updates the project to a new revision while keeping earlier revisions intact, renders a PNG preview frame for visual review, runs strict preflight QA, and exports the final MP4 with optional `.srt` subtitles and a portable `.zip` project handoff.

---

## What You Can Create

| Use Case | What VidCraft Handles | Showcase |
|---|---|---|
| Vertical Social Edits (9:16) | Multi-clip cuts, crossfades, dips, safe-zone framing | [Multi-Clip Vertical Edit](docs/SHOWCASE.md#3-multi-clip-vertical-edit) |
| Multilingual & Vietnamese Captions | UTF-8 `libass` burn-in, `.srt`/`.vtt` import/export, custom `.ttf`/`.otf` fonts | [Vietnamese Caption Editing](docs/SHOWCASE.md#2-vietnamese-caption-editing) |
| Product Intros & Motion | Ken Burns zoom/pan, keyframe opacity/position overlays | [Motion Typography](docs/SHOWCASE.md#4-motion-typography) |
| Audio Mixing & Delivery | Fade-in/out, per-clip EQ/gain, voice-over-music ducking, strict QA, ZIP handoff | [Audio Mixing and Delivery](docs/SHOWCASE.md#5-audio-mixing-and-editable-delivery) |

---

## Why VidCraft

- **Local-first**: Projects, footage, and renders stay on your disk under `VIDCRAFT_WORKSPACE`. Core editing works completely offline.
- **Editable and reversible**: Every AI change uses atomic revisioned patches with `dry_run` preview and monotonic `revert` without touching original source files.
- **Visual review before export**: Inspect single PNG frames (`preview`), 6-frame contact sheets (`render_storyboard`), and low-res motion previews (`render_preview`) before committing to a full export.
- **Rights and quality gates**: Built-in preflight checks catch missing media, unverified files, font fallbacks, and license restrictions before rendering.

---

## Quickstart

Install Python 3.11+, [`uv`](https://docs.astral.sh/uv/), and FFmpeg with `ffprobe` and `libass`:

```bash
git clone https://github.com/KienPC1234/vidcraft-mcp.git
cd vidcraft-mcp
uv sync --frozen
uv run vidcraft setup --demo
```

- `uv run vidcraft setup --demo` inspects your environment, initializes your workspace cleanly, optionally generates or merges your MCP client config, and renders an 18-second vertical showcase project (`vidcraft demo`).
- `uv run vidcraft doctor` runs unified diagnostics with actionable fixes.
- `uv run vidcraft demo --smoke` runs the fast 3-second three-color smoke check.
- See the [Installation Guide](docs/INSTALLATION.md) for `Creator`, `Studio`, and `Custom` profiles, `--dry-run`, `--json`, and `--repair`.

---

## MCP Client Setup

VidCraft supports two MCP exposure modes (`simple` with **10** compact creator tools under `20 KB`, or `full` with all **42** engine tools; see [MCP Modes](docs/MCP_MODES.md)):

Generate a snippet, safely merge an existing client config with automatic `.bak` backup, and verify a real MCP `stdio` handshake:

```bash
uv run vidcraft setup --client opencode --mcp-mode simple --non-interactive --apply-client --verify
uv run vidcraft setup --client codex --mcp-mode simple --non-interactive --apply-client --verify
uv run vidcraft setup --client claude-code --mcp-mode simple --non-interactive --apply-client
uv run vidcraft setup --client cursor --mcp-mode simple --non-interactive --apply-client
uv run vidcraft setup --client vscode --client-scope project --mcp-mode simple --non-interactive --apply-client
```

Or add the generic `stdio` configuration manually (replace `/absolute/path/to/vidcraft-mcp` with your checkout path):

```json
{
  "mcpServers": {
    "vidcraft": {
      "command": "uv",
      "args": [
        "--directory", "/absolute/path/to/vidcraft-mcp",
        "run", "python", "-m", "vidcraft.mcp.server"
      ],
      "env": {
        "VIDCRAFT_WORKSPACE": "/absolute/path/to/vidcraft-workspace",
        "VIDCRAFT_ALLOWED_ROOTS": "/absolute/path/to/your/footage"
      }
    }
  }
}
```

---

## First Editing Workflow

In **Simple Mode** (`VIDCRAFT_MCP_MODE=simple`):

1. **Create or open a project** with `video_project` (optionally pass `media_paths` to ingest files in the same call).
2. **Propose and apply edits safely** with `video_edit` (`mode="propose"` dry-run first -> `mode="apply"` with `proposal_id`).
3. **Add captions & inspect frames** with `video_caption` and `video_preview` (`kind="frame"`), or undo anytime via `video_history`.
4. **Verify and export** with `video_export` (orchestrates strict QA, rights check, render, and post-export verification).

In **Full Mode** (default `42` tools: `project_create`, `asset_ingest`, `timeline_patch`, `qa_inspect`, `render_export`, `project_maintain`), see [Creator Guide](docs/CREATOR_GUIDE.md) and [MCP Workflow](docs/MCP_WORKFLOW.md).

---

## More Examples

- [Showcase Gallery](docs/SHOWCASE.md): 5 reproducible offline workflows with actual rendered preview images.
- [20 Copy-Paste Prompts](docs/PROMPTS.md): Bilingual (English + Vietnamese) prompts ready to send to your AI agent.
- [Release Notes](docs/RELEASE_NOTES.md), [Migration Guide](docs/MIGRATION_GUIDE.md), and [Rollback Guide](docs/ROLLBACK_GUIDE.md): verified P10 versioning/handoff changes, upgrade compatibility, and rollback steps.

---

## Core vs Optional Capabilities

| Tier | Capabilities | Dependencies |
|---|---|---|
| **Core (Included)** | Timeline editing (`54` ops), transitions (opt-in audio crossfade), Ken Burns motion, audio ducking/fades, UTF-8 captions (in-place `set_text`, advisory timing diagnostics), frame preview, MP4/SRT export, ZIP handoff | Python 3.11+, FFmpeg (`libass`) |
| **Optional: Local AI & Speech** | Faster Whisper transcription/alignment, OpenCLIP search, YOLOv8 detection, GTCRN speech cleanup, VieNeu neural TTS | Opt-in extras (`--extra stt`, `vision`, `text-ai`, `audio-ai`) + `vidcraft models fetch` |
| **Optional: Code Video & HTML** | VCM TSX/HTML/Tailwind motion modules and 3D GLB Product Orbit under browser isolation | `--extra codevideo-render` + Playwright Chromium (+ Node/esbuild/Tailwind) |
| **Optional: Remotion (experimental)** | React/TSX compositions with editable props, local Player preview, and timeline overlays through the isolated Node worker | Operator-installed Node runtime under `integrations/remotion` or `VIDCRAFT_REMOTION_RUNTIME`; not bundled in the wheel ([guide](docs/REMOTION_OPTIONAL.md)) |

Full matrix: [Capabilities Matrix](docs/CAPABILITIES.md).

---

## Documentation

| Audience | Guide |
|---|---|
| Creators & Agent Users | [Installation Guide](docs/INSTALLATION.md) · [Creator Guide](docs/CREATOR_GUIDE.md) · [Simple MCP Reference](docs/SIMPLE_MCP.md) · [MCP Modes](docs/MCP_MODES.md) · [20 Prompts](docs/PROMPTS.md) · [Showcase Gallery](docs/SHOWCASE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Capabilities & Status | [Capabilities Matrix](docs/CAPABILITIES.md) · [Current Status](docs/STATUS.md) · [Benchmarks](docs/BENCHMARKS.md) |
| Developers & Contributors | [Developer Guide](docs/DEVELOPER_GUIDE.md) · [MCP Workflow](docs/MCP_WORKFLOW.md) · [Agent Workflows](docs/AGENT_WORKFLOWS.md) · [Architecture](docs/architecture/README.md) · [Documentation Index](docs/README.md) |

---

## Known Limitations

- **Platform verification**: Linux (`x86_64`) is verified across current checks; native Windows CI for the current architecture branch and macOS remain `NOT_VERIFIED` ([Current Status](docs/STATUS.md)).
- **Versioning and handoff**: Independent variants, named snapshots, captions-only sync, delivery/safe-zone profiles, and offline package validate/import are verified on Linux; human usability evaluation and full Flagship A/B/C E2E remain open ([Release Notes](docs/RELEASE_NOTES.md), [RFC Gate](docs/rfcs/README.md)).
- **Interactive UI**: Local Studio review (`vidcraft studio`), templates, and brand kits are implemented (P04/P05). The Remotion Player prototype is a minimal editable preview, not a full editor ([Remotion guide](docs/REMOTION_OPTIONAL.md)).
- **Remotion backend**: Optional and experimental. It requires an operator-installed Node runtime and a Remotion Company License where the free-license eligibility does not apply; full video rendering of heavy CSS compositions is slower than real time and remains Linux-verified only.
- **Speech & autonomous workflows**: Automatic speech transcription/TTS requires opt-in local extras and explicit weight downloads; human listening evaluation (MOS) on natural multi-accent Vietnamese speech remains open.

---

## Contributing and License

VidCraft-MCP is dual-licensed under `AGPL-3.0-only` and a separate commercial license. Section 13 of the AGPL covers source availability for modified versions that users interact with over a network. For commercial licensing inquiries, contact **hatrikien@acmc.vn**.

Contributions require a signed CLA. See [Contributing](CONTRIBUTING.md), [CLA](CLA.md), [Open-source license](LICENSE), and [Commercial licensing](COMMERCIAL.md).
