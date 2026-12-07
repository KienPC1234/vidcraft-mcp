---
name: vidcraft-quality-review
description: Review VIDCraft timelines and rendered artifacts for technical defects, fallback behavior, rights and delivery compliance.
---

# VIDCraft Quality Review

1. Use `qa_inspect` on the revision to review preflight. With `strict=true`,
   named silent-loss warnings can block export. Record the exact code and
   recovery option. Each accepted `allow_fallbacks` code needs explicit
   approval of its consequence. Asset rights remain a separate gate.
2. Use `render_storyboard` for coverage, `preview` for critical output frames
   and `render_preview` for motion and sound. Re-request stale frames.
   Inspect transition endpoints/interiors, captions, and overlay edges.
3. Use `qa_inspect` with the completed artifact for delivery verification.
   Use scopes and audio checks when they answer the review question.
   Check codec, dimensions, rate, duration, sound, and credits against
   the requested deliverable. Treat blur, exposure and clipping reports as
   measurements tied to the artifact and timestamps.
4. For regressions compare the same revision, sources, toolchain and settings.
   A queued job, cached frame from an old revision or partial output cannot
   establish that the current deliverable passed.
