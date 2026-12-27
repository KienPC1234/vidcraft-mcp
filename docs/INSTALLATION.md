# VidCraft Installation and Onboarding Guide

VidCraft installs from source checkout using `uv` and ships an interactive or non-interactive onboarding command (`vidcraft setup`) to inspect dependencies, initialize a workspace, configure MCP clients safely, and run your first offline video demo.

## 1. Prerequisites

Required for core editing (`Basic` profile):

- **Python**: `3.11` or later (`>=3.11`)
- **`uv`**: Python package and environment manager
- **FFmpeg + FFprobe**: On `PATH` (or set via `VIDCRAFT_FFMPEG` and `VIDCRAFT_FFPROBE`). Burned-in captions require FFmpeg compiled with `--enable-libass`.

No GPU, API keys, Node.js, Chromium, or downloaded AI weights are required for core timeline editing, captions, audio mixing, or offline demos.

## 2. Quick Install and Setup

```bash
git clone https://github.com/KienPC1234/vidcraft-mcp.git
cd vidcraft-mcp
uv sync --frozen
uv run vidcraft setup --demo
```

On an interactive terminal, `vidcraft setup` guides you through:

1. Selecting an installation profile (`basic`, `creator`, `studio`, or `custom`).
2. Choosing or confirming your `VIDCRAFT_WORKSPACE` directory (defaults to `~/VIDCraft`, supports spaces and Unicode characters).
3. Selecting your MCP client (`opencode`, `codex`, `claude-code`, `cursor`, `vscode`, `claude-desktop`, or `generic`).
4. Explicitly confirming before any external client configuration file is modified (with automatic `.bak` backup).
5. Running an optional live MCP stdio handshake check (`--verify`) and offline 18-second demo (`--demo`).

## 3. Installation Profiles

| Profile | Target User | Core Requirements | Optional Recommendations / Extras |
|---|---|---|---|
| `basic` | New users & core MCP video editing | Python 3.11+, FFmpeg, FFprobe, writable workspace | `libass` for burned-in captions (SRT export works without it) |
| `creator` | Creators, YouTubers, podcasters | `basic` requirements | Recommends CPU/CUDA Whisper preset from host RAM/VRAM; `--extra stt`, `--extra audio-ai`, `--extra text-ai`, `--extra vision` + explicit `vidcraft models fetch` |
| `studio` | Code Video TSX/HTML motion & 3D creators | `creator` requirements | `--extra codevideo-render` + `playwright install chromium` + Node.js/esbuild/Tailwind; preserves `VIDCRAFT_BROWSER_ISOLATION` |
| `custom` | Tailored capability selection | `basic` requirements | Pass `--capability <name>` repeatedly (`core`, `captions`, `transcription`, `audio_enhancement`, `semantic_search`, `detection`, `tts`, `browser_rendering`, `codevideo`, `thumbnail`, `3d`) |

VidCraft never downloads large AI weights silently and preserves already-installed extras in its suggested `uv sync` command so switching profiles does not accidentally prune existing optional packages.

## 4. Non-Interactive and Dry-Run Automation

For scripts, CI, or previewing changes before writing anything:

```bash
# Read-only inspection and setup plan (zero filesystem mutations)
uv run vidcraft setup --profile basic --dry-run

# Machine-readable JSON output (valid JSON on stdout, zero ANSI colors or secrets)
uv run vidcraft setup --profile creator --non-interactive --dry-run --json

# Non-interactive workspace setup + real MCP stdio verification + 18s demo
uv run vidcraft setup --profile basic --non-interactive --workspace /path/to/workspace --verify --demo
```

## 5. Connecting an MCP Client

Generate a snippet or safely merge VidCraft into a supported MCP client configuration (existing settings, unrelated MCP servers, and comments are preserved where supported, and malformed files are never overwritten):

```bash
# OpenCode CLI (global ~/.config/opencode/opencode.json or --client-scope project ./opencode.json)
uv run vidcraft setup --client opencode --non-interactive --apply-client --verify

# OpenAI Codex (~/.codex/config.toml or CODEX_HOME/config.toml)
uv run vidcraft setup --client codex --non-interactive --apply-client --verify

# Claude Code (~/.claude.json or --client-scope project .mcp.json)
uv run vidcraft setup --client claude-code --client-scope project --non-interactive --apply-client

# Cursor (~/.cursor/mcp.json or --client-scope project .cursor/mcp.json)
uv run vidcraft setup --client cursor --non-interactive --apply-client

# VS Code MCP (.vscode/mcp.json or user mcp.json using `"servers"` JSONC)
uv run vidcraft setup --client vscode --client-scope project --non-interactive --apply-client

# Claude Desktop (macOS / Windows config location; template on Linux)
uv run vidcraft setup --client claude-desktop --non-interactive --dry-run
```

For `generic` or manual copy-paste into any `mcpServers`-compatible client:

```bash
uv run vidcraft setup --client generic --non-interactive --dry-run
```

Notice the client verification boundary:
- `--verify` tests a real standalone MCP `stdio` handshake (`initialize` -> `tools/list` -> `settings_capabilities`) and cleans up the server process.
- `opencode` and `codex` config adapters are verified against local CLI schemas (`opencode debug config` and `codex mcp get`).
- External desktop GUI apps (Claude Desktop, Cursor, VS Code) use verified JSON/JSONC format adapters; live GUI app clicks remain outside headless automation.

## 6. Workspace, Precedence, and Media Root Safety

Both CLI commands and the MCP server resolve your workspace in strict precedence order:

1. `VIDCRAFT_WORKSPACE` environment variable
2. `VIDCRAFT_DATA` environment variable
3. `storage.workspace` in user `config.toml` (`~/.config/vidcraft/config.toml` on Linux, `%APPDATA%/VIDCraft/config.toml` on Windows)
4. `./projects` if present in the current directory
5. `~/VIDCraft`

Security note: `vidcraft setup` never expands `VIDCRAFT_ALLOWED_ROOTS` automatically to `$HOME` or `/`. Keep imported footage either inside a chosen folder you add explicitly to `VIDCRAFT_ALLOWED_ROOTS` or copy media into your workspace project.

## 7. Diagnostics and Recovery

Run `vidcraft doctor` (or `vidcraft doctor --json`) for unified system diagnostics across Python, FFmpeg, FFprobe, encoders, `libass`, fonts/Vietnamese glyphs, workspace permissions, optional extras, and browser isolation:

```bash
uv run vidcraft doctor
```

If your `config.toml` becomes corrupted or your workspace directory is missing, inspect or repair safely without touching projects, footage, or caches:

```bash
# Read-only diagnosis
uv run vidcraft setup --repair

# Apply safe fixes (create missing workspace folder, restore valid config.toml .bak)
uv run vidcraft setup --repair --yes
```

## 8. Platform Status and Limitations

- **Linux (`x86_64`)**: Primary verified environment (`vidcraft setup`, `vidcraft doctor`, `mcp_verify`, offline demo, `opencode` + `codex` CLI config adapters).
- **Windows (`win32`)**: Core `pathlib`, `%APPDATA%` / Windows path checks are covered by unit tests and Wave 12 CI; Wave 13+ and native Windows `vidcraft setup` integration remain pending a native Windows CI run.
- **macOS**: Platform config path resolution is covered in unit tests, but native macOS runtime behavior is unverified.
- **Packaged distribution (`pip` / `uvx`)**: Source checkout via `git clone` and `uv sync --frozen` is the documented path; wheel/PyPI distribution is not published yet.

For error-specific fixes, see [Troubleshooting](TROUBLESHOOTING.md).
