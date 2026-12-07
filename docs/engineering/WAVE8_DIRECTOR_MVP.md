# Wave 8 Batch B — Video Director MVP (advisory Brief → EDL)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Date: 2026-12-04 · Branch: `feat/wave8-director` · Scope: priority 3+4.

## What landed

A **typed advisory** `edit_plan`/EDL contract plus a genuine brief-to-export
proof. The director-plus increment adds one thin `edit_plan` MCP tool
(`validate` dry-run / `compile` plan+EDL) and bumps the contract pin from 37
to 38 tools; the tool writes nothing (agents still apply through
`timeline_patch`). No changes to the V2 executor, VCM, or benchmarks.

| File | Status |
|---|---|
| `src/vidcraft/domain/edit_plan.py` | NEW (~700 lines): `EditBrief` → `EditPlan` → `EDL` compiler, BCP-47 + script-agnostic helpers |
| `tests/test_wave8_director_contract.py` | NEW: 24 pure unit tests (no ffmpeg/network) |
| `tests/test_wave8_director_e2e.py` | NEW: real brief→export (ffmpeg lavfi fixtures, MCP patch path, encoder, QA) |
| `src/vidcraft/mcp/tools/edit_plan.py` | NEW: thin `edit_plan` tool (validate/compile delegation, no I/O) |
| `src/vidcraft/mcp/server.py`, `mcp/contracts.py` | typed registration + schema |
| `skills/vidcraft-video-director/` | NEW: `SKILL.md` + `agents/openai.yaml` (advisory recipes only) |
| `docs/engineering/WAVE8_DIRECTOR_MVP.md` | NEW: this note |

No edits outside the Batch B file set (`timeline/*`, `domain/operations.py`,
`mcp/server.py`, `mcp/contracts.py`, `render/*`, `app/*` were read-only and
reused via imports).

## Contract shape

```
EditBrief  (goal DATA, fps rational, target frames, aspect, footage handles,
             captions/markers with lang, transition id+frames, duck/loudness refs)
   │ compile_brief (pure: no I/O, clock, randomness, network, LLM)
   ▼
EditPlan   (shots laid sequentially from frame 0, captions/markers with
             lang + lang_set, deterministic plan_id hash)
   │ compile_edl (inside compile_brief)
   ▼
EDL        (step "layout": insert_clip/add_text/add_marker/set_ducking/
             set_loudness — one atomic patch, no clip-id refs;
             transition_pairs + transition_ops(v1_clip_ids) — second patch
             bound from the post-commit timeline_get summary)
```

`EDL.validate_ops(asset_ids?, track_ids?, v1_clip_ids?)` checks every op
against the real `domain/operations.py` `Op` union and returns
`domain/errors.py` payloads (`[]` = valid). `validate_brief` returns
`{"ok": True, ...}` or `{"ok": False, "error": {...}}` — never a traceback.

## Key decisions

1. **Two-phase EDL, not placeholders in ops.** Clip ids are minted by the
   transaction at commit time, so the director cannot name them in advance.
   The layout patch carries no clip-id references; transitions bind from
   the committed V1 order (shot *i* ↔ clip *i*, verified in the E2E test).
   This mirrors how agents actually work (dry-run → commit → read ids).
2. **One thin MCP tool, no timeline writes.** `edit_plan` only delegates
   to the pure `validate_brief`/`compile_brief` functions: `validate`
   returns a dry-run summary, `compile` returns plan+EDL JSON. It never
   imports storage or patch internals; the agent applies the layout ops
   through the existing `timeline_patch` (dry-run first, `base_revision`
   lock, `request_id` idempotency). The deliberate pin bump to 38 tools is
   asserted in `tests/test_wave2_parity.py`.
3. **`lang` defaults to `""` (unset) on brief models**, normalized to
   `("en", lang_set=False)` at compile time. `"en"` therefore means *tag
   unset*, never *content is English*; explicit `"en"` keeps
   `lang_set=True`. No locale is assumed anywhere; matching is
   `casefold` substring (vi/ko/en share one code path).
4. **Prompt-injection discipline:** all free text is DATA — stored
   verbatim into `add_text`/`add_marker` (covered by a test with hostile
   strings), never interpolated into commands. No shell/SQL/URL is built
   from brief content; asset ids must match an ingest-handle pattern
   (never paths).
5. **License-by-design:** `compile_brief(asset_ids=...)` rejects footage
   without manifest records (`NOT_FOUND`); `validate(..., asset_ids)`
   re-checks every `insert_clip`.

## Honesty (what the director does NOT do)

No auto creative judgment, no take scoring, no semantic shot selection,
no quality verdicts, no LLM. It lays out exactly what the brief asks;
meaning stays with the reviewing agent. Transition ids are restricted to
the renderer's tested `transition.*` natives; anything else is a typed
`SCHEMA` error, never a fake success.

## Gates (all green, 2026-12-04)

* `ruff check src tests` on touched files: clean.
* `pytest tests/test_wave8_director_contract.py` (24) + `tests/test_wave8_director_e2e.py` (1): **25 passed**.
* Regression: `test_wave2_parity` (tool-count contract, now 38), `test_wave1_commit`,
  `test_wave1_persist`, `test_catalog_truth`, `test_ass_unicode`,
  `test_golden_m1`: **all passed** (45 + 20 with overlap counted once).

E2E evidence (real encoder, 320×180, 30 fps): authored 120 frames →
108-frame mp4 (12-frame xfade fold recorded by the backend), decodable,
duration ≈ 3.6 s, `transition.crossfade` blend proven by mid-transition
pixel mix, caption burn proven by bottom-band pixel diff vs an
uncaptioned render of the same timeline, `qa_inspect` post-export with
zero blocks. Fixtures: two ffmpeg lavfi `color` PNGs, < 2 MB combined.

## Security self-review (checklist)

* [x] No paths from brief text reach the filesystem (asset-id pattern
      rejects `/`, `..`, separators; ingest allow-roots unchanged).
* [x] No URLs, no SQL, no subprocess built from text (module has zero
      shell/network imports).
* [x] Secrets: none handled (no provider/model code in scope).
* [x] Prompt-injection: hostile strings stored as DATA, asserted verbatim
      in output ops, validated clean.
* [x] Frames are integers; rational timebase carried from the brief;
      single rounding at layout.

## Remaining / next batch

* Optional thin `edit_plan` MCP tool (validate/compile wrapper) — needs a
  deliberate `test_wave2_parity` pin bump; not required for the advisory
  flow to work.
* Multicam/ducking E2E coverage (unit shape tests exist; no music-bus
  footage in the MVP export).
* `set_loudness` two-pass and audio-bed E2E stay future work (silent MVP
  timeline by design).
* Consider `import_srt`-backed caption ingest as a brief source (server
  expands to `add_text`; lang tags would ride the same sidecar).

## Wave 8 Director-plus: thin `edit_plan` tool + brief-from-SRT (2026-12-04)

Branch: `feat/wave8-director-plus` (base `6def503`). Closes the remaining
director gaps with small, exclusive-file diffs — no `render/`, `timeline/`,
or `ci.yml` changes.

| File | Change |
|---|---|
| `src/vidcraft/mcp/tools/edit_plan.py` | NEW thin tool (~80 lines): `edit_plan_impl` with `validate` (dry-run summary) / `compile` (full plan+EDL JSON); never writes, never renders, no LLM/network |
| `src/vidcraft/mcp/contracts.py` | `EditPlanIn` hunk only (`action`, `brief`, `asset_ids`, `track_ids`, `asset_frames`) |
| `src/vidcraft/mcp/server.py` | Registration hunk only (`edit_plan` delegating to `_t_edit_plan`) |
| `src/vidcraft/domain/edit_plan.py` | `brief_from_srt()` helper hunk only (cues or `srt_text` → `BriefCaption[]` in rational frames, per-cue BCP-47) |
| `tests/test_wave2_parity.py` | Pin 37 → 38 + `edit_plan` tool-name hunk only |
| `tests/test_wave8_director_contract.py` | +8 tests: 4 via the real MCP surface (validate-ok, validate-error bad asset, compile-deterministic, unknown action), 1 advisory-honesty (no timeline/storage/network refs), 3 brief-from-SRT (2-cue EN+VI at 30000/1001 → correct tags + frames on the EDL; `srt_text` path; typed rejections) |
| `skills/vidcraft-video-director/*` | Tool map + workflow + honesty rules updated for `edit_plan` / `brief_from_srt` |

Tool count: **37 → 38**. `edit_plan` keeps the one-envelope discipline
(`ok`/`fail`/`fail_code` only, pinned by `test_tool_impls_share_one_envelope_shape`)
and the delegation discipline (single `_t_*` call, pinned by
`test_server_tools_contain_no_tool_logic`). `brief_from_srt` reuses the
patch path's `parse_srt` (one parser, no drift); the EDL lang sidecar is
unchanged (`"en"` + `lang_set=false` still means tag unset).

Gates: `ruff check src tests` clean; `pytest tests/test_wave8_director_contract.py
tests/test_wave8_director_e2e.py tests/test_wave2_parity.py` green (53 passed:
32 contract + 20 parity + 1 e2e brief-to-export).
