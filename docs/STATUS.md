# Current capabilities and release status

Evidence is from local Linux runs on 2026-12-07. Full regression ran in four
shards on Python 3.11 and 3.14 (1,476 passed and 5 skipped on each).
Python 3.12 passed all 193 core tests.
Native Windows browser and delivery verification is still pending for
this checkout. [Regression commands](../CONTRIBUTING.md#checklist-before-pr)

| Workflow | Verified behavior | Boundary |
|---|---|---|
| Core edit | Atomic typed patches and history, rational frame timing, immutable media ingest, nested sequences and manual multicam | Inspect the current revision and use dry-run before commit |
| Workspace handoff | Portable project discovery, revision-aware retarget and revert, asset inventory preserved across history, ZIP handoff with linked asset IDs | Package mounted project folders separately |
| Production delivery | V1 FFmpeg renders preview and final video, plus audio-only output and SRT. Commercial rights checks run before queueing | Host codec, font and acceleration support comes from capability checks |
| Interactive preview | V2 direct frames for eligible edits and one active supported VCM overlay. V1 reference preview for complex scenes | PNG scrubbing gives frame evidence. Use a preview video for audio and motion |
| RenderIR v2 slice | Opt-in cuts, crossfades, constant speed, exact VFR frame selection, static image overlays, gain, supported duck/loudness, static timed captions and attached fonts | Production delivery still uses v1. Dynamic grades, masks, motion, HDR, browser VCM nodes and karaoke remain outside the slice subset |
| Code Video | Managed Chromium renders approved artifacts. VCM alpha overlays and host-bound media slots work. Frame-input effects and transitions work with the required bindings | Plain Chromium requires the local runtime. Clip speed/effect stacks on VCM, dynamic neighbor styles and shared transition sides remain gated |
| 3D Code Video | Product Orbit renders a trusted, project-bound GLB as an alpha overlay. The keyless Khronos provider offers five pinned CC0 models | Requires WebGL2 and supported embedded GLB textures. The template uses a static model pose and a frame-indexed orbit |
| VCM neighbor transition | One overlay marker can consume one matching native overlap. Static side placement and explicit audio-track timing work | Primary video supplies picture. Route audible source material through an explicit audio track |
| Thumbnails | Pillow stills and managed-browser HTML/TSX capture, editable variants and footage frame binding | Browser capture needs managed Chromium; TSX and Tailwind also need their build toolchain |
| Asset acquisition | Live examples for Wikimedia Commons, Internet Archive, Openverse and Production Library. Google Fonts provides a locally searchable pinned OFL catalog. Provider provenance and export credits are recorded | Pexels/Pixabay live verification needs local keys. Review-required and unsupported sources remain subject to license policy |
| Optional media analysis | Local classical signals, optional STT/CLIP/YOLO, and CPU speech cleanup | Configure and fetch optional models explicitly. Detector signals need review |

## Isolation and platform coverage

Approved package hashes, managed Chromium and browser request guards apply
to Code Video rendering. Bubblewrap can isolate the Linux build worker.
A browser request for an OS helper wrapper returns `SANDBOX_UNAVAILABLE`.
`VIDCRAFT_CHROMIUM_SANDBOX=1` requests Chromium's native sandbox. The local
Linux host refused launch in that mode, and the runtime stopped.

CI includes core tests on Linux and Windows. The automatic integration
suite is sharded on Linux with managed Chromium. Manual CI dispatch runs
integration on both systems. [CI workflow](../.github/workflows/ci.yml)

## Evidence

- MCP stdio verified project creation, image ingest, dry-run and commit,
  preview, storyboard, strict QA, MP4 export with Vietnamese SRT, and ZIP
  handoff for one revision. [Editing and delivery workflow](MCP_WORKFLOW.md)
- The Khronos Avocado GLB was downloaded and checked against its pinned
  byte count and digest. Linux Chromium produced 360×640 transparent
  previews with repeatable out-of-order seeks. A separate regression
  renders a bound GLB through commercial export and checks provenance.
  [Product Orbit workflow](engineering/VIDEO_3D.md#product-orbit-workflow)
- Google Fonts was verified over MCP stdio on Linux. Be Vietnam Pro and
  Noto Sans Arabic were downloaded, attached and packaged with both OFL
  notices. The installed wheel includes the offline index and its notices.
  [Asset provider guide](ASSET_PROVIDERS.md#google-fonts)
- [Preview parity and latency](engineering/WAVE9_PREVIEW_BENCHMARKS.md)
- [Acquisition and the commercial-policy production demo](engineering/WAVE10_KEYLESS_ASSETS.md#production-library)
- [VCM media slot contract](VCM_MEDIA_SLOTS.md) and [speech cleanup evidence](AUDIO_CLEAN.md)
- [Outstanding engineering work](engineering/NEXT_ACTIONS.md) and [checkpoint history](engineering/HISTORY.md)
