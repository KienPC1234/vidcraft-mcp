---
name: vidcraft-asset-finder
description: Discover, compare and select licensed or local footage, images, audio, fonts and reference videos for a VidCraft project using existing providers, local media search and rights-aware acquisition.
---

# VIDCraft Asset Finder

Use when a creative brief needs media discovery: stock footage, open media,
scientific imagery, local footage, fonts, audio or reference videos. This
workflow prepares project-ready assets; it does not compile the timeline.

1. Clarify the creative need in structured terms: subject, action,
   environment, camera/motion, lighting, mood, orientation, target duration and
   production role. Prefer existing project assets first.
2. Call `asset_provider(action="capabilities")` (or `catalog`) to inspect
   providers, media types, categories, capabilities and configured status.
   Choose only providers that fit the brief; check whether required API keys
   are configured. Never ask for or print API keys.
3. Search eligible sources:
   - Local project footage: `asset_provider(action="search", provider="local_library", project_id=..., query="...")`
     (or Simple Mode `video_analyze(action="search", search_mode="local")`);
     empty query is allowed for local/NASA browse.
     Start lightweight (metadata/transcript); enable `filters.semantic=true`
     only when the existing local model is configured and useful.
   - One source: `asset_provider(action="search", provider=..., query=...)`.
   - Several sources: `providers=[...]` with bounded fan-out; inspect
     `diagnostics` for unconfigured, timed-out or rate-limited providers and
     keep usable results.
   - YouTube is reference-only: use `provider="youtube"` only for reference
     discovery. Single-provider YouTube search returns reference-only
     `candidates`; multi-provider search places them in `reference_candidates`.
     Never attempt to download, clip or acquire it.
4. Generate useful queries, not query floods. Keep the original query; add at
   most a few agent-provided variants or a structured `intent`; respect
   provider-specific search restrictions. Use Vietnamese or other languages
   as needed; local search handles diacritics and ASCII-folded queries.
5. Inspect top candidates with `asset_provider(action="inspect")` or `resolve`.
   Compare relevance reasons/warnings, resolution, orientation, duration,
   creator, license status, attribution and provenance. Do not treat unknown
   metadata as verified; report filter limitations honestly. Do not invent
   visual analysis.
6. Check rights before acquisition. `ALLOWED` can be acquired; `REVIEW_REQUIRED`
   needs explicit `allow_review_required=true` after reviewing terms;
   `DENIED`, `UNKNOWN` and reference-only results cannot be acquired. A search
   license filter is not final authorization.
7. Acquire authorized selections with `asset_provider(action="acquire")` and a
   real `project_id`/`intended_use`. Keep provenance and attribution; retrieve
   credits with `asset_provider(action="attribution")`.
8. Return usable project asset IDs and suggested scene matches. Use existing
   timeline/preview/QA tools for edits and delivery; do not insert media into
   the timeline during discovery.

Avoid duplicate footage across scenes, reuse local assets when they satisfy
the requirement, and avoid downloading several candidates when metadata is
enough. If a provider fails, continue with other eligible/local results and
surface the typed diagnostic.

Examples:

- Documentary: local data-center clips first, then configured stock/open
  providers and NASA for scientific shots; request 5–15 s landscape clips.
- Space explainer: NASA images/videos (review-required by default) plus
  Wikimedia; keep attribution and review third-party notices.
- Vietnamese vertical short: `"thành phố hiện đại"` with portrait/local-first
  search and 720×1280+ minimum dimensions.
- Local footage: search previously imported footage by transcript or metadata
  and return project-timebase frame ranges for editing.
- Product video: prefer existing high-resolution local assets; use fonts/audio
  from curated catalogs when already available.
- Reference discovery: YouTube videos for research only; ingest an authorized
  local file separately if you own the rights.
