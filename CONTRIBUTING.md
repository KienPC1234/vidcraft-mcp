# Contributing to VIDCraft-MCP

Thank you for your interest in contributing to VIDCraft-MCP!

## Contributor License Agreement (CLA)

Because VIDCraft-MCP is dual-licensed (`AGPL-3.0-only` + Commercial),
**all contributors must accept our CLA** before any Pull Request can be merged.

By submitting a Pull Request, you agree to the terms in [CLA.md](CLA.md):
you own (or may submit) the code, you grant the maintainer a perpetual,
worldwide, non-exclusive, royalty-free, irrevocable license to re-license it
under both `AGPL-3.0-only` and Commercial Licenses, and your contribution
stays public here under AGPL-3.0.

The CLA Assistant bot enforces this on your first PR.

## Ground rules (from `AGENTS.md`)

- **Atomic timeline is sacred.** New edit semantics go in
  `domain/operations.py` → `timeline/transaction.py` (atomic, `base_revision`
  optimistic lock, `request_id` idempotency, `dry_run` first). Never write
  `timeline.json` directly from handlers.
- **Rational time only.** Frames are integers in `{fps_num, fps_den}`
  (supports `30000/1001`). No float seconds as source of truth.
- **Effect honesty.** Only advertise effects with `status: tested` on your
  platform. Everything else returns
  `unavailable | experimental | requires_gpu` — never fake success.
- **No raw execution.** No new `run_ffmpeg`, shell, file-write, SQL, or free
  URL fetch as MCP tool. FFmpeg goes through `render/ffmpeg_backend.py`.
- **Long work never blocks.** Heavy renders run on the single background
  worker with progress + `poll_interval_ms`. No polling faster than advertised.
- **License-by-design.** Every external byte needs a manifest record
  (provider, URL, license, author). No Tenor/GIPHY auto-download, no YouTube
  rip in v1. Network tests are forbidden; provider tests are mocked.
- **Workspace separation.** Footage never lives in the repo. Golden fixtures
  live in `tests/fixtures/` and stay under 2 MB.
- **Multilingual by design.** English `message` is canonical; localized text
  goes in `locale`. Transcripts/captions carry BCP-47 `lang` tags.
- One concern per commit: `feat(domain): ...`, `feat(render): ...`,
  `feat(mcp): ...`, `test: ...`, `chore: ...`.

## What to add where

| Want to add | Put it here | Do not put here |
|---|---|---|
| New edit semantics (slip, J-cut, mounts) | `domain/operations.py` + `timeline/transaction.py` | MCP handler or ffmpeg string |
| New visual/audio look | `src/vidcraft/effects/registry.py`, `src/vidcraft/render/` and `src/vidcraft/resources/effects.yaml` | New MCP tool per filter |
| New output size / safe area | `src/vidcraft/resources/formats.yaml` | Hardcoded render code |
| New QA check | `render/qa.py` (`block`/`fail`/`warn`) | Silent `print` |
| OS paths, file locks, process flags, or measurements | `platforms/` | Timeline rules or media algorithms |
| Code Video package, manifest, trust and authoring | `codevideo/manifest.py`, `package.py`, `trust.py`, `authoring.py`, `build.py` | Browser session or FFmpeg I/O |
| Code Video capture and frame-input effects | `render/browser_executor.py`, `render/vcm_frame_fx.py` | MCP handler |

New effects need: `id`, `family`, params + ranges, `requires`, backend
implementation + priority, `cost`, `fallback`, `qa.golden_fixture`, license.
Shader/GPU packs stay `experimental` until Windows+Linux E2E passes.

## Checklist before PR

For day-to-day edits, `uv run pytest tests/core` covers the frame clock,
typed timeline ops, compile plans, cache keys, and Code Video contracts.
It runs without FFmpeg or Chromium. Keep pixel and audio assertions in the
integration tests and performance report checks in `tests/benchmarks`.

```bash
uv sync --frozen --extra dev --extra codevideo-render
uv run playwright install chromium
uv run vidcraft-doctor
uv run ruff check src tests
uv run pytest -q
```

CI runs the core checks (`tests/core`, plus lint/types/lockfile on Linux) on
Linux and Windows with Python 3.12. Non-doc PRs and pushes to `master` run the
full regression suite in four duration-balanced Linux shards on Python 3.11
with managed Chromium; `tests/core` is excluded from the shard assignment to
avoid repeating every core test, and integration shard 0 runs a short
`tests/core` parity step on Python 3.11 (both Linux and Windows on manual
dispatch). Docs/skills-only changes run lightweight documentation/skill checks
(including release/RFC documentation contracts) instead of the full matrix,
while `ci-ok` always reports the aggregate status. Manual CI dispatch runs the
full matrix on Linux and Windows.

Useful focused commands:

```bash
uv run pytest tests/core -q                            # fast core checks
uv run pytest tests/test_expansion_skills.py -q        # docs/skills contracts
uv run pytest tests/test_wave9_providers.py tests/test_wave10_keyless_providers.py -q
uv run pytest tests/test_wave13_incremental_render.py tests/test_wave12_hybrid_compositing.py -q
uv run pytest tests/test_browser_executor.py -q
VIDCRAFT_REMOTION_E2E=1 uv run pytest tests/test_remotion_timeline_e2e.py -q
```

To preview shard assignment without running tests:
`uv run python .github/scripts/test_shard.py 0 4 --dry-run`.
To refresh `.github/test-timings.json` from a full run with JUnit XML:
`uv run pytest -q --junitxml=junit.xml`, then
`uv run python .github/scripts/collect_test_timings.py --platform linux --input junit.xml --output .github/test-timings.json`
(use `--platform windows` from a Windows run; missing platform data falls back
to the other platform/default weights).

- [ ] CLA signed via bot
- [ ] Golden test + QA gate for every new effect or op
- [ ] Current guide, skill references and status updated for changed contracts. [Documentation ownership](docs/README.md#ownership-and-evidence)
- [ ] No secrets, URLs with keys, transcripts, or PII in logs or fixtures
- [ ] `uv lock --check` clean if dependencies changed

Good first issues are labeled `good first issue` (TikTok/Shorts presets,
`.cube` samples, `vidcraft-doctor` macOS polish, docs). Ask in the issue
before large refactors.
