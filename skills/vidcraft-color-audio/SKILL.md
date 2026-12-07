---
name: vidcraft-color-audio
description: Grade VIDCraft shots, clean dialogue, mix explicit audio tracks and check delivery loudness.
---

# VIDCraft Color & Audio

Choose the color delivery intent before authoring transforms. Check
`effect_inspect` for the desired look and `op_inspect` for typed parameters.
Use a dry-run patch and compare representative source and output frames.

Place dialogue and music on explicit audio tracks. Use typed audio ops such
as `set_eq`, `set_audio_clean`, `set_ducking` and `set_loudness` as needed.
Check which cleanup backend is configured. Keep linked stereo channels
and the intended dialogue-to-music balance when adjusting gain.

Use `render_preview` for listening and `qa_inspect` on the actual output.
Report measured loudness or clipping when available. Production delivery
uses v1. Experimental slice parity depends on the supported policy subset.
