# Engineering priorities

Use [current status](../STATUS.md) for verified behavior and
[engineering history](HISTORY.md) for past checkpoints.

| Priority | Work | Acceptance evidence |
|---|---|---|
| 1 | Validate native Windows and macOS preview, export, jobs, project storage, fonts and browser workflows | Recorded CI runs or equivalent native test runs on the current revision |
| 2 | Verify Chromium native sandbox where supported and implement the browser helper wrapper | Real isolation evidence and typed refusal on missing prerequisites |
| 3 | Expand V2 parity one delivery case at a time | V1/V2 artifact comparison for frame count, timing, pixels and audio before promoting a feature |
| 4 | Extend VCM transition coverage for shared neighbors and dynamic styling | Playback evidence for chained transitions, static and dynamic placement, and explicit audio-track timing |
| 5 | Verify configured Pexels and Pixabay paths | Live search, verified acquisition, and stored rights evidence without logging credentials |

Use the [regression commands](../../CONTRIBUTING.md#checklist-before-pr).
Record supported subsets or newly verified platforms in [current status](../STATUS.md).

## Editor and workspace follow-up

| Work | Acceptance evidence |
|---|---|
| Making an editable handoff with mounted sequences | A project with a transitive mount opens and renders in a fresh workspace from the packaged dependencies, with an explicit report for external linked media |
| Binding review to the whole render input | QA and export agree on the parent revision, mounted revisions and asset inputs. A child edit after QA requires a new review |
| Matching SRT to the delivered timeline | Cues after native and VCM overlap transitions match the delivered caption frames, including a cue crossing a transition boundary |
| Managing tracks through typed edits | Agent can remove empty tracks, reorder layers and mute supported tracks. Preview and delivery agree on track visibility and audio behavior |

See the [3D Code Video assessment](VIDEO_3D.md) for the proposed first 3D
overlay and the release evidence it needs.
