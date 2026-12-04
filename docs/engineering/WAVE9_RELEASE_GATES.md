# WAVE 9 release gates — preview + strict preflight checkpoint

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
| E | Asset search through approved providers with real results | **NOT_VERIFIED (live)** — Pexels/Pixabay adapters, normalization, deterministic ranking, TTL cache and 429 mapping are implemented and offline-tested (mocked HTTP); no real provider key was used, so this gate cannot be called VERIFIED. Mocked responses are not live evidence |
| F | Safe acquisition + ingest with provenance | **NOT_VERIFIED (live) / VERIFIED offline security+ingest** — SSRF/DNS-pinning/redirect/byte/MIME checks and local ingest/provenance/quota tests pass; a real provider asset was not acquired in this checkpoint |
| G | Video Director uses discovered/imported assets end-to-end | **PARTIALLY_VERIFIED** — Wave 8 advisory brief→EDL→timeline_patch→render→QA path remains green; an acquired provider asset becomes a normal manifest id usable in `EditBrief.footage`, but automatic candidate selection/acquisition inside the Director is not implemented |
| H | Strict QA blocks silent feature loss | **VERIFIED for the named set (offline)** — no-op effect, all transition-to-hard-cut variants, ignored/tracked mask, flattened nested text/transition, approximate ramp, unresolved/unverified font, invalid/offline LUT, and license DENIED/UNKNOWN/REVIEW_REQUIRED under commercial intent (including nested projects and commercial `intended_use` provenance) become recoverable PREFLIGHT blocks; strict export refuses before queueing; `allow_fallbacks` is explicit. Delivery-profile/alpha cases are not all enumerated |
| I | VCM hybrid newly supported cases | **NOT_IMPLEMENTED in Wave 9** — audible transitions, alpha contracts, VCM motion/masks and shared-clip chaining remain Wave 8 typed refusals |
| J | Release reliability | **PARTIALLY_VERIFIED** — ruff/mypy clean; final full suite **1423 collected, exit 0, 5 environment skips → 1418 passed, 0 failed** (code `3e44d30`); `uv build` + `vidcraft-doctor` green; independent reviewer P0/P1 findings fixed with tests; wheel/clean-venv model inference and Windows/macOS not re-run in this checkpoint; preview benchmarks same-host only |

## Release blockers

1. Live Pexels/Pixabay verification (Gates E/F) still requires real keys; the
   offline adapters/security/ingest are tested but that is a different claim.
2. Director does not automatically select/acquire provider candidates; the
   agent must chain `asset_provider` then `edit_plan` explicitly.
3. VCM hybrid Wave 9 cases (Gate I) are not implemented.
4. Continuous playback (Level 3) is not implemented and must not be claimed.
5. Windows/macOS execution is NOT_VERIFIED; CI remains Linux-only by the
   recorded user decision.
6. A packaged client demo of Level 2 before/after preview is not produced.

**Verdict for this checkpoint: PARTIALLY_VERIFIED.** The preview core and
strict preflight are real, tested code; no public beta claim is made.
