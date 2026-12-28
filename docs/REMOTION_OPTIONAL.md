# Optional Remotion adapter (experimental)

> **Status: `EXPERIMENTAL` — Linux (`x86_64`) prototype verified, not a
> default backend.** Native Windows/macOS, browser-side rendering and full
> editor UX are `NOT_TESTED`. Remotion is **not** installed by `uv sync`, not
> bundled in the Python wheel, and not required for any core VidCraft workflow.
> It is feature-frozen at its current verified scope; see the
> [creative engine policy](architecture/README.md#creative-engine-policy-phase-3).

## Why this adapter exists

Remotion is a mature React/TSX programmatic-video framework. VidCraft already
owns the difficult product invariants — canonical timeline, atomic revisions,
immutable media, asset provenance, rational frame timing, trust approvals,
content-addressed caching, FFmpeg delivery and QA. The adapter connects the two
through the existing **VCM content contract** instead of adding a second
timeline, project format, job queue or trust system.

```
AI Agent / CLI / Studio
        |
VidCraft application workflows + canonical timeline (unchanged)
        |
VCM composition reference (add_vcm_clip backend="remotion")
        |
Exact-hash TrustStore approval (human-only)
        |
Optional Node worker (integrations/remotion/worker.mjs, locked down)
        |
Remotion Renderer / local Remotion Player
        |
Cached still / Player HTML / QTRLE alpha overlay / H.264 scene
        |
Existing FFmpeg compositor + QA + revision history
```

## Licensing (read before installing)

- Remotion is **source-available** under the Remotion License
  (`SEE LICENSE IN LICENSE.md`), not an OSI license.
- The free license covers individuals, non-profits/evaluation and for-profit
  organizations with **up to 3 people**. Larger or automated commercial use
  (renderer, Player embedding, pipelines) requires a Company License; see
  <https://www.remotion.dev/docs/license/pricing>. VidCraft does not provide a
  license key, purchase a license, or make legal conclusions for your use.
- The adapter does not vendor Remotion source or `node_modules`; `node_modules/`
  is ignored and absent from the wheel. The operator installs the pinned
  packages. Telemetry is not enabled by VidCraft (no `licenseKey` is passed;
  `renderMedia` only reports usage when a key is supplied). H.264/AAC patent
  obligations are separate from the Remotion license.
- Never expose license keys or secrets through MCP, logs or props.

## Operator installation

From the repository checkout (human action, never an MCP call):

```bash
npm ci --ignore-scripts --prefix integrations/remotion
# Use an existing local browser, or install Remotion's pinned Chrome explicitly:
export VIDCRAFT_REMOTION_BROWSER=/absolute/path/to/chrome-or-chromium
uv run --no-sync vidcraft remotion status --json
```

`VIDCRAFT_REMOTION_RUNTIME` may point at an operator-managed copy of the
`integrations/remotion` directory outside the repo. An installed wheel does
not ship this runtime: it checks the current working directory's
`integrations/remotion` as a convenience, otherwise set
`VIDCRAFT_REMOTION_RUNTIME` (or `VIDCRAFT_REMOTION_ROOT`) explicitly. The
readiness report's install hint reflects both checkout and wheel setups.
Because the CWD fallback executes a runtime found there, run an installed
wheel only from a trusted working directory or set the env var explicitly.
`VIDCRAFT_NODE` overrides the Node binary. VidCraft never downloads a browser
implicitly; if `VIDCRAFT_REMOTION_BROWSER` is unset it only probes local
`chrome-headless-shell` / Chrome / Chromium candidates (including Playwright's
managed Chromium). The pinned package versions are hashed into the runtime
fingerprint and bundle cache key, so swapping installed packages invalidates
cached bundles and stills even when `package.json` is unchanged.
Pinned versions: `remotion`, `@remotion/bundler`, `@remotion/renderer`,
`@remotion/player` = `4.0.551`; React/React DOM `19.3.1`; esbuild `0.28.1`.
The package versions must stay exactly aligned.

## How a composition is represented

A Remotion composition is an extension of the existing `.vcm` package format:

- `runtime.type = "remotion"`, `runtime.entry = "composition.json"`.
- `composition.json` (validated by `RemotionSourceConfig`) declares
  `composition`, `component`, `entry`, `component_entry`, canvas, rational
  `fps`, `duration_frames`, `alpha`, `license`, `default_props` and a bounded
  JSON-schema subset `props_schema`.
- Editable TSX lives in the existing `vidcraft-authoring-v1/` retained-source
  namespace; `vidcraft codevideo restore-source` recovers it.
- The package is written to `<project>/.vidcraft/modules/<sha256>.vcm`; trust is
  **not** granted at registration. A human approves the exact archive hash via
  `vidcraft codevideo trust <sha256>` (or the GUI flow). Any source/prop change
  that needs a new package hash must be re-approved.
- Timeline attachment uses the existing `add_vcm_clip` op with
  `backend="remotion"`. Props remain editable through `set_vcm_props`; project
  save/reopen, revision history, dry-run, idempotency and preflight are
  unchanged.

`composition.json` rejects `package.json`, lockfiles, `remotion.config.*`,
`tsconfig.json`, `.env`, hidden files, symlinks, `node_modules` and extensions
outside a small allow-list. Source trees are capped at 512 files / 16 MiB.

## Commands (verified on Linux)

```bash
# Build retained source into the project's immutable module registry
uv run --no-sync vidcraft remotion build <project_id> integrations/remotion/examples/product-launch

# Human approval of the exact SHA-256 printed by build
uv run --no-sync vidcraft codevideo trust <sha256> --level local --package-id <module_id>

# Readiness (no host paths in the public report)
uv run --no-sync vidcraft remotion status --json

# One frame to the content-addressed PNG cache; the CLI prints its cache path.
# (MCP codevideo remotion_preview additionally publishes a project artifact +
# vidcraft://frames/... URI.) --props accepts a JSON object.
uv run --no-sync vidcraft remotion still <project_id> <module_id> <sha256> --frame 30 \
  --props '{"title":"Edited title"}'

# Self-contained local Remotion Player HTML (no export or bundle rebuild on edits)
uv run --no-sync vidcraft remotion player <project_id> <module_id> <sha256>

# Full H.264 MP4 export
uv run --no-sync vidcraft remotion render <project_id> <module_id> <sha256> --out renders/remotion/demo.mp4
```

The same operations are available on the existing `codevideo` MCP tool:
`remotion_status`, `remotion_build`, `remotion_preview`, `remotion_player`,
`remotion_render`. The existing `preview` action auto-routes a trusted Remotion
`.vcm` package to `remotion_preview`. No new MCP tool was added.

### Timeline example

```json
{
  "op": "add_vcm_clip",
  "track_id": "O1",
  "module_id": "org.vidcraft.remotion.LowerThirdOverlay",
  "module_hash": "sha256:<approved sha256>",
  "entrypoint": "scene",
  "backend": "remotion",
  "at_frame": 0,
  "duration_frames": 45,
  "props": {"name": "Nguyễn Minh Anh", "role": "Giám đốc sáng tạo"}
}
```

Transparent compositions (`alpha: true`) are rendered as PNG frames, arranged
on the project frame clock and encoded as QTRLE alpha movies by the existing
VCM overlay encoder. Opaque timeline scenes are rendered with `renderMedia`
(contiguous frames at project fps). Timeline previews with Remotion clips
honestly fall back to `v1-preview`; they do not enter the direct VCM v2 seek
path.

## Reusable components

`integrations/remotion/src/components/` exports ten deterministic, frame-based
components (no wall-clock timers, unseeded randomness or CSS animations):

`AnimatedTitle`, `KineticCaption`, `LowerThird`, `ProductReveal`,
`AnimatedCounter`, `BarChart`, `Callout`, `GradientBackground`, `ImageReveal`,
`SceneTransition`.

They derive sizes and safe margins from the composition width/height,
support editable colors/typography/timing, and render Vietnamese diacritics in
the verified showcases. `@vidcraft/remotion-components` is resolved by the
worker at bundle time. Rebuilds are invalidated when this component runtime
changes (`component_runtime_hash` in the bundle marker).

Repo-owned examples live under `integrations/remotion/examples/`:
`product-launch`, `explainer`, `vietnamese-short`, `lower-third-overlay`.

## Preview prototype

`remotion_player` / `vidcraft remotion player` emits one self-contained HTML
file with an embedded esbuild bundle, a `<Player>` from `@remotion/player`, and
generated controls for every property in `props_schema` (text, textarea,
color, number, boolean, enum, JSON). Source imports allowed by the source
validator (`.png/.jpg/.jpeg/.webp/.gif/.svg`, `.woff/.woff2/.ttf/.otf`) are
inlined as data URLs, and relative `.css` imports are injected as a runtime
`<style>` element; both remain confined to the approved source/runtime
boundary. Hex-pattern string props are rendered with the color control. In a Playwright/Chromium smoke, the
title edit became visible immediately, play/pause and frame seeking advanced
`0 → 32` frames, and there were zero page errors. This is a minimal preview
prototype, not a full editor; it does not touch timeline state. It can serve as
the basis of a future optional Studio panel.

## Security model and limitations

- **Approval before execution:** Node and Chromium start only for an
  exact-hash-approved package. MCP can request approval but cannot approve.
- **Fixed argv / no installs:** Python launches `node worker.mjs <req> <resp>`
  with `shell=False`, scrubbed environment (no proxies/credentials/`VIDCRAFT_*`),
  a fresh writable work directory, timeouts and process-tree cancellation. The
  worker never runs `npm`, `npx`, package scripts or lifecycle hooks.
- **Linux isolation verified:** when `bwrap` is available, the whole
  Node+Chromium tree runs under `prlimit` + `bwrap` with `--unshare-all`
  (network namespace), read-only runtime/source/browser and Node-binary mounts,
  writable work and bundle cache, `--clearenv`, and loopback brought up inside
  the namespace so Remotion's local bundle server works. A persistent
  workspace-cache `fontconfig` directory is bind-mounted at
  `/tmp/.cache/fontconfig` so each worker does not rebuild Chrome's font cache
  in a fresh tmpfs (~1 s saved per bwrap invocation).
  `VIDCRAFT_REMOTION_SANDBOX=required` (or the host policy
  `VIDCRAFT_BROWSER_ISOLATION=ISOLATION_REQUIRED`, or
  `require_os_isolation=true`) fails closed with `SANDBOX_UNAVAILABLE` if
  `bwrap` is missing **or if the namespace/uid map fails at runtime** (there is
  no direct retry in required mode); default `best_effort` retries the scrubbed
  direct process and reports `sandbox: "direct"` in cache metadata. `off` is
  for debugging only and is overridden by a required host policy. Direct mode
  has host filesystem/network access: only use it for approved trusted local
  compositions.
- **Persistent still worker (Linux-verified, bounded):** repeated stills reuse
  a per-(project, exact package hash, sandbox mode, runtime/browser
  fingerprint) `worker.mjs --serve` process with one Chromium browser and serve
  URL. Sessions are capped (2), reaped after 60 s idle, killed with their
  process tree on cancellation/timeout, and terminated at interpreter exit.
  Each request still gets a fresh work subdirectory; Python re-verifies the
  package hash and live trust before dispatch, and the worker still enforces
  source containment, bundle marker and canvas/fps/duration agreement. Other
  actions (media/frames/player/inspect) keep the one-shot worker. A persistent
  crash/no-answer failure falls back to the one-shot worker for the same
  trusted request; typed validation errors propagate. A worker-reported error
  resets the cached browser so a dead browser cannot poison later stills.
  An active request is never reaped by the idle sweep (its session lock is
  held). When all cached sessions are busy the cap is kept and the caller
  falls back to a one-shot worker. A `best_effort` bwrap failure retries
  direct under the same requested mode/key (`isolation_requested` stays
  `best_effort`, `sandbox` reports `direct`). Worker error codes starting
  with `REMOTION_` (e.g. `REMOTION_COMPOSITION_MISMATCH`) are preserved in
  the Python error envelope, with the original code also in `details`.
- **Source/import boundary:** relative imports in source TSX that resolve
  outside the approved source tree are rejected during bundling (webpack and
  esbuild boundary plugins); `@vidcraft/remotion-components` and the pinned
  runtime packages are the only additional module roots. `source_hash` must be
  a 64-hex SHA-256 and `composition.json` canvas/fps/duration must match the
  actual Remotion registration (`REMOTION_COMPOSITION_MISMATCH` otherwise).
- **Untrusted code boundary:** approved source can still run arbitrary
  TypeScript inside the worker/browser. Treat approval as the trust decision;
  do not approve code you have not inspected. On Windows/macOS the existing
  OS containment story is unverified for this Node worker (Linux-verified only).
  The worker's `--unshare-net` namespace blocks external network access;
  Chromium flags are defense in depth, not a substitute.
- **Cache integrity:** outputs are keyed by package hash, worker/renderer and
  installed Remotion versions, browser version, component/preview/worker
  runtime fingerprint, sandbox mode, composition, effective props, canvas, fps
  and frame range/list. The bundle marker additionally detects worker/component
  source changes. Stale outputs are not reused after source, prop, color,
  timing, canvas or runtime changes. Bundle directories are keyed by source
  hash plus runtime hash and published under a cache lock (temp build, then a
  rename swap with a brief old-path rename window; the live directory is never
  deleted before the replacement exists); old temp/bundle directories are
  garbage collected by age, and the marker mtime is refreshed whenever a
  bundle is reused so an actively used bundle is not collected. Still PNG and movie cache entries store and verify
  a SHA-256 digest (same-size corruption is a miss, never reused); the still
  metadata is published atomically. Packages are re-verified from the
  immutable archive copy before each execution. The shared restored-source
  cache (`sources/<package_sha>`) is keyed by the verified hash but is not
  re-hashed per still (same workspace-cache trust assumption as the existing
  extracted composition cache). Remotion stills served through
  `vidcraft://frames/.../remotion/...` carry a sidecar SHA-256 and require
  current exact-hash trust (tampering or revoked approval is refused).
- **Output normalization:** `renderMedia` now encodes `yuv420p` with
  `imageFormat: "png"` and `colorSpace: "bt709"`, producing H.264
  `yuv420p / tv / bt709` (range, matrix, transfer, primaries) instead of the
  earlier full-range `yuvj420p / pc / bt470bg`. HD SDR delivery assembly and
  incremental chunk encodes write the same BT.709 VUI tags (with explicit
  BT.709 matrix conversion in the scale filter); QA probes expose the color
  fields and verify them when a delivery profile requests them; the
  backend passes its applied HD SDR color tags to `post_export`, and missing
  required color tags block the export.
- **Not implemented / not claimed:** browser-side `@remotion/web-renderer`
  (WebCodecs/Mediabunny) is evaluated from official docs only and not shipped;
  GPU/WebGL rasterization and NVENC experiments are documented separately and
  are not required or enabled by default, audio-bearing Remotion exports,
  transparent H.264/VP9 delivery, Windows/macOS sandbox parity (and therefore
  persistent worker parity) and full Studio integration are not implemented.

## Technology evaluation summary

| Candidate | Classification | Reason |
|---|---|---|
| FFmpeg (native V1 + incremental chunks) | **ADOPT** | Primary delivery backend; deterministic, fast, already integrated and tested |
| Existing VCM browser-HTML pipeline | **KEEP / OPTIMIZE** | Differentiated hybrid raw-footage + code compositing, media slots and frame effects; stop expanding generic React primitives that duplicate Remotion |
| Remotion Renderer + Player (`4.0.551`) | **OPTIONAL / EXPERIMENTAL** | Best React/TSX authoring and instant Player preview; heavier/slower full renders, Node+browser runtime, license obligations |
| `@remotion/web-renderer` + Mediabunny/WebCodecs/OffscreenCanvas | **MONITOR** | Not integrated; limitations and telemetry need separate evaluation |
| Motion Canvas | **MONITOR / REJECT as default** | Overlaps Remotion authoring/runtime; adds another engine without a current product need |
| Three.js / React Three Fiber | **OPTIONAL via Remotion** | Product Orbit VCM already covers GLB; add only when a concrete 3D composition requires it |
| PixiJS / Skia | **MONITOR** | Heavy graphics runtimes not justified by current workloads |
| GSAP / Motion | **REJECT as new core dependency** | Native Remotion frame primitives (`interpolate`, `spring`) and our deterministic helpers are sufficient and offline |
| WebGPU / Vulkan / hardware encoders | **MONITOR / OPTIONAL** | Existing capability detection stays; no unverified performance claims |

Engineering measurements and the architecture decision are recorded in
[REMOTION_EVALUATION.md](engineering/REMOTION_EVALUATION.md).
