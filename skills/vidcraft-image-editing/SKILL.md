---
name: vidcraft-image-editing
description: Apply non-destructive adjustments to imported still images in VIDCraft and export derived stills or collage grids.
---

# VIDCraft Image Editing

Resolve image handles with `asset_inspect`. Use `op_inspect` for
`image_adjust` to see the stack, parameter ranges and edit modes. Dry-run the
ops and review the impact before committing. Originals remain immutable.

Use `project_maintain(action="export_images")` for derived stills. Supply
`asset_ids`, output format, quality and an approved destination as needed.
Use `project_maintain(action="collage")` for a grid, or the HTML Thumbnail skill
for designed, text-heavy covers and variants.

Compare the exported still with its source at the intended size. Report the
output format and path. Keep VCM frame-input roles separate from the still
adjustment stack.
