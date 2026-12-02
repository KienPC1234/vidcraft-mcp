# EXPANSION task ledger — durable progress (Wave 0, EXP-01)

Base SHA: `206991a7295e717ec3d99ea46f474de48b7f7e9d` (master, clean).
Execution mode: single orchestrator, sequential tasks (no concurrent coding
agents spawned — environment favors verifiable sequential integration; see
mission §2 fallback). Independent review is recorded per task below.

| ID | Status | Owner | Owned files | Completion evidence |
|---|---|---|---|---|
| EXP-01 | DONE | lead | `docs/engineering/EXPANSION_*.md` | matrix + roadmap + this ledger |
| EXP-02/03/04 | DONE | lead | `src/vidcraft/render/thumbnail.py` (new), read-only `render/frames.py`, `render/image_dsp.py` | `test_expansion_thumbnail.py` 8 passed: deterministic PNG, VI glyphs, safe-area warn, footage cover/fit, JPEG/WEBP |
| EXP-05 | DONE | lead | `src/vidcraft/render/design_tokens.py` (new) | `test_expansion_design_tokens.py` 7 passed: presets + safe box + stack resolution |
| EXP-06 | DONE | lead | `src/vidcraft/render/thumbnails/` (new pkg) | `test_expansion_templates.py` 4 passed: 7 templates render 1280, variants deep-copy safe |
| EXP-07 | DONE | lead | `src/vidcraft/render/executor_v2.py` (new) | `test_expansion_executor_v2.py` 8 passed: pixel-math blend, UNSUPPORTED honest for transition/audio/mux, still determinism |
| EXP-08 | DONE | lead | `render/executor_v2.py` (extended) | color_correct/adjustment/effect/transition/MODES in `test_expansion_ports_fx.py`; cut never faked |
| EXP-09/10/11 | DONE | lead | `codevideo/composition.py`, `codevideo/components.py` (new) | `test_expansion_composition.py` 9 passed: flatten/nesting/cycle/stateful/components |
| EXP-12/13/14/15 | DONE | lead | `render/frame_ports.py`, `code_effects.py`, `compositing.py` (new) | `test_expansion_ports_fx.py` 14 passed: contracts, pixel math, fx/tx registry |
| EXP-16 | DONE | lead | `domain/image_edits.py`, `render/image_dsp.py`, `render/ffmpeg_backend.py` (+3 verbs) | `test_expansion_image16.py` 6 passed: validation + Pillow + ffmpeg graph |
| EXP-17 | DONE | lead | `SetLayout` op + `render/layouts.py` (new) | `test_expansion_layout17.py` 7 passed: op math, atomicity, CPU grids, v1 coupling |
| EXP-18 | DONE | lead | `skills/` (new tree) | `test_expansion_skills.py` 5 passed: 8 SKILL.md + openai.yaml, tool refs validated vs `mcp/server.py` |
| EXP-19 | DONE | lead | `tests/test_expansion_demo_thumbnail.py` | 3 PNG variants + editable specs + validation report; re-render byte-identical |
| EXP-20 | DONE | lead | `tests/test_expansion_demo_hybrid.py` | real mp4 (mp4v) via cv2: exact frame count/size, decodable |
| EXP-21 | DONE | lead | `bench/bench_expansion.py` | `test_expansion_bench.py`: schema + sanity bounds |
| EXP-22 | DONE | lead | `docs/engineering/EXPANSION_RELEASE.md`, README section | this doc + full gates |

## Baseline evidence (this host, 2026-12-03 UTC)

- `git status --short` → clean; HEAD `206991a`.
- `uv run ruff check src tests` → All checks passed.
- `uv run mypy src` → Success, no issues in 119 source files.
- `uv run pytest -q` → exit 0 (926 collected, skips are optional-dep guards).
- `uv run vidcraft-doctor` → GREEN (`codevideo render=no`: no Playwright here).
- Public MCP surface: 36 `@mcp.tool` handlers in `mcp/server.py` (unchanged).

## Review log

- EXP-01 self-review: matrix entries cite file-level evidence; no new public
  contract; docs-only, no test gate required. Accepted by lead.
- EXP-02/03/04 review (lead, cross-read of diff): during testing found and
  fixed a real compositing-order bug (outline ring buried gradient fill);
  regression covered by `test_vietnamese_headline_renders`. No existing file
  touched. Accepted.
- EXP-05 review: tokens reuse `formats.yaml` safe-area semantics; no locale
  default (BCP-47 `lang` carried, never interpreted). Accepted.
- EXP-07 review: unsupported kinds raise `UNSUPPORTED` with hints; time
  collapse emitted as warning; V1 remains delivery path (documented).
  Accepted.
- EXP-18 review: every backticked tool in skill tables validated against
  `mcp/server.py` handlers by test; `effect`/`transition` honestly marked
  unimplemented. Accepted.
- EXP-19 review: variants are byte-deterministic re-renders, not mocks.
  Accepted.
