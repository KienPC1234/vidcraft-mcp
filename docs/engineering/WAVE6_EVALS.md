# Wave 6 evals (W6-05): real end-to-end evaluations of all 8 skills

Executable proof: `tests/test_wave6_evals.py` (9 tests green). This doc is
the per-skill narrative + numbers; the test file is the measurable part
(tool-call counting wrapper, recovery assertions, artifact validity).

Method: each eval drives one skill's documented workflow through the real
`vidcraft.mcp.server` functions only (monkeypatched `SETTINGS` /
`TRUST_STORE`, tmp workspaces, real lavfi fixtures, real ffmpeg renders) —
the W6-01 proof pattern (`tests/test_wave6_mcp_proof.py`). No network, no
new deps, no browser (see environment). Intentional failures (CONFLICT,
IDEMPOTENCY_CONFLICT, SCHEMA, UNSUPPORTED, VCM_UNTRUSTED, NEEDS_EXTRA,
DELIVERY_MISMATCH) are asserted as recovery steps inside the tests.

Environment (this run): Linux x86_64, ffmpeg 8.0.1 (libx264/aac/xfade/
tonemap/zscale present; ocio absent), 56-core CPU, NVIDIA GPU present but
unused (all renders CPU ultrafast). Playwright **not installed**, managed
Chromium absent: `settings_capabilities` reports
`codevideo.render.configured = false`. All browser-dependent steps are
therefore NOT_RUN and the skill-prescribed NEEDS_EXTRA fallbacks are
exercised instead. `codevideo.build` toolchain (node + esbuild) *is*
present but no TSX build was needed (plain-HTML packages).

Re-run: `W6_EVAL_VERBOSE=1 uv run pytest tests/test_wave6_evals.py -q`
prints the per-skill tool sequences quoted below.

## Tool-call totals (measured, this run)

| Skill (eval tag) | Calls | Sequence |
|---|---|---|
| core-editing | 20 | project_create → project_list → project_open → asset_ingest → asset_inspect → op_catalog → op_inspect → timeline_patch → timeline_patch → op_inspect → timeline_patch → timeline_patch → timeline_get → timeline_patch → timeline_patch → timeline_patch → timeline_history → timeline_history → timeline_get → asset_inspect |
| html-thumbnail | 8 | project_create → asset_ingest → project_open → asset_inspect → footage_storyboard → footage_inspect → settings_capabilities → qa_inspect |
| code-video | 12 | codevideo ×6 (validate, describe, library, trust_request, trust_status, trust_status) → project_create → timeline_patch → codevideo → asset_ingest → timeline_patch → render_compile → codevideo (preview → NEEDS_EXTRA) |
| motion-design | 20 | project_create → asset_ingest → timeline_patch → timeline_get → op_inspect → effect_catalog → effect_inspect → timeline_patch → timeline_patch → timeline_get → timeline_get → render_compile → render_preview → job_get ×3 → timeline_patch → render_preview → job_get ×2 |
| image-editing | 10 | project_create → asset_ingest → op_inspect → timeline_patch ×3 → project_maintain → timeline_history → asset_inspect → footage_inspect |
| color-audio | 15 | project_create → asset_ingest → timeline_patch → timeline_get → op_catalog → effect_catalog → effect_inspect → timeline_patch ×3 → media_scan → render_compile → render_export → job_get ×2 |
| quality-review | 13 | project_create → asset_ingest → timeline_patch → render_compile → render_preview → job_get ×2 → render_storyboard → qa_inspect → media_scan → project_maintain → job_cancel → job_get |
| project-workflow | 19 | project_create → asset_ingest ×2 → timeline_get → timeline_patch ×2 → timeline_get → timeline_patch → render_compile → render_preview → job_get ×2 → render_storyboard → qa_inspect → render_export → job_get ×2 → timeline_history → project_maintain |

Total: 117 measured MCP calls. `job_get` counts vary run to run (poll
intervals); everything else is deterministic per the test code.

## Per-skill evaluations

### 1. vidcraft-core-editing — PASS

- Task: create → ingest → dry-run → commit, then conflict/idempotency/
  schema recoveries, branch + revert with assets intact.
- Failures encountered (all recovered, asserted): SCHEMA on an unknown
  op (fixed after `op_inspect`); CONFLICT on a stale `base_revision`
  (re-read `timeline_get`, rebased); IDEMPOTENCY_CONFLICT reusing a
  `request_id` with different ops; identical replay returns the original
  revision without a new commit.
- Correctness: revision 1 → 2 → 3 monotonically; revert lands a new
  revision restoring revision-2 state; `asset_inspect` sha256 identical
  before/after revert (footage untouched).
- Output quality: n/a (no media artifact; timeline state only).
- Verdict: PASS. Every tool-map row exercised against the real surface.

### 2. vidcraft-html-thumbnail — PASS (static + Pillow) / NOT_RUN (browser)

- Task: "make a 1280x720 thumbnail from a footage frame": ingest →
  `footage_storyboard` frame + hash → `settings_capabilities` →
  Pillow compose → `qa_inspect`; browser path gated on
  `codevideo.render.configured`.
- Failures: none on the Pillow path. Browser path correctly NOT taken
  (`render=false`); the skill's NEEDS_EXTRA fallback (SKILL.md:46,63) is
  what the eval followed.
- Correctness: storyboard image + strip both resolve; capabilities shape
  carries `codevideo.render.{configured,playwright,chromium}`.
- Output quality: 1280x720 PNG composed twice from the same frame →
  byte-identical (determinism claim SKILL.md:42 verified for the Pillow
  path); `qa_inspect` preflight green.
- Verdict: PASS for the offline path; browser capture
  (`render_browser_thumbnail` TSX/Tailwind/footage-slot binding) NOT_RUN
  — no Chromium in this env. The deterministic-re-render claim for the
  *browser* path is still proven only by the module's own suite.

### 3. vidcraft-code-video — PASS (offline) / NOT_RUN (browser render)

- Task: hybrid overlay flow: `codevideo validate|describe|library` →
  `trust_request` → out-of-band approve → `add_vcm_clip` (+ footage bed)
  → `render_compile` → `preview`.
- Failures encountered (all recovered, asserted): `add_vcm_clip` with an
  unapproved hash fails closed with VCM_UNTRUSTED (dry-run, nothing
  placed); `codevideo preview` without a browser fails NEEDS_EXTRA.
- Correctness: validate sha256 matches `inspect_package`; trust_status
  pending → approved after the CLI-equivalent `TrustStore.approve`;
  approved clip commits (revision 2); `render_compile` green on the
  hybrid timeline (60f V1 + 30f VCM overlay).
- Output quality: no rendered frame (no browser); preflight/compile
  only. Note: `render_compile` on an overlay-*only* timeline (no V1
  bed) returns SCHEMA (`range [0, 0) is invalid for project duration
  0`) — consistent with the skill, whose hybrid recipe always pairs
  footage; recorded here so agents keep the bed.
- Verdict: PASS offline; browser preview + full hybrid export NOT_RUN
  (covered by `test_mcp_vcm_flow_build_trust_preview_place` when
  Chromium exists).

### 4. vidcraft-motion-design — PASS with surface block filed

- Task: two 45f clips, integer-frame `motion_add` (x + opacity),
  12f `transition.crossfade`, compile → preview → frame-count check.
- Failures encountered: non-integer keyframe rejected (SCHEMA,
  recovered); **preview of the transition timeline FAILED with
  DELIVERY_MISMATCH** (`duration_sec` expected 3.0, got 2.6) — the
  worker verifies against the *timeline* duration (90f) while the
  backend correctly consumes the 12f overlap (renders 78f). Recovery
  taken: `set_transition` duration 0 (cut) → preview completes →
  decodable, exactly 90 frames.
- Correctness: timeline keeps 90f with the transition recorded
  (`left_clip_id`/`right_clip_id`/`duration_frames: 12`); overlap math
  confirmed at the render boundary (90 − 12 = 78 attempted, 90 after
  cut). `effect_catalog`/`effect_inspect` gate holds (tested only).
- Output quality: post-cut preview decodable via cv2, nonzero pixels,
  exact frame count.
- Verdict: PASS for keyframes + verification workflow; the skill's
  transition promise (SKILL.md:16,20,34–35) is **blocked by the surface**
  — filed below as finding F1. The VCM-effect/transition UNSUPPORTED
  guards were not tripped (no VCM in this eval).

### 5. vidcraft-image-editing — PASS

- Task: non-destructive still stack (exposure + saturation) with an
  UNSUPPORTED recovery, still export, revert-keeps-asset.
- Failures encountered: unknown image op `clarity` → UNSUPPORTED with
  suggestions (recovered with catalog ops).
- Correctness: dry-run commits nothing; commit bumps to revision 2;
  `timeline_history revert` restores revision 1 while `asset_inspect`
  still lists the source PNG.
- Output quality: `project_maintain export_images` (JPEG) exists,
  nonzero, PIL-verified; `footage_inspect` strip on the source scans.
- Verdict: PASS.

### 6. vidcraft-color-audio — PASS

- Task: grade (`look.saturation` 1.2) + EQ + ducking + single-pass
  loudnorm on an AV timeline → compile → loudness scan → full export.
- Failures encountered: `set_loudness target_lufs: -3.0` rejected
  (recovered to −16.0/−1.0 dBTP single-pass).
- Correctness: revision chain 2 → 3 → 4; `op_catalog` carries the audio
  ops; `effect_catalog(family="look")` exposes only tested looks.
- Output quality: `media_scan` loudness/silence numbers returned;
  `render_export` (crf 30 ultrafast) completed; MP4 decodable, exact
  60-frame count, nonzero pixels. Audio-bed audibility is *not*
  numerically asserted here (no RMS gate in this eval) — the skill's
  "report LUFS/RMS, no broadcast-ready without numbers" rule (SKILL.md
  quality-check) is honored by reporting scan output, not by claiming
  delivery.
- Verdict: PASS.

### 7. vidcraft-quality-review — PASS

- Task: release gate on a 60f timeline: `render_compile` →
  `render_preview` (polled via `job_get`) → `render_storyboard` →
  post-export `qa_inspect scopes=true` → anomaly scan → health →
  `job_cancel` on the finished job.
- Failures encountered: none — including the cancel path, which
  returns `cancelled: false` + "already finished" note (graceful,
  asserted; partials never surface).
- Correctness: compile diagnostics present; preview completes; final
  `job_get` still `completed` after cancel.
- Output quality: preview decodable, exact 60 frames; storyboard JPG
  exists; post-export QA green with scopes measured.
- Verdict: PASS.

### 8. vidcraft-project-workflow — PASS

- Task: social-cut recipe in tool order: ingest footage + logo → V1 bed
  + O1 overlay + caption → `set_layout pip_bottom_right` → compile →
  preview → storyboard → QA → export → `timeline_history list` →
  `project_maintain package`.
- Failures encountered: none.
- Correctness: dry-run then commit with fresh `request_id`; overlay
  clip resolved from `timeline_get` for `set_layout`; revisions 1 → 3.
- Output quality: preview AND export both decodable with exact 90-frame
  counts; storyboard JPG exists; `social_cut.zip` package written
  (portability claim verified on disk).
- Verdict: PASS.

## Findings filed (report only — no skill/src edits per W6-05 rules)

**F1 — transition timelines fail MCP delivery verification (blocks
`vidcraft-motion-design` SKILL.md:16,20,34).**
`queue_render` (`src/vidcraft/mcp/tools/common.py:252`) sets the
post-render gate `duration_sec = p.duration_frames() / fps`, but
`Project.duration_frames` (`src/vidcraft/domain/models.py:162`) sums
clip extents and ignores transition overlap, while the backend consumes
it (90f timeline → 78f render). `qa._delivery_checks`
(`src/vidcraft/render/qa.py:744`) then blocks with DELIVERY_MISMATCH →
RENDER_FAILED. Reproduced deterministically in
`test_eval_04_motion_design`. Any agent following the skill's "animate
→ transition → render_preview → check timing" loop hits this on every
transition render. Fix direction (owner's call): make the expectation
transition-aware (subtract overlap) or teach `duration_frames` about
transitions — not done here.

**F2 — `render_storyboard` cache misses suffixed previews
(observation, not a skill bug).** `render_storyboard_impl`
(`src/vidcraft/mcp/tools/render.py:91`) reuses only the exact file
`renders/preview_r{N}.mp4`, but `queue_render`
(`src/vidcraft/mcp/tools/common.py:139`) appends a `_{tag}` suffix
whenever delivery overrides are non-default — so storyboard-after-
preview with explicit crf/preset queues a *second* (default-profile)
preview instead of building the sheet. Workaround used in evals 7–8:
render the preview with defaults first. Skills promise nothing
contrary; agents should know the cache only hits the default profile.

**F3 — transition record shape differs by verbosity (note for agents).**
`timeline_get summary=true` reports transitions as
`{id, left, right, dur}` (asserted in `tests/test_batch_e.py:184`),
while `summary=false` returns
`{id, left_clip_id, right_clip_id, duration_frames, params}` (asserted
in `test_eval_04_motion_design`). Both are correct; agents reading full
bodies must use the long keys.

## Deliberately NOT_RUN (no Chromium / no weights in this env)

- Browser thumbnail capture + TSX/Tailwind compile (`render=false`).
- `codevideo preview` frame render and full hybrid export render.
- Seek-driven motion frame tests (`window.VidCraft.seek` purity).
- STT/CLIP-backed `transcript_transcribe` / semantic `footage_search`
  (faster-whisper, open-clip, torch all absent per capabilities; the
  skills gate these behind explicit opt-in, which this eval honors by
  not invoking them).
- GPU/ten-bit/NVENC delivery paths; macOS/Windows behavior.

## Size gate

`tests/test_wave6_evals.py` is one file (~950 lines incl. docstrings);
`docs/engineering/WAVE6_EVALS.md` is this file. No changes to
`skills/`, `src/`, or any existing file (verify: `git status` shows
only these two new paths).
