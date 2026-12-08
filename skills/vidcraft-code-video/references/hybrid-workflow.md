# Place VCM over footage

1. Import footage and any separate audio with `asset_ingest`. Keep primary
   footage on a video track. Use an overlay track for transparent graphics.
2. Build the package and get local approval for its exact hash.
   [Manifest and trust](vcm-contract.md)
3. Dry-run and commit `add_vcm_clip` with `track_id`, `module_id`,
   `module_hash`, `entrypoint`, `at_frame` and `duration_frames`.
   Pass author `props` and any `bindings` keyed by manifest port.
   Use `set_vcm_props` and `set_vcm_binding` for subsequent changes.
4. Use `set_layout` for PiP or split-screen placement and normal
   compositing. Use integer project frames for trims and placement.
5. Ask `render_storyboard` for the overview. Run `render_preview` to
   check alpha edges, animation, and audio. Run `qa_inspect` and address
   blocks before `render_export`.

Transparent overlays and media slots are supported by the hybrid delivery
path. A media slot binds a project image or video and draws it via a
`data-vc-slot` element. The host samples the bound video and the
composition clock at render time. Frame-input effects follow their own
[contract](frame-fx.md).

`preview(action="frame")` can capture simple active overlays directly.
The response identifies the backend and limitations. Bound media, frame
effects and other features outside the inline compositor use the reference
preview. Speed curves and non-normal blend on VCM clips are blocked by
preflight.
