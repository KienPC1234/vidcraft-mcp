# Engineering Report: Phase P03 — Simple MCP, Session Management and Agent Orchestration

- **Program**: VIDCraft Creator Experience (Milestone 2 — Ready to Create)
- **Baseline**: `feat/wave13-production` (`164bba5`), working branch `feat/creator-experience-p00`
- **Status**: `DONE` (Linux `x86_64`)

## 1. Architecture & TD-01 Resolution

- **Mode selection (`src/vidcraft/mcp/mode.py`, `src/vidcraft/mcp/server.py`)**:
  - `VIDCRAFT_MCP_MODE=full` (default when unset/empty) preserves all **42** existing MCP tools verbatim.
  - `VIDCRAFT_MCP_MODE=simple` or `--mode simple` (`vidcraft mcp --mode simple`, `python -m vidcraft.mcp.server --mode simple`) builds a curated **10-tool** FastMCP server sharing the exact same resource URIs (`vidcraft://frames/...`, `vidcraft://jobs/...`).
  - Invalid mode strings return a structured `SCHEMA` error and exit with code `2` (zero silent fallback).
- **Technical Debt `TD-01` Resolved (`app -> mcp`)**:
  - Extracted shared application execution logic (`write_frame_artifact`, `preview_action_core`, `inspect_project_qa`, `render_inputs`, `compute_review_token`, `artifact_scopes`, `seq_context`, `load_edit_revision`) into `src/vidcraft/app/execution.py`.
  - Updated `src/vidcraft/app/review_evidence.py` to call `vidcraft.app.execution` directly, eliminating every import of `vidcraft.mcp.*` from `src/vidcraft/app/` (enforced by `test_p03_td01_app_layer_decoupled_from_mcp`).
  - `src/vidcraft/mcp/tools/preview.py` and `render.py` retain existing re-exports for full compatibility.

## 2. Simple Mode Tool Surface (`10` Tools)

1. `video_project`: `create`, `open`, `list`, `inspect`, `close_session` (supports `media_paths` batch ingest on `create` with per-file partial failure isolation).
2. `video_media`: `ingest`, `list`, `inspect` (uses `P00.1` pre-copy validation, paginated compact metadata).
3. `video_edit`: Typed 14-op discriminated union (`SimpleEditOp`: `append`, `insert`, `trim`, `split`, `move`, `remove`, `reorder`, `transition`, `audio_gain`, `track_mute`, `add_title`, `motion`, `speed`, `remove_silence`), `Fraction`-based rational timing, `$prev`/`$N` batch linking, `mode=propose` dry-run + `mode=apply` atomic commit.
4. `video_analyze`: `scan`, `transcribe`, `search`, `footage`, `detect`, `capabilities` (bounded `wait_ms`, no silent model downloads).
5. `video_caption`: `add`, `import_srt`, `from_transcript`, `update`, `export_srt`, `list` (UTF-8 Vietnamese + SRT sidecars; zero guessed timings).
6. `video_preview`: `frame` PNG, `storyboard` sheet, `video` preview with bounded `wait_ms` and artifact URIs.
7. `video_export`: Strict QA preflight, commercial rights provenance check, `mp4`/`audio_only`, profile presets, and post-export file verification.
8. `video_history`: `list`, `inspect`, `undo` (session-ownership & external mutation conflict protected), explicit `revert`.
9. `video_status`: Compact session/project summary, bounded `wait_ms` job status, optional `include_capabilities`.
10. `video_cancel`: Clean cancellation of queued/running background jobs without timeline mutation.

## 3. Session & Proposal Lifecycle (`src/vidcraft/mcp/session.py`)

- **Process-scoped & isolated**: Each `session_id` tracks `project_id`, `last_revision`, bounded asset/clip/job IDs, and TTL-bounded proposals with no global active project shared across clients.
- **Proposal pinning & idempotency**: `proposal_id` binds `(session_id, project_id, base_revision, canonical ops_hash)`; replays with matching `request_id` replay idempotently without duplicate commits, mismatched `request_id`s return `IDEMPOTENCY_CONFLICT`, and stale revisions raise `CONFLICT` with zero silent rebasing.
- **Expiration & restart recovery**: Expired or post-restart volatile sessions return structured `NOT_FOUND` with recovery guidance while `.vidcraft/` timelines and media on disk remain preserved.

## 4. Setup & Primary Skill Integration

- `vidcraft setup` supports `--mcp-mode simple|full` across `opencode`, `codex`, `claude-code`, `cursor`, `vscode`, `claude-desktop`, `generic`.
- Re-running setup without `--mcp-mode` detects (`detect_configured_mcp_mode`) and preserves existing `simple` entries.
- `verify_mcp_stdio` validates mode alignment (`detected_mode` + `video_status` in Simple Mode vs `settings_capabilities` in Full Mode).
- Primary routing skill added at `skills/vidcraft/SKILL.md` with `skills/vidcraft/agents/openai.yaml` and validated by `tests/test_expansion_skills.py`.

## 5. Full vs Simple MCP Benchmark (`bench/bench_creator_simple_mcp.py --samples 3`)

Measured on Linux `7.0.0-48-generic` (`x86_64`), Python `3.14.6`, FFmpeg `8.0.1`, Intel Xeon E5-2690 v4 / RTX 4070 SUPER, `640x360` `30 fps` `1.5s` 2-clip deterministic workload (`/tmp/creator_simple_mcp_bench.json`, medians across 3 samples):

| Metric | Full Mode (`full`) | Simple Mode (`simple`) | Delta / Reduction |
|---|---|---|---|
| Exposed tools | `42` | `10` | `-76.19%` |
| Discovery payload (`compact` JSON) | `57,810 B` | `17,631 B` | `-69.50%` (`<= 20 KB` target met) |
| Discovery payload (`bench` model_dump) | `63,910 B` | `19,886 B` | `-68.88%` (`<= 20 KB` target met) |
| Input schema bytes | `40,456 B` | `16,654 B` | `-58.83%` |
| Description bytes | `12,960 B` | `798 B` | `-93.84%` |
| MCP calls (equivalent 2-clip -> export) | `12` | `6` | `-50.00%` (`>= 40%` & `<= 8` calls met) |
| Job polling calls | `2` | `0` | `-100.0%` |
| Response payload bytes | `9,718 B` | `3,241 B` | `-66.65%` |
| End-to-end workflow time | `9,095.09 ms` | `8,874.05 ms` | `-2.43%` |
| Server startup + initialize | `1,374.90 ms` | `1,465.28 ms` | `+6.57%` (`+90.4 ms` variance) |
| Failure rate | `0.0` | `0.0` | Parity (`0` failures) |

Peak RSS across benchmark process tree: `102.17 MiB` client / `1,108.45 MiB` children.

## 6. Known Limitations

- The 15-scenario workflow suite (`test_p03_15_creator_workflow_evaluations`) evaluates deterministic tool contracts, FFmpeg rendering, and error recovery rather than live LLM natural-language planning accuracy.
- Volatile Simple Mode sessions clear across MCP server restarts (projects/revisions on disk remain intact and reopen via `video_project(action="open")`).
- Linux (`x86_64`) verified; native Windows Wave 13+ CI and macOS remain `UNVERIFIED` until `P11`.
