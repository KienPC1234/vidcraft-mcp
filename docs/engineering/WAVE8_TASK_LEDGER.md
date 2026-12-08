# WAVE 8 task ledger — VCM hybrid incremental + benchmarks + release (Batch D)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

> Scope: this batch owns ONLY `render/codevideo_render.py`,
> `render/videoslot.py`, `render/compositing.py` (VCM incremental, no
> renderer duplication), `bench/bench_*.py` + `tests/test_wave8_bench*.py`
> + `tests/test_wave8_vcm*.py` (new), `docs/engineering/WAVE8_*.md`,
> `docs/STATUS.md` (header hunk only). `docs/engineering/WAVE7_*` are
> read-only history. `.github/workflows/ci.yml` is READ-ONLY.

Base: `3012994` (Wave 7 closeout, Linux-only CI window).
Branch: `feat/wave8-vcm-bench` in worktree `/tmp/opencode/wt-wave8-vcmbench`.
Never commit to master, never push/merge (AGENTS.md + docs/COMMIT_POLICY.md).

## Task board

| ID | Task | Pri | Status | Evidence |
|---|---|---|---|---|
| W8-01 | VCM hybrid incremental: ONE additional honest neighbor case | P0 | VERIFIED | static placement (mode/x/y/scale/flip) baked host-side; `test_wave8_vcm_static.py` 31 tests: 21 units/gates + 7 v1-geometry cross-checks (ffmpeg-only) + 2 real-Chromium E2E + 1 cache |
| W8-02 | Typed refusals for everything else (no silent fake) | P0 | VERIFIED | rotation/deinterlace/tonemap/expression-pan/unknown-key/zoom-range + effects/masks/motion/speed + shared-clip/multi-match + audible + short-handles; each names the feature |
| W8-03 | Reuse existing compositor/pipeline (no second renderer) | P0 | VERIFIED | change is confined to `codevideo_render.py` (+200 lines); `videoslot.py`/`compositing.py` untouched; H1/H2/H3 pipeline + cache namespaces unchanged |
| W8-04 | Real Chromium E2E proof + production v1 export pixels/duration | P0 | VERIFIED | `test_static_sides_end_to_end` (managed Chromium 1255 + bwrap): flip+zoom sides → endpoints, v1 export 50–51 frames, duration 50/30 ±0.12, mid-frame == module output |
| W8-05 | Pillow path tested when Chromium missing | P1 | VERIFIED | v1-geometry cross-checks run on ffmpeg only (no browser); validator/baker units run everywhere; browser legs carry an honest `needs_browser` skip |
| W8-06 | Reproducible 1080p benchmark script (lavfi → storyboard+preview+export) | P0 | VERIFIED | `bench/bench_1080p.py`: 1920x1080 software-x264, MCP knobs (preview crf30/veryfast, export crf18/medium), JSON report under `/tmp` |
| W8-07 | Small-subset pytest proving reproducibility without CI minutes | P0 | VERIFIED | `test_wave8_bench_1080p.py`: 320x180/10fps/1s twice → same dims/duration/frames; exact fold (9 frames incl. native xfade); schema + decodability asserts |
| W8-08 | Document hardware + commands, no GPU/4K claims | P1 | VERIFIED | report carries ffmpeg version, CPU model/count, platform, exact lavfi commands, step timings, RSS+source |
| W8-09 | `ruff check src tests` green | P0 | VERIFIED | (release-checks section below) |
| W8-10 | Targeted pytest green, no weakening/skipping of failing tests | P0 | VERIFIED | new suites + `test_wave7_vcm_neighbor.py` + `test_expansion_bench.py`; zero edits to existing tests |
| W8-11 | `uv build` wheel smoke + `vidcraft-doctor` green | P1 | VERIFIED | (release-checks section below) |
| W8-12 | Linux-only CI still documented; Windows restoration plan recorded | P1 | VERIFIED | `.github/workflows/ci.yml` untouched (read-only); limitation + `windows-latest` restoration recorded in STATUS + gates + matrix |

## Decisions (with reasons)

- **Picked case: styled sides with static placement.** Of the three
  candidates, disjoint multi-overlap folds already compose in Wave 7
  (`test_two_disjoint_folds_compose`), and shared-clip chaining would
  need output-chaining across markers (new machinery, not incremental).
  Static placement is the smallest honest increment: one Pillow baker
  (~90 lines) + validators, reusing the existing H3 decode/cache/surgery
  path; no change to `videoslot.py`/`compositing.py`, no new renderer.
- **Cover-based geometry (v1 fill/fit), not stretch.** Plain sides keep
  the historical stretch-to-canvas decode byte-for-byte; styled sides use
  the v1 fill/fit geometry (aspect-preserving cover + pan, or fit + pad,
  then zoom re-center, flip last). Every allowed key is proven against
  production v1 within tolerance, per key.
- **Style is part of the cache identity** (`:style:<sha16>` appended to
  the neighbor tag only when a side is styled): plain-side entries keep
  their exact keys (no mass invalidation); a trim that keeps assets and
  windows but changes styling re-renders.
- **Trimmed sides keep their styling in v1.** After the fold, L'/R' still
  carry the clip transform and v1 renders them styled; the H3 input baked
  the same style. The E2E asserts this consistency (export frame 0 shows
  the flipped side, not the raw footage).
- **Bench bug found and fixed in-batch:** the first draft used
  `Transition(id="x")`, which is not in `NATIVE_XFADE`, so v1 rendered a
  hard cut and the bench measured no fold. Fixed to
  `transition.crossfade`; the pytest now asserts the exact folded frame
  count (9, not just duration ±0.15).

## Release checks (this host: Linux 7.0.0-43-generic x86_64,
Intel Xeon Gold 5120T @ 2.20GHz x56, ffmpeg 8.0.1-3ubuntu2,
Playwright 1.65.2 + managed Chromium 1255, bwrap uid 994)

- `uv run ruff check src tests` → `All checks passed!`
- `uv run pytest tests/test_wave8_vcm_static.py
  tests/test_wave8_bench_1080p.py tests/test_wave7_vcm_neighbor.py
  tests/test_expansion_bench.py -q` → **47 passed** (31 static-placement
  + 1 bench-reproducibility + 14 Wave-7 neighbor + 1 expansion bench)
- `uv build` → sdist + wheel built; wheel smoke (`packaged_yaml` for
  formats/effects + `create_project` smoke) → ok
- `uv run vidcraft-doctor` → GREEN (`codevideo: render=yes`,
  `os sandbox: bwrap`, ffmpeg/ffprobe libass OK)
- `.github/workflows/ci.yml` → `git diff` EMPTY (read-only respected);
  Linux-only matrix with Windows steps preserved; restoration = add
  `windows-latest` back to `os` before public beta

## Benchmark numbers (full 1080p run, `/tmp/vidcraft-bench-1080p-full.json`)

- Fixtures: lavfi `testsrc2` + `smptebars`, 1920x1080p30, 5.0 s (150 f),
  native `transition.crossfade` 15 f; work dir
  `/tmp/vidcraft-bench-1080p-20261204-090424/` (17 MB, kept for audit)
- Steps (wall): lavfi_generate 1.085 s, preview 4.621 s (crf 30 /
  veryfast, cold segment cache), storyboard 0.634 s,
  export 1.625 s (crf 18 / medium, reuses shared segment cache)
- Outputs: preview 535,110 B, export 2,279,570 B, sheet 579,957 B;
  1920x1080, 30/1, h264/yuv420p, silent, decodable, **135 frames /
  4.5 s == expected exact** (fold proven, not assumed)
- Peak RSS 261.8 MB (`resource`); no GPU/4K numbers quoted anywhere

## Remaining blockers / next batch

- Shared-clip overlaps (a side shared with a second, unconsumed or
  consumed transition) still refuse with typed reasons — needs
  output-chaining design, explicitly NOT in this batch.
- Multi-overlap-per-marker (one marker matching 2 transitions) stays
  ambiguous → refuse (honest: unrepresentable window).
- Rotation/deinterlace/tonemap/expression-pan sides stay v1 (bake first).
- Full 1080p run is manual (`python bench/bench_1080p.py --seconds 5`);
  CI runs only the small subset.
- No Windows/macOS execution in this batch (code paths exist; CI file
  untouched by design).

## W8-plus (Wave 8 Batch VCM-plus, 2026-12-04)

Scope: Option A first (sequential multi-fold markers with styled sides on
BOTH folds). Base `26d61be`, branch `feat/wave8-vcm-plus`, worktree
`/tmp/opencode/wt-wave8-vcmplus`. Exclusive files only:
`tests/test_wave8_vcm_plus.py` (new) + the three `WAVE8_*.md` docs below.
No change to `src/` (zero-line production hunk), no compositor
duplication, no `ir_v2`/lowering/executor/`plan_to_slice`/mcp/`edit_plan`/
`ci.yml` touch.

| ID | Task | Pri | Status | Evidence |
|---|---|---|---|---|
| W8P-01 | Option A: two disjoint folds, styled sides on both, one E2E | P0 | VERIFIED | `test_wave8_vcm_plus.py`: prepare asserts `rendered == 2`, 2 distinct cache keys, ids `L1/m1~xfade/R1/L2/m2~xfade/R2`, end == 130, m2 window (90, 10); E2E asserts both blends (flip-h / zoom-2x / flip-v / fit-bars) + v1 export 130–131 frames, duration 130/30 ±0.12, per-fold mid-frame == module output |
| W8P-02 | Option B fallback check (shared-clip overlap) | P0 | REFUSED (by design) | `test_shared_side_handles_exhausted_refuses`: R1 shared between x1 and x2; after fold 1 trims R1 to exactly the overlap width, fold 2 raises typed `UNSUPPORTED` naming the overlap (no output-chaining, no second renderer) |
| W8P-03 | `ruff check src tests` + targeted pytest green, no existing test touched | P0 | VERIFIED | (release-checks below) |

## Decisions (W8-plus, with reasons)

- **Option A shipped with zero production lines.** The Wave 7 sequential
  surgery (`project=prepared` live resolution) already generalizes to
  styled sides: placements and the `:style:` cache tag are computed per
  fold from the live timeline, so no `codevideo_render.py` change was
  needed. The increment is tests-only — the smallest honest step.
- **Option B stays refused.** A shared side whose handles the first fold
  exhausts leaves the second fold no window to decode; fixing it needs
  output-chaining across markers (second renderer machinery), explicitly
  out of scope. The refusal test pins the typed `UNSUPPORTED` so a future
  batch can flip it to VERIFIED without guessing the contract.
- **Per-fold H3 assets keep their own identity.** `report["assets"]` order
  is render order (m1 then m2); the E2E reads each fold's frames from its
  own asset, so the blend asserts cannot pass against the wrong fold.

## Release checks (W8-plus, same host as Batch D)

- `uv run --frozen ruff check src tests` → `All checks passed!`
- `uv run --frozen pytest tests/test_wave8_vcm_static.py
  tests/test_wave7_vcm_neighbor.py tests/test_wave8_vcm_plus.py` →
  **48 passed** (31 static + 14 neighbor + 3 plus), zero skips on this
  host (managed Chromium 1255 + bwrap, ffmpeg present)
- `git status` → only `tests/test_wave8_vcm_plus.py` + the three
  `WAVE8_*.md` docs; `src/` untouched (`git diff --stat src/` empty)

---

# WAVE 8 Batch A + integration checkpoint (2026-12-04)

Base: `14af989` (master, GTCRN speed curves). Local branches:
`feat/wave8-streaming` (`f25f7cc`) and `feat/wave8-consolidated`
(`76b811f`, squash of `feat/wave8-integrate` `c20c9f7` + merge of
streaming). Merged to `master` as squash commit `c0678a2` and pushed to
`origin/master` on explicit user authorization (2026-12-04). Every row
below ran on this Linux host; Windows/macOS remain NOT_VERIFIED.

## Task board

| ID | Task | Status | Evidence |
|---|---|---|---|
| W8-01 | Streaming RenderIR v2 video (bounded frame memory, backpressure, cancel, atomic publish) | VERIFIED | `executor_v2_video.render_slice` writes one composed frame at a time to encoder stdin; no whole-timeline list and no 2 GiB length cap (per-frame 512 MiB canvas cap only). Cleanup now covers compose/encode/mux failures: a private work dir per render, late-cancel removal tested at frame 20, and a 50 ms-sliced write wait so a stalled encoder can be cancelled/killed. `tests/test_wave8_streaming.py`: live-frame spy ≤2, 5 s vs 30 s RSS growth <160 MiB, late cancel leaves no `silent-*`, dying encoder raises and publishes nothing, 30 s 1080p opt-in test. Bench numbers in `WAVE8_BENCHMARKS.md` |
| W8-02 | Persistent source decoder | VERIFIED | `SourceDecoder`: one capture per source, sequential `read` (no seek), `grab` for ≤12-frame gaps, explicit seek for random/reverse, LRU frame cache + explicit eviction, pooled by path+mtime+ctime+size (max 4). `tests/test_wave8_decode.py`: one capture for 5 calls, zero seeks on 20 sequential reads, shuffled+reverse pixels equal sequential decode, cache/eviction, MEDIA/SCHEMA/NOT_FOUND preserved, file change reopens |
| W8-03 | Real VFR PTS tables (scan + cache + frame selection, production bridge) | VERIFIED | `media/pts.py`: ffprobe `-show_frames` with integer ticks × rational time_base, `start_time` in SECONDS converted exactly, duplicate timestamps KEPT so table indices equal decoded frame indices (last duplicate selected), non-monotonic input sorted, missing PTS refused, 1M-frame cap, source-change-during-scan guard, content+ffprobe-version keyed JSON cache (atomic, corrupt=miss). `read_vfr` uses a frame-index seek verified against the exact PTS with a full sequential fallback (`CAP_PROP_POS_MSEC` was proven unreliable); speed ≠1 refused. The production `plan_to_slice` bridge now probes `vfr_suspect` and attaches a cached table automatically. `tests/test_wave8_vfr.py`: 12 tests incl. a real irregular-colour fixture, seconds-based start_time, duplicate index mapping, no-fallback seek, and a plan→slice→mp4 colour-mapped render |
| W8-04 | Crossfade frame-by-frame correctness | VERIFIED | V1 `offset=0` fix (integrated `e554597`) pinned by `test_wave8_correctness`; v2 progress corrected to `k/d` (was `(k+1)/(d+1)`); `tests/test_wave8_xfade.py` asserts first/interior/last overlap frames on real V1 and v2 renders, chained `A>B>C` folds (70–71 frames, both interiors blend), short-middle refused with `SCHEMA` before render |
| W8-05 | Cache correctness / mutation tests | PARTIALLY_VERIFIED | v2: source+audio identity now SHA-256 content (in-place edit with restored mtime misses), canvas + frame-scaled duration validated on hit, unique work/staging + atomic publish, concurrent same-key test checks pixels. V1: source content SHA-256 (hashed once per path per render) + `pix_fmt` + `SEG_RENDER_VERSION` in the segment key; decodable-but-wrong duration/canvas rejected with frame-scale tolerance (gaps included). Preview sidecar reuse probes media decodability. `tests/test_wave8_cache.py` 8 tests. Still open: `CacheStore.get` payload verification, manifest `manifest_key` omission, H1/H3 rate stamps, loudness-bed key, scene-frame integrity, embeddings options |
| W8-06 | GTCRN long-audio scalability | PARTIALLY_VERIFIED | `enhance`/`enhance_stereo` process STFT frames in blocks (default 2048) with carried model state and blockwise overlap-add; bit-exact vs the full-frame reference for blocks 1..2048 on non-aligned input; cache hits validated with `soundfile` (header-valid data truncation, wrong rate/channels and wrong duration = miss); unique staging tmp. Bench RTF 0.57–0.61 at 10/60/300 s. Blocker to full VERIFIED: padded/output/norm arrays and the decoded clip window are O(window); a piped decode→model→encode path is next |
| W8-07 | Audio cache + packaging | VERIFIED | Bundled `gtcrn.onnx` (1,378,155 B) + `rnnoise/voice.rnnn` (299,741 B) + NOTICs present; model SHA pinned by key; cache invalidates on model change; `resources._extract_to_cache` now creates nested dirs and publishes atomically (old zip-wheel extraction could not create `models/...`); 8-thread concurrent extraction test; clean wheel install at `/` loads both models and runs inference (`vidcraft_mcp-0.1.0-py3-none-any.whl`) |
| W8-08 | V2 duck + loudness | VERIFIED (integrated batch) | constant policy + single/two-pass loudness stages with v1 differentials (`test_wave8_v2parity`); legacy raw dicts still refused |
| W8-09 | V2 caption burn | PARTIALLY_VERIFIED (integrated batch) | full-plan static captions through the v1 ASS writer (Unicode differential). Karaoke, motion and partial-window captions stay v1/refused |
| W8-20..25 | Video Director MVP | VERIFIED (integrated batch) | `domain/edit_plan.py`, `edit_plan` MCP tool (validate/preview/apply/revise), brief-from-SRT, director Skill; `test_wave8_director_contract` + `_e2e` |
| W8-11..14, W8-16..19 | Audible VCM transitions, alpha contracts, VCM advanced edits, component library, mattes/3D, shared thumbnail/video composition | NOT_IMPLEMENTED / PARTIAL | VCM static-placement sides + sequential styled folds are verified (`test_wave8_vcm_static/_plus`); audible sides, rotation, effects, shared-clip chains remain typed `UNSUPPORTED`. Creative caption compositions, alpha/premultiply contracts, 2.5D and the shared design contract have no Wave 8 code |
| W8-26..32 | Benchmarks + production demos | PARTIAL | decode/stream/GTCRN benches + 1080p render bench measured; the four narrative demos (product ad, explainer, social, hybrid effects, thumbnail suite) were not produced this batch |
| W8-33..35 | Security, platform, docs | PARTIALLY_VERIFIED | VCM trust/sandbox unchanged and re-run; Linux gates green; Windows/macOS NOT_VERIFIED (CI intentionally Linux-only); docs updated (`STATUS`, ledger, matrix, parity, benchmarks, gates). No new network surface or shell execution |

## File ownership / collisions

- Batch A work (streaming/decoder/VFR/cache/audio) touched
  `render/executor_v2_video.py`, `media/pts.py`, `media/probe.py` (read only),
  `render/audio_clean_gtcrn.py`, `render/ffmpeg_backend.py`,
  `mcp/tools/common.py`, `resources/__init__.py` + new tests/benches.
- Integrated batches came from disjoint worktrees
  (`/tmp/opencode/wt-wave8-*`) and were squash-merged after their own
  green suites. One merge conflict (executor `__all__` / render loop) was
  resolved by keeping both: streaming loop + caption burn.
- The one behavioural regression found during integration (a still image
  inside a `media_decode` node could not be read frame-by-frame by the new
  decoder) was fixed by looping single-frame images through Pillow,
  matching v1 semantics; the integrated loudness/duck differentials then
  went green again.

## Gate results (this host)

- `uv lock --check` → lock resolved; `uv sync --frozen --extra dev
  --extra codevideo-render` → ok (playwright/greenlet reinstalled).
- `uv run ruff check src tests` → **All checks passed!**
- `uv run mypy src` → **Success: no issues found in 141 source files.**
- `uv run pytest` → **1331 passed, 5 skipped in 407.49 s** (5 environment-
  gated skips; zero failures; includes real ffmpeg renders, real Chromium
  VCM/director E2E, and the full Wave 1–7 history).
- `uv build` → sdist + wheel; wheel contains `resources/models/gtcrn/
  gtcrn.onnx`, `rnnoise/voice.rnnn` and both NOTICs. Clean venv install at
  `/` (outside the repo) loads both models, `available()=True`, and
  `enhance()` returns exactly 16000 samples.
- `uv run vidcraft-doctor` → **GREEN** (ffmpeg/ffprobe+libass, codevideo
  validate/build/render, bwrap uid 994, 3 fonts).
- `.github/workflows/ci.yml` → `git diff` against master EMPTY (Linux-only
  matrix preserved; Windows still disabled by the recorded user decision).

## Independent QA review (Agent F) — findings and disposition

A read-only reviewer audited the Batch A delta against the real code and
reproduced several issues. Fixed before the final gate:

- late cancel/encoder failure left a `silent-*.mp4` in the shared work dir →
  one private work dir per render + cleanup in a single `finally`; new test
  cancels after 20 composed frames.
- a blocked encoder write could not observe cancellation → the write runs on
  a thread and the caller waits in 50 ms slices with a 300 s stall guard.
- `start_time` was treated as ticks (ffprobe reports seconds) → exact
  seconds subtraction; test uses `"1.400000"` + 90 kHz ticks.
- duplicate/non-monotonic PTS were collapsed, desynchronising table indices
  from decoded frame indices → duplicates are kept in presentation order and
  `index_at` selects the last; duplicate-index unit test added.
- `-show_frames` was fully parsed before the frame cap → a stream-metadata
  pre-check refuses declared-oversize sources before the scan.
- head+tail used `<=`, rejecting a valid middle source exactly consumed by
  two disjoint overlaps → `<` + equality regression test (40-frame plan).
- V1 segment identity was still mtime+size → per-render content SHA-256
  (hashed once per unique path); gap segments and short durations validated.
- `_valid_clean_wav` accepted a header-valid data-truncated WAV → PCM byte
  presence + tighter frame-scaled duration.
- cache hit validation accepted short/wrong-fps files → frame-scaled
  duration + fps check; concurrent test now checks pixels.
- VFR timestamp seeking relied on `CAP_PROP_POS_MSEC`, which OpenCV 5.1
  silently ignores on the fixture → frame-index seek verified against the
  PTS (no-fallback test) with a full sequential fallback.
- the plan→slice bridge never attached a PTS table → it now probes
  `vfr_suspect` and attaches the cached table; a real plan→slice→mp4 VFR
  colour test was added.
- resource extraction followed nested symlinks and used default perms →
  nested dirs created, symlink targets refused, cache dir mode 0700.
- claims softened where code was weaker: GTCRN O(n) padded/output arrays,
  Windows ctime limitation, v2 caption fonts (attached fonts stay v1).

Accepted residual items are recorded in the blockers below (CacheStore
payload verification, H1/H3 rate stamps, loudness-bed key, scene-frame
integrity, embeddings options, full piped GTCRN).

## Known blockers / next actions

1. Audible VCM neighbour transitions need independent video+audio output
   chaining (H3 video is opaque and silent); design first, no fake mix.
2. Creative captions (word highlighting, kinetic cards) need a frame-driven
   stage above the current static ASS burn.
3. Alpha/premultiply contracts and track mattes need explicit pixel-format
   and color-space tests before claim.
4. `CacheStore.get` should verify payload sizes/hashes; manifest without
   `manifest_key` should not be usable.
5. Full piped GTCRN decode→model→encode to remove the O(window) decode
   array; listening tests on licensed real recordings.
6. Windows CI restoration branch + real run before public beta; macOS
   remains NOT_VERIFIED.
