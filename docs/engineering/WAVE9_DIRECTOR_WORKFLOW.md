# WAVE 9 Video Director workflow (assembled from existing tools)

This is the honest end-to-end workflow an external AI agent can run. The engine
is deterministic; creative selection stays with the agent/human. `edit_plan`
never writes the timeline and never calls a provider or LLM.

## Inputs

- A project (`project_create` / `project_open`) in the workspace.
- A brief (goal, target frames, aspect, captions, markers, transitions).
- Optional provider keys configured in the local Settings GUI (never passed to
  MCP).
- Local assets already ingested, or provider candidates to acquire.

## Steps

1. **Inspect local media** — `asset_inspect`; for project-local search use
   `footage_search` (this is NOT stock discovery).
2. **Discover stock (optional)** — `asset_provider` `action="search"`,
   `media_type`, query, orientation, resolution/duration filters. Review
   creator, dimensions, page URL, license status, attribution and ranking
   signals. Search downloads nothing.
3. **Resolve one item (optional)** — `action="resolve"` for the numeric provider
   asset id. Pixabay has no documented single-item endpoint; it resolves from
   the bounded search item cache.
4. **Approve under policy** — `action="approve"`. Default accepts `ALLOWED`
   only. `REVIEW_REQUIRED` needs `allow_review_required=true` after reviewing
   the terms/identifiable people/trademarks. `DENIED`/`UNKNOWN` never pass.
5. **Acquire + ingest** — `action="acquire"` with `project_id` and
   `intended_use`. Only a provider-returned, allow-listed HTTPS URL is fetched;
   media/MIME/SHA-256/quota/provenance are verified and the existing manifest
   assigns the asset id. No URL parameter exists.
6. **Build the brief** — put the resulting **manifest asset id** (never a
   provider URL/path) into `EditBrief.footage`, with integer frames, BCP-47
   caption/marker tags, transition id/frames.
7. **Compile** — `edit_plan action="validate"` then `"compile"`. Typed errors
   name the bad field; nothing is written.
8. **Apply** — `timeline_patch` `dry_run=true`, then commit with the same
   `base_revision` and a fresh `request_id`. All-or-nothing.
9. **Wire transitions** — `timeline_get`, then a second patch with
   `set_transition` using the committed clip ids.
10. **Inspect frames** — `preview action="frame"` at first/last, clip
    boundaries, transition interiors and caption windows. `frame_index` is the
    rendered/output clock; a stale result is never current. Use
    `render_storyboard` for an overview.
11. **Strict QA** — `qa_inspect strict=true`; fix named blocks or explicitly
    accept a fallback code after review.
12. **Export** — `render_export strict=true`, poll `job_get`, then
    `qa_inspect` with the artifact for post-export verification.
13. **Revise** — user feedback / QA codes / preview inspection → new typed ops
    → dry-run patch → preview → strict QA. Never rewrite `timeline.json`.

## What is verified in Wave 9

- Steps 1, 6–13 (local/advisory path) are covered by the Wave 8 Director E2E
  and the Wave 9 preview/strict tests.
- Steps 2–5 are covered by **offline** provider/security/ingest tests and the
  `asset_provider` MCP test. **Live Pexels/Pixabay verification is
  NOT_VERIFIED** (no real key used).
- The agent must choose candidates; the engine does not infer relevance
  semantically beyond deterministic token/orientation/resolution signals. CLIP
  reranking is optional and not part of this workflow.

## Gaps (do not overclaim)

- No automatic "brief → candidate → acquired asset" loop inside `edit_plan`.
- No live provider run.
- No continuous playback; `preview` is frame scrubbing.
- VCM Wave 9 hybrid cases remain typed refusals.
