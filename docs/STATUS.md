# Current capabilities and release status

The Wave 12 Linux integration candidate on `feat/wave12-production` passed
1,671 tests with 7 skipped (0 failures) across four Linux shards on
2026-12-09. The prior Wave 11 baseline at `39c7d5f` (`c099729` CI) passed
Linux and Windows CI integration. Wave 12 awaits native Windows CI
verification and human listening evaluation (`CANDIDATE_WITH_LIMITATIONS`).
[CI baseline](https://github.com/KienPC1234/vidcraft-mcp/actions/runs/48026205712)

Native Windows browser and delivery checks run in the manual integration
workflow. [Regression commands](../CONTRIBUTING.md#checklist-before-pr)

| Workflow | Verified behavior | Boundary |
|---|---|---|
| Core edit | Atomic typed patches and history, rational frame timing, immutable media ingest, nested sequences and manual multicam | Inspect the current revision and use dry-run before commit |
| Workspace handoff | Portable project discovery, revision-aware retarget and revert, and ZIP handoff for transitive mounts with per-project checksums | Relink external media in the receiving workspace |
| Production delivery | V1 FFmpeg renders preview and final video, plus audio-only output and SRT. Commercial rights checks run before queueing. QA can pin timeline and manifest inputs with a review token | Host codec, font and acceleration support comes from capability checks |
| Interactive preview | MCP PNG screenshots and frame diagnostics for editable 2D and compatible 3D overlays. V2 renders eligible frames directly, including up to two simple VCM overlay layers; mattes and complex scenes route explicitly to `v1-preview` | Complex scenes, track mattes, dynamic motion/grades, and captions use the V1 reference preview. Use a preview video for audio and motion |
| RenderIR v2 slice | Opt-in cuts, crossfades, constant speed, exact VFR frame selection, static image overlays, gain, supported duck/loudness, static timed captions and attached fonts | Production delivery still uses v1. Track mattes, dynamic grades, masks, motion, HDR, browser VCM nodes and karaoke remain outside the slice subset |
| Code Video | Managed Chromium renders approved artifacts under unified isolation (`ISOLATION_REQUIRED`, `ISOLATION_BEST_EFFORT`, `TRUSTED_LOCAL_ONLY`). Straight and premultiplied sRGB alpha, H2 media slots, frame-input effects/transitions, mixed GLB+footage bindings, and alpha/luma track mattes (`set_clip_matte`) work with required bindings and exact-hash approval | Plain Chromium requires the local runtime. Clip speed/effect stacks on VCM, non-sRGB color spaces, and overlapping sequential shared-clip transitions stay gated |
| 3D Code Video | Product Orbit supplies preview and dry-run inputs for a bound GLB with frame-indexed camera, yaw, lighting, translation and scale. The keyless Khronos provider offers five pinned CC0 models | Requires WebGL2 and supported embedded GLB textures. Model meshes use their static pose. Object transforms require a v3 Product Orbit package |
| VCM neighbor transition | One overlay marker can consume one matching native overlap. Static side placement and explicit audio-track timing work | Primary video supplies picture. Route audible source material through an explicit audio track |
| Thumbnails | Pillow stills and managed-browser HTML/TSX capture, editable variants and footage frame binding under unified browser isolation | Browser capture needs managed Chromium; TSX and Tailwind also need their build toolchain |
| Asset acquisition | Live examples for Wikimedia Commons, Internet Archive, Openverse and Production Library. Google Fonts provides a locally searchable pinned OFL catalog. Provider provenance and export credits are recorded | Pexels/Pixabay live verification needs local keys. Review-required and unsupported sources remain subject to license policy |
| Optional media analysis | Local multilingual speech and cross-language transcript search, timestamped CLIP matches, YOLO boxes, classical signals, CPU speech cleanup, and offline Faster Whisper forced alignment (`media/align.py`) | Configure weights explicitly. Synthetic evaluation only (`human_naturalness_claim: false`); human multi-accent recordings remain unverified |
| Local speech | `speech_synthesize` queues verified WAV synthesis with process-tree cancellation. eSpeak NG is a comparison voice. Optional offline VieNeu Turbo CPU runs via a persistent warm isolated worker (`3.32x` benchmark speedup, stat+SHA256 guarded, crash auto-recovery) | Separate local runtimes and an operator-managed model cache are required. Human listening evaluation of naturalness and prosody remains open |
| Director revisions | `revision_plan` evaluates projected post-edit preflight (including `image_adjust`), `narration_plan` drives karaoke captions and VCM `animation_cues` from verified alignment, `post_edit_qa` checks samples/diffs/`post_export`, and `attach_creative_review` stores separated subjective reviews | Engine does not judge aesthetics autonomously; narration rejects overflow conflicts cleanly instead of auto-stretching |
| MCP job efficiency | `job_get(..., wait_ms=...)` uses condition-variable waiting with FastMCP progress notifications, `vidcraft://jobs/...` resource updates, and synchronous zero-poll cache hits (`84.55%` poll reduction measured) | Non-subscribing clients use bounded `wait_ms` polling |
| Resumable STT | Local Faster Whisper CPU can checkpoint bounded windows and attach the complete transcript for paginated review, preserving word confidence and non-overlapping timestamps | Long-form natural-speech accuracy and human listening evaluation remain open |

## Isolation and platform coverage

Approved package hashes, managed Chromium, unified isolation policy
(`VIDCRAFT_BROWSER_ISOLATION`), and browser request/WebSocket guards apply across
Code Video preview, timeline delivery, VCM frame-fx, thumbnails, and scene
runtime. On Linux, `bwrap`, `prlimit`, and user `systemd-run` cgroup v2 scopes
isolate Chromium namespaces and enforce memory/task/CPU/wall budgets with
process-group teardown (`Driver` runs outside `bwrap` with scrubbed env).
Windows ships `WindowsJobObject`, 64-bit Win32 memory queries, and
process-tree kill, while AppContainer remains unimplemented and
`ISOLATION_REQUIRED` fails closed with `SANDBOX_UNAVAILABLE`. macOS remains
`NOT_VERIFIED`. See the [Wave 12 security review](engineering/WAVE12_SECURITY_REVIEW.md)
and [Wave 12 release gates](engineering/WAVE12_RELEASE_GATES.md).

CI includes core tests on Linux and Windows. The automatic integration
suite is sharded on Linux with managed Chromium. Manual CI dispatch runs
the sharded integration suite on both systems. [CI workflow](../.github/workflows/ci.yml)

## Evidence

- A separate Linux CPU run used an English query to retrieve timed Japanese,
  Arabic and Hindi cues through MCP and verified cache reuse and reindexing
  after an edit. Whisper Small and Turbo processed synthesized French,
  Spanish, Arabic and Hindi speech. Paused French–Spanish speech produced
  cues in both languages. Recognition still missed words, and one Arabic
  result was repetitive. Segment review flags are available for cases like this.
  [Source review workflow](MCP_WORKFLOW.md#review-source-media)
- A local Linux CPU smoke used cached Whisper Tiny/Small, OpenCLIP ViT-B/32,
  and YOLOv8n. MCP stdio returned the review PNG and timed transcript for a
  video with a delayed audio stream. Whisper Small recognized more of the
  reference text in the synthesized
  Vietnamese sample but both models made errors. CLIP located the bus in a
  two-scene clip and YOLO detected the bus and people in its sample image.
  On this host, processing eight CLIP frames took a median of 0.58 s with
  one frame per inference and 0.37 s in one batch (three runs each).
  In a separate targeted search on the four-second clip, the cold job took
  9.14 s including model load and a warm repeat took 0.08 s. These samples
  do not measure accuracy over production footage.

- MCP stdio verified project creation, image ingest, dry-run and commit,
  preview, storyboard, strict QA, MP4 export with Vietnamese SRT, and ZIP
  handoff for one revision. [Editing and delivery workflow](MCP_WORKFLOW.md)
- The Khronos Avocado GLB was downloaded and checked against its pinned
  byte count and digest. Linux Chromium produced 360×640 transparent
  previews with repeatable out-of-order seeks. A separate regression
  renders a bound GLB through commercial export and checks provenance.
  [Product Orbit workflow](engineering/VIDEO_3D.md#product-orbit-workflow)
- MCP stdio verified the proposed Product Orbit patch, exact-hash trust,
  preview, storyboard, strict QA review token, a vertical MP4 and the editable
  ZIP. The ZIP contains the acquired GLB and the built module.
- Google Fonts was verified over MCP stdio on Linux. Be Vietnam Pro and
  Noto Sans Arabic were downloaded, attached and packaged with both OFL
  notices. The installed wheel includes the offline index and its notices.
  [Asset provider guide](ASSET_PROVIDERS.md#google-fonts)
- [Preview parity and latency](engineering/WAVE9_PREVIEW_BENCHMARKS.md)
- [Acquisition and the commercial-policy production demo](engineering/WAVE10_KEYLESS_ASSETS.md#production-library)
- [VCM media slot contract](VCM_MEDIA_SLOTS.md) and [speech cleanup evidence](AUDIO_CLEAN.md)
- [Outstanding engineering work](engineering/NEXT_ACTIONS.md) and [checkpoint history](engineering/HISTORY.md)
