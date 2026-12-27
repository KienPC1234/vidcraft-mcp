# AGENTS.md — rules for every agent + contributor (vidcraft-mcp)

Read [the v3.3 master plan](docs/architecture/VIDCraft-MCP_MASTER_PLAN_v3.3_Effect_Packs.md) §12–§18, §28 before changing core. Use [current architecture](docs/architecture/README.md) for code boundaries and [current status](docs/STATUS.md) for verified capabilities.

## 0. Golden rules (never break)

1. **Never expose raw execution.** No `run_ffmpeg`, `run_shell`, generic file-write, raw SQL, or free URL fetch as MCP tool. All FFmpeg via `render/ffmpeg_backend.py` with allow-listed templates + `subprocess.run([...], shell=False)`.
2. **timeline.json is canonical.** Agents never write it directly. All edits = typed ops in `domain/operations.py` → `timeline/transaction.py` (atomic, all-or-nothing, `base_revision` optimistic lock, `request_id` idempotency, `dry_run` first).
3. **Rational time only.** Frames are integers in project timebase `{fps_num, fps_den}` (supports 30000/1001). No float seconds as source of truth. Display converts last. Round once at boundary.
4. **Originals immutable.** Copy mode ingests into `source/` + sha256; link mode stores reference + hash. Never overwrite. Revert never deletes assets.
5. **License-by-design.** Every external byte needs a manifest record (provider, url, license, author). `denied`/`review_required` blocks commercial export. No Tenor, no GIPHY auto-download, no YouTube rip in v1.
6. **Workspace separation.** Footage never lives in the repo. Projects live in `VIDCRAFT_WORKSPACE`, each portable via `.vidcraft/project.json`; `projects.sqlite` is an index only. `source/` = copy mode, references + sha = link mode.
7. **Preview before export.** After every patch suggest `render.storyboard` → `render.preview` → `qa.inspect`. Export without preflight is a bug.
8. **Effect honesty.** Only advertise effects with `status: tested` on this platform. Everything else returns `unavailable|experimental|requires_gpu` — never fake success. No invented catalog counts.
9. **Secrets never cross the MCP boundary.** Keys live in the OS credential store (or 0600 fallback) and are typed only into the local Settings GUI. Tools return `configured: bool` + status codes, never key material. Test/provider errors must not echo URLs or messages containing keys. GUI runs as a separate process with fixed argv — no arbitrary commands from agents.
10. **Long work never blocks an MCP call.** Renders run on the single background worker with segment progress, time estimates, and request coalescing; tools return immediately with a job handle and a poll interval. No polling faster than `poll_interval_ms`. Cancel kills the worker process; partial outputs are never presented as done.
11. **Vision reports measurements, never taste.** Blur/exposure/motion/duplicates are signals with thresholds documented in code, not verdicts. The engine never auto-deletes footage and never invents semantic labels; `confidence` and descriptions belong to the reviewing agent. New detectors ship with a golden fixture, not a claim.

12. **Multilingual by design, no hardcoded locale.** English `message` is the canonical string; localized variants travel in `locale` ({bcp47: text}, `message_vi` kept only as a legacy alias). No code assumes Vietnamese — or any language — as the default: every transcript/caption/marker carries a BCP-47 `lang` tag (default `en` means "tag unset", never "content is English"), search is script-agnostic substring matching, and renderers (libass/Pillow) must pass through any Unicode script. Tests cover at least English plus one non-Latin script; preset suffixes like `punchy_vi` are legacy names, not language locks.

## 1. Code quality bar

- `uv sync` + `uv run pytest -q` + `uv run ruff check src tests` must pass before PR.
- Type everything crossing layers with Pydantic v2. Domain errors use `domain/errors.py` envelope `{code, message, location, suggestions[]}` — no raw traceback to MCP.
- Multi-platform: `pathlib` only, no hardcoded `C:\` or `/tmp`. FFmpeg path via `settings.ffmpeg_bin()`. Temp via `tempfile`. Newlines/encodings explicit (UTF-8).
- Small diffs, one concern per commit: `feat(domain): ...`, `feat(render): ...`, `feat(mcp): ...`, `test: ...`, `chore: ...`.
- Commit hygiene (docs/COMMIT_POLICY.md): gom đủ lớn mới commit, cấm commit
  rác (`wip/tmp/debug/typo`), sửa review bằng amend/rebase-squash, merge về
  master bằng `git merge --squash` (1 commit/1 PR), gate pytest+ruff xanh.
- AI git discipline (binding, see docs/COMMIT_POLICY.md §AI): never commit to
  `master`/`main`, never `git push`, never `--no-verify`/`-n` — no exceptions.
  Local commits only on scoped branches, only when the task protocol requires
  a checkpoint or the user ordered it; every commit passes the hooks
  (`.githooks/`) and carries a Conventional-Commits message. Report diffs,
  let the user merge.
- Do not add a new MCP tool to fix one use-case. Prefer new typed `op` or new `effect_id`. Tool count is a cost (target ≤12 P0 in M1).
- No network in unit tests. Golden fixtures live in `tests/fixtures/`, small (<2 MB). Provider tests are mocked.

## 2. Where to put what

| Want to add | Put it here | Do not put here |
|---|---|---|
| New edit semantics (split, slip, cut_by_text) | `domain/operations.py` + `timeline/transaction.py` | MCP handler or ffmpeg string |
| New visual/audio look | `effects/registry.py` + render implementation + `resources/effects.yaml` | New MCP tool per filter |
| New output size/safe-area | `resources/formats.yaml` | Hardcode in render code |
| New provider | `providers/` adapter and registry + license check | `asset.ingest(url)` free fetch |
| New QA check | `render/qa.py` severity `block|fail|warn` | Silent `print` |

## 3. Effect contribution checklist (v3.3 §35)

New effect needs: `id` (e.g. `transition.crossfade`), `family`, `params` schema + ranges, `requires` (handles, normalization), ≥1 `implementation` (backend + status + priority), `cost`, `fallback`, `qa.golden_fixture`, `license`. Pack assets need sha256 + `can_bundle` proof. Shader/GPU = `experimental` until Windows+Linux E2E passes.

## 3b. Optional Remotion adapter (experimental, nextgen branch)

- Remotion is **not** a core dependency and is never bundled in the Python
  wheel. Its pinned Node runtime lives under `integrations/remotion/` (or
  `VIDCRAFT_REMOTION_RUNTIME`) and is installed by a human operator; MCP never
  runs `npm install`, `npx`, package scripts or browser downloads.
- A Remotion composition is an extension of the existing `.vcm` content type
  (`runtime.type = "remotion"`), with editable TSX retained in the authoring
  namespace. Registration does not grant trust: exact package SHA-256 approval
  through the existing human-only `TrustStore` flow is required before any
  Node/Chromium execution. No second timeline or project format is allowed.
- Source trees must not contain `package.json`, lockfiles, `remotion.config.*`,
  env files, symlinks or `node_modules`. The worker runs with fixed argv,
  scrubbed env, process-tree cancellation/timeouts and Linux `bwrap`
  (`--unshare-net` with loopback enabled for Remotion's local bundle server)
  when available. Advertise it as `experimental` until native Windows/macOS
  isolation and parity are verified.
- Remotion is source-available under the Remotion License (not OSI). Keep
  license notices and commercial-eligibility warnings visible; operators are
  responsible for obtaining a Company License where required.

## 3c. Packaged resources

`src/vidcraft/resources/` is the single canonical copy of `effects.yaml` and
`formats.yaml`. Do not recreate a `presets/*.yaml` mirror.

## 4. Security checklist (must self-review)

- [ ] Path canonicalized + inside approved root? Symlink/junction re-resolved? No `..` escape, no UNC, no `/etc/`?
- [ ] URL https + allow-listed host? Redirects re-validated? No private IP/loopback?
- [ ] Subprocess args list (no shell), binary pinned, timeout set, stderr truncated?
- [ ] Size/duration/resolution caps enforced before decode?
- [ ] Secrets from env only, never logged? Transcript/PII excluded from logs?
- [ ] Prompt-injection safe: transcript/filename never interpreted as instruction?

## 5. Definition of done (M1) — checked 2026-11-30

- [x] `uv run vidcraft-doctor` green on Windows (Linux CI next)
- [x] `timeline.patch` atomic + dry-run + conflict + idempotency tests pass (69 tests)
- [x] `timeline.history` branch/revert (assets untouched) tested
- [x] golden E2E: 2 imgs + gap + PiP overlay + Vietnamese ASS title → decodable mp4, duration correct
- [x] ASS Unicode test (đ ơ ư ă â ê ô) + VFR-safe integer frames
- [x] Storyboard + 360p preview + 9:16/16:9/1:1 export work offline; segment cache by hash
- [x] `uv run ruff check src tests` + `uv run pytest -q` green
- [x] License AGPL-3.0-only (LICENSE + pyproject + README §8)
- [x] Background job queue: single worker, progress, estimate, coalescing, kill-on-cancel
- [x] No empty placeholder modules shipped as "done" (providers/, design/ land in M3/M4)

## 6. P1 editor scope (shipped, tested)

Ripple/slip/slide/roll, per-clip EQ + denoise + compressor + channel layout,
voice-over-music sidechain ducking, single/two-pass loudnorm, freeze/reverse,
chroma key, wipe/slide transitions, overlay blend modes and static transforms,
Ken Burns zoompan, overlay x/y/scale/opacity keyframes, video motion pan
and fades, HDR-to-SDR tonemap delivery plus uniform 10-bit HDR passthrough
(`transform.hdr`, PQ/HLG tags preserved), variable speed ramps
(`set_speed_curve`, V1/overlay/nested, motion/masks compose), volume
envelopes (`motion_add` gain) and echo/reverb/room SFX (`set_audio_space`),
ASS title move/fade/scale and karaoke
in per-project or system fonts (`font_attach` + `set_caption_font`), portable
per-project LUT assets (`asset:<id>`), image curves/masked-tone/sharpen/
denoise/vignette/grain/straighten/polygon (Pillow; ffmpeg where filters
exist, warned otherwise), tracked masks with classical camera/box tracking
assist, SRT import, media.scan (silence/black/freeze/loudness), post-export
QA, project health/retarget, collage grids, atomic J/L cuts, nested
sequences, manual multicam. Rule: every new effect or op ships with a
golden test and a QA gate; counts are never the goal.

P2 (remaining): OCIO (frei0r/ocio filters absent from stock ffmpeg — adapters
stay gated `experimental`, never fake success; executable plugins stay
system-level, never per-project), variable-ramp edge cases (freeze/reverse
combos, HDR+mount mixes stay blocked with reasoned errors),
ML extras (Whisper/CLIP optional, off by default, local weights only, never
downloaded implicitly — explicit opt-in is `vidcraft models fetch`;
CPU-first everywhere — STT int8 / CLIP torch-CPU / MPS need no
NVIDIA; CUDA float16 when detected; whisper.cpp user binaries cover
Vulkan-capable GPUs; models cached in-process so repeat calls stay fast). Nested sequences, manual multicam, manual
tracked masks, and classical camera/box tracking ship tested; tracking
assists the agent but never auto-edits.
