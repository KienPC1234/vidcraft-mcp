# BÁO CÁO CUỐI WAVE 9 (checkpoint nội bộ, chưa push)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

> Báo cáo này là bản ghi kỹ thuật trung thực của checkpoint Wave 9. Mọi con số
> đo trên máy Linux hiện tại; không có tuyên bố Windows/macOS, GPU/4K hay
> provider live. Đã squash-merge vào **local `master`**, chưa push.

## 1. HEAD bắt đầu

`d6255e7ea6cee8d08b2ff500e61ae4b265fc8ebe` — khớp baseline đã nêu.
Baseline gate: `uv lock --check`, ruff clean, mypy clean (141 file), full suite
hoàn tất 0 failure / 5 skip môi trường (collect 1335).

## 2. HEAD cuối local

Code HEAD `3e44d30`; docs/final-report HEAD `66644cb` trên nhánh
`feat/wave9-integrate`, sau đó **squash-merge vào local `master`**. Full suite
chạy trên code HEAD `3e44d30`; một post-merge smoke chạy trên `master`.
Không push.

## 3. Worktrees / branches

| Worktree | Branch | Commit |
|---|---|---|
| `/tmp/opencode/wt-wave9-preview` | `feat/wave9-preview` | `635e360` |
| `/tmp/opencode/wt-wave9-assets` | `feat/wave9-assets` | `3b13efe` + `d4151e2` |
| `/tmp/opencode/wt-wave9-integrate` | `feat/wave9-integrate` | `fe38999` (local HEAD) |

Các nhánh cũ `/tmp/opencode/wt-wave8-*` vẫn giữ nguyên, không tái sử dụng làm
source of truth.

## 4. Phân công subagent

- **Agent B (asset discovery/acquisition)**: một general coding subagent, sở
  hữu duy nhất `src/vidcraft/providers/*` + 2 test asset. Kết quả: 7 module,
  41 test offline pass, ruff/mypy sạch. Orchestrator review, commit, merge.
- **Independent reviewer**: một explore subagent read-only audit toàn bộ diff
  preview/provider/strict/MCP. Báo cáo findings được tổng hợp ở §21.
- **Preview runtime**: orchestrator triển khai trực tiếp để giữ thống nhất
  frame clock/signature/scheduler contract giữa các layer; không dùng coding
  subagent thứ hai để tránh hai schema không tương thích.

## 5. Tính năng đã triển khai

### Preview (W9-02..09)
- `render_project_frame`: evaluator frame cấp project, clock = rendered/output
  timeline (cùng clock với `render_preview`/`render_export`).
- Backend `v2-slice`: compose một frame qua đúng `_frame_plan` +
  `_compose_output_frame` của streaming v2 renderer; không encode video.
- Backend `v1-preview`: fallback render một reference preview v1 đầy đủ,
  content-addressed, cho captions/VCM/grades/masks/motion/nested flattening.
  Không silent-omit; limitations được ghi rõ.
- Kết quả gồm project/revision/current revision, frame index, rational +
  display timestamp, width/height, pixel format, color profile, backend,
  cache hit/key, quality, content signature, warnings, limitations, render ms,
  stale, authored frame, PNG bytes (bounded).
- Quality `draft/standard/full` chỉ là raster budget; compose trên canvas rồi
  scale, không đổi timeline semantics.

### Cache (W9-05/06)
- Content-addressed disk + memory cache; key từ timing + visible clip bodies +
  asset SHA-256/edit-stack + VCM bindings + backend + quality + renderer
  version. Không dùng revision làm identity.
- Sidecar validation: byte count, SHA-256, PNG decode, width/height; sai =
  miss, quarantine. Atomic publish, bounded eviction, project invalidation.
- Audio-only edit và text ngoài frame không invalidate ảnh; transform/asset/
  transition timing thay đổi thì invalidate đúng phạm vi (timing đổi thì toàn
  bộ frame, correctness trước hit rate).
- Cache spec biên dịch bounded (8 project, giới hạn overlays/VFR stamps).

### Scheduler/session (W9-07/08)
- Worker preview riêng, bounded queue, priority rõ ràng, aging chống starvation.
- Latest-request-wins theo session scrub; coalescing theo request id; cancel
  running job khi shutdown; session idle expiry.
- Không preempt export; export worker FIFO của Wave 8 giữ nguyên.

### Transport (W9-10)
- Loopback-only `127.0.0.1`, token ngẫu nhiên per-start, chỉ `/health`,
  `/stats`, `/frame`; không có path/file/URL browsing; bounded concurrency;
  typed JSON errors; header revision/backend/cache/stale.
- CLI `vidcraft preview-serve` để client local dùng thật.

### Strict preflight (W9-20)
- `render/preflight_strict.py` nâng các warning mất tính năng thành block có
  thể phục hồi: effect no-op, transition thành hard cut, mask bị bỏ, adjust
  transform ignored, nested text/transition flattened, ramp approximate,
  font unresolved, license DENIED/UNKNOWN/REVIEW_REQUIRED (theo policy).
- `render_export(strict=true)` từ chối trước khi queue; `qa_inspect(strict=true)`
  trả report; `allow_fallbacks=[CODE]` là escape hatch tường minh.
- Mặc định `strict=false` giữ nguyên hành vi cũ.

### Asset discovery/acquisition (W9-11..16)
- Pexels/Pixabay adapters: search/resolve, normalize, deterministic ranking,
  TTL cache, pagination, 429 structured, key redaction.
- License states ALLOWED/REVIEW_REQUIRED/DENIED/UNKNOWN; stock mặc định
  REVIEW_REQUIRED; DENIED/UNKNOWN không bao giờ acquire; REVIEW_REQUIRED cần
  opt-in.
- `safe_fetch`: HTTPS, host allow-list, DNS resolve + reject private/loopback,
  IP-pinned connection (DNS rebinding defence), redirect revalidation, byte
  caps, compressed response refused.
- Acquire: provider-returned URL only, MIME/magic/Pillow/ffprobe verify,
  atomic staging, SHA-256, quota dưới project lock, existing ingest, manifest
  provenance, staging cleanup.
- MCP `asset_provider` một tool: search/resolve/approve/acquire/status.

## 6. Bug đã sửa trong quá trình tích hợp

- Guard kiến trúc `test_export_actuator_is_v1_only` cập nhật để cho phép
  preview evaluator đọc lowering nhưng vẫn cấm mọi delivery path; thêm assert
  preview không chạm `queue_render`/`mcp.tools`.
- `test_server_tool_set` cập nhật cho `preview` + `asset_provider` (40 tool).
- MCP `render_export` thêm `strict`/`allow_fallbacks` (additive, mặc định
  tương thích); drift guard cập nhật có chủ đích.
- Reference preview staging giữ suffix `.mp4` để ffmpeg chọn đúng muxer.
- Reference preview sidecar thêm byte/mtime check; VCM trust bit nằm trong
  signature để revoke trust không reuse preview cũ.
- Compiled-spec cache bounded theo overlays/VFR stamps.
- Scheduler shutdown set cancel cho running job (deterministic stop).
- Latest-wins chỉ áp dụng cho session scrub tường minh, không cancel lẫn nhau
  giữa các MCP call độc lập.
- Asset branch reset nhầm branch pointer sau checkpoint commit; orchestrator
  khôi phục `feat/wave9-assets` về `3b13efe`, thêm commit hardening `d4151e2`.

## 7. Tái sử dụng thay vì viết lại

`_frame_plan`/`_compose_output_frame` (v2), `lower_project`/`plan_to_slice`,
`ffmpeg_backend.render_project`, `prepare_codevideo_project`, `SourceDecoder`,
`qa.preflight`, `ingest_local`, `project_lock`, `SecretsStore`,
`storage.write_json`, `build_render_context`, toàn bộ timeline transaction.
Không có renderer thứ ba, không browser runtime mới, không LLM bắt buộc.

## 8. MCP contract thêm/đổi

- `preview` (mới): action frame/session_open/session_close/stats/cache.
- `asset_provider` (mới): action search/resolve/approve/acquire/status.
- `render_export`: + `strict`, `allow_fallbacks` (default false/[]).
- `qa_inspect`: + `strict`, `allow_fallbacks`.
- Không có tool shell/raw ffmpeg/fetch URL/file-write/SQL.

## 9. Preview capabilities theo level

- **Level 1 — frame scrubbing**: VERIFIED (MCP + transport + cache + stale).
- **Level 2 — revision-aware**: PARTIALLY_VERIFIED (cache invalidation,
  revision conflict, caption/transform edit; chưa có before/after VCM visual
  demo và chưa có GUI client đóng gói).
- **Level 3 — continuous playback**: NOT_IMPLEMENTED / không claim.

## 10. Asset provider verification

Implemented + offline-tested (mocked HTTP, 41 test). **Live Pexels/Pixabay:
NOT_VERIFIED** vì môi trường không có key (`settings_status` báo cả hai
`configured=false`). Mock không được tính là live verification.

## 11. Acquisition security

Offline tests pass cho: non-HTTPS/userinfo, host lạ, private/loopback DNS,
redirect từng hop, redirect loop, credential stripping cross-host, oversize
body/Content-Length, compressed response, HTML content-type, staging cleanup,
quota, max_bytes, MIME/magic, missing project. Residual: live TLS/CDN/provider
metadata chưa chạy; safe_fetch pin địa chỉ đầu tiên; body buffer theo cap.

## 12. License/provenance

Policy ALLOWED/REVIEW_REQUIRED/DENIED/UNKNOWN; default stock = REVIEW_REQUIRED;
DENIED/UNKNOWN hard stop; REVIEW_REQUIRED cần opt-in. Manifest lưu provider,
provider asset id, page URL, creator, license id/URL/status, attribution,
intended use, approval time, download time, SHA-256, asset id, source metadata.
Strict preflight chặn license chưa duyệt cho project commercial. Live license
metadata chưa kiểm chứng.

## 13. Director E2E

Wave 8 advisory brief→EditPlan→EDL→`timeline_patch`→render→QA→export vẫn
green trong full suite (`test_wave8_director_e2e`). Provider candidate chưa
được tự động chọn/acquire trong Director; workflow hiện tại là agent gọi
`asset_provider` rồi đưa manifest asset id vào `EditBrief.footage`. Gate G:
PARTIALLY_VERIFIED.

## 14. VCM integration

Không mở rộng VCM trong Wave 9. Audible transitions, alpha/premultiply
contracts, VCM motion/masks, shared-clip chaining vẫn là typed refusal của
Wave 8. Preview VCM đi qua fallback v1 (có code path), nhưng chưa có E2E visual
VCM trong checkpoint này. Gate I: NOT_IMPLEMENTED.

## 15. Test counts

- Full suite trên `1df2b8e` (preview + providers + hai MCP tool + docs):
  **1410 collected, exit 0, 5 skip môi trường → 1405 pass, 0 fail**.
- Checkpoint cuối (sau khi sửa toàn bộ P0/P1 của reviewer): **1423 collected,
  exit 0, 5 skip môi trường → 1418 pass, 0 fail** (code HEAD `3e44d30`,
  docs HEAD `f4d5a10`). Focused Wave 9 + surface + provider: **110 pass**,
  ruff/mypy sạch.
- Baseline master: 1335 collect, 0 fail, 5 skip.

## 16. Skip / blocked

- 5 skip môi trường (không đổi so với baseline; không thêm skip/xfail mới).
- Live provider (Gate E/F) blocked vì không có key.
- VCM hybrid (Gate I), continuous playback, Windows/macOS: not implemented /
  not verified.
- Clean-wheel install mới: `uv build` + clean venv
  `/tmp/opencode/wave9-clean-venv` import `preview`, `providers`,
  `preflight_strict`, `asset_provider` thành công; chưa chạy lại model
  inference trong venv sạch.

## 17. Performance (same-host, Linux, 56 CPU, ffmpeg 8.0.1)

Fixture 640x360p30, 4 clip 3 s, 3 crossfade 12 frame (authored 360, rendered
324), quality standard:

| Measure | Median | p95 | Cache |
|---|---:|---:|---:|
| Cold seek (10 frame) | 21.96 ms | 363.98 ms | 0/10 |
| Warm seek | **2.43 ms** | 2.47 ms | 10/10 |
| Sequential 20 frame | 10.81 ms | 11.63 ms | 0/20 |
| Random 20 frame | 18.46 ms | 55.39 ms | 3/20 |

47 entry = 69,601 B; peak RSS 207.2 MB. Trước spec cache, warm ~225 ms.
Không có số 1080p/4K/GPU/cross-machine.

## 18. Demo files

- Demo B: `bench/demo_wave9_preview.py`; artifact
  `/tmp/vidcraft-wave9-demo-b/report.json`, `frames/`, `exports/demo_b.mp4`
  (19,676 B, 1.211 s). Dùng v1 fallback vì có caption; cache hit repeat 4.78 ms.
  Không có VCM animation.
- Demo C: `tests/test_wave9_preview_export.py` (export 8 s 640x360 chạy song
  song preview; cả hai hoàn tất; output probe đúng).
- Demo A: `tests/test_wave9_asset_mcp.py` (search→approve→acquire→status với
  HTTP mock; provenance thật trong manifest). Live: NOT_VERIFIED.
- Demo D: `tests/test_wave8_director_e2e.py` (Wave 8, chạy lại trong full suite).
- Demo E: không sản xuất trong Wave 9.

## 19. Known limitations

- Live provider chưa chạy; không có key.
- Director chưa tự động candidate selection/acquire.
- VCM Wave 9 hybrid và continuous playback chưa có.
- Caption buộc v1 fallback (chưa có single-frame ASS burn); cold fallback phụ
  thuộc độ dài project.
- HDR passthrough preview là PNG 8-bit, có limitation HDR_PREVIEW_8BIT.
- Cache/spec memory bounded nhưng chưa có benchmark Chromium preview.
- Provider `safe_fetch` pin first address, refuse compressed response, buffer
  body theo cap; crash giữa ingest/provenance/quota có thể lệch bookkeeping
  (manifest provenance là source of truth); acquisition là call đồng bộ.
- 40 MCP tools (không phải mục tiêu ≤12 của M1; hai tool mới gộp nhiều action).
- Chưa có GUI client đóng gói; transport + CLI là bề mặt client hiện tại.
- Preview artifacts/reference previews có pruning nhưng chưa có benchmark
  dung lượng dài hạn.
- VCM visual E2E, multicam preview, HDR color-managed preview chưa có.

## 20. Cross-platform

Chỉ Linux. Windows/macOS NOT_VERIFIED; CI vẫn Linux-only theo quyết định đã
ghi. Không claim sandbox/transport trên Windows/macOS.

## 21. Independent reviewer findings

Reviewer read-only (explore agent) tìm thấy các lỗi thật và chúng đã được sửa
trước checkpoint cuối:

- **P0 transition-window cache identity**: frame output trong crossfade có thể
  reuse ảnh cũ sau khi sửa incoming clip vì signature dùng authored clock.
  Đã sửa: cả hai đầu transition nằm trong signature; test sửa incoming clip
  trong blend → cache miss/ảnh mới.
- **P0 nested-sequence invalidation**: sửa project con không invalidate frame
  cha. Đã sửa: signature nhận `sequences` và băm nội dung/asset stamps của
  project con; test nested.
- **P0 strict license bypass**: không set được commercial qua MCP và không
  kiểm tra asset trong project con. Đã sửa: `commercial` trên
  `render_export`/`qa_inspect`, suy luận từ policy + `intended_use` provenance,
  đệ quy project con; test MCP commercial + nested DENIED.
- **P1 VCM trust revocation**: cache có thể trả pixel VCM sau khi revoke trust.
  Đã sửa: trust check trước mọi cache hit; test.
- **P1 preview fallback silent**: fallback v1 không surface QA warnings/blocks.
  Đã sửa: gắn warnings/limitations; test effect no-op.
- **P1 stateless cancel**: timeout một call stateless có thể cancel mọi call
  stateless. Đã sửa: empty stream key không cancel; test.
- **P1 strict hard-cut/LUT gaps**: thêm `TRANSITION_HANDLE_SHORT_AS_CUT`,
  `TRANSITION_GAP_AS_CUT`, `LUT_*`, `FONT_UNVERIFIED`; test.
- **P1 scheduler fairness**: background không thể đẩy interactive khỏi queue;
  empty-stream cancel no-op; test.
- **P2**: shutdown cancel running job; session-scoped latest-wins; cache key
  có project id; bounded reference/frame artifact pruning; Pixabay item TTL;
  OGG/Opus ingest; spec-cache overlay/schedule bounds.

Residual accepted: live provider key chưa có; acquisition đồng bộ; crash
window giữa ingest/provenance/quota; `safe_fetch` pin first address + refuse
compressed; `/health` anonymous; chưa có GUI client; chưa có VCM visual E2E.

## 22. Release verdict

**PARTIALLY_VERIFIED** — preview core + cache + scheduler + loopback transport
+ strict preflight + offline provider security/ingest are real and tested.
Live providers, Director auto-selection, VCM hybrid, continuous playback and
cross-platform remain unverified/not implemented. Không phải PUBLIC_BETA_READY.

## 23. Next engineering tasks

1. Chạy live Pexels/Pixabay với key thật; ghi Gate E/F evidence.
2. Nối candidate selection/acquire vào Director (requirements → search →
   approve → acquire → edit_plan).
3. Level 2 before/after VCM preview E2E + GUI client dùng transport.
4. VCM Wave 9: audible transitions, alpha contracts, motion/masks, shared-clip
   chaining — từng case có E2E pixel/audio.
5. Continuous playback (playback clock/audio/buffering/backpressure).
6. Clean-wheel install + model inference; Windows restoration branch; macOS.
7. Benchmark Chromium/decoder resources + 1080p preview; ghi số thật.

## 24. Xác nhận git

- **Không push.**
- **Đã squash-merge vào local `master`** theo yêu cầu trực tiếp của user; master
  local tiến lên commit Wave 9, không có push/remote update.
- Các nhánh `feat/wave9-preview`, `feat/wave9-assets`, `feat/wave9-integrate`
  vẫn giữ nguyên để audit.
- Không dùng `--no-verify`.
