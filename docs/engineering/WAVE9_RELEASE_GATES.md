# WAVE 9 release gates — preview + strict preflight checkpoint

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base: `d6255e7` (master after Wave 8). Preview branch `feat/wave9-preview`
(`635e360`), integrated locally into `feat/wave9-integrate`. Verdict scale:
VERIFIED / PARTIALLY_VERIFIED / NOT_VERIFIED / NOT_IMPLEMENTED / BLOCKED.
Only VERIFIED counts toward release readiness.

| Gate | Criterion | Verdict |
|---|---|---|
| A | Interactive frame core: any supported project frame returns an accurate visual result, matching production export within documented tolerance | **VERIFIED for the tested subset (Linux)** — v2 single-frame compose through the production per-frame compositor; v1 fallback for captions/VCM/grades etc.; parity mean-abs ≤14 (v2 vs v1 export) and ≤20 (v1 fallback caption vs export) on 320x180 real fixtures; frames at first/last/gap/clip boundary/transition interior/30000-1001 rational timebase tested. Unsupported paths are typed, never silent |
| B | Preview cache: revisions invalidate every relevant dependency and preserve unaffected frames safely | **VERIFIED after independent-review fixes** — content signature covers timing, visible bodies, both transition endpoints (incoming clip during overlap), nested project content/asset stamps, asset SHA-256/VCM bindings, backend/quality; VCM trust is checked before any hit; tests cover audio/off-frame no-op, transform, transition-incoming edit cache miss, nested edit, asset/VCM-binding change; sidecar SHA-256/PNG/size validation, atomic publish, bounded eviction, project invalidation, stale revision |
| C | Responsive scheduler: interactive requests during background work, no export starvation, bounded resources | **VERIFIED on this host** — separate bounded preview worker, priorities, aging, latest-wins per session, coalescing, queue caps, background cannot evict queued interactive, empty-stream cancel no-op, running job cancelled on shutdown; real 8 s 640x360 export + preview test completes both correctly; measured warm median 2.43 ms / cold 21.96 ms (640x360). No hard real-time claim |
| D | Live preview MVP: frame scrubbing + revision-aware updates through a supported client interface | **PARTIALLY_VERIFIED** — Level 1 frame scrubbing (MCP `preview` + loopback transport) verified; Level 2 content-addressed invalidation + revision conflict verified, but a before/after VCM visual comparison and a packaged GUI client are not demonstrated; Level 3 continuous playback **NOT_IMPLEMENTED / NOT CLAIMED** |
| E | Asset search through approved providers with real results | **VERIFIED for keyless Wikimedia/Internet Archive/Openverse** — real search responses (Wikimedia/IA/Openverse) without keys; Pexels/Pixabay live remain **NOT_VERIFIED** (no key) |
| F | Safe acquisition + ingest with provenance | **PARTIALLY_VERIFIED** — real Wikimedia JPEG acquisition + manifest provenance + SHA-256 (Demo A); IA/Openverse/Pexels/Pixabay acquisition still offline/mocked |
| G | Video Director uses discovered/imported assets end-to-end | **VERIFIED (keyless live)** — Demo A: Wikimedia search → acquire 2 JPEGs → `director acquire_assets` → `edit_plan` → EDL → `timeline_patch` → 5 `preview` frames → `qa_inspect(strict=true)` → `render_export(strict=true)` → real 640x360/2.6 s MP4 (224,118 B) |
| H | Strict QA blocks silent feature loss | **VERIFIED for the named set (offline)** — no-op effect, all transition-to-hard-cut variants, ignored/tracked mask, flattened nested text/transition, approximate ramp, unresolved/unverified font, invalid/offline LUT, and license DENIED/UNKNOWN/REVIEW_REQUIRED under commercial intent (including nested projects and commercial `intended_use` provenance) become recoverable PREFLIGHT blocks; strict export refuses before queueing; `allow_fallbacks` is explicit. Delivery-profile/alpha cases are not all enumerated |
| I | VCM hybrid newly supported cases | **NOT_IMPLEMENTED in Wave 9** — audible transitions, alpha contracts, VCM motion/masks and shared-clip chaining remain Wave 8 typed refusals |
| J | Release reliability | **PARTIALLY_VERIFIED** — ruff/mypy clean; final Wave 9G full suite **1441 collected, exit 0, environment skips only, 0 failed**; `uv build` + `vidcraft-doctor` green; independent reviewer P0/P1 findings fixed with tests; wheel/clean-venv model inference and Windows/macOS not re-run in this checkpoint; preview benchmarks same-host only |

## Release blockers

1. Live Pexels/Pixabay still require keys; keyless live search/acquisition is
   verified for Wikimedia (search for all three, acquisition Wikimedia only).
2. The Director returns candidates; the agent still chooses. There is no
   automatic creative "best asset" selection (by design).
3. VCM hybrid Wave 9 cases (Gate I) are not implemented.
4. Continuous playback (Level 3) is not implemented and must not be claimed.
5. Windows/macOS execution is NOT_VERIFIED; CI remains Linux-only by the
   recorded user decision.
6. A packaged client demo of Level 2 before/after preview is not produced.

**Verdict for this checkpoint: PARTIALLY_VERIFIED.** The preview core and
strict preflight are real, tested code; no public beta claim is made.
