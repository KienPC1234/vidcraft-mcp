# VCM media slots

Image, video and GLB slots have been exercised on Linux with managed
Chromium and FFmpeg. Native Windows E2E verification is pending.

## What it is

A `.vcm` composition can show real project footage inside its HTML without
streaming video bytes into JavaScript. The manifest declares slot **ports**;
the timeline binds project assets to them; the host decodes frames and hands
the page one image per rendered frame.

## Manifest

```json
"media_bindings": [
  {"name": "product_video", "type": "video_slot", "required": true,
   "source": "project_asset_id", "render_mode": "host_composite"},
  {"name": "logo", "type": "image_slot", "required": false}
]
```

`type` must match the bound asset kind (`video_slot` <- video,
`image_slot` <- image) or the render fails `PORT_MISMATCH`.

## Timeline binding

```
set_vcm_binding  clip_id=... port="product_video" asset_id=...   # bind
set_vcm_binding  clip_id=... port="product_video" asset_id=""    # unbind
```

Unknown ports → `PORT_MISMATCH`; a required port with no asset →
`MISSING_BINDING`; a bound asset whose file is missing → `MEDIA` (relink first).

## Page contract

The host injects, for every rendered frame:

- `window.__VCM_MEDIA__ = { "<port>": "data:image/png;base64,..." }`
- it also sets `src` on `<img data-vc-slot="<port>">` (or
  `background-image` on any other element carrying `data-vc-slot`).

So a minimal composition is:

```html
<img data-vc-slot="product_video"
     style="position:absolute;left:40px;top:60px;width:480px;height:270px;object-fit:cover">
<script>
  // CSS/layout/rounding/shadow stay in the page; pixels come from the host.
  window.VidCraft = { seek: async () => {} };
</script>
```

The clip's `src_in` offsets the module clock in project frames. The video
slot seeks using the asset's stamped source rate when available and the
project rate otherwise. A batched FFmpeg decode samples subsequent frames
at the project rate. Short footage holds its last frame.

## Caching

The overlay cache key includes the module bytes, props, frame window, canvas,
rates, the rational slot start and the SHA-256 of every bound asset. Re-ingesting/relinking a bound
asset therefore re-renders; unchanged bindings hit the cache.

## Renderer boundaries

`effect` and `transition` use the separate frame-input executor with
`video_frame` ports. [Frame-input workflow](../skills/vidcraft-code-video/references/frame-fx.md)

Use straight alpha and sRGB for host-composite overlays. The slot renderer
returns `UNSUPPORTED` for premultiplied alpha, non-sRGB and GPU-texture
effects. [Current capabilities](STATUS.md)

## GLB model slots

Use `type: "model_slot"` with `render_mode: "browser_model"` for a
project asset of kind `model_3d`. The host verifies the GLB and passes
base64 bytes once per browser session through `window.__VCM_MODELS__`.
The page owns decoding and rendering. Product Orbit validates its props,
slot and frame window during timeline dry-run. Use a model-only binding
set for an overlay that will go through export QA.
[Product Orbit workflow](engineering/VIDEO_3D.md#product-orbit-workflow)
