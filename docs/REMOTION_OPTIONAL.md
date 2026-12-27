# Optional Remotion adapter (experimental)

> **Status: `EXPERIMENTAL` — Linux (`x86_64`) prototype verified, not a
> default backend.** Native Windows/macOS, browser-side rendering and full
> editor UX are `NOT_TESTED`. Remotion is **not** installed by `uv sync`, not
> bundled in the Python wheel, and not required for any core VidCraft workflow.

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
`integrations/remotion` directory outside the repo. `VIDCRAFT_NODE` overrides
the Node binary. VidCraft never downloads a browser implicitly; if
`VIDCRAFT_REMOTION_BROWSER` is unset it only probes local `chrome-headless-shell`
/ Chrome / Chromium candidates (including Playwright's managed Chromium).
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

# One frame (cache + project artifact); --props accepts a JSON object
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
color, number, boolean, enum, JSON). In a Playwright/Chromium smoke, the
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
  the namespace so Remotion's local bundle server works.
  `VIDCRAFT_REMOTION_SANDBOX=required` (or the host policy
  `VIDCRAFT_BROWSER_ISOLATION=ISOLATION_REQUIRED`, or
  `require_os_isolation=true`) fails closed with `SANDBOX_UNAVAILABLE` if
  `bwrap` is missing or cannot create a namespace; default `best_effort`
  retries the scrubbed direct process and reports `sandbox: "direct"` in cache
  metadata. `off` is for debugging only and is overridden by a required host
  policy. Direct mode has host filesystem/network access: only use it for
  approved trusted local compositions.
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
  timing, canvas or runtime changes. Packages are re-verified from the
  immutable archive copy before each execution. Remotion stills served through
  `vidcraft://frames/.../remotion/...` carry a sidecar SHA-256 and require
  current exact-hash trust (tampering or revoked approval is refused).
- **Not implemented / not claimed:** browser-side `@remotion/web-renderer`
  (WebCodecs/Mediabunny) is evaluated from official docs only and not shipped;
  GPU compositing, persistent Node browser pool, audio-bearing Remotion
  exports, transparent H.264/VP9 delivery, Windows/macOS sandbox parity and
  full Studio integration are not implemented. Output MP4s from `renderMedia`
  were observed as `yuvj420p` and are not silently claimed to be delivery-
  normalized; use the FFmpeg timeline path or verify conversion for strict
  delivery profiles.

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
