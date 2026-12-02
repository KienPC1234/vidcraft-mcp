# Status matrix — evidence-based, 2026-12-02

"Tested" = a test in `tests/` exercises it on this host (Linux, Python 3.14,
ffmpeg 8.0.1, Playwright 1.65.2 + Chromium, bwrap, uid 994).
"Needs platform run" = code + tests exist but only Linux was executed here.
"Missing" = no execution path yet; the tool refuses honestly.

## Closed this round

| Area | Evidence | Status |
|---|---|---|
| Crash-safe project writes | atomic tmp+fsync+replace, snapshot recovery, `test_p0_hardening` | tested |
| Patch idempotency + per-project lock | journal + flock/msvcrt, replay/conflict tests | tested |
| Monotonic revert | r1→r2→r3→revert(r1)=r4, history retained | tested |
| Project-id boundary | `POLICY` on `..`, separators, reserved names | tested |
| Packaged presets/effects in wheel | isolated install from `/tmp`, catalogs load | tested |
| CI workflows | `.github/workflows/ci.yml` Linux+Windows, wheel smoke | needs platform run |
| Rational source timebase | `domain/timemap.py`, 32 golden tests + real VFR e2e | tested |
| Source-rate stamping on patch | `src_rates_stamped`, mixed-fps seek exact | tested |
| Timeline/MCP hotspot split | handlers + tools, 805 tests before/after | tested |
| RenderIR v2 parity harness | v1-vs-v2 semantics, `test_render_parity` | tests only (no v2 executor) |
| Content-signature render cache | `.sig.json`, invalidation tests | tested |
| Controlled TS/TSX+Tailwind worker | offline, pinned, deterministic hashes | tested |
| OS sandbox | bwrap prefix + real uid 994 run, read-only composition | tested (Linux) |
| VCM media slots (image+video) | real red→blue footage painted in HTML | tested (Linux) |
| Delivery verification | codec/size/fps/pix_fmt/duration, wrong profile fails job | tested |
| Doctor capability report | codevideo/toolchain/sandbox/gui/fonts lines | tested |
| Relink byte verification | sha256 mismatch refused, reported | tested |
| Error envelope hygiene | correlation id, secret scrubbing | tested |

## Still missing (honest)

| Area | What is missing | Why it is not advertised |
|---|---|---|
| RenderIR v2 execution | v2 lowers to typed nodes but no executor stage consumes them; export runs v1 | parity harness only; v1 remains the delivery path |
| VCM `effect`/`transition` roles | roles need input A/B frames; only generator/overlay execute | `UNSUPPORTED`, never faked |
| Windows/macOS sandbox + CI | code paths exist (msvcrt lock, platform probes) | only Linux executed here |
| GUI | `--extra gui`, not installed in CI image | optional, MCP never imports it |
| Web Live Studio | not started | out of core release gate |
| Benchmark breadth | one 1080p software-x264 run | no GPU/4K/multi-run numbers yet |

## Known limitations in shipped features

- Video slots play from the bound asset's start; `src_in` trimming of the
  bound source is not applied yet (bind a pre-trimmed asset).
- VFR rate stamping uses the container average; exact per-frame mapping needs
  an explicit PTS table (supported in `timemap`, not wired into probe).
- Segment cache for the legacy v1 path still keys some intermediates by
  path/mtime; the v2 cache is content-addressed.
