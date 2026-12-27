# Milestone 1 Acceptance Report — Ready to Try (`P00`, `P00.1`, `P01`, `P02`)

- **Branch**: `feat/creator-experience-p00` (clean fast-forward from `feat/wave13-production` `164bba5` / `master` `a4fd26c`)
- **Host verified**: Linux `7.0.0-48-generic` (`x86_64`), Intel Xeon E5-2690 v4 (28 logical / 14 physical cores, 30.7 GB RAM), NVIDIA RTX 4070 SUPER (12282 MiB), Python `3.14.6`, FFmpeg `8.0.1` (`libass=True`), `opencode v2.4.6`, `codex-cli 0.177.3`
- **Verdict**: `PASS_WITH_LIMITATIONS`

---

## 1. Phase Verification Summary

| Phase | Scope | Verification Evidence | Verdict |
|---|---|---|---|
| `P00` | Roadmap, feature inventory, baseline audit, fixtures, MCP benchmark (`42` tools) | `tests/test_creator_p00_baseline.py`, `bench/bench_creator_baseline.py`, `docs/engineering/CREATOR_BASELINE_AUDIT.md` | `DONE` |
| `P00.1` | Pre-copy ingest validation, MCP descriptions (`42/42`), YAML preset parity, TD register | `tests/test_p00_1_stabilization.py`, `src/vidcraft/app/assets.py`, `src/vidcraft/media/probe.py`, `src/vidcraft/render/qa.py` | `DONE` |
| `P01` | Product-first `README.md`, 18s offline demo (`+ --smoke`), 5 showcases, 20 bilingual prompts, creator/dev/troubleshooting docs | `tests/test_p01_presentation_and_demo.py`, `tests/test_expansion_skills.py`, `assets/showcase/demo_contact_sheet.jpg`, `docs/SHOWCASE.md` | `DONE` |
| `P02` | Unified diagnostics (`TD-03`), `vidcraft setup` (`Basic`/`Creator`/`Studio`/`Custom`), `--dry-run`/`--json`/`--repair`, MCP client merge + `.bak` backup (`opencode`, `codex`, `claude-code`, `cursor`, `vscode`, `claude-desktop`, `generic`), stdio `--verify`, first-run demo, wheel packaging smoke | `tests/test_p02_setup.py`, `tests/test_settings.py`, `tests/test_wave13_mcp_clients.py`, `bench/bench_creator_setup.py`, isolated wheel run from `/tmp`, `docs/INSTALLATION.md` | `DONE` |

---

## 2. End-to-End Creator Journey Walkthrough (`Install -> First Video -> Reopen -> Edit`)

| Step | Action | Result on This Baseline |
|---|---|---|
| 1 | Clone checkout & `uv sync --frozen` | Works cleanly offline with locked 152 packages |
| 2 | Run `uv run vidcraft setup --profile basic --dry-run` | Zero disk mutation; detects FFmpeg/FFprobe/`libass`/hardware/RAM/workspace and renders MCP snippet |
| 3 | Run `uv run vidcraft setup --profile creator --non-interactive` | Recommends CPU/CUDA Whisper preset from verified host hardware without auto-downloading weights |
| 4 | Run `uv run vidcraft setup --profile basic --non-interactive --workspace <dir> --client opencode --apply-client --verify --demo` | Creates workspace cleanly, atomically writes `opencode.json` (`mcp.servers.vidcraft`) with `.bak` backup, passes live MCP stdio `initialize` -> `tools/list` (`42` tools) -> `settings_capabilities`, renders 18s vertical `1080x1920` stereo MP4 + 6-frame contact sheet |
| 5 | Inspect `vidcraft demo` MP4 via `ffprobe` & `post_export` QA | Video + stereo audio verified, zero clipping (`< 0.98`), `post_export` green |
| 6 | Reopen generated demo project and edit opening title via `timeline_patch` (`dry_run=true` then commit) | Reopens cleanly (`missing == []`), increments `revision` monotonically, preserves source assets |
| 7 | Corrupt `config.toml` / malformed client JSON recovery (`vidcraft setup --repair`) | Read-only diagnosis identifies invalid TOML/missing workspace without deleting data; `--repair --yes` restores valid `.bak` backup |

---

## 3. Measured Benchmarks (`bench/bench_creator_setup.py`, `3` samples)

| Metric | Median (`ms`) | Range (`ms`) |
|---|---|---|
| `vidcraft doctor --json` | `2012.63` | `1911.51 - 2128.12` |
| `diagnostics.inspect_environment` | `1668.17` | `1648.53 - 1680.78` |
| `setup.plan_setup` (`basic`) | `1587.02` | `1579.66 - 1631.26` |
| `setup.plan_setup` (`creator`) | `1639.20` | `1630.99 - 1645.63` |
| `setup.apply_setup` (`basic` apply) | `4.52` | `4.29 - 5.98` |
| Repeated idempotent setup roundtrip | `1631.71` | `1587.57 - 1668.91` |
| MCP config gen + safe merge | `1.28` | `1.26 - 1.32` |
| Live MCP stdio handshake (`initialize` + `tools/list` + `settings_capabilities`) | `3475.60` | `3412.81 - 3481.24` |
| Time to first video (`basic` setup + 18s 1080x1920 demo) | `32246.62` | `1 sample` (`32.25s`) |

UX reduction: manual commands reduced from `3` (`uv sync` + `vidcraft-doctor` + manual config edit + `vidcraft demo`) to `1` (`vidcraft setup --demo` / `--apply-client --verify`); manual JSON/TOML edits reduced from `1` to `0` for supported client targets.

No performance regression on core MCP operations (`bench/bench_creator_baseline.py --quick` after P02 changes: `42` tools, `0.0` failure rate, `server_startup_ms=1180.3`, `frame_preview_warm_ms=12.95`, `render_export_warm_ms=81.25`).

---

## 4. Platform Coverage and Known Limitations (Honest Scope)

| Surface | Status | Boundary / Next Owner |
|---|---|---|
| Linux (`x86_64`) | `VERIFIED` | Full `setup`, `doctor`, stdio `--verify`, wheel isolated run from `/tmp`, `opencode v2.4.6` & `codex-cli 0.177.3` parity |
| Windows (`win32`) | `PARTIAL` / `UNVERIFIED` (Win13+) | `%APPDATA%` paths, `GlobalMemoryStatusEx`, `replace_with_retry`, and `WindowsJobObject` unit-tested / Wave 12 CI checked; native Windows Wave 13+ CI and interactive `vidcraft setup` remain unverified (`P11`) |
| macOS | `UNVERIFIED` | Config/font directories follow standard Apple paths in code; native macOS execution not verified (`P11`) |
| External GUI apps (Claude Desktop, Cursor, VS Code) | `FORMAT_ADAPTER_VERIFIED` | Exact JSON/JSONC schemas and safe merge/backup tested in `tmp_path`; live desktop Electron UI connection not automated |
| Packaging (`uv build` wheel) | `VERIFIED_LOCAL` | Built cleanly and verified from `/tmp` with `vidcraft setup --dry-run --json`; not published to PyPI (`P11`) |
| Tool surface complexity | `KNOWN_LIMITATION` | `42` tools remain exposed by default (`P03` will introduce 7-10 tool Simple Mode) |

Because native Windows Wave 13+ CI, macOS runtime verification, and human Vietnamese speech listening evaluation require external hardware/evals beyond this local Linux environment, Milestone 1 is accepted as **`PASS_WITH_LIMITATIONS`** with clean readiness to proceed to **Phase `P03` (Simple MCP and Agent Orchestration)**.
