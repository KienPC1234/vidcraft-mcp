# VidCraft MCP Exposure Modes (`full` vs `simple`)

VidCraft exposes two distinct, mutually exclusive MCP tool surfaces from the same local server:

- **Full Mode** (`VIDCRAFT_MCP_MODE=full`, default): Exposes all **42** typed engine and specialist tools (`project_create`, `timeline_patch`, `op_catalog`, `op_inspect`, `director`, `codevideo`, `thumbnail`, `asset_provider`, `speech_synthesize`, etc.). Designed for multi-track compositing, `.vcm` code-video authoring, brief/EDL compilation, and full automation.
- **Simple Mode** (`VIDCRAFT_MCP_MODE=simple`, opt-in): Exposes **10** curated, session-aware creator tools (`video_project`, `video_media`, `video_edit`, `video_analyze`, `video_caption`, `video_preview`, `video_export`, `video_history`, `video_status`, `video_cancel`). Designed for common editing workflows with lower context overhead (`<= 20 KB` serialized `tools/list` payload vs ~`64 KB` in Full Mode) and fewer sequential calls.

> [!NOTE]
> Installation profiles (`basic`, `creator`, `studio`, `custom`) control optional packages and model recommendations. MCP exposure mode (`simple`, `full`) controls which tools the MCP server exposes to your AI agent. Both settings are completely independent.

## Selecting a Mode

### 1. During Setup (`vidcraft setup`)

Configure an MCP client to launch in Simple Mode:

```bash
uv run --no-sync vidcraft setup --client codex --mcp-mode simple --apply-client --yes --verify
```

Supported clients for `--mcp-mode simple|full`: `codex`, `opencode`, `claude-code`, `cursor`, `vscode`, `claude-desktop`, `generic`.

Re-running `vidcraft setup` without `--mcp-mode` detects and preserves an already-configured Simple Mode entry without silently resetting it to Full Mode.

### 2. CLI Entrypoint (`vidcraft mcp`)

```bash
uv run --no-sync vidcraft mcp --mode simple
uv run --no-sync vidcraft mcp --mode full
```

### 3. Environment Variable

```bash
VIDCRAFT_MCP_MODE=simple uv run --no-sync python -m vidcraft.mcp.server
VIDCRAFT_MCP_MODE=full uv run --no-sync python -m vidcraft.mcp.server
```

## Validation and Switch Behavior

- Leaving `VIDCRAFT_MCP_MODE` unset or empty defaults to `full` for backward compatibility.
- Passing any value other than `simple` or `full` raises a structured `SCHEMA` error and exits non-zero (`2`); VidCraft never silently falls back on a typo.
- Switching modes never modifies saved projects on disk. A project created or edited in Simple Mode can be opened immediately in Full Mode and vice versa.

## When to Choose Simple vs Full

| Scenario | Recommended Mode |
|---|---|
| Trim, merge clips, add Vietnamese captions, fade/zoom motion, adjust audio, preview, export MP4 | `simple` |
| Complex multi-track matte compositing, speed ramps, `.vcm` Code Video, AI asset provider search, HTML/TSX thumbnails, manual `director` pipelines | `full` |

See also: [Simple MCP Reference](SIMPLE_MCP.md), [Agent Workflows](AGENT_WORKFLOWS.md), [Full MCP Workflow](MCP_WORKFLOW.md).
