# Optional Remotion backend (experimental)

Use Remotion only when a React/TSX composition with editable props is the best
fit and the operator has installed the optional Node runtime. It is not bundled
in the Python wheel, is Linux-verified only, and needs a Remotion Company
License for organizations/automation outside the free-license eligibility.
See [the full guide](../../../docs/REMOTION_OPTIONAL.md).

## Choose the backend

| Need | Backend |
|---|---|
| Cut/trim/color/audio/captions or footage compositing | Native FFmpeg timeline (default) |
| Lightweight HTML/Canvas/GLB overlay with existing `.vcm` packages | VCM (existing workflow) |
| React/TSX component composition with rich editable props and local Player preview | Optional Remotion adapter |
| Complex heavy CSS motion at delivery quality | Prefer FFmpeg/VCM unless Remotion timing is acceptable |

## Workflow

1. Check readiness with `codevideo(action="remotion_status")` (or
   `vidcraft remotion status --json`). Missing prerequisites return actionable
   fields; do not install packages from an MCP call.
2. Author a source directory with `composition.json`, `Root.tsx` and
   `Composition.tsx`. Reuse the deterministic components from
   `@vidcraft/remotion-components` (`AnimatedTitle`, `KineticCaption`,
   `LowerThird`, `ProductReveal`, `AnimatedCounter`, `BarChart`, `Callout`,
   `GradientBackground`, `ImageReveal`, `SceneTransition`). No `package.json`,
   lockfile, `remotion.config.*`, environment files or `node_modules` are
   allowed in the source tree.
3. Package retained source into the project with
   `codevideo(action="remotion_build", project_id=..., path=..., module_id=...)`.
   The result contains `module_id`, `module_hash` (`sha256:...`), `entrypoint`
   (`scene`), canvas/fps/duration, default props and `props_schema`.
4. Request trust with the existing `codevideo(action="trust_request")`; a human
   approves the exact hash with `vidcraft codevideo trust <sha256>` (or
   `vidcraft remotion build` + the same command). Approval is never an MCP
   action and a changed source hash must be re-approved.
5. Preview without export:
   - `codevideo(action="remotion_preview", project_id=..., module_id=...,
     module_hash=..., frame=..., props={...})` returns a trusted PNG path and
     `vidcraft://frames/<project>/remotion/<file>` URI.
   - `codevideo(action="remotion_player", ...)` builds a self-contained local
     Remotion Player HTML. Open it in a browser to play, seek, and edit text,
     color, number, boolean, enum or JSON props immediately with no bundle
     rebuild.
6. Attach to the canonical timeline with a dry-run `timeline_patch`:
   `add_vcm_clip` with `backend="remotion"`, the returned `module_id`,
   `module_hash`, `entrypoint="scene"`, `duration_frames` and editable `props`.
   Update props with `set_vcm_props`; revisions, undo and project reopening work
   unchanged. Preview the timeline and run preflight before export.
7. Export standalone with `codevideo(action="remotion_render", out_path=...)`
   or let timeline delivery pre-render the clip through the isolated worker
   (transparent compositions become QTRLE alpha movies; opaque clips become
   H.264 and are then handed to the existing FFmpeg compositor).

## Honest limits

- Exact-hash trust is required before execution; unapproved hashes return
  `VCM_UNTRUSTED`.
- Linux uses `bwrap` when available; `VIDCRAFT_REMOTION_SANDBOX=required`
  fails closed without it. Windows/macOS isolation and `@remotion/web-renderer`
  are not verified.
- A composition's canvas must match the project canvas for timeline use.
- Opaque timeline clips need contiguous frames at project fps; transparent
  overlays remap rational frame rates and are cached by source hash, props,
  frame range, canvas, fps and runtime versions.
- Full renders of heavy CSS motion are slower than real time on the tested
  Linux host; check measured performance before choosing Remotion for final
  delivery.
