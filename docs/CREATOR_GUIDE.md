# VidCraft Creator Guide

This guide walks through creating, editing, previewing, and exporting videos locally with VidCraft and your AI agent.

## 1. First Installation

VidCraft requires Python 3.11 or later, `uv`, and FFmpeg (with `ffprobe` and `libass` for burned-in captions).

```bash
git clone https://github.com/KienPC1234/vidcraft-mcp.git
cd vidcraft-mcp
uv sync --frozen
uv run vidcraft setup --profile basic --verify
```

Or run `uv run vidcraft-doctor` to confirm `doctor: GREEN` and `libass=True`. See the [Installation Guide](INSTALLATION.md) for `Creator`/`Studio`/`Custom` profiles and [Troubleshooting](TROUBLESHOOTING.md) if FFmpeg or fonts are missing.

## 2. Run Your First Demo

Generate an offline 18-second vertical showcase video (no API keys, AI models, or browser required):

```bash
uv run vidcraft demo
```

The command prints your new `project_id`, the project folder path, the rendered MP4 path, a 6-frame contact sheet (`demo_contact_sheet.jpg`), and a sample prompt you can immediately send to your AI agent to customize the project.

For a quick 3-second smoke check instead, run:

```bash
uv run vidcraft demo --smoke
```

## 3. Connect an AI Agent (MCP Client)

Use `vidcraft setup` to generate or safely merge client configs (`opencode`, `codex`, `claude-code`, `cursor`, `vscode`, `claude-desktop`, `generic`) with automatic `.bak` backups. Pass `--mcp-mode simple` for the compact 10-tool creator surface (see [MCP Modes](MCP_MODES.md) and [Simple MCP](SIMPLE_MCP.md)):

```bash
uv run vidcraft setup --client opencode --mcp-mode simple --non-interactive --apply-client --verify
```

Or configure any generic `stdio` MCP client manually (replacing `/absolute/path/to/vidcraft-mcp` with your checkout path):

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
        "VIDCRAFT_WORKSPACE": "/absolute/path/to/your/vidcraft-workspace",
        "VIDCRAFT_ALLOWED_ROOTS": "/absolute/path/to/your/footage"
      }
    }
  }
}
```

- `VIDCRAFT_WORKSPACE` stores your projects, timelines, and exports outside the code repository (defaults to `~/VIDCraft`).
- `VIDCRAFT_ALLOWED_ROOTS` lists external directories VidCraft is permitted to read footage from.

## 4. Import Footage

Ask your AI agent to create a project and import your media files, or inspect an existing project:

- **Create a project**: *"Create a new vertical 9:16 project named Travel Reel."* (`project_create`)
- **Import media**: *"Import clip1.mp4, clip2.mp4, and bg_music.wav into this project."* (`asset_ingest`)

VidCraft copies imported media into the project's `source/` directory (or links by reference if `media_mode="link"`), verifies streams with `ffprobe`, and never modifies your original files.

## 5. Make Your First Edit

Describe the edit in plain language:

- *"Place clip1 followed by clip2 on the main video track with a 0.5s crossfade between them."*
- *"Trim the first 2 seconds off clip1 and remove silences longer than 0.6 seconds."*

Behind the scenes, your agent previews the change with `timeline_patch(..., dry_run=true)` and commits atomically against the project's current `revision`.

## 6. Add Captions

VidCraft burns UTF-8 subtitles (`libass`) and exports `.srt` sidecars across languages including Vietnamese (`đ ơ ư ă â ê ô`) and English:

- **Inline title or lower third**: *"Add a lower-third caption reading 'Xin chào Đà Lạt' from 0s to 3s."* (`add_text`)
- **Import an SRT file**: *"Import captions.srt onto the text track using the lower-third style."* (`import_srt`)

If your captions need a custom `.ttf` or `.otf` font, ingest the font file and register its family name with `project_maintain(action="font_attach")`.

## 7. Add Music and Balance Audio

Place music on an audio track (`A1` or `A2`), add smooth fades, and duck music automatically under speech:

- *"Add bg_music.wav on track A2 with a 0.5s fade-in and 1s fade-out, and duck it under the voice on A1."* (`insert_clip`, `set_fade`, `set_ducking`)

## 8. Preview Your Work

Before waiting on a full export, inspect frames or a low-res preview:

- **Single frame check**: *"Render a preview frame at 2.5 seconds so I can check the caption placement."* (`preview(action="frame")`)
- **Contact sheet**: *"Generate a 6-frame storyboard of the current timeline."* (`render_storyboard`)
- **Motion + audio preview**: *"Render a quick preview video."* (`render_preview`)

## 9. Request Changes

After reviewing frames or watching the preview, iterate conversationally:

- *"Move the title caption up slightly, shorten the second clip by 1 second, and lower the music by 3 dB."*

Every committed edit creates a new revision number without overwriting previous snapshots.

## 10. Undo or Revert

If a change does not look right, revert safely at any time:

- *"Show the revision history and revert the timeline to revision 2."* (`timeline_history`)

Reverting creates a new forward revision restored from your chosen snapshot while leaving all imported source files untouched.

## 11. Export Final Video

Ask your agent to validate and export:

- *"Run strict QA and export the final 1080p MP4 with an SRT subtitle file."* (`qa_inspect` -> `render_export`)

VidCraft checks for missing media, unsupported effects, font availability, and license provenance before writing the final file under `<project>/exports/`.

## 12. Reopen or Hand Off a Project

Every project lives in a self-contained folder under `VIDCRAFT_WORKSPACE` with `.vidcraft/project.json` and `.vidcraft/timeline.json`:

- **Reopen later**: *"List my VidCraft projects and open my travel reel."* (`project_list` -> `project_open`)
- **Archive or share**: *"Package this project into a portable ZIP."* (`project_maintain(action="package")`) or `uv run vidcraft package <project_id>`

For copy-paste prompt ideas, see [20 Creator Prompts](PROMPTS.md) and [Showcase Gallery](SHOWCASE.md).
