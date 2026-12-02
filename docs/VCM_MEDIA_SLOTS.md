# VCM media slots (host-composite contract)

Status: **tested** for `image_slot` and `video_slot` on Linux (Chromium +
FFmpeg). Windows/macOS still need their own E2E run before being advertised.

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

Video slots play from the bound asset's start at the clip's start time,
sampled at the project frame rate (one FFmpeg batched decode; short footage
holds its last frame). Trimming the bound source (`src_in`) is not applied to
the slot yet — bind a pre-trimmed asset for now.

## Caching

The overlay cache key commits to the module bytes, props, frame window, canvas,
rates **and the sha256 of every bound asset**. Re-ingesting/relinking a bound
asset therefore re-renders; unchanged bindings hit the cache.

## Not supported (honest refusals)

- `effect` / `transition` roles: they need frame inputs; still `UNSUPPORTED`.
- Premultiplied alpha and non-sRGB canvases: `UNSUPPORTED`.
- GPU texture effects: no executor yet (future backend).
