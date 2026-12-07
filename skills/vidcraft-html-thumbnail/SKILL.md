---
name: vidcraft-html-thumbnail
description: Create VIDCraft video covers and still variants with Pillow or managed Chromium HTML and TSX capture.
---

# VIDCraft HTML Thumbnail

Find the source asset with `asset_inspect` and select its frame with
`footage_storyboard` or `footage_inspect`. Reuse the same asset and source time
across variants unless the user needs different imagery.

- **Pillow stills.** Use `thumbnail(action="compile")` with a spec to check it,
  then `thumbnail(action="render")` for the output.
- **HTML/TSX.** Pass `source_kind` and `document`. Run the tool's compile check
  and use `thumbnail(action="preview")` for managed-browser capture.
  [Browser inputs and frame binding](references/browser-thumbnail.md)
- **Variants.** Use `thumbnail(action="package")` for the editable manifest
  and parameterized variants from the chosen path.

Check the actual capture at its intended scale for safe-area placement,
font coverage, legibility and the requested file format. If a runtime is
unavailable, explain the affected path before proposing a different design.
