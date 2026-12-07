<img src="assets/logo.svg" alt="VIDCraft logo" width="96">

# VIDCraft-MCP

VIDCraft is a local-first video editor for MCP agents. It assembles footage,
photos, audio and titles on an editable timeline, then previews and exports
through a controlled FFmpeg backend.

## Quickstart

Install Python 3.11 or later, `uv`, and FFmpeg with `ffprobe`. Caption burn-in
requires libass in the FFmpeg build. From the checkout:

```bash
uv sync --frozen
uv run vidcraft-doctor
uv run vidcraft demo
```

The offline demo creates a three-second vertical slideshow and prints its
output path. Set `VIDCRAFT_WORKSPACE` to keep projects and footage in a
directory outside the checkout. For a longer workflow with captions, voice
and music, see the [vertical delivery demo](bench/demo_vertical_delivery.py).

## MCP client setup

Register a local stdio server. Replace the example checkout path with the
absolute path on your machine.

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

Use a client-provided `env` setting or environment variable to set
`VIDCRAFT_WORKSPACE` for the server. Managed Chromium is optional for browser
thumbnails and Code Video. Install it explicitly when those workflows need it.

```bash
uv sync --frozen --extra codevideo-render
uv run playwright install chromium
```

Code Video source builds may also need Node and esbuild. Check
`settings_capabilities` before using a host-dependent path.

## Workflows

- **Edit a video.** Ingest assets and apply typed timeline patches. Check
  storyboards and previews before export. [MCP workflow](docs/MCP_WORKFLOW.md)
- **Find licensed production assets.** Use `asset_provider` and set
  `asset_role` to `sound_effect`, `music`, `video_effect`, or `font` for
  the Production Library. Use `google_fonts` for additional locally indexed font families. [Asset provider guide](docs/ASSET_PROVIDERS.md)
- **Build graphics and covers.** Use approved VCM packages for Code Video
  and use Pillow or HTML/TSX for thumbnails. [Choose a skill](docs/SKILLS.md)
- **Verify a release.** Read supported workflows, backend limits and native
  platform evidence in the [current status matrix](docs/STATUS.md).

Start at the [documentation index](docs/README.md) for architecture, feature
guides, engineering history and contribution checks.

## License & Commercial Use

VIDCraft-MCP is dual-licensed:

1. **Open Source (`AGPL-3.0-only`):** free for personal use, local AI agent workflows, academic research, and AGPL-compatible open source. If you run a modified or unmodified version over a network (including hosted MCP HTTP/SSE servers or SaaS backends), Section 13 requires you to offer the complete Corresponding Source under AGPL-3.0. See [LICENSE](LICENSE).
2. **Commercial:** to embed VIDCraft-MCP in a proprietary product, closed-source SaaS, or commercial app without AGPL source-disclosure duties, you need a commercial license. See [COMMERCIAL.md](COMMERCIAL.md) or contact **hatrikien@acmc.vn**.

Notes: FFmpeg is invoked as an external subprocess (not statically linked). Optional AI backends (`faster-whisper`, `open-clip-torch`, `ultralytics`/YOLOv8n) remain explicit opt-in via `vidcraft models fetch` and keep their upstream licenses.

Contributions require a signed CLA — see [CONTRIBUTING.md](CONTRIBUTING.md) and [CLA.md](CLA.md).
