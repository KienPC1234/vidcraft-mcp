# Migration Guide

This guide covers projects and workspaces created by earlier Waves
(1-13) and earlier Creator Experience phases when opened with this branch.

## Workspace and project compatibility

- **No mandatory migration.** `timeline.json` stays canonical and
  `.vidcraft/project.json` stays schema version `2` with strictly additive
  optional keys.
- Legacy projects created before P10 have no `variants` or `snapshots`
  sections in `.vidcraft/project.json`; they open unchanged. Variant/snapshot
  metadata is only added when you create one.
- Legacy v1 projects whose timeline lives at `timeline.json` (root of the
  project folder) remain readable; the next save writes the v2 layout under
  `.vidcraft/` as before.
- Timeline schema `3.0` is normalized to `3.1` on load by the existing
  migration; unknown legacy manifest keys are preserved.
- Existing `.vidcraft/branches/` snapshots continue to work unchanged.

## New optional metadata

Creating a variant or snapshot adds optional keys to `.vidcraft/project.json`:

```json
{
  "variants": {
    "shorts": {
      "name": "shorts",
      "file": ".vidcraft/variants/shorts.json",
      "revision": 1,
      "base_variant": "main",
      "base_revision": 2
    }
  },
  "snapshots": {
    "before_caption_edit": {
      "name": "before_caption_edit",
      "file": ".vidcraft/snapshots/before_caption_edit.json",
      "source": "main",
      "source_revision": 2,
      "label": "baseline"
    }
  }
}
```

Older clients that only read the known manifest keys ignore these fields.
Deleting the optional sections later leaves the main timeline and assets
intact.

## Delivery/safe-zone profiles

`src/vidcraft/resources/formats.yaml` gains additive profiles (the legacy
`presets/` mirror was removed in the nextgen cleanup):
`tiktok_vertical`, `youtube_shorts`, and `instagram_reels`. Existing profile
ids and canvas/timebase fields are unchanged. Safe-zone insets are
approximate UI reservations; preview burned-in captions against the live
platform before publishing.

## Portable handoff workflow

1. `vidcraft package <project_id> --out handoff.zip` (or
   `project_maintain(action="package")`).
2. `vidcraft validate-package handoff.zip` checks archive safety, manifests,
   timelines, and embedded asset hashes.
3. In a fresh workspace, `vidcraft import-package handoff.zip` extracts
   without overwriting existing project folders.
4. For link-mode external footage, run `vidcraft relink <project_id>
   --root <moved-footage-folder>`; candidates must match name/size and
   `sha256` when recorded. No file is trusted on name alone.

## CLI additions

Existing commands and MCP tool schemas are unchanged. New additive commands:
`vidcraft delivery`, `vidcraft missing-media`, `vidcraft validate-package`,
`vidcraft import-package`, and `vidcraft variants ...`.

## If you need to go back

See [ROLLBACK_GUIDE.md](ROLLBACK_GUIDE.md). Variant metadata is additive; a
client that only reads `.vidcraft/timeline.json` still sees the main project
revision with no conversion required.
