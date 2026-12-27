# Troubleshooting Guide

Common setup, path, media, rendering, and MCP issues and how to resolve them with VidCraft's current tools.

## 1. Missing FFmpeg

**Symptom**: `vidcraft-doctor` reports `ffmpeg: ffmpeg [MISSING]`.
**Fix**:
- Linux (Ubuntu/Debian): `sudo apt-get update && sudo apt-get install -y ffmpeg`
- Windows: `choco install ffmpeg -y` or download a full FFmpeg build and add its `bin` folder to `PATH`, or set `VIDCRAFT_FFMPEG=/path/to/ffmpeg`.
- Re-run `uv run vidcraft-doctor`.

## 2. Missing FFprobe

**Symptom**: `vidcraft-doctor` reports `ffprobe: ffprobe [MISSING]`, or `asset_ingest` returns `MEDIA` with `FFPROBE_MISSING`.
**Fix**: Install the full FFmpeg package (which includes `ffprobe`) or set `VIDCRAFT_FFPROBE=/path/to/ffprobe` in your environment.

## 3. Missing `libass` Support

**Symptom**: `vidcraft-doctor` reports `libass=False`, or caption rendering fails.
**Fix**: Burned-in captions require FFmpeg compiled with `--enable-libass`. Install a standard distribution FFmpeg build (e.g., `apt install ffmpeg` on Linux or official Gyan/BtbN full builds on Windows) rather than minimal builds without `libass`.

## 4. Missing Fonts or Substituted Vietnamese Glyphs

**Symptom**: `qa_inspect` warns `FONT_MISSING`, `FONT_FALLBACK`, or rendered captions substitute a box/wrong weight for Vietnamese characters (`đ`, `ơ`, `ư`, `ă`, `â`, `ê`, `ô`).
**Fix**:
- Configure a Unicode font stack via `VIDCRAFT_FONTS="DejaVu Sans,Arial,Liberation Sans"`.
- Or ingest a `.ttf`/`.otf` font (or acquire one from `asset_provider` `google_fonts`) and register its family via `project_maintain(action="font_attach", asset_ids=[...], family="...")` or `uv run vidcraft font-attach`.

## 5. Unicode Paths and Filenames

**Symptom**: Paths containing Vietnamese or non-Latin characters fail in external tools or client shells.
**Fix**: VidCraft reads/writes UTF-8 paths internally via `pathlib.Path`. Ensure your terminal and MCP client JSON pass UTF-8 strings, and ensure `VIDCRAFT_ALLOWED_ROOTS` uses the canonical path with matching characters.

## 6. Permission Denied on Workspace or Exports

**Symptom**: `vidcraft-doctor` reports `data_dir: ... [FAIL: PermissionError]`, or writes fail.
**Fix**: Point `VIDCRAFT_WORKSPACE` to a user-writable directory outside system/read-only folders (for example `~/VIDCraft`), then verify with `uv run vidcraft-doctor`.

## 7. Workspace Configuration

**Symptom**: Projects created in CLI do not appear in your MCP client, or `vidcraft setup --workspace ...` warns about an environment override.
**Fix**: Both CLI and MCP server resolve workspace priority as: `VIDCRAFT_WORKSPACE` > `VIDCRAFT_DATA` > `storage.workspace` in user `config.toml` > `./projects` (if present) > `~/VIDCraft`. Set the exact same `VIDCRAFT_WORKSPACE` path in your shell and your MCP client's `env` block, or unset `VIDCRAFT_WORKSPACE` when switching to a `config.toml` workspace. Run `uv run vidcraft setup --repair` to inspect broken configs or missing directories safely.

## 8. `POLICY`: Path Outside Allowed Roots

**Symptom**: `asset_ingest` or `import_srt` returns `POLICY: Path outside approved roots`.
**Fix**: Move the file into your `VIDCRAFT_WORKSPACE`, or add its parent directory to `VIDCRAFT_ALLOWED_ROOTS` (separated by `:` on Linux/macOS or `;` on Windows) and restart the MCP server. Symlinks escaping allowed roots are rejected intentionally.

## 9. MCP Server Startup Failures

**Symptom**: Your MCP client fails to connect to `vidcraft` over stdio.
**Fix**:
- Verify the checkout runs directly from shell: `uv --directory /absolute/path/to/vidcraft-mcp run python -m vidcraft.mcp.server` (exit with Ctrl+C).
- Ensure `--directory` points to the repository root containing `pyproject.toml`, and `uv sync --frozen` has been run.
- Do not wrap the server with commands that print non-JSON text to stdout.

## 10. Missing AI Models (`NEEDS_EXTRA` or Missing Weights)

**Symptom**: `transcript_transcribe`, `footage_search(mode="semantic")`, `footage_detect`, or `speech_synthesize` reports `NEEDS_EXTRA` or missing local weights.
**Fix**: Core editing never downloads AI weights automatically. Install the needed extra and fetch weights explicitly:

```bash
uv sync --frozen --extra stt --extra text-ai
uv run vidcraft models fetch
```

Check availability with `ai_status` or `uv run vidcraft models status`. See [Model setup](GPU_SETUP.md).

## 11. Slow Preview or Export Renders

**Symptom**: High-resolution exports or multi-layer VCM scenes take longer than expected.
**Fix**:
- Use `preview(action="frame")` for instant frame inspection and `render_preview` (`crf 30`, `veryfast`) while iterating.
- Keep `render_export` defaults or `preset="veryfast"` for drafts; try `hwaccel="auto"` only if `settings_capabilities` confirms runtime `nvenc`/`qsv` support.
- Avoid unnecessary edits to early clips so the incremental chunk cache reuses unchanged segments.

## 12. Missing Chromium or Build Tools (Code Video / HTML Thumbnails)

**Symptom**: `codevideo` or browser `thumbnail` returns `NEEDS_EXTRA` or `SANDBOX_UNAVAILABLE`.
**Fix**:
- Install browser dependencies: `uv sync --frozen --extra codevideo-render && uv run playwright install chromium`.
- For TypeScript/JSX or Tailwind `.vcm` packages, install Node.js, `esbuild`, and `@tailwindcss/cli`.
- On hosts without Linux `bwrap`, use `VIDCRAFT_BROWSER_ISOLATION=ISOLATION_BEST_EFFORT` for trusted local packages (never bypass `ISOLATION_REQUIRED` for untrusted code).

## 13. Video or Image Import Failure (`MEDIA` / `UNSUPPORTED`)

**Symptom**: `asset_ingest` rejects a file with `MEDIA` (`MEDIA_UNREADABLE`, `NO_MEDIA_STREAMS`, `IMAGE_UNREADABLE`) or `UNSUPPORTED`.
**Fix**:
- Check the file is non-empty (`> 0` bytes) and uses a supported extension (`.mp4`, `.mov`, `.mkv`, `.webm`, `.avi`, `.m4v`, `.mp3`, `.wav`, `.m4a`, `.flac`, `.aac`, `.ogg`, `.opus`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.gif`, `.tif`, `.tiff`, `.ttf`, `.otf`, `.ttc`, `.cube`, `.glb`).
- Verify the file plays or probes locally with `ffprobe -v error -show_streams <file>`. Re-encode corrupted or unsupported containers to H.264/AAC MP4 before ingesting.

## 14. Revision `CONFLICT` or `IDEMPOTENCY_CONFLICT`

**Symptom**: `timeline_patch` returns `CONFLICT` or `IDEMPOTENCY_CONFLICT`.
**Fix**:
- On `CONFLICT`: call `project_open` or `timeline_get` to fetch the latest `revision`, rebase your ops, dry-run again, and commit with the new `base_revision`.
- On `IDEMPOTENCY_CONFLICT`: you reused a `request_id` with different operations. Only reuse a `request_id` when retrying the exact same payload; generate a new `request_id` for any new edit.

## 15. Missing Media (`ASSET_OFFLINE` / `PREFLIGHT`)

**Symptom**: `project_open` lists asset IDs under `missing`, or `render_export` blocks with `PREFLIGHT: MISSING_ASSET` / `ASSET_OFFLINE`.
**Fix**: When files used in `link` mode were moved, place their folder in `VIDCRAFT_ALLOWED_ROOTS` and run `project_maintain(action="relink", project_id=..., search_roots=[...])` or `uv run vidcraft relink <project_id> --root <dir>`. Relink matches by exact SHA-256 hash.

## 16. Invalid `VIDCRAFT_MCP_MODE` or Expired Simple Session

**Symptom**: MCP server exits immediately with `SCHEMA: Invalid MCP mode`, or a Simple Mode tool reports `NOT_FOUND` for `session_id` after idle TTL / restart.
**Fix**:
- Valid MCP modes are `simple` or `full` (`unset` defaults to `full`). Verify `VIDCRAFT_MCP_MODE` in your client config or run `uv run vidcraft mcp --mode simple`. See [MCP Modes](MCP_MODES.md).
- Volatile Simple Mode sessions clear on server restart while project timelines stay safely on disk. Reopen your project with `video_project` (`action="open"`, `project_id=...`) to start a fresh session cleanly.
