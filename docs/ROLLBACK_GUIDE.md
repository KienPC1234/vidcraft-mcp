# Rollback Guide

Rollback is local and non-destructive. Original footage, main
`.vidcraft/timeline.json`, and revision snapshots (`timeline.vN.json`,
`assets.vN.json`) are never deleted by rollback steps below.

## Scope of this branch

Everything added in Creator Experience P10-P12 is additive:

- new module `src/vidcraft/app/variants.py`;
- additive functions/metadata in `src/vidcraft/app/maintain.py`,
  `src/vidcraft/storage/store.py`, `src/vidcraft/app/service.py`, and
  `src/vidcraft/cli.py`;
- additive profiles in `src/vidcraft/resources/formats.yaml` (single canonical
  file; the legacy `presets/` mirror was removed on the nextgen branch);
- documentation/tests and optional `variants`/`snapshots` metadata under
  `.vidcraft/`.

No SQLite schema migration, no new dependency, and no MCP tool schema change
is required. Existing `42`-tool Full Mode and `10`-tool Simple Mode surfaces
remain intact.

## Code rollback

1. Stop running MCP servers that use this workspace.
2. Revert the branch commits (or switch back to the prior branch/commit) for
   `src/vidcraft/app/variants.py`, `src/vidcraft/app/maintain.py`,
   `src/vidcraft/storage/store.py`, `src/vidcraft/app/service.py`,
   `src/vidcraft/cli.py`, `src/vidcraft/resources/formats.yaml`, and the
   P10/P11 docs/tests. To roll back only the nextgen cleanup, restore the
   deleted `presets/*.yaml` mirror and the optional `src/vidcraft/remotion/`
   adapter independently of P10/P11.
3. Remove `variants`/`snapshots` from `.vidcraft/project.json` if desired;
   older clients ignore them anyway. Do **not** delete `.vidcraft/timeline.json`,
   `timeline.vN.json`, `assets.vN.json`, or `source/`.
4. Keep or delete `.vidcraft/variants/` and `.vidcraft/snapshots/` — they are
   inert files for older clients. Deleting them does not touch main timeline or
   media.
5. Re-run `uv run --no-sync pytest tests/core` (and the project regression
   suite on your host) to confirm the prior code still passes.

## Project-level rollback (without changing code)

- Main timeline: restore a named snapshot with
  `vidcraft variants restore <project_id> <snapshot>` or revert with the
  existing monotonic history (`timeline_history(action="revert",
  revision=N)`). Both create a new revision; snapshots and originals remain.
- Variant: `vidcraft variants revert <project_id> <variant> <revision>` creates
  a new variant revision from the prior variant history file; the base
  timeline and other variants are untouched.
- Captions-only sync: selective sync never modifies audio tracks. To undo a
  sync on the target variant, revert that variant to its previous revision or
  restore a pre-sync snapshot.

## Package/import rollback

`vidcraft import-package` refuses to overwrite an existing project folder and
writes only into the fresh workspace. To undo an import, delete the imported
project folder from the receiving workspace (after confirming you do not need
it) — the source ZIP and original workspace are unaffected.

## Platform and environment limits

Rollback steps are verified on Linux in the P11 test suite. Native Windows
and macOS execution remain `NOT_VERIFIED` on this branch; follow the same
path-based steps and verify locally. If a release claim must be withdrawn,
revert the affected docs/claims first (`docs/STATUS.md`,
`docs/RELEASE_NOTES.md`) and record the date and reason rather than deleting
history.
