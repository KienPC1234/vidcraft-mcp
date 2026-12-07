# Browser thumbnail capture

Call `thumbnail(action="compile")` with the browser inputs to check the
request and runtime configuration. Call `thumbnail(action="preview")` for
a Chromium capture. Supply `project_id`, `composition_id`, `source_kind`
(`html` or `tsx`) and `document`. Optional `css` stages local author
styles. `use_tailwind` requires the local Tailwind CLI, and TSX requires
local Node and esbuild. The managed browser renders with networking disabled.

Select a composition-local integer `frame` and pass JSON `props`.
They reach `window.__VCM_PROPS__` and the optional
`window.VidCraftThumbnail.onFrame(frame, props)` hook. Use
`footage_asset_id` and `footage_time_sec` to supply a still from an
ingested project asset. Bind it in the page with
`<img data-vc-slot="footage">`.

Set `width` and `height` from 16 to 4096 pixels and `device_scale` from
1 to 3. The final image uses the requested width and height after capture
and downsampling. `output_format` supports PNG, JPEG, and WebP.
JPEG composites transparent pixels on white. Specify `quality` from
1 to 100 for lossy formats.

The preview returns `file`, `staged_entry`, and `source` paths plus
dimensions and digests. Open the returned still to check legibility and
layout. For an editable bundle with named `variants`, call
`thumbnail(action="package")` with variant `props`.
