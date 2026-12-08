# Timeline frame effects and transitions

Declare one required `video_frame` input for an `effect` or two for a
`transition`. For an explicit binding, map each manifest port name to
a project video asset ID in `add_vcm_clip` or `set_vcm_binding`. The
transition reads A and B in manifest order.

Install `window.VidCraftFx.render(progress)` in the entry file's inline
script. Draw the supplied images into the `#vc-fx` canvas. The host provides
`[data-vc-slot="a"]` for an effect and `[data-vc-slot="a"]` and
`[data-vc-slot="b"]` for a transition. Read author props from
`window.__VCM_PROPS__`. Render from the staged pixels and progress for the
current frame. Progress runs from 0 to 1 across the clip, or is 0 for a
single frame. The host stages 8-bit sRGB RGBA and encodes opaque H.264
(yuv420p).

For a transition across adjacent footage, place the VCM clip on an overlay
track covering the exact window of one native overlap, with empty bindings.
The host uses the left tail and right head. The two neighbors can use static
fill or fit, numeric pan and scale, and flip. Shared or ambiguous overlaps,
insufficient handles, and dynamic styling on the neighbors raise typed
errors. Explicit audio tracks keep their timing. To use audio embedded in
the two source videos, arrange it on an audio track.

The runtime captures with managed Chromium and disables network access.
Review endpoint frames, pixel placement, and audio through the overlap
before delivery. Surface renderer and binding errors from the tool result.
