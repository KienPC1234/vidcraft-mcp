# Wave 5 skill evaluations (W5-06)

Manual evaluations of the 8 updated skills against the real MCP server and
the new Wave-5 modules. Skills are docs, so there are no automated
workflow tests here — each entry records a task walk-through, the tools
invoked, expected vs actual, and an honest verdict. Where browser execution
was not run in this session, the entry is marked NOT_RUN with a reason and
points at the test file that is the executable proof.

Ledger context: `docs/engineering/WAVE5_TASK_LEDGER.md` (W5-06 NOT_VERIFIED
before this change; W5-01..W5-05 VERIFIED local-Linux unless noted).

## Tool-name verification (all 8 skills)

Every backtick-quoted MCP tool name cited in `skills/*/SKILL.md` was checked
against the registered tools in `src/vidcraft/mcp/server.py` (`@mcp.tool()`).
Check commands (run from the repo root):

```bash
grep -ho '`[a-z_]*`' skills/*/SKILL.md | sort | uniq -c | sort -rn
grep -n "@mcp.tool()" -A 1 src/vidcraft/mcp/server.py | grep "def " | sort
```

Result: every cited MCP tool exists — `project_create`, `project_list`,
`project_open`, `project_maintain`, `codevideo`, `asset_ingest`,
`asset_inspect`, `timeline_get`, `timeline_patch`, `effect_catalog`,
`effect_inspect`, `op_catalog`, `op_inspect`, `timeline_history`,
`job_get`, `job_cancel`, `settings_capabilities`, `render_compile`,
`render_storyboard`, `render_preview`, `render_export`, `media_scan`,
`qa_inspect`, `footage_storyboard`, `footage_inspect`, `footage_detect`,
`transcript_transcribe`. No invented tool names. Verdict: PASS.

Precise column check (Tool-map cells only, so op/param/role/action names in
the Notes column cannot pollute the result):

```bash
grep -h '| `' skills/*/SKILL.md | grep -o '`[a-z_]*`' | tr -d '`' | sort -u \
  | while read t; do grep -q "def $t" src/vidcraft/mcp/server.py \
  && echo "OK: $t" || echo "MISSING: $t"; done
# every MCP tool -> OK; remaining MISSING hits are op names
# (add_vcm_clip, set_layout, ...), action/param names, or role/severity
# words that always appear qualified by their parent tool
# (timeline_patch / codevideo) on the same row — none is presented as a
# standalone MCP tool.
```

Corrections applied during this pass (previously wrong mappings found by
the same check):

- `vidcraft-code-video` claimed trust approval via `project_maintain`.
  Wrong: `project_maintain` actions are
  relink|package|cleanup|health|retarget|export_images|collage|
  transcript_attach|font_attach. Trust is `codevideo action=trust_request`
  (queues only) + CLI `vidcraft codevideo trust <hash>` (approves).
  Fixed in the skill and in `references/vcm-contract.md`.
- `vidcraft-code-video` said `codevideo` uses `stage=validate|build|render`.
  Wrong: the contract field is `action=` with
  validate|describe|library|build|trust_request|trust_status|preview.
  Fixed.

Python API names cited in skills/references were checked by import:

```bash
uv run python -c "from vidcraft.render import browser_thumbnail as b, \
  scene_runtime as s, vcm_frame_fx as f, executor_v2_video as v; \
  print(b.RENDERER_VERSION, s.RENDERER_VERSION, \
        f.RENDERER_VERSION, v.RENDERER_VERSION)"
# vidcraft-browser-thumbnail/1 vidcraft-scene-runtime/1
# vidcraft-frame-fx/1 vidcraft-v2video/1
```

`render_browser_thumbnail`, `CompositionSession`,
`render_composition_frame`, `composition_cache_key`,
`render_frame_effect`, `render_frame_transition`,
`prepare_codevideo_project`, `ROLE_EXECUTORS`, and the
`add_vcm_clip` / `set_vcm_props` / `set_layout` / `motion_add` op names all
resolve. Verdict: PASS.

## Per-skill evaluations

### 1. vidcraft-html-thumbnail — PASS (static) / NOT_RUN (browser)

- Task: walk through "make a 1280x720 thumbnail from footage frame + TSX".
  Tools invoked (dry walk): `footage_storyboard` (frame + hash) →
  `settings_capabilities` (`codevideo.render.configured`) →
  `render.browser_thumbnail.render_browser_thumbnail` (TSX + Tailwind CSS +
  footage PNG → PNG/JPEG/WebP) → `qa_inspect` (decodability).
- Expected: skill names only real tools, states the Pillow/browser split,
  documents footage-slot binding, formats, caps, and NEEDS_EXTRA fallback.
  Actual: matches; `references/browser-thumbnail.md` mirrors the module
  docstring (caps 4096 px / 512 KiB / 20 MiB, JPEG-flattens-alpha, PNG
  byte-identical re-render).
- NOT_RUN: no Chromium render was executed in this eval session (host probe
  was green for the module authors; re-running the 4 browser tests here was
  out of scope for a docs change). Executable proof:
  `tests/test_wave5_thumbnail_browser.py`.

### 2. vidcraft-code-video — PASS (static) / NOT_RUN (browser)

- Task: walk through "multi-scene overlay + hybrid export". Tools: `codevideo`
  `action=validate|build|trust_request`, CLI trust, `timeline_patch`
  (`add_vcm_clip`, `set_vcm_props`, `set_layout`), `render_preview` →
  `qa_inspect` → `render_export`, `job_get` on the worker handle.
- Expected: correct action names, CLI-only trust, flatten timing authority,
  UNSUPPORTED stateful, hybrid limits (no VCM effects/speed, full-plan
  overlays). Actual: matches after the two corrections above;
  `references/{vcm-contract,scene-runtime,frame-fx,hybrid-workflow}.md`
  carry the contracts so the SKILL.md stays focused (68 lines).
- NOT_RUN: browser/scene execution not re-run here. Executable proof:
  `tests/test_wave5_scene_runtime.py` (5 passed),
  `tests/test_wave5_hybrid_export.py` (4 passed).

### 3. vidcraft-motion-design — PASS (static) / NOT_RUN (browser)

- Task: "animate a title across 3 scenes with PiP". Checks: integer-frame
  rule, seek-only clock (no wall-clock timers), motion primitive bounds
  (|rot|<=360, |tx|<=4096), overlap-transition semantics, VCM
  effect/transition UNSUPPORTED, nonzero-start overlay recovery note.
- Expected vs actual: all statements trace to `scene_runtime.py`
  (`_motion_attrs`, `_SEEK_JS`) and the W5-03b `setpts` fix. No invented
  params. PASS static; browser motion frames NOT_RUN here — proof is
  `test_scene_animation_is_frame_driven` in
  `tests/test_wave5_scene_runtime.py`.

### 4. vidcraft-core-editing — PASS (static)

- Task: "create project, ingest, patch with dry-run, revert". All 12 cited
  tools verified in `server.py`; `op_catalog`/`op_inspect` added (they were
  missing while the skill told agents never to guess params — now the lookup
  path exists). VCM-clip limits appended without duplicating the code-video
  references. Fully statically verifiable: PASS. No browser needed.

### 5. vidcraft-project-workflow — PASS (static)

- Task: end-to-end recipe trace for thumbnail set / hybrid ad / explainer /
  social cut. Pipeline tool chain matches server.py order; recipe 3 links to
  the hybrid-workflow reference instead of restating it. NOT_VERIFIED guard
  (rule 5) added so agents do not promise effect/transition roles,
  VCM speed/effects, partial windows, or macOS/GPU paths. PASS static;
  end-to-end renders NOT_RUN here — proof is the per-demo test files in
  `WAVE5_DEMOS.md`.

### 6. vidcraft-quality-review — PASS (static)

- Task: "release gate for a hybrid export". `job_get`/`job_cancel` added
  (were missing while the skill discussed the background worker); hybrid
  assertions (PiP pixels, clean alpha, prop flow, RMS bed) added per the
  hybrid test's pixel proofs. All tools verified. PASS.

### 7. vidcraft-image-editing — PASS (static)

- Task: "non-destructive still adjustment + reference match". `op_catalog`/
  `op_inspect` added for param lookup; frame-fx role guard added (the
  standalone `vcm_frame_fx` backend is not a timeline op). PASS.

### 8. vidcraft-color-audio — PASS (static)

- Task: "grade + duck + loudnorm delivery". v2-audio honesty rule added:
  the v2 slice supports `audio-passthrough` only; `audio-duck` /
  `audio-loudness` are `UNSUPPORTED` there (per `PARITY_V2VIDEO`), so audio
  finishing stays in v1. PASS.

## Deliberately NOT claimed (NOT_VERIFIED list)

- VCM `effect` / `transition` roles — still `UNSUPPORTED` (`ROLE_EXECUTORS`
  maps both to `None`). The standalone `vcm_frame_fx` backend is documented
  as unwired, never advertised.
- Speed (`set_speed` / `set_speed_curve`) and effects on VCM clips —
  blocked at preflight.
- Partial-window overlays, non-`normal` blend modes, media bindings on the
  hybrid v1 path.
- VCM overlay windows starting past frame 0 (proven only from 0; nonzero
  starts proven for plain video overlays after W5-03b).
- VFR-file remap, audio fx in the v2 slice (ledger: PARTIALLY_VERIFIED).
- Windows/macOS CI, GPU paths (no such hosts here).
- No CTR/readability predictions from thumbnails; no "broadcast-ready"
  without numbers.

## Size gate

All 8 SKILL.md files are under 110 lines (limit: 300). Contracts live in
`skills/*/references/*.md`.
