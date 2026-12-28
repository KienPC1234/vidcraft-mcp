# Release Notes

This file records verified release-facing changes on the Creator Experience
work. It never claims verification for a platform, tool, or human evaluation
that was not actually executed on the recorded environment.

## Unreleased (branch `feat/creator-p10-p12`)

### Phase P10 — Advanced Versioning and Project Handoff (`DONE`, Linux)

- Independent non-destructive project variants and immutable named snapshots
  via `src/vidcraft/app/variants.py` and `vidcraft variants`
  (`list`, `create`, `patch`, `snapshot`, `restore`, `diff`, `sync`, `revert`).
- Deterministic structured timeline diff (`timeline_diff`/`diff_variants`) and
  offline visual A/B frame diff (`visual_frame_diff`/`frame_diff`).
- Selective cross-variant sync (`selective_sync`, default `scope=captions`)
  that replaces caption tracks while preserving audio tracks byte-for-byte in
  the timeline model; divergent edits raise `CONFLICT` instead of auto-merging.
- Additive TikTok, YouTube Shorts, and Instagram Reels delivery/safe-zone
  profiles in `src/vidcraft/resources/formats.yaml`. The legacy `presets/`
  mirror mentioned in the original P10 note was removed in the nextgen
  cleanup; `src/vidcraft/resources/` is now the only copy.
- Structured missing-media, relink, delivery/safe-zone, and portable
  validation reports in `src/vidcraft/app/maintain.py`, plus offline package
  validation (`vidcraft validate-package`) and safe import into a fresh
  workspace (`vidcraft import-package`).
- Additive optional `variants` / `snapshots` metadata in
  `.vidcraft/project.json`; legacy Wave 1-13 manifests and root-level
  `timeline.json` projects load unchanged.
- New CLI inspection helpers: `vidcraft delivery`, `vidcraft missing-media`,
  `vidcraft validate-package`, `vidcraft import-package`, `vidcraft variants`.
- Full Mode remains `42` tools and Simple Mode remains `10` compact tools
  under its existing schema/size gate.

### Phase P11 — Cross-Platform Hardening and Release (`PARTIAL`)

Verified on Linux (`x86_64`) in this worktree:

- Unicode/space workspace paths, legacy/migration compatibility, missing
  media/dependency failure injection, long-running job cancellation and
  interrupted-job recovery semantics, CLI setup/doctor/demo smoke, and doc
  link audit covered by `tests/test_p11_hardening.py`.
- Fresh offline wheel build, isolated venv install with cached dependencies,
  installed CLI setup smoke, and uninstall smoke covered by the same test
  module.
- Release notes, migration guide, rollback guide, updated status matrix, and
  RFC gate documentation added.

**Not verified (`NOT_VERIFIED`):**

- Native Windows CI on this branch/commit.
- macOS runtime, packaging, and UI checks.
- Human usability evaluation and consented natural Vietnamese speech
  listening evaluation.
- Full Flagship Workflows A/B/C E2E on this branch (their P06/P08 feature
  dependencies are not present in this worktree); no claim is made here.

### Phase P12 — Optional Ecosystem Expansion (`DEFERRED`)

- No marketplace, plugin SDK, or template SDK was built.
- Added the RFC gating framework in [docs/rfcs/README.md](rfcs/README.md)
  with a `DEFERRED` template
  [docs/rfcs/RFC-0000-template.md](rfcs/RFC-0000-template.md).

### Upgrade, migration, and rollback

See [MIGRATION_GUIDE.md](MIGRATION_GUIDE.md) and
[ROLLBACK_GUIDE.md](ROLLBACK_GUIDE.md).
