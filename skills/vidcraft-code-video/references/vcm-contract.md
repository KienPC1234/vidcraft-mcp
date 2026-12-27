# VCM package contract

Place `manifest.json` and the entry files in a source directory. Paths in
the manifest are relative POSIX paths inside that directory.

```json
{
  "format": "vidcraft.composition",
  "format_version": "1.1.0-draft",
  "id": "org.example.title",
  "version": "1.0.0",
  "runtime": {"type": "browser-html", "entry": "index.html"},
  "canvas": {
    "width": 360,
    "height": 640,
    "fps": {"num": 30, "den": 1},
    "duration_frames": 60,
    "alpha_mode": "straight",
    "color_space": "srgb"
  },
  "entrypoints": [{
    "id": "title",
    "role": "overlay",
    "entry": "index.html",
    "output_ports": [{"name": "rgba", "type": "video_frame"}]
  }],
  "license": "Apache-2.0"
}
```

Declare the actual license of your package. An HTML overlay implements
`window.VidCraft.seek(frame)` and reads `window.__VCM_PROPS__` when it
needs input props. The overlay renderer supports `scene`, `video_source`,
`overlay`, `title`, `generator`, `composition`, and `audio_visualizer`.
Use straight or premultiplied alpha (`alpha_mode="straight"|"premultiplied"`)
and `srgb` color space for transparent output (`premultiplied` captures are
normalized to canonical straight RGBA before QTRLE encoding; non-sRGB stays
`UNSUPPORTED`). Declare project media slots (`video_slot`, `image_slot`,
`model_slot`) in `media_bindings`; mixed `model_slot` and footage slots are
validated together by `preflight_vcm_bindings`. Overlay and VCM clips also
support external alpha/luma track mattes via `set_clip_matte` /
`clear_clip_matte`, and narration-driven cue props (`narration_cues`,
`narration_words`) projected into clip-local frames (total serialized VCM
`props` bounded to 512 KiB with `allow_nan=False`).

Inside `window.VidCraft.seek(frame)`, read `window.__VCM_CONTEXT__` for the versioned frame
clock. Version 1 provides `frame`, `fps: {num, den}`, `timeSeconds`, `width`,
`height`, and the unsigned 32-bit runtime `seed`. Use the integer frame and
rational rate for scheduling. The display value `timeSeconds` is derived
from them. Author idempotent seeks for out-of-order frame previews.

The frame-fx executor handles `effect` and `transition` with required
`video_frame` inputs and an opaque output. Read [frame input](frame-fx.md)
before writing either role. The manifest accepts more port types than
individual renderers implement.

Use `codevideo(action="scaffold")` to generate a starter `manifest.json`,
`index.html`, `main.tsx`, and typed `vidcraft_primitives.{js,d.ts}` helpers, or
author manually and run `codevideo(action="build")` with the source `path`. Plain
HTML can be packed directly. TSX compilation uses the fixed Node/esbuild
toolchain; Tailwind CLI is only probed when `.css` files exist and `.d.ts`
declaration files are excluded from compilation inputs.
For a compiler error, inspect `details.diagnostic_code` and
`location.source_file`. If the compiler reports a position, the one-based
`location.line` and `location.column` identify it. The `column_encoding`
field identifies UTF-8 bytes for esbuild or UTF-16 code units for Tailwind.
Inspect or validate the built package, then request trust for its exact
`hash`. A person approves it locally with `vidcraft codevideo trust <hash>`.
Capture uses managed Chromium with network disabled.

For a portable editable build, set `retain_source=true` with `project_id`
on `codevideo(action="build")`. The result names an immutable project
module by its package digest. Project handoff includes that file.
`codevideo(action="library")` reports which packages retain source.

To revise a received module, run `vidcraft codevideo restore-source MODULE.vcm NEW_DIRECTORY`.
Edit the restored files and build with `retain_source=true` again. Request
approval for the new digest, preview frames, and use `set_vcm_module` in a
revision-pinned dry-run and commit. To revert, use timeline history. Retained
source is omitted from the browser working directory. Share a retained module
only when you intend to share its source and assets.
