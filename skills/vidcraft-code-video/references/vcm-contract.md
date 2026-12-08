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
Use straight alpha and sRGB for transparent output. Declare project
media slots in `media_bindings`.

The frame-fx executor handles `effect` and `transition` with required
`video_frame` inputs and an opaque output. Read [frame input](frame-fx.md)
before writing either role. The manifest accepts more port types than
individual renderers implement.

Use `codevideo(action="build")` with the source `path`. Plain HTML can be
packed directly. TSX compilation uses the fixed Node/esbuild toolchain.
Inspect or validate the built package, then request trust for its exact
`hash`. A person approves it locally with `vidcraft codevideo trust <hash>`.
Capture uses managed Chromium with network disabled.
