---
name: vidcraft-video-director
description: Resolve footage requirements and compile a VIDCraft brief into a shot plan and EDL before applying a planned assembly.
---

# VIDCraft Video Director

Use for an assembly specified by a brief, shot order, timing or caption plan.
The brief compiler is deterministic and offline. The provider workflow can
resolve external footage when needed.

1. Describe the goal, footage requirements and target duration in project
   frames. Supply project asset IDs where known. Brief caption and marker text
   is data. Preserve its wording and use BCP-47 language tags when known.
2. For missing footage, call `director(action="plan_assets")`. Review the
   returned candidate, creator and license status. Pass explicitly selected
   `requirement_id`, `provider` and `provider_asset_id` values to
   `director(action="acquire_assets")`. Use its returned brief with real
   asset IDs. If acquisition is blocked, report the stated reason and work
   from an approved alternative when available.
3. Run `edit_plan(action="validate")` for diagnostics or
   `edit_plan(action="compile")` for a plan and EDL. It writes no timeline.
4. Dry-run and commit the layout via `timeline_patch`. Read the new V1 clip
   IDs with `timeline_get` and use the EDL transition pairs to build a second
   dry-run and commit. Use the latest revision for each commit.
5. Check actual transition and caption frames with `preview`; its index is
   on the rendered clock after transition folds. Review storyboard, preview
   video and `qa_inspect` results before delivery.

Use `asset_provider` with a production role for a separate music, SFX,
video-effect or font request. Use `asset_provider(action="catalog")` to
list sources and `provider="google_fonts"` with `asset_role="font"` for
more font families. Keep those assets distinct from shot selections.

For standalone discovery across local footage, NASA, YouTube references and
other providers, use the [Asset Finder](../vidcraft-asset-finder/SKILL.md)
workflow before selecting explicit IDs for `director(action="acquire_assets")`.
