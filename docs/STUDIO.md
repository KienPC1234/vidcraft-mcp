# VidCraft Studio Web UI

VidCraft Studio is an **opt-in, local-first browser review studio** for the
VidCraft editing engine. It lets a creator watch the current preview, step
frame-by-frame, inspect a read-only timeline, browse assets and waveforms,
leave frame-pinned comments for the AI Agent, compare revisions, approve a
revision, and export an MP4 using a selected delivery profile.

Studio requires only Python + FFmpeg + a browser. There is no Node runtime,
no cloud service, no telemetry, and no network access.

## Launch

```bash
vidcraft studio                  # ephemeral loopback port, opens browser
vidcraft studio --port 8765      # fixed loopback port
vidcraft studio --project <id>   # open a specific project in the UI
vidcraft studio --no-open        # print the URL/token without opening a browser
```

Studio binds `127.0.0.1` only. Each launch prints a fresh bearer token:

- **Header auth** (API calls): `X-VidCraft-Token: <token>` (also accepts
  `Authorization: Bearer <token>`).
- **Initial UI URL**: `http://127.0.0.1:<port>/?token=<token>` — the bundled
  JavaScript keeps the token in memory and sends it as a header for API calls.
- **Media elements** (`<video>`, `<img>`): the token may be passed as a
  `token=` query parameter for `/api/media/stream` and `/api/frame` because
  browser media elements cannot attach custom headers.

Request lines are never logged, and secrets never appear in responses.

## Security model

- Loopback binding enforced (`StudioServer` rejects `0.0.0.0`/`::`).
- Constant-time token comparison on every data route.
- Strict query parsing: unknown/duplicate parameters return `400 SCHEMA`.
- Strict project-id validation via `vidcraft.storage.project_id`.
- Path confinement: every streamed artifact resolves inside the project folder
  (`renders/`, `exports/`, or copy-mode `source/`); symlink escapes and `..`
  traversal are rejected with a typed `POLICY` error.
- Static assets are served from an allowlist (`index.html`, `app.js`,
  `styles.css`) confined to `src/vidcraft/studio/static/`.
- Static responses carry a restrictive CSP (`script-src 'self'`,
  `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, and
  `Referrer-Policy: no-referrer`.
- Request bodies are bounded to 1 MiB; media streams support only single
  HTTP byte ranges and cap file size (512 MiB).
- Errors are typed JSON envelopes (`ok:false, error:{code,message,...}`), never
  tracebacks or host paths.

## HTTP API

All `/api/*` routes require the token unless noted. Responses are JSON envelopes
(`{"ok": true, ...}` or `{"ok": false, "error": {...}}`).

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/health` | Public health descriptor (`vidcraft-studio`, loopback, route list) |
| `GET` | `/` and `/assets/*` | Bundled dark-theme static UI |
| `GET` | `/api/projects` | Workspace projects + available project profiles |
| `GET` | `/api/project?project_id=` | Project revision, manifest/template/brand kit, asset browser data, revisions |
| `GET` | `/api/timeline?project_id=&revision=` | Read-only timeline summary: tracks, clips, transitions, markers, duration |
| `GET` | `/api/frame?project_id=&revision=&frame=&quality=` | Bounded PNG frame render (reuses preview service/cache) |
| `GET` | `/api/media/stream?project_id=&revision=&kind=&asset_id=` | Bounded preview video/export/audio/source stream with `Range` support (`206`, `416`) |
| `GET` | `/api/waveform?project_id=&revision=&kind=&asset_id=&bins=` | Normalized peak JSON decoded offline with FFmpeg (bounded first 60 s) |
| `GET` | `/api/jobs?project_id=&limit=` | Recent jobs for the project with stage/progress/status |
| `GET` | `/api/jobs/{job_id}?project_id=` | One job snapshot |
| `POST` | `/api/jobs/{job_id}/cancel?project_id=` | Cooperative cancel of a queued/running job |
| `POST` | `/api/render/preview` | Queue a preview render job (`revision`, optional `resolution`, `wait_ms`) |
| `GET` | `/api/revisions?project_id=` | Revision history with per-revision summary |
| `GET` | `/api/revisions/diff?project_id=&from=&to=` | Structured diff: clips/tracks added/removed/changed, duration, template |
| `GET` | `/api/comments?project_id=&revision=` | Frame comments for a revision |
| `POST` | `/api/comments` | Persist a frame-pinned comment for a revision |
| `GET` | `/api/approval?project_id=&revision=` | Approval state for a revision |
| `POST` | `/api/approval` | Record `approved` or `changes_requested` |
| `GET` | `/api/export/profiles` | Delivery profile picker (`standard`, `tiktok`, `shorts`, `reels`, `1080p`, `4k`) |
| `POST` | `/api/export` | Export current approved revision using a profile and optional subtitles/strict QA |

### Stream range semantics

`/api/media/stream` supports `bytes=start-end`, `bytes=start-`, and
`bytes=-suffix` with `Accept-Ranges: bytes`, `Content-Range`, and `206 Partial
Content`. Invalid or unsatisfiable ranges return `416` with `Content-Range:
bytes */<size>`. Preview artifacts are `renders/preview_r<rev>.mp4` (plus
delivery-tagged variants); exports are `exports/export_r<rev>.mp4`; audio-only
exports are `exports/audio_r<rev>.m4a`.

## Frontend features

The self-contained UI (`src/vidcraft/studio/static/index.html`,
`styles.css`, `app.js`) provides:

- HTML5 player controls: play/pause, seek slider, previous/next frame, time and
  frame readouts, and PNG frame fallback when no preview MP4 is rendered yet.
- Read-only multi-layer timeline with ruler, track lanes, clip selection
  details, and a click-to-seek playhead.
- Audio waveform canvas backed by peak JSON.
- Asset browser with kind/status/dimensions/duration and offline flags.
- Render job panel with live progress bars, stage/error labels, and cancel
  buttons, plus a one-click **Render preview** action.
- Revision history list, before/after revision selectors, diff summary, and a
  side-by-side frame comparison toggle.
- Frame-pinned comment form (author, verdict, text) and clickable comment list
  that jumps to the pinned frame/revision.
- Approval workflow (`Approve revision`, `Request changes`) and export profile
  picker with subtitle and strict-QA toggles.
- Keyboard shortcuts: `Space`/`K` play/pause, `←`/`→` frame step, `Shift+←/→`
  jump 10 frames, `Home`/`End`, `C` focus comment box, `R` refresh.
- Loading bar, status live region, error banner (`role="alert"`), empty states
  for projects/assets/timeline/comments/jobs/revisions, skip link, focus-visible
  styling, ARIA labels/progressbars, reduced-motion support, and responsive
  layouts for tablet/mobile.

## Comments ↔ MCP review loop

Studio comments are stored through the existing subjective review storage
(`meta/creative_reviews.json`) using
`vidcraft.app.director_revision.attach_revision_comment`. The typed
`CreativeReviewIn` model gained additive optional fields:

- `frame: int | None`
- `timestamp_ms: int | None`
- `comment_id: str`

Existing MCP review tools read the same file:

- `director(action="attach_creative_review")` writes a review entry that Studio
  displays in the comment list.
- `director(action="post_edit_qa")` returns `creative_reviews` for the current
  revision.
- Simple Mode `video_status` includes `creative_reviews` for the current
  project revision.

Comments on historical revisions are accepted when a timeline snapshot exists,
so before/after review notes stay pinned to the revision they describe.

## Approval and export

Approval decisions are persisted per project/revision in
`meta/studio_state.json`. `/api/export` refuses to export the current revision
unless it has an `approved` decision (`409 CONFLICT`). Export profiles reuse the
same delivery overrides as Simple Mode's `video_export`:

| Profile | Delivery overrides |
|---|---|
| `standard` | project canvas/timebase defaults |
| `tiktok` / `shorts` / `reels` | `resolution=1080p`, `fps=30` |
| `1080p` | `resolution=1080p` |
| `4k` | `resolution=4k` |

Exports run on the existing single background worker; Studio returns the job
handle and polls `/api/jobs`.

## Isolation and rollback

- `src/vidcraft/mcp/**` never imports `vidcraft.studio`; importing
  `vidcraft.mcp.server` or `vidcraft.cli` does not load the Studio package.
- `vidcraft studio` is the only entry point that starts the Studio HTTP server.
- Removing the `studio` CLI command and the `src/vidcraft/studio/` package
  restores the exact prior MCP/CLI behavior; timelines and projects are
  untouched because Studio only writes review/approval metadata and delegates
  export to existing render jobs.

## Known limitations

- Direct source streaming serves only assets physically inside the portable
  project folder (copy mode). Link-mode media outside the project folder is
  not served directly by Studio; rendered preview/export artifacts work.
- Static logo opacity below 1.0 is not rendered by the overlay transform; P04
  template compilation reports a warning instead of silently faking it.
- Native Windows/macOS browser verification remains part of P11 cross-platform
  hardening; the Playwright Chromium test in this baseline ran and passed on
  Linux.
