# Wave 8 Batch A — render correctness (VFR PTS + xfade interior)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base: `3012994`. Scope: `media/probe.py`, `domain/timemap.py` (read-only),
`render/ffmpeg_backend.py` xfade section, new `tests/test_wave8_correctness.py`.

## 1. VFR PTS gap — reproduced, opt-in slow path added

`probe()` on a real VFR mp4 (30fps/1s + 6fps/2s + 30fps/1s concat,
`-fps_mode vfr`; ~71 frames / 4 s) reports `avg_frame_rate != r_frame_rate`
with `vfr_suspect=True` and — by design — no per-frame table (default stays
a fast `-show_streams` call). `timemap.vfr_index_at / vfr_pts_at` refuse
empty tables instead of guessing.

New `probe_frames(s, path, *, timeout=60, max_frames=10000)` (`probe.py`):
`-show_entries frame=pkt_pts_time,best_effort_timestamp_time`, list-args,
`shell=False`, pinned binary, timeout, stderr truncated to 500 chars.
Returns `{pts, count, monotonic, source}`; raises on empty tables, on
`count > max_frames` (never silent truncation), on missing/empty/non-video
input. Policy note: only regular files are probed; approved-root
enforcement stays in the ingest layer, same as `probe()`.

## 2. V1/V2 crossfade interior — reproduced, fixed on the V1 side

Two stills (red/green) + `transition.crossfade` overlap 10/30 fps. Before:
v1 interior at t=0.85 was pure A `BGR=(58,59,198)` vs slice blend
`(57,147,110)` (meandiff 59); endpoints/outside agreed. Root cause:
`_apply_transitions` fed already-trimmed overlap tails (length d) into
`xfade` with the full-project offset `da-d`, which sits past the tail's
end. Fix (`ffmpeg_backend.py`, 2 lines + key bump): `offset="0"` — the
xfade clock starts at 0 over the trimmed windows for every input kind,
not just stills. After: v1 interior `(58,142,113)` vs v2 `(57,147,110)`,
meandiff 3.0. The `off0` cache-key suffix keeps pre-fix cached xfade
segments from serving stale pure-A blends (segment cache is deletable/
rebuildable, but a silent stale hit would be a false pass).

Honest-semantics choice: fixed V1 (slice was already honest). No test
weakened: `test_wave6_v2parity.py::test_differential_v1_crossfade` still
passes unchanged (it only pins outside-overlap agreement + duration).
NOTE: its interior comment (lines ~380-388, "v1 … lands as a cut … v1
output is never changed to match v2") is now stale — owned by another
wave, flagged for update, not edited here.

## 3. Tests (all real ffmpeg output, `tests/test_wave8_correctness.py`)

- `test_probe_default_flags_vfr_without_frame_table`
- `test_probe_frames_extracts_irregular_table`
- `test_probe_frames_timemap_roundtrip` (incl. sparse-gap `index_at`)
- `test_probe_frames_caps_and_errors` (cap / 0-cap / missing / wav)
- `test_v1_xfade_still_interior_blends_honestly` (endpoints + interior)

Gates: `ruff check src tests` clean; new file 5/5 pass; related suites
(`test_timemap_vfr`, `test_vfr_e2e`, `test_golden_m1`,
`test_wave6_v2parity`, `test_wave2_backend/clipmath/parity`,
`test_wave1_videocorrect`, `test_wave5_v2video`, `test_wave7_plan_to_slice`,
`test_render_parity/editor`) all green (1 pre-existing Playwright skip).

## 4. Security self-review (AGENTS.md §4)

- Path canonicalized via `resolve()`; regular-file + non-empty guards.
- Subprocess: list-args, `shell=False`, pinned `s.ffprobe`, timeout,
  stderr truncated; `FileNotFoundError` → clear install hint.
- Caps enforced before decode: `max_frames` (default 10000) + timeout;
  no unbounded JSON parse beyond the explicit cap.
- No secrets/keys anywhere near this path; no transcript/filename
  interpreted as instruction (filenames only passed as argv items).
- No network in tests (lavfi + local PNGs); fixtures generated per-test
  in `tmp_path`, nothing committed; rational timing only (Fraction).

## Artifacts (repro, `/tmp/w8corr/`)

`vfr2.mp4` (6.6 KB, avg 60/7 vs r 30/1), `xf_v1.mp4` / `xf_v2.mp4`
(post-fix interior-agreeing pair), `xfa/b.png` stills.
