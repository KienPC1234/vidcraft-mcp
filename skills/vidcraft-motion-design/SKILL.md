---
name: vidcraft-motion-design
description: Animate VIDCraft timeline clips with keyframes, transitions, layouts, PiP and nested timing.
---

# VIDCraft Motion Design

Read the current clip positions with `timeline_get`. Use `op_inspect` for
`motion_add`, `set_layout`, `set_transition` and any speed operations.
Check the selected transition with `effect_inspect` before drafting ops.

Author keyframes in integer frames. A transition consumes an overlap;
check handles and the rendered clock before timing an absolute overlay,
caption or bed. Dry-run the combined patch, then inspect transition endpoints
and an interior frame with `preview`. Use `render_preview` for playback.

Use Code Video when the asset itself needs an authored HTML/TSX animation.
Allowed VCM placement and layout are timeline operations. For frame-driven
effects use the VCM role and binding contract. If preflight rejects a
requested transform or combination, report the exact unsupported feature.
