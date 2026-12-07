# Python scene runtime

Use `vidcraft.render.scene_runtime.render_composition_frame` for a
single global frame. For repeated calls, use `CompositionSession` with
the composition and `SceneRenderContext`. Start the session once, call
`session.render_frame(i)` in any order and close it when finished. This is an
internal Python API.

The composition and staging code resolve exact layer and scene windows.
Nested compositions share the rational frame rate. The staged page selects
the active scene and its local frame on seek, so a frame can be rendered
without replaying the preceding frames. Active audio cues are reported as
metadata. The still renderer leaves audio mixing and transition blending
to the video workflow.

Media layers stage as full-frame images from `ctx.media_frames`.
Component layers use the local component library. Precompositions honor
their layer window and opacity. Deterministic motion can use
`rotate_deg_per_frame` or `translate_x_px_per_frame` in layer motion params.
Stateful compositions, incompatible rates and cycles are rejected.

The optional frame cache keys on composition, library, media bytes, rational
frame rate, seed and renderer version. Cached PNGs are validated before
reuse. The browser starts when a capture is needed.
