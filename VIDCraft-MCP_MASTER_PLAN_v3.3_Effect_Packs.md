# VIDCraft-MCP — MASTER DEVELOPMENT PLAN v3.3

> **AI-native video editing engine** | Local-first | Deterministic editing | Semantic timeline | MCP-first | Security-by-design
>
> Cập nhật: 29/11/2026 (v3.3, kế thừa v3.2: giữ v3.1 Local Media Intelligence, bổ sung Visual Design Engine, Design System, typography, advanced image editing, color management và motion graphics, nay bổ sung Effect Registry, Shader Backends, Licensed Asset Packs, ASS Captions). Tài liệu là **đề xuất thiết kế và triển khai**, chưa phải báo cáo tính năng đã được hiện thực. Các chỉ tiêu đo là **mục tiêu nghiệm thu dự kiến**, không phải kết quả benchmark.

---

## 0. Executive decision — những quyết định phải chốt

**Tầm nhìn:** Tạo một backend dựng video đủ tin cậy để agent nhận ý định tự nhiên, hiểu kho media, đề xuất cấu trúc câu chuyện, tạo và sửa một timeline có version, rồi xuất video chất lượng cao. Người dùng giữ quyền kiểm soát thay đổi, assets, quyền sử dụng tư liệu, profile xuất và chi phí tính toán.

**Kiến trúc cuối cùng:** `Intent -> Creative Brief -> EDL/Shot Plan -> Validated Timeline -> Render IR -> Proxy/Preview -> Programmatic QA + Agent Review -> Export Package`.

**12 quyết định quan trọng:**

1. `timeline.json` là **canonical edit state**, không phải JSON tùy ý để LLM viết trực tiếp. Mọi sửa đổi phải đi qua domain operations, atomic transaction và revision.
2. Mốc thời gian nội bộ dùng **số nguyên frame/tick và rational FPS**; không dùng float làm nguồn chính xác.
3. Render engine là **compiler** từ timeline sang render IR (intermediate representation), rồi mới sang graph FFmpeg; không nối chuỗi FFmpeg ad hoc từ tool.
4. File nguồn bất biến; assets remote phải được **ingest và pin bằng checksum** trước khi vào timeline nếu điều khoản cho phép.
5. Phân biệt **reproducible edit** và **byte-for-byte deterministic export**: output có thể khác byte giữa encoder/OS; cam kết tương đương nội dung với môi trường đã khóa.
6. MCP expose API theo **công việc**, không expose `run_ffmpeg`, `run_shell`, generic file write, SQL, download URL tự do.
7. Agent luôn có **read-only inspection**, `dry_run` và `preview` trước các thay đổi hàng loạt; các hành động tốn phí/remote hoặc pháp lý cần policy approval.
8. M1 bắt đầu từ dựng video **ảnh và clip có sẵn**, không ôm 42 effects, voice AI, 4K, OTIO và cloud cùng lúc.
9. **Provider licensing là feature của core**, không phải metadata đẹp. Thiếu bằng chứng về quyền sử dụng -> không auto-export commercial.
10. Công bố benchmark có phân biệt cold/warm cache, phần cứng, input, độ phân giải, số effect, thời gian hàng đợi; không lấy chỉ số "<2s" làm cam kết phổ quát.
11. **Visual Design Engine là subsystem hạng nhất**: brand kit, constraint layout, type system, non-destructive image editing, color pipeline và motion graphics đều có schema, QA, diff/revert; chi tiết ở **mục 33**.
12. **Effect Registry / Pack Manager is versioned and license-aware**: FFmpeg, shader, LUT, overlay, SFX and caption templates are implementations of typed effects, not opaque commands. See **section 35**.

**Đường đi khuyến nghị:** MVP lõi timeline/render -> audio/caption -> semantic editing -> licensed stock -> agent closed-loop -> export interop. Kế hoạch thực tế: **8–12 tuần cho 1 developer có kinh nghiệm** hoặc **5–8 tuần cho nhóm 2–3 người**, tùy GPU, test và provider approval. Đây là ước lượng quản lý dự án, không phải SLA.

---

## 1. Phân tích v2: giữ gì, bỏ gì, sửa gì

### 1.1. Những phần nên giữ nguyên tư tưởng

- Agent không sinh FFmpeg command tùy ý; backend chịu trách nhiệm media pipeline.
- Timeline có revision, patch, undo/branch; assets gốc không bị sửa.
- Proxy, thumbnails, waveform, cảnh và transcript được tạo theo nhu cầu, có cache.
- Tìm tài nguyên ngoài, ghi nguồn và xuất credits; song song với workflow offline.
- QA tự động và preview giúp agent tự sửa thay vì export mù.
- OpenTimelineIO là lớp trao đổi cấu trúc dựng phim, không phải renderer.

### 1.2. Sai sót / giả định cần loại bỏ

| V2 | Vấn đề | Quyết định V3 |
|---|---|---|
| `16 tools` | Thực tế danh mục đánh số theo nhóm, chứa nhiều endpoint hơn; không có API inventory nhất quán. | Đưa tool registry chính thức, public names, schema, scope, quyền, version. |
| `42 effects` | Tổng các nhóm và mục liệt kê không thống nhất; nhiều effect không thực sự "cheap". | 12–15 core effects có golden test, advanced dùng feature flag. |
| Float seconds và `round(t*fps)` | Sai lệch ở 24000/1001, 30000/1001; drift khi nối dài; VFR nguồn. | Rational time, tick/frame units, resampling explicit. |
| Overlap một track bị cấm trừ transition | Không mô tả handle của source và semantics transition; không phân biệt clip vs overlay. | Track policy + overlap region/transition objects; handles được kiểm tra chính xác. |
| `timeline.json -> FFmpeg` | Filter graph đồ sộ khó cache, sửa và debug. | Timeline -> normalized graph -> Render IR -> stages -> FFmpeg. |
| `sha1(clip+effects)` | Bỏ sót upstream transform, color pipeline, font, audio, dependencies, output profile. | Dependency DAG + BLAKE3/SHA-256 canonical keys và invalidation phân cấp. |
| Preview <2s | Không nêu CPU/GPU, cold/warm, khung hình, thời lượng preview. | Benchmark matrix; storyboard <2s warm là stretch; preview video theo thời lượng thực. |
| `loudnorm 1-pass` final | Có thể lệch target do tính chất chương trình; không kiểm soát true peak đúng. | Hai-pass integrated loudness khi xuất final; verify thực đo. |
| `tiny` whisper cho word timestamps chuẩn | Không bảo đảm chính xác tiếng Việt, tên riêng, word boundary. | Model tier + confidence + language-aware alignment + human review paths. |
| `auto-reframe` từ face detector | Có thể sai với nhiều người, vật không phải mặt, mất chủ thể. | Subject tracking + camera smoothing + manual anchors + fail-safe crop. |
| `royalty-free` tự động an toàn | Royalty-free không đồng nghĩa public domain hay được quyền dùng mọi trường hợp. | License engine phân biệt quyền, nội dung, use case và trạng thái xác minh. |
| GIPHY/Tenor là asset download providers | Tenor API đã đóng; GIPHY hạn chế lưu trữ/cache/media mixing. | Loại Tenor; GIPHY chỉ nghiên cứu nếu có quyền phù hợp, không làm core download provider. |
| `OTIO/XML round-trip sang Premiere/Resolve` | OTIO chứa editorial references, không bảo đảm bảo toàn hiệu ứng độc quyền/animation. | Publish compatibility matrix: cuts/gaps/basic transitions trước, không hứa round-trip full fidelity. |
| 20 ngày cho mọi thứ | Rủi ro chất lượng rất cao, đặc biệt Windows, graph, multi-track, security. | Roadmap 6 mốc với exit gates và thời gian đệm. |

### 1.3. Định vị khác biệt có thể chứng minh

Không khẳng định "đánh bại đối thủ" trước khi benchmark. Giá trị kiểm chứng được:

1. **Semantic editing** dựa trên speech/scene events, có timestamps và confidence.
2. **Safe edit transactions**: người dùng biết cái gì đổi, vì sao đổi, rollback được.
3. **Composable render graph**: video/audio/text nhiều track được dựng chính xác, cache invalidation tốt.
4. **Agent observability**: không chỉ một file preview, mà có QA, waveform, frame comparison và suggestions có nguyên nhân.
5. **License-aware asset workflow**: không tùy tiện lấy meme/nhạc không rõ quyền.
6. **Local-first reproducibility** và phù hợp Windows/Linux/macOS.
7. **Cross-editor interchange** với giới hạn được kiểm thử rõ ràng.

---

## 2. Product scope và success criteria

### 2.1. Persona ưu tiên

- **P0 — Short-form editor:** ảnh/clip quay điện thoại -> video dọc 15–90s có nhạc, tiêu đề, caption, B-roll.
- **P1 — Interview/Podcast:** tìm đoạn nói, bỏ pause, clip highlights, nhiều camera, phụ đề VI/EN, loudness phù hợp.
- **P2 — Slideshow/Travel:** sắp xếp ảnh thành story, Ken Burns, transitions nhẹ, match nhạc và tự đổi layout.
- **P3 — Professional handoff:** rough cut, marker, transcript link, OTIO/FCP7 XML, relink portable.
- **P4 — Meme/commentary:** dùng assets có quyền rõ ràng hoặc assets người dùng cung cấp, thêm SFX/text/TTS; **không mặc định** tải meme bên thứ ba không có quyền.

### 2.2. Ba cấp độ trải nghiệm

1. **Manual API:** agent/người dùng quyết định patch, engine thi hành.
2. **Assisted:** agent phân tích, gợi ý edit plan và gửi dry-run để duyệt.
3. **Autonomous within policy:** agent lặp plan->patch->preview->QA trong giới hạn số vòng, budget, quyền và thời gian, có thể dừng để xin duyệt.

### 2.3. Must-have / Should-have / Later

| Cấp | Chức năng |
|---|---|
| P0 Must | ingest local, probe, timeline multi-track, trim/split/move/replace, text, basic effects, audio mix, preview/export, safe transactions, checksums, job queue, tests. |
| P1 Must | caption VI/EN, transcript/scene/silence analysis, semantic clip selection, LUFS/ducking, storyline planner, QA, stock với license rõ. |
| P2 Should | auto-reframe, beat align, shot scoring, templated storytelling, fingerprint duplicates, perceptual QA, cache DAG, Windows installer, OTIO export. |
| P3 Later | multi-cam sync, advanced speed ramp, animation curves cao cấp, HDR mastering, GPU distributed workers, browser/editor UI, cloud, AI-generated B-roll. |

### 2.4. KPI đo ở các giai đoạn

- Correctness: **0** lỗi mất/corrupt originals; patch atomic 100%; normalized frame placement exact; 0 clip out-of-bounds trong test.
- Workflow: P0 slideshow, P1 speaking-head highlight, P2 podcast/captions hoàn tất không cần sửa JSON bằng tay.
- Reliability: 95% E2E pass trên corpus cố định trong CI ổn định; target 99% trước v1.0.
- Audio: final integrated loudness cách target không quá ±1 LU theo kịch bản đã định; true peak không vượt policy; kiểm lại bằng FFmpeg.
- Captions: không tràn safe area trên fixture; timing theo target định nghĩa; human review nếu confidence thấp.
- Performance: đo wall clock ingest/analyze/preview/export và cache-hit p50/p95 theo matrix, không chỉ một con số chung.
- Portability: mở gói export trên Windows và Linux, macOS khi có runner.

---

## 3. Kiến trúc v3: 8 lớp và ranh giới trách nhiệm

```text
[MCP Clients: Claude / Cursor / OpenCode / local dashboard]
                   |
       [MCP Facade + Auth + Policy]
                   |
         [Application Services]
   Project | Asset | Timeline | Intelligence | Design | Render | QA | Export
       |                  |                   |
 [Creative Planner] [Design Solver] [Job Controller] [Provider Registry]
       |                  |                   |
       +---------[Core Domain Model]----------+
                         |
           [Timeline Compiler/Normalizer]
                         |
            [Render IR + dependency DAG]
                         |
           [Execution Backends/FFmpeg]
                         |
         [SQLite + Content-addressed FS]
                         |
       [Preview, report, export package]
```

### 3.1. Lớp MCP Facade

- Cung cấp typed tools, resources, prompts; một response style nhất quán.
- Xác thực nếu HTTP được bật, scopes theo project và action, local stdio giới hạn file roots.
- Nên target FastMCP 4 nếu đã qua compatibility tests; pin phiên bản cụ thể từ lockfile. Hỗ trợ client cũ dựa trên capability negotiation; không giả định tất cả hỗ trợ background tasks.
- Output nhỏ mặc định; pagination, references/URIs thay vì inline payload lớn.

### 3.2. Application Services

- Mỗi command là một use case; Pydantic validate request và domain invariants.
- Không cho transport layer biết path implementation FFmpeg.
- Không để long-running FFmpeg chiếm thời gian của MCP request; phát job/handle để poll.

### 3.3. Core Domain

- Project, Asset, Track, Clip, Gap, Transition, Effect, Keyframe, Caption, Marker, SourceRef, RenderProfile, Job, Policy, Revision.
- **Design domain v3.2:** DesignSystem, BrandKit, LayoutNode, Constraint, Artboard, TypographyToken, FontManifest, ColorOperation, Mask, Shape, CompositeGroup, MotionCurve.
- Business rules đặt ở domain layer; dùng common return types `Result[T]`, `DomainError`.

### 3.4. Intelligence

- STT, VAD, scene segmentation, beat/onset, shot similarity, faces/objects, OCR (nếu bật), color metadata.
- Mỗi module optional, lazy load; output có `model_id`, `model_version`, `confidence`, input hash và human override.

### 3.5. Compiler và Renderer

- Compiler duyệt timeline, resolve assets, gaps, transitions, transforms, captions, overlays, audio busses.
- Mỗi stage emit typed IR; `ffmpeg_backend` serialize filter graph và có unit snapshot tests.
- Hỗ trợ backend tương lai khác nhưng **không abstract quá sớm**; chỉ tách input/output contracts.

### 3.6. Storage và cache

- SQLite WAL cho metadata/job/revisions; files immutable và cache trên filesystem.
- Sử dụng atomic rename/fsync khi commit; tránh SQLite ghi metadata success trước khi file được ghi hoàn chỉnh.
- Mỗi artifact có content hash, provenance, producer version, status và GC policy.

### 3.7. Provider layer

- Registry có interface search/fetch/license + bounded concurrency + rate limiting + retry.
- Provider được bật chỉ khi terms cho phép use case. Không fan-out/kết hợp kết quả nếu terms hạn chế.
- Không coi TTS, fonts, LUT, stock/meme có cùng giấy phép.

### 3.8. Observability

- Structured logging `job_id`, `project_id`, `revision`, `asset_id`, stage, elapsed, cache_hit; redact secrets/user transcript.
- Metrics duration, bytes processed, CPU/GPU memory, failures; optional trace context.
- Debug bundle có timeline được scrub, sanitized FFmpeg graph, stderr excerpt, environment manifest và QA report.

---

## 4. Repository layout đề xuất

```text
vidcraft-mcp/
  README.md
  PLAN.md
  CHANGELOG.md
  LICENSE
  SECURITY.md
  CONTRIBUTING.md
  pyproject.toml
  uv.lock
  .env.example
  .github/workflows/{lint,unit,integration,security,release}.yml
  src/vidcraft/
    cli.py
    settings.py
    app/
      project_service.py
      asset_service.py
      edit_service.py
      render_service.py
      export_service.py
      policy_service.py
      design_service.py  # v3.2: layout, typography, image/color, graphics
    mcp/
      server.py
      tool_registry.py
      handlers/
      resources.py
    domain/
      models/{project,asset,timeline,track,clip,transition,effect}.py
      timebase.py
      operations.py
      validation.py
      errors.py
    timeline/
      transaction.py
      commands.py
      diff.py
      branch.py
      semantic_ops.py
      compiler.py
    render/
      ir.py
      graph.py
      planner.py
      ffmpeg_backend.py
      audio_graph.py
      subtitle_ass.py
      worker.py
      cache.py
      color.py
      design_compositor.py  # v3.2: pre-rasterized design layers
    design/              # v3.2: module opt-in, khong can tao file trong M1
      tokens.py
      brandkit.py
      layout_constraints.py
      typography.py
      fonts.py
      shapes.py
      image_edit.py
      masks.py
      color_pipeline.py
      motion.py
      design_qa.py
    intelligence/
      probe.py
      proxy.py
      transcribe.py
      align.py
      vad.py
      scenes.py
      beats.py
      shots.py
      reframe.py
      qa_video.py
      qa_audio.py
      qa_caption.py
    agents/
      brief.py
      shot_planner.py
      edit_plan.py
      critic.py
      review_policy.py
    providers/
      base.py
      pexels.py
      pixabay.py
      freesound.py
      local_library.py
      tts.py
    licensing/
      policy.py
      provenance.py
      attribution.py
      evidence.py
    storage/
      database.py
      migrations/
      asset_store.py
      revision_store.py
      job_store.py
      artifact_store.py
    interchange/
      otio_export.py
      otio_import.py
      fcp7_xml.py
      package.py
    presets/
      formats.yaml
      looks.yaml
      captions.yaml
      design_systems/   # v3.2: kits + fonts manifests + templates
      effects.yaml
      templates/
    util/
      sandbox.py
      safe_fetch.py
      checksums.py
      subprocesses.py
      json_canonical.py
  tests/
    unit/
    integration/
    golden/
    security/
    perf/
    fixtures/
  examples/
    slideshow/
    podcast/
    travel/
  docs/
    architecture.md
    tool-api.md
    timeline-schema.md
    render-ir.md
    licensing.md
    performance.md
    visual-design-engine.md
    compatibility.md
  scripts/
    doctor.py
    build_fixtures.py
    run_bench.py
```

**Lưu ý:** cấu trúc này biểu diễn đích đến, không nên tạo hàng chục file trống ở milestone 1. Scaffold tăng dần theo chức năng có test.

---

## 5. Technology stack và dependency policy

| Thành phần | Đề xuất | Lý do / giới hạn |
|---|---|---|
| Runtime | Python 3.11/3.12, chọn 3.11 làm baseline CI | Tương thích phổ biến với media/ML; không mặc định nâng nếu dependencies chưa ổn. |
| Packaging | `uv` + locked dependencies, wheel release | Reproducibility, binary compatibility. |
| MCP | FastMCP 4 **sau compatibility spike** | Hỗ trợ protocol đời mới, nhưng cần test clients thực tế. |
| Schema | Pydantic v2 | Structured validation và JSON schema. |
| Render | FFmpeg/ffprobe pinned tested builds | Dễ kiểm chứng, đa nền tảng, explicit codecs. |
| Timings | rational `Fraction`/integer ticks | Frame accuracy; không phụ thuộc float. |
| DB | SQLite WAL + FTS5 | Local-first, không cần server DB. |
| Hash | BLAKE3 cho cache nhanh; SHA-256 cho checksums/provenance | Hai mục đích khác nhau; khóa canonical. |
| Image | Pillow | Contact sheet, image preparation, golden diff. |
| STT | faster-whisper configurable `base/small` theo hardware | `tiny` là chế độ low cost, không phải preset chất lượng chung. |
| VAD | Silero VAD hoặc WebRTC VAD sau PoC | Accuracy tiếng Việt/noise phải đo; không tự giả định. |
| Scenes | PySceneDetect hoặc FFmpeg scene score | Benchmark local. |
| Beat | librosa/Essentia optional | Chỉ bật trong smart-edit. |
| Vision | CLIP hoặc embedding alternative optional | Lazy-load, không kéo theo cho minimal install. |
| TTS | Provider adapter + consent/terms; Edge-TTS optional | Network service có thể thay đổi; cache audio được phép theo điều khoản. |
| OTIO | OpenTimelineIO + adapters tùy phiên bản | Có giới hạn effect interoperability. |
| Testing | pytest, hypothesis, golden files, ffprobe checks | Test schema, time, graph và visual. |
| Security | pip-audit, bandit/semgrep, SBOM | Kiểm dependency, input validation. |

### 5.1. Cài đặt phân tầng

- `vidcraft-core`: server + FFmpeg + image + basic timeline, không torch.
- `vidcraft[stt]`: speech-to-text/VAD.
- `vidcraft[vision]`: CLIP/face tracking.
- `vidcraft[providers]`: HTTP connectors/auth.
- `vidcraft[interop]`: OTIO/XML.
- `vidcraft[all]`: mục đích dev, không phải mặc định.

### 5.2. CPU/GPU strategy

- CPU luôn phải hoạt động được cho các hiệu ứng core.
- GPU chỉ bật khi capability probe xác minh encoder/filter cụ thể; lựa chọn NVENC/QSV/AMF/VAAPI/VideoToolbox theo nền tảng.
- STT và detector chạy separate worker process để tránh memory fragmentation và crash toàn server.
- Fallback GPU->CPU có warning; không im lặng hạ profile chất lượng khi export final.

---

## 6. Timing model: frame-accurate thực sự

### 6.1. Domain conventions

- Project rate biểu diễn `{numerator, denominator}`: `24/1`, `25/1`, `30/1`, `24000/1001`, `30000/1001`, `60/1`.
- Timeline position/duration biểu diễn **integer frames** thuộc project timebase; video clip cần tách source timebase và timeline timebase.
- Audio internal positions tính theo integer samples tại target mix sample rate, thường 48 kHz.
- Source PTS được giữ khi ingest; VFR source được **map timestamps** sang project timeline rõ ràng, không ép duration bằng giả định FPS.
- Drop-frame timecode là cách hiển thị, không phải cách lưu thời gian.
- Speed ratio là rational hoặc curve có sampling policy; reverse và freeze có semantics riêng.

### 6.2. Clip model revised

```json
{
  "id": "clip_01",
  "asset_id": "asset_42",
  "track_id": "V1",
  "source": {"in_pts": 48000, "out_pts": 168000, "timebase": [1, 24000]},
  "placement": {"start_frame": 0, "duration_frames": 150},
  "retime": {"mode": "constant", "rate": [1, 1]},
  "transform": {"fit": "cover", "anchor": [0.5, 0.5], "rotation_deg": 0},
  "opacity": 1.0,
  "effects": [],
  "audio": {"enabled": true, "gain_db": 0.0},
  "enabled": true
}
```

Ví dụ này minh họa cấu trúc, không được coi là clip hợp lệ nếu `duration_frames` không khớp source duration/rate theo policy. `placement.duration_frames` phải được **derived/validated** chứ không cho metadata tùy tiện mâu thuẫn.

### 6.3. Invariants

1. Không có clip `duration_frames <= 0` trừ marker/gap special entity.
2. Mỗi clip có asset tồn tại, checksum hợp lệ, stream được chọn, source interval có handle hợp lệ.
3. Mỗi track định nghĩa `compositing_policy`, `overlap_policy`, z-order rõ ràng.
4. Audio/video các nguồn VFR/VBR có mapping về clock tổng, tránh drift.
5. Transition có `left_clip_id`, `right_clip_id`, `duration_frames`, alignment và handle validation.
6. Gaps là đối tượng hợp lệ; track không mặc định auto-ripple trừ khi operation yêu cầu.
7. Transform matrix và crop phải normalize theo project resolution hoặc canvas coordinates.
8. Chỉ round ở boundary được định nghĩa, không mỗi stage round một lần.

### 6.4. Unit tests tối thiểu

- 30000/1001 1h timeline với hàng nghìn cuts không trượt frame.
- VFR smartphone 24–60fps, audio AAC 44.1/48k, orientation metadata.
- Speed 0.5x, 1.25x, 2x, reverse/freeze.
- Xfade 12 frames có/không đủ handles; audio không xuất khoảng im lặng vô tình.
- 23.976 -> 30 output and 25 -> 29.97, có video framerate conversion policy rõ.

---

## 7. Timeline domain và transaction semantics

### 7.1. Project state

```json
{
  "schema_version": "3.0",
  "project_id": "prj_abc",
  "revision": 12,
  "profile_id": "short_vertical",
  "timebase": {"fps_num": 30, "fps_den": 1},
  "canvas": {"width": 1080, "height": 1920, "pixel_aspect": [1,1]},
  "tracks": [],
  "markers": [],
  "policy_id": "personal_noncommercial",
  "links": {"manifest_ref": "asset-manifest.json"}
}
```

Canonical state snapshot có schema version để migration; metadata lớn lưu riêng. Transcript không được nhét hết vào timeline.

### 7.2. Operations v3

- Structural: `insert_clip`, `append_clip`, `remove_clip`, `replace_clip`, `duplicate_clip`, `move_clip`.
- Temporal: `trim_source`, `trim_timeline`, `split_at`, `ripple_delete`, `roll_edit`, `slip_edit`, `slide_edit`, `set_speed`, `freeze`.
- Track: `add_track`, `remove_track`, `reorder_track`, `mute_track`, `solo_track`, `lock_track`.
- Transition: `add_transition`, `remove_transition`, `set_transition_duration`.
- Visual: `set_transform`, `set_effect`, `remove_effect`, `set_keyframe`, `set_opacity`.
- Audio: `set_gain`, `set_pan`, `set_bus_route`, `set_fade`, `set_ducking`.
- Text: `add_title`, `set_text_style`, `add_caption_batch`, `edit_caption_token`.
- Semantic: `cut_by_transcript`, `remove_pauses`, `select_highlights`, `replace_shot_by_query` — compile ra low-level ops; trace mapping evidence.

### 7.3. Transaction contract

```json
{
  "project_id": "prj_abc",
  "base_revision": 12,
  "request_id": "edit-uuid-001",
  "dry_run": true,
  "ops": [
    {"op": "split_at", "clip_id": "clip_01", "at_frame": 90},
    {"op": "set_gain", "clip_id": "audio_02", "gain_db": -8.0}
  ]
}
```

- `base_revision` optimistic locking; conflict trả revision hiện tại, không ghi đè.
- `request_id` idempotency key; duplicate không áp dụng thêm lần thứ hai.
- **All-or-nothing**: validate toàn bộ ops trên clone -> compute impact -> commit atomically; nếu op thứ N fail, không commit 1..N-1.
- Response `dry_run` phải có `diff`, ảnh hưởng đến timeline duration, render segments, required asset, warnings, estimated cost.
- `no-op` không tự tăng revision trừ khi có policy ghi audit.
- Undo dựa transaction inverse/snapshot, không rewrite lịch sử và không xóa files gốc.

### 7.4. Error envelope

```json
{
  "ok": false,
  "error": {
    "code": "TRANSITION_HANDLE_INSUFFICIENT",
    "message": "Clip trái thiếu 8 frames nguồn để crossfade 12 frames.",
    "location": {"track_id":"V1", "clip_id":"clip_01"},
    "details": {"required_frames":12,"available_frames":4},
    "recoverable": true,
    "suggestions": [
      {"op":"set_transition_duration","duration_frames":4},
      {"op":"remove_transition"}
    ]
  }
}
```

Các lỗi có nhóm `SCHEMA`, `NOT_FOUND`, `CONFLICT`, `MEDIA`, `POLICY`, `UNSUPPORTED`, `QUOTA`, `RENDER`, `INTERNAL`; không trả raw traceback cho LLM.

### 7.5. Branch/history

- Revisions append-only trong SQLite, JSON snapshots theo checkpoint mỗi N bản; small diffs ở các revisions trung gian.
- Branch `experiment_hook_A`, `experiment_hook_B`; merge đơn giản dựa object-id, conflict explicit. Chưa triển khai CRDT.
- Side effects của job/download tách khỏi edit revisions; revert timeline không nhất thiết xóa assets.

---

## 8. Asset ingest, normalization và provenance

### 8.1. Ingest pipeline

1. Kiểm tra path thuộc **approved roots** hoặc upload handle; không chấp nhận tùy ý `C:\Windows\...` hay `/etc/...`.
2. Sniff content + ffprobe với time/memory limit, reject malformed/oversized payload, file count cap.
3. Hash content; xử lý duplicate; copy/hardlink có kiểm soát sang asset store immutable.
4. Capture streams/video rotation/SAR/DAR/fps/PTS/color primaries/HDR/audio layouts/chapters.
5. Metadata lưu DB + JSON debug manifest, tạo thumb nhỏ, waveform hoặc preview poster.
6. Proxy job queued; priority ảnh/clip đang dùng trước. Phần mềm vẫn cho timeline thao tác khi proxy chưa xong.
7. Media analysis chỉ chạy khi cần, không tự chạy CLIP/Whisper cho toàn bộ 100GB.

### 8.2. Formats tối thiểu

- Images: JPG/PNG/WebP (GIF optional, multi-frame khi có test).
- Video: MP4 H.264/H.265; MOV; WebM VP8/VP9 là extra; metadata rotate.
- Audio: WAV/MP3/AAC/M4A/FLAC; sample rate normalize về render mix 48k.
- Text: UTF-8; Vietnamese accents/emoji/RTL chỉ hỗ trợ nếu font và shaping pipeline đã test.

### 8.3. Content normalization policy

- **Không re-encode originals**. Proxy tạo CFR/resampled với metadata mapping về nguồn.
- SDR BT.709 default khi output SDR; HDR sources phải có explicit tone-mapping hoặc warn/block profile không tương thích.
- Color pipeline: input range limited/full, pixel format, alpha premultiplication, transfer function; nhất quán giữa preview và export.
- Audio channel layout: mono/stereo/5.1 downmix policy; không tự bỏ kênh vô tình.

### 8.4. Provenance manifest

```json
{
  "asset_id": "a42",
  "sha256": "...",
  "origin": "local_upload",
  "source_url": null,
  "creator": null,
  "license_id": "USER_ASSERTED_RIGHTS",
  "license_evidence": null,
  "permitted_uses": ["project_personal"],
  "commercial_approved": false,
  "retrieved_at": null,
  "policy_status": "review_required"
}
```

Không tự quy kết user-supplied asset là CC0; ghi `USER_ASSERTED_RIGHTS` và loại yêu cầu xác nhận quyền theo context.

---

## 9. Render IR và graph compiler

### 9.1. Vì sao cần Render IR

Một lệnh `filter_complex` duy nhất tiện demo nhưng dễ gặp giới hạn: hiệu ứng độc lập không cache được; debug khó; xfade dài nhánh; cả graph invalidated vì thay caption; audio routing rối; xử lý 60-minute podcast tốn bộ nhớ.

### 9.2. IR node types ban đầu

- `DecodeInput`, `SourceRange`, `TimeRemap`, `ConvertFps`, `Scale`, `Crop`, `Pad`, `Transform`, `ColorConvert`, `EffectChain`.
- **v3.2 extension:** `LayoutResolve`, `TextShape`, `VectorRaster`, `LayerComposite`, `MaskApply`, `ColorPipeline`, `GradeOperation`, `AnimatedProperty`, `ScopesAnalyze`; có color-space/alpha/timebase metadata tường minh (mục 33).
- `Sequence`, `Composite`, `Transition`, `TitleRaster`, `SubtitleBurn`, `SolidColor`.
- `AudioDecode`, `AudioTrim`, `Resample`, `Gain`, `Fade`, `Denoise`, `Dynamics`, `Duck`, `MixBus`, `LoudnessNormalize`.
- `Encoder`, `Mux`, `Artifact`, `ThumbnailAt`, `Waveform`, `ProbeCheck`.

IR nodes có: `id`, `type`, `inputs`, `params`, `time_range`, `format`, `estimated_cost`, `cacheability`, `dependency_hash`.

### 9.3. Compiler passes

1. **Parse/validate:** schema, references, constraints.
2. **Normalize:** rational timebase, transforms, default values, track order.
3. **Resolve:** assets, source stream, font, LUT, profile, permissions.
4. **Lower:** timeline clips -> typed IR nodes; subtitles/audio separated.
5. **Optimize:** eliminate no-ops, fuse scale/crop/format where safe, dedupe assets, choose materialization boundaries.
6. **Schedule:** choose nodes for preview/export; cache lookups; prioritize requested range.
7. **Emit:** FFmpeg command arguments as list under hardcoded trusted builders; not concatenated shell.
8. **Verify:** ffprobe artifact, duration/frame count, loudness, metadata, thumbnails.

### 9.4. Render graph thực thi

- Video V1 nối theo timeline, có gap output và transition-aware compositor.
- Overlay tracks V2+ composited theo z-order và alpha; adjustment layers áp lên group đã định nghĩa.
- Audio track + bus: narration/voice, music, SFX, source; mute/solo và sidechain routing.
- Subtitle burn là layer render; xuất sidecar SRT/VTT/ASS có cùng canonical tokens nhưng không buộc giống hoàn toàn hiệu ứng karaoke.
- Hiệu ứng time-dependent phải có `time_context`: source-local, clip-local hay timeline-global.

### 9.5. Transition design đúng

- Transition giữa clip A/B là đối tượng, không lặp `transition_in/out` mâu thuẫn.
- Kiểm nguồn handle in/out và hiệu ứng applied trước hay sau blend.
- `xfade` có điều kiện pixel format, fps, resolution, timebase tương thích; compiler insert normalize stages.
- `acrossfade` không đồng nhất với video transition nếu audio của B không có. Cần audio policy riêng.

### 9.6. Render profiles

- `draft_storyboard`: poster contact sheet, 6–12 frames, low resolution.
- `draft_video`: 360/540p, segment 3–12s, preview-friendly codec.
- `review_video`: 720p/1080p, watermark 'PREVIEW' optional, low cost.
- `final_social`: 1080x1920/1920x1080 H.264/AAC.
- `final_master`: higher bitrate/ProRes optional sau khi tested.

**Không cho render cache một profile được dùng trực tiếp thành final nếu chất lượng/metadata khác policy.**

---

## 10. Cache: dependency DAG và invalidation

### 10.1. Phân tầng cache

1. Asset probe/metadata, hash theo content.
2. Analysis (ASR, scenes, embeddings), hash theo asset + model+params.
3. Proxy (codec, FPS, scale, color transform, audio), hash theo asset+profile+build.
4. Clip effects segments, hash theo input+effect graph+range+profile.
5. Composite segments, hash theo dependency graph của mọi track ảnh hưởng đoạn đó.
6. Final subtitle/audio mix, hash theo token timing/fonts/mixer+profile.
7. Export packages, hash theo timeline revision snapshot+profile+licenses+binary versions.

### 10.2. Quy tắc invalidate

- Đổi **caption một đoạn**: regenerate title layer và composite segments liên quan, không transcode originals.
- Đổi **gain nhạc**: audio bus/final mux ảnh hưởng, không invalidate video picture nếu pipeline hỗ trợ remux.
- Đổi **global LUT**: invalidate tất cả segments đi qua LUT.
- Đổi **fps output**: invalidate video proxy/composite liên quan, không cần re-run STT.
- Đổi **Whisper model**: invalidate transcript và downstream captions/semantic selection, không xóa frames.
- Đổi **font**: invalidate typography layer và composites, không xóa narration.
- v3.2: đổi `design_tokens` chỉ invalidate layout/text/graphics dependents; thay grade của một clip chỉ invalidate grade+composite đúng vùng timeline; sửa mask chỉ invalidate các đoạn mask thay đổi.

### 10.3. Cache safety

- Canonical JSON serialization stable order, normalize numerical representations.
- Cache writes qua temp file + fsync/atomic rename; partial không công bố.
- LRU disk quota theo project/global; pin final outputs và input originals, bảo vệ active jobs.
- Không lưu provider content nếu terms cấm. Cache chỉ có ý nghĩa cho **owned/permitted assets**.

### 10.4. Segment strategy

- Segments theo key boundary: clip boundary, transition, overlay change, captions, effect interval.
- Không cắt quá nhỏ làm overhead encoding lớn; coalesce dưới ngưỡng.
- Encode chunk boundaries phải xử lý audio sample continuity/keyframe timestamps; concatenate chỉ khi codecs/params tương thích, nếu không re-encode seam.
- Có **correctness mode** ban đầu render full để làm oracle đối chiếu optimized segmented mode.

---

## 11. Job system, cancel/resume và fault tolerance

### 11.1. Trạng thái

`queued -> running -> completed | failed | cancelled` và `interrupted` khi process restart.

Jobs: `ingest`, `proxy`, `analyze`, `search`, `fetch`, `preview`, `export`, `qa`, `package`.

### 11.2. Contracts

```json
{
  "job_id": "job_123",
  "type": "render.preview",
  "project_id": "prj_abc",
  "revision": 14,
  "status": "running",
  "progress": {"stage":"encode_segment", "done":3, "total":8},
  "artifacts": [],
  "warnings": [],
  "started_at": "...",
  "estimated_remaining_sec": null
}
```

- `job.submit` returns handle; `job.get`/`job.cancel`/`job.list` minimal.
- FastMCP background task extension chỉ dùng khi client hỗ trợ, fallback application-level job handles cho khả năng tương thích.
- Revision snapshots của job cố định: timeline đang thay đổi không làm output "trộn" nhiều phiên bản.
- CPU concurrency limit, memory budget, GPU slots, per-project priority; không launch 5 export 4K song song mặc định.
- Handle `SIGTERM`, timeout, FFmpeg exit code, unfinished file, worker crash; restart job nếu idempotent, không double-charge provider.
- Hiển thị lý do cancelled/failed và artifact nào còn hợp lệ.

---

## 12. Audio engine: tính năng và độ chuẩn

### 12.1. Audio busses

- `dialogue`, `voiceover`, `music`, `sfx`, `source_ambient`, `master`.
- Track volume dB và channel routing; automate gain bằng keyframes; mute/solo.
- Sidechain ducking theo voice VAD/envelope, `attack/release/threshold`, có dB gain reduction cap.
- Preview duy trì tương đối cân bằng; final measurement riêng.

### 12.2. Processing chain (đề xuất)

`decode -> resample -> trim/time-remap -> denoise? -> EQ? -> clip gain -> fades -> bus mix -> duck/compress -> limiter/peak safety -> loudness normalization -> encode`.

Tùy trường hợp, cần thử nghiệm thay đổi thứ tự; không ép một chain cho mọi loại audio.

### 12.3. Loudness policy

- Không dùng số LUFS target như quy tắc tuyệt đối cho mọi nền tảng. Preset target configurable, ví dụ speech-focused -16 LUFS, social music-heavy -14 LUFS là **giá trị khởi đầu để kiểm thử**, không cam kết chuẩn của mọi mạng xã hội.
- Final: loudnorm two-pass nếu phù hợp, đo integrated LUFS/LRA/true peak, đối chiếu `TP <= -1 dBTP` hoặc profile policy.
- Peak sample dBFS khác true peak dBTP; không dùng một giá trị để thay thế giá trị kia.
- Silence-cut cần bảo vệ khoảng ngắt tự nhiên trong câu, âm nhạc và breathing; có preview/dry-run.
- Denoise có preset `light/medium`, đừng khử nặng làm giọng méo; preserve-original switch.

### 12.4. Beat-sync

- Beat detector trả tempo hypothesis và confidence, không giả định detect chorus chính xác.
- Nhạc có rubato / EDM half-time/double-time phải thử alternative BPM hypotheses.
- Tối ưu cut positions trong cửa sổ an toàn, không ép cắt lệch hành động hoặc câu nói.
- Score: `temporal_fit + beat_alignment + semantic_continuity - excessive_cut_penalty`.

---

## 13. Caption/subtitle engine

### 13.1. Data model

`TranscriptSegment -> WordToken(start,end,text,confidence,speaker?) -> CaptionGroup -> StyledOverlay + Sidecar`.

- Word alignment là output riêng có nguồn và confidence; nếu STT không hỗ trợ alignment ổn định, dùng segment-level subtitles thay vì giả vờ độ chính xác từ.
- Token có punctuation, whitespace policy; normalized text không làm mất dấu, emoji, tên riêng.
- Tự gộp cụm dựa semantic pause, độ dài ký tự, cps, giới hạn dòng, không chỉ cứng max_words=3.
- Hỗ trợ style anchored trong safe area; smart avoidance tại vùng mặt/caption của UI platform.

### 13.2. Typography

- Render ASS/libass khi phù hợp, test fallback fonts và fontconfig từng OS.
- Bundle font chỉ nếu có **quyền phân phối**, khai báo version/license; không copy font trademark tùy tiện.
- Nếu không hỗ trợ emoji màu/complex scripts đầy đủ, phải có fallback và warning.
- Các style cơ bản: `clean_lower_third`, `shorts_pop`, `podcast_classic`, `karaoke_word`, `meme_top_bottom`.
- Preview thumbnail layout khác export size phải dùng cùng typography layout engine/scaling policy.

### 13.3. Caption QA

- Overflow safe rectangle; không cắt dấu tiếng Việt; contrast readability; lines/chars, minimum on-screen duration.
- WPM/cps và speech timing; flag segments quá ngắn, overlap trái phép, caption che mặt.
- Video 9:16 và 16:9 có safe areas profile-specific; hỗ trợ override theo từng app UI version.

---

## 14. Local Media Intelligence Engine — hiểu footage thô trước khi dựng (mở rộng v3.1)

> **Nguyên tắc:** đây là một **pipeline trích xuất bằng chứng có timestamp**, không phải một lệnh "AI xem video" mơ hồ. Mỗi kết quả phải truy ngược được về `asset_id`, track/stream, source PTS, thuật toán, model, phiên bản và mức độ tin cậy. Tất cả tính năng cơ bản chạy local sau khi tải model lần đầu.

### 14.1. Mục tiêu cụ thể và ranh giới

AI cần trả lời được các câu hỏi: *Ở giây nào người A nói câu X? Khi nào người B bắt đầu nói? Đoạn nào tiếng nhạc bắt đầu lên? Video có những shot nào? Đâu là đoạn rõ nét, không rung, không trùng cảnh? Có shot phù hợp với câu narration hiện tại không? Nên cắt tại ranh giới nào để vừa đúng nghĩa lời nói, vừa liền mạch nhạc/hình?*

**Không đồng nhất:** (a) transcript văn bản, (b) forced-aligned word timestamps, (c) diarization (phân biệt speaker), (d) nhận diện danh tính người thật, (e) sound-event classification. Đây là các bài toán riêng; nhận diện speaker **không có nghĩa** nhận diện tên hay danh tính.

**Không đồng nhất:** FFT/STFT/spectrogram là thông tin **phổ tần âm thanh**; muốn phân tích video phải dùng frame statistics, motion vectors/optical flow, temporal embeddings, scene boundaries và thị giác máy tính. Phân tích phổ tần của một chuỗi tín hiệu chuyển động cũng có thể làm, nhưng chỉ là tính năng nghiên cứu P3, không thay thế nhận diện cảnh.

**Local-first đúng nghĩa:** không tự upload media/transcript lên cloud. `remote_asr`, `remote_vision` chỉ được phép nếu người dùng bật opt-in rõ ràng; AI phải biết kết quả nào ở local và kết quả nào là remote. Thư viện local không phải MCP tool: chúng là backend adapters được điều phối bởi vài tool ở mục 18.

### 14.2. Analysis DAG — pipeline 9 bước

```text
Raw asset (MP4/MOV/MKV/MP3/WAV/...)
    |
    v
[0. ffprobe + stream selection + source PTS map + checksum]
    |-----> [A. Video decode / sparse sampling]
    |                 |-> shot boundaries / keyframe thumbnails
    |                 |-> exposure / blur / shake / camera motion
    |                 |-> OCR / object / subject / visual embeddings (optional)
    |                 '--> time-stamped visual events
    |
    '------> [B. Audio demux -> mono 16 kHz ASR + original analysis stream]
                      |-> Silero VAD -> speech windows
                      |-> faster-whisper -> text segments
                      |-> forced alignment -> word intervals
                      |-> pyannote diarization -> speaker intervals
                      |-> FFT/STFT -> spectrum / spectral flux / RMS / loudness
                      |-> onset / BPM / beat grid / music vs speech
                      '--> audio / speech / music events
    |
    v
[C. Source-Time Fusion + confidence + provenance]
    |
    v
[D. SQLite FTS5 + optional vector index + typed analysis artifacts]
    |
    v
[E. Candidate Cut Generator + Multi-objective Shot Ranker]
    |
    v
Agent: evidence-rich search -> edit.plan -> timeline.patch(dry_run) -> preview -> QA
```

Điều phối bằng **DAG job tasks**: `probe` là dependency của tất cả; `audio.extract` chia ra `vad`, `spectrum`, `asr`; `asr` là dependency của `align`; `diarize` có thể chạy song song; `scene.detect` trước `shot.embed`; `fusion` chờ outputs yêu cầu. Cho phép `partial_result`, resume và cache theo stage.

### 14.3. Danh mục local analysis modules (không đồng nghĩa public MCP tools)

| Nhóm | Module / thư viện đề xuất | Dữ liệu đầu ra có timestamp | Mức |
|---|---|---|---|
| Decode | FFprobe, FFmpeg, PyAV tùy tác vụ | streams, codec, duration, rotation, fps, PTS, channels | P0 |
| Proxy | FFmpeg | proxy, thumbnails, audio waveform cache | P0 |
| Speech activity | Silero VAD / `faster-whisper` tích hợp VAD | khoảng lời nói, pause candidates | P1 |
| Speech transcription | `faster-whisper` (`base/small/medium/large-v3/turbo` theo benchmark) | segments, language, tokens/words, confidence proxies | P1 |
| Word alignment | WhisperX + language-specific CTC aligner | word start/end được căn lại theo nguồn | P1 |
| Speaker diarization | `pyannote.audio` Community-1 optional | speaker turns, overlap, uncertainty | P2 |
| Transcript cleanup | rules + multilingual tokenization | normalized/search text, punctuation, fillers; giữ bản verbatim | P1 |
| Audio waveform | FFmpeg/NumPy | RMS envelope, peak envelope, audio gaps | P0 |
| Loudness | FFmpeg `ebur128`, `loudnorm`, true-peak | LUFS, LRA, true peak, region gain | P1 |
| Spectrum | `scipy.signal` / `librosa` STFT | spectral bins, mel spectrogram, energy | P1 |
| Audio descriptors | librosa | centroid, rolloff, spectral flux, ZCR, contrast | P2 |
| Music rhythm | librosa hoặc Essentia | onsets, BPM hypotheses, beat grid, confidence | P2 |
| Music structure | novelty/self-similarity segmentation | section change candidates, not guaranteed chorus | P3 |
| Sound events | pretrained PANNs/YAMNet adapter (opt-in) | applause/laughter/traffic/etc., probabilistic tags | P2 |
| Audio separation | Demucs-compatible adapter (optional) | vocal/instrument stems; high compute/copyright policy | P3 |
| Scene/shot cuts | PySceneDetect Adaptive/Content | hard cuts, fades, boundaries, content scores | P1 |
| Keyframe sampling | FFmpeg/PyAV | representative frames tied to source PTS | P1 |
| Frame quality | OpenCV/NumPy | focus/blur, exposure, noise proxies, black/flash | P1 |
| Motion metrics | optical flow / encoded motion vectors | camera pan/tilt/shake, motion energy | P2 |
| Visual embeddings | local OpenCLIP/SigLIP adapter | image/shot embeddings; semantic retrieval | P2 |
| Visual duplicates | pHash/SSIM + temporal similarity | duplicate or near-duplicate candidates | P2 |
| Detection/tracking | optional lightweight object/person detector | bbox, track id, visibility for reframe | P2 |
| OCR | optional PaddleOCR/Tesseract with VI/EN config | signs, visible text, timestamps, bbox | P2 |
| Shot summarization | optional local VLM after sparse sampling | scene caption/hypothesis, confidence/references | P3 |
| Multimodal fusion | VIDCraft deterministic + ranking rules | event/cut candidates, evidence, ranking rationale | P1 |

**Không bật hết mặc định.** Trong "ingest fast", chỉ chạy probe/proxy/thumbnail/waveform + sampling. `deep_inspect` mới khởi động diarization, OCR, semantic embeddings, visual tracking hoặc VLM. Một máy yếu vẫn phải làm được slideshow/podcast thông thường.

### 14.4. Local Whisper STT hoàn chỉnh — từ video raw đến transcript tìm kiếm được

**Luồng:** `extract speech audio -> channel selection/downmix có chính sách -> Silero VAD -> chunk+padding -> faster-whisper -> language checks -> alignment -> optional diarization -> transcript index`.

- **Tách audio**: giữ nguyên audio stream gốc; tạo *derived analysis WAV* mono 16 kHz cho ASR, đồng thời giữ luồng 48 kHz/stereo gốc để phân tích chất lượng và export. Không lấy âm thanh ASR đã resample đưa thẳng vào bản xuất.
- **Mapping thời gian**: mỗi speech chunk lưu `chunk_start_pts`/sample offset, padding và drift policy; chuyển word times từ thời gian nội bộ chunk về **PTS nguồn**. Nếu dùng VAD loại khoảng lặng, bắt buộc duy trì map thời gian để timestamps không bị co lại sai.
- **Model quality tiers**: `fast` = base/small hoặc turbo nếu phù hợp máy; `balanced` = small/medium; `accurate` = medium/large-v3 hoặc turbo đã benchmark cho tiếng Việt. **Không tuyên bố model nào tốt nhất trước khi đo WER/CER trên tập tiếng Việt thực tế.** `tiny` là fallback low-memory, không là mặc định "chuẩn" cho caption/speech edit.
- **Language detection**: auto nhưng có override `vi`, `en`, mixed-language; log segment language nếu detect tin cậy. Tiếng Việt có tên riêng, từ tiếng Anh lẫn và phương ngữ -> hỗ trợ custom glossary/hotwords, đồng thời giữ bản nhận dạng thô.
- **Word timestamps**: `faster-whisper(word_timestamps=True)` dùng để có kết quả ngay; khi cần dựng theo từng từ, chạy forced alignment riêng. WhisperX hiện có cấu hình model căn chỉnh tiếng Việt `nguyenvulebinh/wav2vec2-base-vi-vlsp2020` (phải kiểm tra tải/compatibility/licensing lúc tích hợp).
- **Diarization**: pyannote Community-1 chạy local sau khi người dùng chấp nhận điều kiện truy cập model và tải về; lưu `speaker_0`, `speaker_1`, overlap và confidence/uncertainty. Không gán tên thật nếu người dùng chưa cung cấp.
- **Không tin transcript một cách mù quáng**: thiết lập flags `low_confidence`, `likely_hallucinated_silence`, `inaudible`, `overlap`, `alignment_gap`; có editor sửa transcript, versioning và invalidate semantic cuts/captions phụ thuộc vào nó.
- **Verbatim-first**: vẫn giữ "ừ", "à", lặp lời, ngắt câu trong bản raw. Clean transcript là một bản phái sinh, không làm thay đổi câu chữ và ý nghĩa nguồn khi tự cắt nội dung.

**Transcription output ví dụ (rút gọn):**

```json
{
  "asset_id": "raw_interview_01",
  "stream_id": "a:0",
  "language": "vi",
  "model": {"asr": "faster-whisper", "tier": "balanced", "alignment": "whisperx-vi"},
  "source_timebase": {"num": 1, "den": 48000},
  "words": [
    {"id":"w_001", "text":"Hôm", "start_tick":495360, "end_tick":506400, "speaker_id":"spk_0", "status":"aligned"},
    {"id":"w_002", "text":"nay", "start_tick":506400, "end_tick":518400, "speaker_id":"spk_0", "status":"aligned"}
  ],
  "segments": [
    {"id":"seg_1","start_tick":495360,"end_tick":628800,"text":"Hôm nay chúng ta...", "review":"not_required"}
  ],
  "review_flags": [],
  "provenance": {"audio_chunk_map":"meta/analysis/asr_chunk_map.json","model_rev":"pinned-hash"}
}
```

`start_tick/end_tick` ở ví dụ là tick trên timebase mẫu 1/48000; **không mặc định mỗi file nguồn đều có timebase này**. Backend phải chọn/convert qua `RationalTime` domain. Word-level độ chính xác là mục tiêu kiểm định, không phải bảo đảm tuyệt đối từ ASR.

### 14.5. Phổ tần của audio trong video raw: tính cái gì và dùng để edit thế nào?

**A. Waveform/RMS/peak**: tìm khoảng có tín hiệu, vùng âm lượng tăng đột ngột, khả năng có clap/pop, tiếng nền quá lớn; gợi ý fade/ducking và chọn điểm cắt tránh click. RMS **không** phân biệt chắc chắn lời nói với nhạc.

**B. STFT/FFT spectrogram**: biểu diễn năng lượng theo tần số và thời gian; giúp phát hiện thay đổi timbre, khoảng chuyển nhạc/noise, tiếng cao đột ngột. Không dump toàn bộ ma trận nhiều MB vào context; lưu local dạng array và trả chart/region + các feature đã tổng hợp.

**C. Spectral flux/onset strength**: ứng viên điểm nhấn nhạc, clap, tiếng gõ, hiệu ứng; phù hợp căn điểm chuyển cảnh. Cần lọc trùng/những onset không mang ý nghĩa dựng phim.

**D. Tempo/BPM/beat grid**: đề xuất `cut_on_beat`, `cut_half_bar`, `cut_on_downbeat`; có nhiều BPM hypothesis (nửa/gấp đôi tempo) và confidence, không ép cắt theo mọi beat. Với lời thoại, ưu tiên câu/ý nghĩa hơn beat.

**E. Spectral centroid/rolloff/ZCR/contrast**: đặc trưng bổ trợ phân biệt đoạn nhiều âm cao/ồn, thay đổi texture; **không diễn giải trực tiếp "cảm xúc", "hay", "viral"** chỉ từ chúng.

**F. Sound-event detector (optional)**: phân loại laugh/applause/dog bark/traffic/crowd/cheer với xác suất; khi tìm "đoạn mọi người cười", phối hợp sound tag + transcript + thumbnail. Nhãn model chỉ là candidate, không làm chứng cứ tuyệt đối.

**G. Speech/music mix**: VAD + music activity + acoustic event fusion để đề xuất giữ lời, hạ nhạc nền, xóa pause hay giữ lại reaction. Với nhiều kênh audio, phân tích từng stream/kênh thích hợp thay vì gộp nhầm.

`audio_features.parquet` / `npz` lưu dense spectral/temporal features; `audio_events.json` lưu events sparse:

```json
{
  "asset_id":"raw_01",
  "events":[
    {"type":"speech_end","at_tick":806400,"source":"vad+aligned_text","confidence":0.91},
    {"type":"onset","at_tick":813600,"source":"spectral_flux","strength":0.78},
    {"type":"beat","at_tick":816000,"source":"essentia","confidence":0.64},
    {"type":"laughter_candidate","start_tick":835200,"end_tick":888000,
     "source":"sound_event_model","score":0.71}
  ],
  "dense_features_ref":"vidcraft://assets/raw_01/analysis/audio/series"
}
```

Các confidence ở ví dụ chỉ minh họa cấu trúc, **không phải kết quả đo**.

### 14.6. Video raw: phân tích thị giác *và* chuyển động theo thời gian

1. **Shot boundary**: PySceneDetect Adaptive/Content theo PTS, trả ranh giới cú cắt cứng và fade candidates. *Shot* (đoạn máy quay liên tục) khác *semantic scene* (một sự kiện có thể gồm nhiều shot).
2. **Sampling thông minh**: một frame đầu/giữa/cuối shot + sample bổ sung ở peak motion/face change; không gửi toàn bộ 30fps cho VLM.
3. **Visual technical quality**: Laplacian variance (blur proxy), exposure/contrast/clipping, black frame, noise approximation, horizon tilt; normalize theo kích thước/nguồn, không so chỉ số tuyệt đối giữa mọi camera.
4. **Motion**: optical flow/motion vectors, shake, static vs dynamic, camera pan/zoom; đánh dấu đoạn camera di chuyển gấp để tránh cắt vào lúc motion xấu.
5. **Subjects**: face/person/object bbox, tracklets, subject persistence và occlusion; phục vụ auto reframe và phân biệt cảnh có người/cảnh B-roll.
6. **Semantics**: local OpenCLIP/SigLIP embedding trên keyframes; optionally VLM viết caption *có gắn frame refs* để tìm "người đang nấu ăn", "đồi núi", "biển chiều".
7. **OCR**: nhận chữ trong cảnh để tìm đoạn giới thiệu slide, bảng tên, địa điểm, mốc số; OCR bẩn phải được gắn uncertainty.
8. **Duplicates/diversity**: perceptual hash + embedding similarity để tránh cắt 5 shot trông gần giống nhau.
9. **Source video metadata**: color primaries/HDR/rotation/aspect ratio/rolling shutter artifacts nếu nhận biết; shot matching không được bỏ qua orientation/color transform.

Một visual shot cần có `start/end source PTS`, `technical_score_components`, `motion_summary`, `embedding_ref`, `keyframes`, `subjects[]`, `text_regions[]`, `tags[]`, `model_versions`. Không tự lấy `aesthetic_score` làm quyết định tuyệt đối vì thiên kiến đối với da người, ánh sáng, phong cách quay, hoặc nội dung cá nhân.

### 14.7. Multimodal Fusion Timeline — tài sản quan trọng nhất cho AI

**Không nhét tất cả dữ liệu vào `timeline.json`.** Tạo **Analysis Timeline** riêng, là kho bằng chứng mô tả file gốc, độc lập với Editorial Timeline (quyết định clip nào được dùng).

```text
SOURCE ANALYSIS TIMELINE (immutable input, versioned derived data)
  speech:     [speaker_0: phrase A] ... [speaker_1: phrase B]
  words:      w1 w2 w3 ... (source PTS)
  audio:      onset | beat | clap | speech pause | noise
  visual:     [shot A] | [shot B] | [shot C]
  subject:    face/person tracks
  quality:    blur/shake/exposure series
  semantics:  embeddings / tags / OCR
                         |
                         v
  Edit Candidate Generator -> range [in,out] + reasons + restrictions
                         |
                         v
EDITORIAL TIMELINE: selected clips, transitions, captions, mix, output profiles
```

**Fusion policy:** luôn convert mốc đo của từng module về *nguồn PTS* trước; thay đổi `src_in/out` không được làm mất mối liên kết. Khi clip speed=0.75x hoặc reverse, map thời gian nguồn sang project frame phải có explicit warp function.

**Cắt theo lời thoại**: lấy exact phrase -> resolve word range -> mở rộng handles 80–200ms có điều kiện -> tìm speech pause gần nhất -> tránh cắt giữa âm tiết/nguyên từ -> giới hạn body context -> dry-run. Với câu nhiều lần xuất hiện trả nhiều candidate ranges thay vì chọn mù.

**Cắt theo nhạc**: tìm beat/downbeat gần edit boundary; nếu snap gây mất ý nghĩa lời, giữ speech boundary và dùng audio crossfade/SFX phù hợp. Music bed và source speech không nhất thiết có cut điểm trùng.

**Cắt theo hình**: tránh vùng blur/shake, giữ khoảng đủ cho người xem hiểu hành động, ưu tiên scene event continuity, frame in/out phải theo policy. Khả năng nhận diện action phức tạp là P3, không khẳng định chỉ optical flow là hiểu hành động.

**Score candidates** *theo mục tiêu*:

`score = 0.28 semantic + 0.20 speech_completeness + 0.15 visual_quality + 0.12 temporal_continuity + 0.10 beat_fit + 0.10 subject_visibility + 0.05 diversity - penalties`

Trọng số trên chỉ là **khởi tạo để thử nghiệm**, không là "công thức tối ưu"; học/tune từ dataset manual human labels và user preferences. Report tách từng điểm, evidence và uncertainty; không chỉ một số score.

### 14.8. Hai tool truy xuất mới — KHÔNG nhân mỗi analysis module thành MCP tool

Giữ `asset.analyze` là **entrypoint duy nhất để chạy local jobs**, với:

```json
{
  "asset_ids":["raw_01"],
  "profile":"balanced",
  "types":["speech","word_alignment","speakers","spectrum","sound_events","scenes","quality","motion"],
  "range":{"start_seconds":0,"end_seconds":90},
  "device_policy":"auto",
  "budget":{"max_vram_mb":4096,"max_runtime_seconds":300},
  "cache_policy":"reuse",
  "dry_run":false
}
```

Trả `job_id`, cache hits, stage status, feature refs, errors từng stage; không trả cả transcript dài hoặc spectrogram đặc vào tool response.

**Thêm đúng 2 public tools ở P1 (đưa tổng từ 24 lên 26):**

- `analysis.get(project_id, asset_id, types, range, detail=summary|events|words|dense_ref, page_size, cursor)`: đọc transcript words/speaker/scene/audio events theo thời gian; trả typed results và references. Đây là read-only.
- `footage.search(project_id, query, modalities=[speech,visual,audio], filters, limit)`: hybrid search; kết quả `asset_id`, `source_range`, `why_match`, `evidence_refs`, `confidence`, thumbnail/audio sample reference. Ví dụ `"lúc nói về giá rồi mọi người cười"` hoặc `"ảnh cận mặt không bị rung"`.

Các API hiện có không phải nhân bản:
- `transcript.search` tiếp tục tối ưu exact/FTS phrase query; `analysis.get` trả nội dung đầy đủ khi cần.
- `edit.plan` dùng candidates, không gọi thẳng model/FFmpeg không kiểm soát.
- `timeline.patch` vẫn là lối duy nhất thay đổi editorial timeline.
- `qa.inspect` phân tích output đã render, **khác** `asset.analyze` phân tích raw input.

**Token strategy**: query -> 5–10 top candidates + reasoning/evidence khoảng ngắn -> agent chọn -> `analysis.get(range)` nếu cần -> patch. Keyframe images gửi bằng MCP resources/URI có quyền, không nhúng base64 mặc định.

### 14.9. Output layout, indexing và cache

```text
projects/{project_id}/assets/analysis/{asset_id}/
  manifest.json                     # sha256, source streams, modules, versions
  source_pts_map.json               # per-stream PTS/offset/drift metadata
  audio/
    extracted_asr_16k.wav           # optional derived, delete policy
    waveform_1k.npz                 # small view for UI
    spectrogram_chunks/*.npz        # dense, NEVER dump into LLM prompt
    acoustic_features.parquet
    events.json                     # beats/onsets/pauses/sound labels
    loudness.json
  speech/
    vad.json
    asr_segments.json
    aligned_words.json
    speaker_turns.json
    transcript_search.txt
    corrections.json
  video/
    shots.json
    quality_features.parquet
    motion_events.json
    keyframes/*.jpg
    OCR.json
    embeddings.npz
  index.sqlite                      # FTS5 + numeric time indexes
  provenance.json                   # model hashes/configs/licensing
```

- **Fingerprint cache keys**: `(asset_checksum, stream_id, module_id, model_revision, params, segment_range, decoding_policy, tool_version)`. Model update chỉ invalidate module phụ thuộc; chỉnh caption không re-run STT.
- **Indexing**: SQLite FTS5 cho transcript/chữ OCR; B-tree theo `asset_id/start_pts/end_pts`; ANN chỉ khi số frames/shot vượt ngưỡng benchmark cụ thể. Dữ liệu dense ưu tiên NPZ/Parquet, không JSON.
- **Data retention**: người dùng xóa derived audio/embeddings/transcript riêng; không xóa originals. Transcript có thông tin cá nhân, cần exclude khỏi debug logs mặc định.
- **Scheduling**: CPU pool cho probes/STFT, GPU worker tuần tự hoặc giới hạn đồng thời cho ASR/vision; tránh load cùng lúc Whisper + pyannote + VLM trên GPU nhỏ. Cold-model warm-up hiển thị riêng trên progress.
- **Resource modes**: `lite` (CPU/no models); `balanced` (ASR small + scene + audio descriptors); `deep` (alignment, diarization, embeddings, OCR, events). Thiết bị không đủ RAM -> skip với status, không crash.
- **Graceful degradation**: nếu WhisperX tiếng Việt fail, dùng timestamps của faster-whisper + đặt `alignment_status=approximate`; nếu model sound event không có, vẫn dùng waveform/onsets. Không giả vờ phân tích thành công.

### 14.10. Acceptance tests cho local intelligence

1. **STT tiếng Việt 10 phút**: lấy một corpus có transcript chuẩn, đánh giá WER/CER riêng VI/EN/codeswitch, không tự đặt ngưỡng "97%" nếu chưa biết chất lượng nguồn.
2. **Alignment**: annotate thủ công 100–200 word boundaries trên ít nhất 3 chất giọng và 2 mức nhiễu; báo median/p95 absolute boundary error (ms), không chỉ WER.
3. **Diarization**: 2/3 speakers + overlapped speech; DER/JER hoặc chỉ số tương đương; sai speaker phải visible cho reviewer.
4. **Audio beat/onset**: so với manually labeled clap/downbeats, precision/recall trong tolerance; tempo half/double policy.
5. **Shot detection**: 20–50 edits labeled, precision/recall ranh giới +/- 1–2 frames khi input cho phép; VFR mapping test.
6. **Footage search**: 30 natural queries local (speech/visual/audio/hybrid), đo Recall@5/nDCG@5 và lý do đúng/sai; không "1 shot demo đẹp = tốt".
7. **Semantic cut**: 20 câu VI có nhiều chỗ lặp, filler, pause, overlap; dry-run cut không cắt mất âm tiết/đổi nghĩa ngoài objective.
8. **Reproducibility**: cùng asset+model+params -> cùng normalized event data trong môi trường pinned; version change invalidates đúng nhánh.
9. **Budget degradation**: CPU-only, GPU 4 GB và GPU cao hơn (nếu có), long video >60min, cache cold/warm, cancel/resume và no-OOM.
10. **Privacy**: đo không có network transmission trong local mode; transcript không lộ stdout/logs; deletion derived data hoạt động.

### 14.11. Phân kỳ thực hiện để không phá deadline

**P1A — ưu tiên ngay sau core render:** `audio demux/source PTS`, Silero VAD, faster-whisper local, raw/verbatim transcript, word timestamps, waveform/RMS/spectrogram cơ bản, PySceneDetect, `analysis.get`, `footage.search` dựa FTS. Đạt được "cắt đúng câu nói + phát hiện khoảng im lặng".

**P1B — hoàn thiện cắt thông minh:** WhisperX VI forced alignment, tiếng Việt hỗn hợp, versioning transcript corrections, sound onsets, technical shot quality, evidence-rich cut proposals. Đạt được "bám sát từ/câu và không cắt vào âm thanh chuyển".

**P2 — tăng khả năng tự chọn footage:** pyannote diarization, beat grid, local visual embeddings, shot ranking, OCR, audio event classes, motion/subject tracking. Đạt được "tìm cảnh, phản ứng, cắt theo nhạc và đa speaker".

**P3 — mở rộng nghiên cứu:** audio source separation, VLM scene understanding, semantic action localization, visual temporal-frequency analytics, long-form content structure, GPU batch optimization. Chỉ thêm khi P1/P2 đã chứng minh có lợi ích bằng benchmark.

### 14.12. Quyết định chốt cho Media Intelligence

**Chọn xây dựng một `Local Analysis Engine` phong phú (~25 backend adapters), không phải ~25 MCP public tools.** Public interface của toàn dự án chỉ tăng từ **24 lên 26 tools** (`analysis.get`, `footage.search`), còn thư viện local được orchestration trong worker. Lợi thế sản phẩm không nằm ở số lượng thư viện đã import mà ở **source-time mapping, confidence, evidence retrieval, cut quality, cache và khả năng debug**.


---

## 15. Creative intelligence và agent closed-loop (phần mở rộng lớn nhất)

### 15.1. Các vai trò logic (không nhất thiết cần nhiều LLM)

1. **Brief Interpreter:** chuyển prompt thành objective, audience, duration, platform, tone, mandatory assets, prohibited content, rights policy.
2. **Media Librarian:** biết assets nào có, thiếu assets nào, điểm mạnh/yếu/chất lượng/quyền sử dụng.
3. **Story Planner:** tạo hook -> build -> payoff/call-to-action, outline và shot plan, không sửa trực tiếp timeline.
4. **Timeline Editor:** biến plan thành atomic domain ops; không sinh FFmpeg.
5. **Audio Director:** chọn bed/voice/ducking/cut points theo objective.
6. **Quality Critic:** đọc visual samples+reports, phát hiện timing/layout/audio issues, đề xuất edit nhỏ.
7. **Policy Guardian:** điều kiện quyền sử dụng asset, nội dung nhạy cảm, network budget, approval.

Các vai trò có thể là **logic modules + prompts** chạy trên cùng LLM, không nhất thiết kiến trúc multi-agent tốn token.

### 15.2. Creative Brief structure

```json
{
  "goal": "Video du lịch 30 giây",
  "audience": "bạn bè và người xem TikTok",
  "duration_range_sec": [25,35],
  "aspect_ratio": "9:16",
  "language": "vi",
  "narrative": ["hook", "highlights", "ending"],
  "pacing": "medium",
  "music_mood": "chill",
  "must_use_asset_ids": ["a01","a02"],
  "avoid": ["hard_strobe", "copyright_unknown_audio"],
  "rights_policy": "personal_noncommercial",
  "quality_priority": "balanced",
  "agent_budget": {"max_patches":8,"max_previews":4,"max_network_fetches":5}
}
```

### 15.3. Shot Plan format

```json
{
  "segments": [
    {"role":"hook","duration_frames":60,"asset_candidates":["a05","a12"],"why":"cảnh rõ chủ thể"},
    {"role":"build","duration_frames":540,"asset_candidates":["a01","a03"],"why":"mạch thời gian"},
    {"role":"payoff","duration_frames":240,"asset_candidates":["a07"],"why":"kết mạnh"}
  ]
}
```

Editor chỉ commit shot plan nếu nguồn hợp lệ, tổng duration fit budget và quality constraints.

### 15.4. Scoring và selection

Đề xuất điểm tương đối, không xem là điểm thị hiếu có tính khách quan:

`shot_score = 0.30*semantic_relevance + 0.20*technical_quality + 0.15*motion_interest + 0.15*narrative_fit + 0.10*diversity + 0.10*music_fit - penalties`

- Weights thành config có A/B evaluation; phải normalize scores theo modality.
- Penalize repeated near-duplicate shots, low resolution, abrupt mismatched direction, rights uncertainty, excessive cuts.
- Có explainable selection: tại sao chọn/loại một clip.
- Không dùng mô hình aesthetic làm tiêu chuẩn tuyệt đối (bias với người, bối cảnh, chủ đề).

### 15.5. Closed-loop protocol

```text
Request
  -> Inspect project/assets/rights
  -> Build or revise Brief
  -> Generate Shot Plan
  -> timeline.patch(dry_run=true)
  -> Validate + approval if needed
  -> timeline.patch(commit)
  -> render.storyboard + optional preview sample
  -> qa.check + critic.review
  -> if high-severity issues: propose bounded patch
  -> repeat at most K iterations, or stop on no progress
  -> final export and post-export verification
```

- Mỗi iteration báo `issues_before`, `issues_after`, `revision`, token/tool budget, changes.
- **Không tự sửa vô hạn**. Stop nếu improvement score không tăng qua 2 vòng hoặc vượt budget.
- Ưu tiên objective metrics (audio clipping, overflow) trước aesthetic subjective.
- Không tự gắn nhãn `viral`, không khẳng định đảm bảo lượt xem/CTR.
- Những việc có thể phá creative intent (đổi nội dung phát ngôn, xóa câu, tìm stock thay cảnh thật) cần confirmation rule theo mode.

---

## 16. Resource providers và license-by-design

### 16.1. Phân loại nguồn đúng

- **User assets**: do user import, quyền sử dụng do user xác nhận hoặc gắn bằng chứng.
- **First-party templates/CC0**: có giấy phép hoặc public domain rõ, metadata được đóng gói hợp lệ.
- **Stock with specific license**: Pexels/Pixabay; phải tuân terms và hạn chế từng trường hợp.
- **CC-BY/CC-BY-SA/CC-NC**: sử dụng theo điều kiện cụ thể; CC-NC không auto-export thương mại.
- **Unverified rights/reaction GIFs**: chỉ search/recommend nếu provider cho phép; không mặc định tải/lưu và xuất bản.

### 16.2. Thay đổi provider quyết liệt

| Provider | V3 disposition | Giải thích |
|---|---|---|
| Pexels | P1 với attribution/license metadata + compliance | Không tự bulk crawl, không phân phối asset dưới dạng standalone, không tạo dataset/training nếu không được phép. |
| Pixabay | P1 với asset-level checks và source records | Royalty-free có hạn chế; không giả định đồng nghĩa CC0. |
| Freesound | P2, chỉ file có license phù hợp + compliance | API/rate limits, CC BY/NC khác nhau. |
| Local licensed library | P0, ưu tiên cao nhất | Offline, chủ động quyền sử dụng. |
| Tenor | **Không tích hợp** | API chính thức sunset từ 30/06/2026. |
| GIPHY | **Không đưa vào auto-fetch/render pipeline v1** | Terms/API hạn chế cache/store media và việc mix results; cần phương án cấp phép rõ trước khi dùng. |
| YouTube rip/audio mirror | Không tích hợp | Không thu thập và tải trái điều khoản/bản quyền. |
| TTS providers | P2, theo điều khoản riêng | Không tự khẳng định giọng hay service được phép mọi mục đích. |

### 16.3. Provider interface

```python
class MediaProvider(Protocol):
    id: str
    capabilities: set[str]
    async def search(self, query: SearchQuery) -> SearchPage: ...
    async def get_license(self, candidate_id: str, intended_use: UseCase) -> LicenseDecision: ...
    async def fetch(self, candidate_id: str, dest: SafeDestination) -> ImportedAsset: ...
```

- Interface `fetch` chỉ được gọi khi `get_license` trả `allowed` cho use case và provider cho phép download/cache.
- `SearchPage` có provider-specific ranking; không tự hợp nhất danh sách vi phạm terms.
- Per-provider request limiter/backoff/quota, ETag và caching **chỉ khi được phép**.
- Network search offline fallback rõ ràng, không nói dối "tìm được".

### 16.4. License Decision

`allowed | denied | review_required | unavailable`; kèm `rights`, `source_url`, `license_url`, `author`, `attribution`, `restrictions`, `evidence_time`, `intended_use`.

- Check `commercial`, `derivatives`, `distribution`, `attribution`, identifiable people/trademarks, platform constraints, media download/storage rules.
- Quy định nào không xác minh được -> `review_required` chứ không auto-approve.
- Ghi `asset_license_snapshot` để kết quả export có bằng chứng tại thời điểm lấy file.
- Không tự thêm end-card 2 giây cho mọi CC-BY: attribution có thể ở nơi thích hợp khác tùy license; user chọn format credits. Quyền của nguồn và nội dung credit phải đáp ứng điều kiện.

### 16.5. License QA gate

- User chọn `personal`/`commercial`/`editorial`/`internal`.
- Export preflight kiểm mọi asset trong graph reachable, không chỉ asset đang import.
- `denied` -> block; `review_required` -> request approval/evidence theo policy; `allowed` -> credits package.
- Export `asset_provenance.json`, `credits.txt`, và optional metadata/description template.

---

## 17. Security model cho MCP/local/remote

### 17.1. Threat model

- Agent/LLM prompt injection từ tên file, transcript, EXIF, web description và metadata provider.
- Local path traversal/symlink escape, UNC paths và Windows junctions.
- SSRF qua `asset.ingest(url)`/provider fetch; localhost/cloud metadata/internal services.
- Arbitrary command execution qua user-controlled FFmpeg filters/paths/font/lut filenames.
- Decompression bombs/malformed media gây crash/DoS, oversized outputs, disk fill.
- Leaked API keys/logs, unauthorized HTTP MCP access, DNS rebinding.
- Project-id guessing/cross-project file access khi có HTTP multi-user.
- Network download và disk writes tốn phí hoặc dùng quá hạn mức.

### 17.2. Concrete controls

1. **No generic code execution**: danh sách filters/options từ trusted registry; `subprocess.run([...], shell=False)`, PATH/executable pinned.
2. **Project sandbox**: canonicalize/re-resolve paths; allowlist roots; chống symlink race, kiểm path ownership sau open bằng file descriptor khi có thể.
3. **URL policy**: allowlist provider domains, HTTPS, redirects có giới hạn và revalidate mỗi hop, block private IP/ranges/localhost/link-local; reject schemes khác.
4. **Resource limits**: max file bytes/duration/resolution/frames, max concurrent tasks, CPU/memory/time budgets, network quota.
5. **Content sniffing** và FFprobe/FFmpeg trong low-privilege worker; container sandbox tùy nền tảng.
6. **MCP auth**: local stdio mặc định. HTTP bind loopback; remote mode phải có auth, origin/host allowlists, TLS qua reverse proxy.
7. **No secret in LLM outputs**: keys lấy từ env/OS secret storage; log scrubbing; avoid `.env` upload.
8. **Prompt injection separation**: transcript/metadata là data untrusted; không cho chúng ra lệnh tool. Policy quyết định quyền và network trước LLM.
9. **Asset content rights**: tránh data exfiltration bằng yêu cầu upload toàn bộ file lên remote analyzer mà user không đồng ý.
10. **Secure release**: dependency scanning, pin wheels, SBOM, signed checksums khi có khả năng.

### 17.3. Security tests

- `../../secret`, `%2e%2e`, symlink/junction, alternate data streams Windows, UNC.
- SSRF localhost, IPv6 loopback, redirect external->private, DNS rebinding.
- Malicious filenames `' ; & |` không thực thi shell, FFmpeg concat demuxer quoting safe.
- EXIF/prompt injection không làm agent đổi policy hoặc truy cập file khác.
- Oversized image/zip/short file claiming huge frames; timeout và graceful error.
- Concurrent edit conflict, cancelled export, power-loss during atomic commit.

---

## 18. MCP API — inventory chuẩn hóa

**Nguyên tắc:** Số lượng tool không phải KPI. Tách rõ **public MCP API** và internal Python methods. Các tên bên dưới là đề xuất namespace, không phụ thuộc cú pháp dấu chấm của từng client.

### 18.1. P0 public tools — 12 tools

| # | Name | Input chính | Output |
|---|---|---|---|
| 1 | `project.create` | name, profile, policy | project_id/revision |
| 2 | `project.inspect` | project_id, fields | summary/settings |
| 3 | `asset.ingest` | project_id, local handles | asset IDs, job ID |
| 4 | `asset.inspect` | project_id, asset_ids | metadata/preview refs |
| 5 | `timeline.get` | project_id, view, range/page | revision/clip summary |
| 6 | `timeline.patch` | project_id, base_revision, ops, dry_run | diff/new revision |
| 7 | `timeline.history` | project_id, action=branches/revert/create | revision reference |
| 8 | `render.storyboard` | project_id, revision, range | contact sheet ref |
| 9 | `render.preview` | project_id, range/profile | job_id/artifacts |
| 10 | `render.export` | project_id, preset/policy | job_id/artifacts |
| 11 | `job.get` | job_id | status/progress/result |
| 12 | `job.cancel` | job_id | cancellation status |

### 18.2. P1 tools — thêm 7

| # | Name | Input | Output |
|---|---|---|---|
| 13 | `asset.analyze` | asset_ids, types | job_id/analysis refs |
| 14 | `media.search` | query, kind, intended_use | candidate page/license |
| 15 | `media.import` | approved candidates | local asset refs |
| 16 | `transcript.search` | phrase/time/speaker | grounded segments |
| 17 | `caption.generate` | source, language/style | dry-run caption ops |
| 18 | `audio.process` | track/ops, dry_run | audio changes/report |
| 19 | `qa.inspect` | revision, profile, severity | report/ref/issues |

### 18.2b. P1 read-only local-analysis tools — thêm 2

| # | Name | Input | Output |
|---|---|---|---|
| 25 | `analysis.get` | project, asset, modalities/types, source time range, pagination | word/scene/audio event evidence, dense artifact refs |
| 26 | `footage.search` | query, modalities, filters, top_k | candidate ranges với score, evidence, confidence và thumbnail/audio preview refs |

Hai tool này không chạy model. Chúng đọc kết quả `asset.analyze`, do đó không lặp lại nhiệm vụ và không làm nở tool surface một cách không cần thiết. Chi tiết contract tại **14.8**.

### 18.3. P2 tools — thêm 5

| # | Name | Input | Output |
|---|---|---|---|
| 20 | `edit.plan` | brief, candidate assets | explainable shot plan |
| 21 | `edit.auto` | plan, bounded policy | revisions/iterations |
| 22 | `effect.catalog` | category/profile | effect schema/example |
| 23 | `style.apply` | style, scope, dry_run | timeline operations |
| 24 | `interchange.export` | format, package | portable package |

**Tổng v3.1:** P0 = 12, P1 = 21 (trong đó 2 read-only local-analysis tools), P2 = 26.

**Mở rộng v3.2:** thêm **7 optional design tools** (ID 27–33) tại mục 33.11; đầy đủ **33 tools**, nhưng MCP facade chỉ quảng bá subset được yêu cầu theo capability để tránh bơm token không cần thiết. Đánh số 25/26 là ID append-only để không đổi identity các tool 1–24. Có thể hiển thị tool subsets theo client/profile, tránh nhồi mô tả tất cả tool vào context của agent; chỉ expose subset phù hợp với client/profile. Không phải cả 33 tools đều cần có trước MVP.

### 18.4. Cross-cutting tool contract

Every tool receives/derives: `project_id` where applicable, request/correlation ID, policy context. Outputs:

```json
{
  "ok": true,
  "data": {},
  "revision": 14,
  "warnings": [],
  "artifacts": [{"uri":"vidcraft://projects/prj_abc/previews/p14.mp4","kind":"video"}],
  "next_actions": ["qa.inspect"]
}
```

- Use MCP resources (`vidcraft://...`) for thumbnails, waveform, transcript slices and reports where client supports. Không dump base64 N ảnh mặc định.
- Cursor pagination/summaries; hard limits on response bytes and token estimates.
- `effect.catalog` với schema; `timeline.patch` dùng discriminated union có tool-generated JSON schema.
- Cần discover tools stable, deterministic order; test schema trên MCP Inspector và ít nhất 2 client thật.

---

## 19. Presets và effect roadmap

### 19.1. 5 core profiles trước

1. `short_vertical`: 1080x1920, 30fps, safe-area by platform, H.264/AAC.
2. `youtube_landscape`: 1920x1080, 30fps (không tự chọn 4K source/canvas).
3. `podcast_landscape`: 1920x1080, flexible fps, voice-priority audio.
4. `slideshow_vertical`: 1080x1920, image Ken Burns, transitions nhẹ.
5. `square_social`: 1080x1080, optional captions.

Meta-presets TikTok/Reels/Shorts là presentation variants của `short_vertical`, không cần duplicate cả engine. Các safe margins/loudness cần version cập nhật theo giao diện nền tảng, tránh hardcode coi là bất biến.

### 19.2. P0 core effects — chính xác 14 effects

| Category | Effect IDs |
|---|---|
| Transform (4) | `fit`, `fill`, `crop_pan`, `ken_burns` |
| Transitions (3) | `cut`, `crossfade`, `dip_to_black` |
| Look (3) | `brightness_contrast`, `saturation`, `lut` |
| Text (2) | `static_title`, `lower_third` |
| Time (2) | `constant_speed`, `freeze` |

- Core registry có `schema`, `cost`, `supports_preview`, `supports_cache`, `dependencies`, `frame_behavior`, `media_types`, `validation`, `render_backend`, `test_fixture`.
- Mỗi effect có preview golden frames và cross-platform checksum/visual tolerance.
- Không tự coi hiệu ứng motion blur, tracking, true speed ramp là cheap.

### 19.3. P1 advanced effects

`slide`, `push`, `zoom_transition`, `vignette`, `blur_background`, `film_grain`, `sharpen`, `denoise_light`, `caption_pop`, `karaoke_highlight`, `meme_text`, `audio_fade`, `audio_duck`, `voice_denoise`.

### 19.4. P2 advanced effects

`auto_reframe`, `subject_tracking`, `beat_zoom`, `speed_ramp`, `motion_stabilization` (cần đo thật), `glitch`, `whip_pan`, `split_screen`, `dynamic_collage`, `camera_shake`, `animated_masks` limited, `color_match`.

- Hard flashing/strobe effects default disabled hoặc warning; accessibility policy.
- LUT inventory dùng content hash và license riêng.
- Nếu một effect chỉ tồn tại dưới dạng ý tưởng FFmpeg, đánh dấu `experimental` chứ không claim implemented.

### 19.5. Style system (v3.2: xem mục 33)

Style là **declarative rule set**, không mutate mù: `typography`, `pacing`, `audio mix`, `color look`, `transition distribution`, `frame composition`, `safe zones`, `watermark/credits`. Apply style có dry-run diff và được revert; không ghi đè manual keyframes nếu không explicit.

---

## 20. QA layer theo ba giai đoạn

### 20.1. Before render: static preflight

- Missing assets; corrupt probe, unsupported codec/filter; invalid bounds/handles; duration mismatch.
- Caption font missing, text potentially overflow, external licensing unresolved.
- Resource estimate quá budget (codec+resolution+duration+effect costs).
- Feature unsupported theo OS/hardware; fallback rõ.

### 20.2. Preview QA

- Storyboard representative ở shot/transition boundaries **và** samples phân bố theo thời gian.
- OCR/layout detector optional; caption safe bbox check from layout stage chính xác hơn screenshot OCR.
- Detect black/blank/frozen intentionally vs accidentally: freeze effect/solid black có thể là chủ ý, không block mù.
- Audio sample waveform và peak; compare planned shot cuts với rendered timestamps.
- Agent critique phải nhận kèm brief, không chỉ xem frame đơn lẻ để tránh đề xuất trái ý người dùng.

### 20.3. Post-export QA

- File decodable toàn bộ hoặc spot/full decode theo release mode; stream count/codecs/pixel format/duration.
- Audio integrated LUFS/LRA/true peak, audible gaps, possible clipping.
- Video black frames/freeze, unexpected letterbox, frame pacing, A/V drift.
- Subtitle sidecar timestamps, CSS/ASS fonts, safe area at final geometry.
- License/provenance package completeness.
- Test export and reverse-probe; artifact QA report kèm `pass/warn/fail` và severity.

### 20.4. Severity và gates

- **BLOCK:** missing source, invalid media, impossible rights, corrupt file, >specified A/V sync drift, clip outside frame.
- **FAIL:** configured loudness/peak targets fail, critical caption crop, severe unexpected blank/frozen artifacts.
- **WARN:** aesthetic, pacing, minor caption contrast, uncertain STT, soft preference.
- `force` chỉ bypass có chọn lọc những gate cho phép; **không bypass license `denied`/sandbox/security**.

---

## 21. Performance benchmarking thực tế

### 21.1. Test machines

- `CPU-LOW`: laptop 4–6 cores, RAM 16 GB, không dGPU.
- `CPU-MID`: desktop 6–8 cores, RAM 32 GB, SSD NVMe.
- `GPU-MID`: dGPU phổ thông với hardware decode/encode, RAM 32 GB.
- Ghi FFmpeg version/build options, encoder, OS, CPU/GPU, drive, thermal state.

### 21.2. Workloads

- `S1`: 20 ảnh 4K -> slideshow 30s, 1080x1920, 2 tracks, Ken Burns, basic transitions.
- `S2`: 8 video smartphone VFR -> 30s vertical, overlay/caption/audio mix.
- `S3`: talking-head 10min -> remove silence, STT/caption, background music.
- `S4`: podcast 60min -> cut/normalize/caption and 1080p export.
- `S5`: 100 media assets -> FTS/thumbnail search and timeline patch.

### 21.3. Metrics

- Time-to-first-**storyboard** cold/warm, not conflated with video preview.
- Time-to-first-**playable preview** cold/warm, measured 5s sample and 30s project.
- Preview/export throughput FPS, realtime ratio, p50/p95 job wait.
- Cache hit ratio and % work avoided after changing text vs music vs global LUT.
- Agent total tool calls, MCP payload bytes/tokens, no-op/failure repair count.
- Peak memory/disk cache, process crashes, canceled job cleanup.

### 21.4. Targets theo maturity

| Metric | MVP target | Stretch after optimization |
|---|---|---|
| `timeline.patch` validation+commit (small project) | p95 <300ms local | p95 <100ms |
| Cached storyboard (6 thumbs) | p50 <3s mid hardware | p50 <1s |
| Warm 5s 360p preview (light effects) | p50 <8s CPU-mid | p50 <3s |
| Re-render cost after caption-only edit | <60% of cold full equivalent | <25% |
| Export 30s 1080p H.264 | Log throughput, no universal SLA | Faster-than-realtime on GPU-mid if supported |
| Audio final LUFS | target ±1 LU on test fixtures | ±0.5 LU when feasible |
| Long-form completion | 60min content no OOM on 32GB | 16GB with segmented processing |

Các ngưỡng này là **provisional**; baseline ở M0 có quyền điều chỉnh và phải công bố số đo mới. Không hứa 2 giây cho cold 30s preview trên laptop yếu.

---

## 22. Interoperability: OTIO, XML, EDL đúng giới hạn

### 22.1. Export tiers

- **Tier A:** cuts, gaps, clip source ranges, track assignments, basic transitions, markers, metadata.
- **Tier B:** transform/crop, audio basic gain/fades khi adapter hỗ trợ; behavior có thể khác editor.
- **Tier C:** custom FFmpeg effects, karaoke typography, auto-reframe curves, audio plugins **không bảo đảm portable**.

### 22.2. Deliverables

`project.otio`, optional `project.xml` (FCP7 XML where tested), `assets/` relink package hoặc manifest absolute/relative, `rendered_reference.mp4`, `export.srt`, `credits.txt`, `provenance.json`, `compatibility_report.md`.

### 22.3. Tests

- OTIO can parse/write and equivalent timing preserved.
- Import into Premiere/DaVinci test bằng GUI/automation khi có môi trường; không chỉ `otiostat` là đủ.
- Media relink trên máy khác; track order, transitions, cut timing, audio sync.
- Report effects not transferable, recommend baked reference when needed.

---

## 23. API workflows E2E cụ thể

### W1. 20 ảnh Đà Lạt -> video 30s

1. `project.create(short_vertical, personal)`, ingest 20 ảnh.
2. Asset probe, dedupe near-identical optional, score composition/quality nếu bật.
3. Agent `edit.plan` sắp hook 2s -> highlights -> ending; tổng 30s.
4. Query local licensed music; remote `media.search` chỉ sau user opt-in và license policy.
5. `timeline.patch(dry_run=true)`, validate duration/source orientation.
6. Commit, storyboard sampling theo cut boundaries; sửa ảnh crop chủ thể.
7. 5s preview, QA text/music; export 1080p, verify + credits.

**Pass:** 1080x1920 decodable 28–32s, 20 ảnh được chọn theo plan, tiếng nhạc không clipping, no missing assets, caption nếu brief có text.

### W2. Podcast 60min -> bản rút gọn 10–15min

1. Ingest audio/video; STT+VAD+speaker segmentation optional.
2. Người dùng chọn objective: summary highlights, remove filler hoặc clean version. **Không tự cắt nội dung làm đổi nghĩa lời nói** khi chưa rõ objective.
3. Search transcript -> candidates ranges; summarize rationale + confidence.
4. Dry-run cuts, preserve minimum pauses, crossfade audio at safe boundaries.
5. Captions, loudness normalization, storyboard/chunk preview tại joints.
6. Export package + transcript references.

**Pass:** Không có A/V gap ngoài ý muốn, captions VI hiển thị dấu đúng, nội dung được review theo sampling của clip joints, LUFS/TP đạt target.

### W3. Meme/short commentary từ 0 assets hợp lệ

1. User prompt -> script/shot plan.
2. Search **approved licensed library** hoặc stock có commercial/right use phù hợp; thiếu meme license thì hỏi để user cung cấp hoặc chuyển sang original text/sticker.
3. TTS optional (license/privacy policy); captions + SFX từ licensed library.
4. Fast cut với meaningful timing (không cứng mỗi 1.5s); preview, QA, credits.
5. Export và provenance; không claim đã có trend/viral music nếu chưa kiểm nguồn.

**Pass:** Mọi source có license state hợp lệ cho intended use, không có GIPHY scraping/download trái terms.

### W4. One long video -> 5 short highlights

1. Ingest và transcribe, chunk scenes.
2. Rank segments theo tự-contained context, hook, speech energy và clip length.
3. Tạo 5 branch versions, mỗi branch độc lập nhưng chia sẻ assets/cache.
4. Captions/reframe per branch; output 5 exports + comparison grid.
5. Export per-branch QA và credits.

**Pass:** 5 outputs không dùng lặp nguyên cùng đoạn trừ khi được yêu cầu; unique edit ratios và reports.

### W5. Pro rough cut -> Premiere/DaVinci

1. Import media, edit multi-track, place markers.
2. Freeze revision; export OTIO + XML khi target tested, media package.
3. Export reference 720p/1080p; compatibility report ghi unsupported effects.
4. Mở trên ít nhất 1 editor target, relink và xác minh source in/out.

**Pass:** cut/timecode/track cơ bản khớp; không claim full effect transfer.

---

## 24. Test strategy: unit -> integration -> golden -> property -> fault injection

### 24.1. Unit

- Rational timebase, VFR mapping, op validators, track overlap, handles, assets/ref constraints.
- JSON canonical hash stable, graph dependency invalidation, error envelopes.
- Policy decisions, safe paths/URLs, budget and permission checks.

### 24.2. Property-based / fuzz

- Random timeline generate valid ops, apply/revert -> canonical state match.
- Split+concat identities, trim boundaries, no negative frames, revision monotonic.
- Random unicode/diacritics/emoji in caption; no parsing crash.
- Malformed provider API response, captions timestamps, MIME/metadata.

### 24.3. Golden render

- Representative 2–10s fixture videos with images/transitions/text/music/voice.
- Compare visual using SSIM/VMAF or perceptual metric with codec tolerance; không checksum compressed outputs trên heterogeneous OS.
- Audio signal tests for timing, silence, gain, LUFS, channel layout.
- Compare optimized segmented render với correctness full render.

### 24.4. End-to-end

1. Slideshow 20 images.
2. Multi-track overlays + sound bed.
3. Vietnamese caption song ngữ, font fallback.
4. Podcast silence-cut + loudnorm two-pass.
5. VFR phone recordings + rotation metadata.
6. Semantic cut with low confidence and transcript correction.
7. Local ASR + VAD + alignment VI, provenance/PTS mapping, speech/scene/acoustic events, source-range footage search.
8. Remote licensed stock with mocked provider offline CI.
9. License review required blocks commercial export.
10. Cancellation/worker crash and resume.
11. OTIO export/reimport core editorial objects.

### 24.5. Release CI matrix

- Windows 11 CPU mandatory; Ubuntu latest LTS CPU mandatory; macOS smoke when runner.
- Fast/slow tests split; FFmpeg packages pinned; model-dependent tests optional/quarantined with model download checksums.
- `ruff`, `mypy/pyright` chosen strictness, `pytest`, docs links, pip-audit/SBOM.
- Public demo assets included **only with redistribution licenses**.

---

## 25. Roadmap triển khai theo dependency và exit gates

> Ước lượng cho 1 developer; số tuần là gợi ý, không phải deadline cứng. Mỗi mốc ship một bản thực sự chạy được.

### M0 — Architectural spike & baseline (4–6 ngày)

**Deliverables:**
- Chốt stack, FFmpeg pinned build, FastMCP client compatibility matrix, licenses audit.
- Proof-of-concept 2 clips + 1 image + 1 audio mixed, output 1080p; đo throughput CPU/GPU.
- Timings spike: 29.97 fps, VFR phone, trim frame exact, transitions handle.
- Repo CI, formatting/tests, security guidelines, ADRs, lockfile.

**Exit:** chạy `make test`/Windows equivalent + one demo export; có baseline bench và decision record.

### M1 — Editable Core (10–14 ngày)

**Deliverables:**
- Project model, immutable asset ingest/probe, revision store.
- v3.2 design foundation: artboard/safe-area, fit/fill, static layout anchor, render chữ Unicode tiếng Việt và 1 preset đơn giản. Không đưa advanced photo editor vào M1.
- P0 tools 1–7; `timeline.patch` atomic + dry-run + errors.
- Timeline/compiler Render IR minimum: image/video/audio, gaps, cuts, basic transforms/transition, text static.
- Storyboard + preview/export + job get/cancel; simple cache.
- Golden fixtures and VFR path; 14 core effects có thể chia nhóm nếu thiếu thời gian.

**Exit:** 20 ảnh+1 nhạc->30s video và 2 video clips+overlay+audio -> export; source untouched, no lost frames beyond policy.

### M2 — Audio & Captions (8–12 ngày)

**Deliverables:**
- Audio bus/mixing, fades/ducking, loudnorm two-pass final, waveform/peak QA.
- Local Silero VAD + faster-whisper STT, source PTS mapping, transcript/token schema, editable captions, Vietnamese libass tests; waveform/RMS/spectrogram cơ bản và scene detection.
- `analysis.get` + `footage.search` (text/FTS mode), analysis artifact versioning và budgeted worker jobs.
- Semantic patch by transcript (v1: exact/search phrases với confidence).
- Cache separation audio/video.

**Exit:** speech video 10min -> transcript có segment/word source-timestamps -> tìm câu và dry-run cut pauses -> phụ đề VI + LUFS target; sửa transcript chỉ invalidate captions/semantic dependents, không phải render/ASR toàn file.

### M3 — Asset discovery + license (6–10 ngày)

**Deliverables:**
- Local licensed library first; Pexels/Pixabay APIs after terms/keys tests.
- License policy states, provenance/credits, SSRF guard, quota/rate limiting.
- Search/fetch mocked CI; commercial export review workflow.
- No Tenor/GIPHY auto-download assumption.

**Exit:** zero-user-asset demo chỉ dùng providers permitted hoặc built-in original library; credits/provenance accurate.

### M4 — Agent editing & QA (10–15 ngày)

**Deliverables:**
- Brief Interpreter, shot plan, bounded edit loop, optional visual/speech score.
- v3.2 Design Engine P1: brand kit/tokens, constraint layout, typography preset, crop/retouch cơ bản, exposure/white balance/curves, design preflight. Đưa vào milestone riêng M4-D nếu làm một người để không trượt scope.
- QA static/preview/post-export; objective severity; diffs/explanations.
- WhisperX VI forced alignment đã test; acoustic onsets/beat cuts; footage search âm thanh/hình ảnh; technical shot quality.
- Pyannote diarization, local visual embeddings/OCR và sound event detectors là optional P2 sau khi có bench GPU.
- Batch variants/branches; budget caps and human review policy.

**Exit:** prompt -> 3 alternative short edits, self-correct caption overflow and audio peak within K iterations; no unauthorized fetch.

### M5 — Performance, interop & release candidate (8–12 ngày)

**Deliverables:**
- Dependency DAG cache; segmented render correctness comparison.
- OTIO + FCP7 XML Tier A (verified target editor); portable package.
- Cross-platform Windows/Linux, macOS smoke, docs, examples, install doctor.
- Bench reproducibility scripts and release pipeline.

**Exit:** 10 E2E + security tests, 60min job without OOM, benchmark table, editor relink verified, signed/checksummed release assets if supported.

### M6 — Optional after v1.0 (backlog)

- Multicam diarization and shot switching; subject tracking/reframe higher quality.
- Advanced motion FX, richer motion graphics templates, HDR color-managed workflows.
- v3.2: tracking masks/rotoscope, selective relighting, depth-aware effects, advanced color management/ACES, VLM-assisted design chọn lọc; chỉ nâng cấp sau benchmark và golden QA.
- Project migration tools and GUI timeline; external renderer support.
- Distributed queue/remote cloud jobs/teams, review annotations.

### 25.1. Phân công nếu nhóm 3 người

| Lane | Trách nhiệm |
|---|---|
| Core/Render | timing, timeline ops, IR, FFmpeg, cache, export quality |
| Intelligence/Agent | STT/scene/brief/planner/critic, captions, edit strategy |
| Platform/QA | MCP, jobs, providers, licensing, security, tests/CI, docs |

**Dependency:** API contracts/timebase phải được thống nhất trước khi tách lanes; integration fixtures chạy hằng ngày để không đến M5 mới phát hiện mismatch.

### 25.2. Backlog ưu tiên (WSJF-style đơn giản)

| Item | Impact | Cost | Priority |
|---|---|---|---|
| Frame-accurate timeline + transaction | Rất cao | Trung bình | P0 |
| Reliable render IR basic | Rất cao | Cao | P0 |
| Atomic asset ingest/security | Rất cao | Trung bình | P0 |
| Audio bus/loudnorm/captions VI | Rất cao | Cao | P1 |
| Jobs/cancel/progress | Cao | Trung bình | P0 |
| Versioned preview QA | Cao | Trung bình | P1 |
| Semantic cut transcript | Cao | Trung bình | P1 |
| Safe licensed media sourcing | Trung bình-cao | Trung bình | P1 |
| Advanced 40+ effects | Trung bình | Rất cao | P3 |
| Full OTIO import/export mapping | Trung bình | Cao | P2 |
| Cloud/distributed render | Thấp ở local v1 | Rất cao | Later |

---

## 26. Definition of Done theo cấp độ

### 26.1. MVP Core

- [ ] User có thể tạo dự án, ingest ảnh/video/audio có sẵn, tạo/patch timeline, xem preview và export.
- [ ] Không dùng generic FFmpeg tool, shell command arbitrary, path ngoài sandbox.
- [ ] Timeline ops atomic + revision conflict + undo + dry-run + version migration.
- [ ] Render frame timing correct trên rational fps/VFR fixtures.
- [ ] 5 basic profiles và ít nhất effect subset cần cho demo; không claim support một effect chưa test.
- [ ] Có tests Windows/Ubuntu CI, E2E fixtures và performance baseline.

### 26.2. Beta

- [ ] Caption VI/EN + SRT, music ducking, loudness check, subtitle safe area.
- [ ] Transcript search/semantic cuts có confidence và review path.
- [ ] Bounded agent editing loop, storyboard, QA static+preview+final.
- [ ] License checking/provenance/credits trên tất cả sources.
- [ ] Cache invalidation đo được; job cancel/recover.
- [ ] Documented supported platforms/hardware/encoders và unsupported cases.

### 26.3. v1.0 Public

- [ ] P0/P1 workflows đạt acceptance, no source data loss in testing.
- [ ] 10 E2E golden scenarios pass trong supported release matrix.
- [ ] Threat tests local path/network/prompt injection/permission; không có critical unresolved.
- [ ] Release packages, README quickstart 3–5 phút, license/legal docs, SECURITY.md.
- [ ] Bench scripts + measured tables (cold/warm, machine spec), demo replayable.
- [ ] Media interop claims tương ứng tests, hạn chế ghi rõ.
- [ ] Changelog, upgrade/migration notes, issue templates, bug triage.

---

## 27. Rủi ro lớn và cách giảm thiểu

| Risk | Severity | Mitigation / fallback |
|---|---|---|
| FFmpeg graph sai ở transition/multitrack | Critical | IR, bounded stage tests, goldens, full-render correctness oracle |
| Caching trả hình cũ | High | Dependency DAG, normalized hash, cache invalidation tests, force-rebuild flag |
| VFR, 29.97 time drift | High | Rational timestamps/PTS map, 1-hour duration tests |
| STT tiếng Việt và tên riêng sai | High | confidence, model tiers, editable transcript, force human review |
| Model/vision vượt RAM GPU | High | opt-in extras, lazy load, separate workers, limits |
| Quyền sử dụng asset chưa rõ | Critical | policy gate/review_required, provenance, no GIPHY/Tenor auto-fetch |
| Server exposed remotely không auth | Critical | loopback default, host/origin allowlist, auth and project ACL |
| Prompt injection từ metadata/transcript | High | hard tool policy, untrusted data isolation, approval on side effects |
| Font dấu tiếng Việt/ASS mismatch | Medium–High | licensed bundled fonts, visual fixture Win/Linux, fallback |
| Rendering 4K/long-form quá chậm | High | queue/proxy/segments/CPU fallback, transparent throughput metrics |
| OTIO loses effects | Medium | Tier compatibility report, render reference, baked effects |
| Provider API shut down/change terms | High | adapters disabled gracefully, local library fallback, periodic compliance review |
| Scope creep 42 FX + AI vision + cloud | Critical to deadline | strict P0/P1 gates and backlog, no "checkbox engineering" |

---

## 28. ADRs (Architectural Decision Records) cần tạo

- ADR-001: Rational project timebase, source PTS, VFR policy.
- ADR-002: Timeline revision as canonical edit state and atomic patch semantics.
- ADR-003: Render IR vs direct FFmpeg graph; compiler phases.
- ADR-004: Cache keys and invalidation rules.
- ADR-005: FFmpeg build/codec licensing/distribution decisions.
- ADR-006: Local stdio vs HTTP security architecture, auth scopes.
- ADR-007: Provider legal/commercial-use matrix.
- ADR-008: Agent approval/budget/loop-stop policy.
- ADR-009: OTIO Tier A compatibility scope.
- ADR-010: CI release matrix and benchmark repeatability.

ADRs ghi problem, options, decision, trade-offs, consequence và ngày review. Không viết hậu kiểm kiểu mọi quyết định đều hiển nhiên.

---

## 29. First implementation sprint: thứ tự commit cụ thể

**Sprint A (M0/M1 early):**

1. `chore: scaffold package and pinned dependencies` — CLI doctor + CI lint/unit.
2. `feat: asset ingest with immutable store and ffprobe metadata` — path sandbox, hash, size limits.
3. `feat: rational time model and timeline pydantic schema` — 24/25/30/29.97 tests.
4. `feat: atomic timeline patch with insert/split/trim/move` — dry-run, history, conflict/idempotency.
5. `feat: render IR for image/video/solid color/audio` — render minimal full-oracle.
6. `feat: ffmpeg backend core transform and concat` — frames/rotation/PTS goldens.
7. `feat: storyboards and basic preview worker` — job handles, file outputs.
8. `feat: basic transitions and text ASS renderer` — Vietnamese smoke visual.
9. `feat: export profile and post-export probe` — 9:16 and 16:9.
10. `test: first complete slideshow and two-video golden e2e` — reference outputs/QA.

**Không bắt đầu bằng** 42 effects, CLIP detector, background jobs phức tạp, provider fan-out, hay OTIO. Lõi render chính xác là dependency của mọi tính năng này.

---

## 30. Tiêu chí đánh giá để quyết định đầu tư công sức

### 30.1. Quality scorecard mẫu

| Dimension | Weight | Evidence |
|---|---:|---|
| Functional correctness | 30% | E2E golden, frame/PTS, audio sync |
| Reliability & security | 20% | Crash/recovery, sandbox tests, CI |
| Agent usability | 15% | Tool-call success, error recovery, token cost |
| Visual/audio quality | 15% | Human review + objective QA |
| Performance | 10% | Cold/warm latency & throughput |
| Interop / extensibility | 5% | OTIO + registry compatibility |
| Documentation/onboarding | 5% | New-user setup and replayable demos |

Số điểm không thay thế critical gates: nếu security/data-loss/license fail thì không release dù tổng điểm cao.

### 30.2. Go/No-Go gates

- **Go MVP** khi short video từ assets local xuất ổn định và reversible editing.
- **Go Beta** khi audio/captions/semantic workflow và license gates hoạt động.
- **Go Public** khi security and reliability checks đạt, docs/installer đủ, benchmarks không thổi phồng.

---

## 31. Tài liệu nguồn/verification cho quyết định v3.1

Các trang dưới đây được đối chiếu ngày 29/11/2026. Cần kiểm tra lại trước khi ship vì thư viện và điều khoản có thể thay đổi.

1. FastMCP 4 overview: https://gofastmcp.com/ ; protocol update: https://blog.modelcontextprotocol.io/posts/2026-07-28/
2. FFmpeg `loudnorm`, `xfade`, `acrossfade`: https://ffmpeg.org/ffmpeg-filters.html
3. OpenTimelineIO: https://opentimelineio.readthedocs.io/en/v0.16.0/ ; adapter docs: https://opentimelineio.readthedocs.io/en/v0.15/tutorials/adapters.html
4. Pexels Terms (2026): https://www.pexels.com/terms-of-service/ ; FAQ: https://help.pexels.com/hc/en-us/articles/900005880463-What-are-the-Terms-and-Conditions/
5. Pixabay license: https://pixabay.com/service/license-summary/
6. Tenor API sunset 30/06/2026: https://support.google.com/tenor/answer/10455265?hl=en
7. GIPHY API Terms: https://support.giphy.com/hc/en-us/articles/360028134111-GIPHY-API-Terms-of-Service ; developer guidance: https://developers.giphy.com/docs/api/
8. Creative Commons BY 4.0: https://creativecommons.org/licenses/by/4.0/
9. MCP Python SDK transport security: https://py.sdk.modelcontextprotocol.io/run/deploy/

**Tài liệu kỹ thuật cho bổ sung v3.1 (local analysis):**

10. faster-whisper (word timestamps/VAD): https://github.com/SYSTRAN/faster-whisper
11. OpenAI Whisper model tiers/turbo: https://github.com/openai/whisper
12. WhisperX Vietnamese aligner: https://github.com/m-bain/whisperX/blob/main/whisperx/alignment.py
13. pyannote Community-1 (offline sau khi đồng ý điều kiện truy cập): https://huggingface.co/pyannote/speaker-diarization-community-1
14. PySceneDetect docs, PTS/VFR: https://www.scenedetect.com/docs/latest/
15. librosa spectral features: https://librosa.org/doc/latest/feature.html
16. Essentia rhythm/beat confidence: https://essentia.upf.edu/tutorial_rhythm_beatdetection.html
17. FFmpeg filters: https://ffmpeg.org/ffmpeg-filters.html


---

## 32. Final recommendation

**Ưu tiên trước hết:** chứng minh `Asset -> Atomic Timeline -> Render IR -> Preview -> Validated Export` với 2 bộ golden E2E. Đây là lõi tạo ra khác biệt lâu dài; mọi khía cạnh sáng tạo và agent tự động đều dựa trên mức chính xác này.

**Sau khi lõi ổn định, ưu tiên thứ hai là local STT + analysis timeline, song song với Design Foundation tối thiểu:** bắt đầu bằng source PTS, VAD, faster-whisper, waveform/STFT, scene boundaries, `analysis.get` và `footage.search`; chỉ bật diarization/visual embeddings/VLM khi cần và có benchmark.

**Giữ ambition nhưng không nhồi feature:** video editor tốt phải render đúng, audio đúng, context đúng, nguồn tư liệu hợp pháp, có thể sửa lại và có thể debug. Một demo "1 prompt sinh video" dễ gây ấn tượng, nhưng dự án chỉ đủ chất lượng để được cộng đồng tin dùng nếu các invariants, tool APIs, test corpus, error handling, privacy và performance được chứng minh.

**Đầu ra đầu tiên khuyến nghị:** bản alpha với 12 P0 tools, 2 golden projects, 5 core output profiles ở mức configuration, khoảng 6–8 core visual operations đủ demo; mở rộng registry theo test thực tế chứ không cố đạt số lượng 42.

---

*VIDCraft-MCP Master Plan v3.1 — bản định hướng kiến trúc + implementation plan, sẵn để chuyển thành backlog Issue/PR và triển khai theo milestone.*


---

## 33. Visual Design & Advanced Editing Engine — phần mở rộng v3.2

> **Trạng thái:** SPEC / kế hoạch triển khai, không khẳng định đã code. **Tư tưởng chủ đạo:** AI không chỉ cắt ghép chính xác mà còn phải **biết thiết kế** — bố cục, font, nhịp thị giác, chỉnh ảnh, cân màu, các lớp đồ họa và chuyển động được quản lý như một hệ thống thống nhất. Giữ nguyên file gốc, mọi edit non-destructive, có diff, undo và render có thể tái hiện.

### 33.1. Vấn đề v3.1 chưa xử lý hết

V3.1 đã có `style.apply`, subtitle typography, 14 core effects và auto-reframe, nhưng **chưa đủ** cho workflow như:

- "Dựng reel sản phẩm, bố cục giống một bộ nhận diện chuyên nghiệp, đồng bộ tất cả tiêu đề và màu chữ."
- "Cân lại sáng và da người cho 4 máy quay, match tone giữa cảnh trời nắng và trong nhà, không phá skin tone."
- "Dùng 20 ảnh dọc/ngang khác nhau: tự căn lề, cắt theo chủ thể, không che mặt/chữ, thêm infographic."
- "Ảnh bị nghiêng và nhiễu: straighten, lens correction, denoise, retouch nhỏ và grade không phá ảnh gốc."
- "Tạo kinetic typography, text reveal, shape/mask transitions, motion đồng bộ beat mà vẫn đọc được."

**Phân biệt 5 vấn đề:** (1) design tokens/brand identity; (2) constraint-based layout; (3) typography/text rendering; (4) photo and color processing; (5) animated compositing/motion. Không gộp cả 5 vào một `style.apply` với vài tham số khó kiểm soát.

### 33.2. Kiến trúc thêm vào hệ thống

```text
[Creative Brief + User References + Project Identity]
                    |
          [Design System Resolver]
       tokens / brand kit / components
                    |
             [Layout Engine]
      artboards / constraints / solver
                    |
  [Typography] [Image Editing] [Color Pipeline]
       \            |             /
         [Graphics & Motion Layer]
                    |
 [Typed Design IR + timeline timebase + revisions]
                    |
      [Render IR -> FFmpeg / Rasterizer]
                    |
[QA: overflow, contrast, faces, color, flicker]
```

- Design Engine **không có timeline riêng**: mọi artboard/layer/clip liên kết với canonical timeline, source time và profile (9:16, 16:9, 1:1...).
- `DesignIR` không phải định dạng thứ hai mà LLM tự ghi: nó là representation được compile từ typed `timeline.patch` và design operations, có schema và hash.
- Tách **measurement/layout pass** (đo kích thước chữ, xác định vùng an toàn, thứ tự lớp) khỏi **rasterization/composition pass** để không phụ thuộc vị trí render FFmpeg ngẫu nhiên.
- Agent chỉ gọi các lệnh cấp tác vụ: `layout.compose`, `image.edit`, `color.grade`...; **không** được truyền biểu thức FFmpeg hay SVG/HTML tùy ý để thực thi.

### 33.3. Design System: token + brand kit + component library

**Tối thiểu mỗi project có:**

| Nhóm token | Cấu trúc | Công dụng |
|---|---|---|
| Colors | `primary`, `accent`, `surface`, `background`, `text`, `text_muted`, `outline`, `warning`; color-space rõ | Màu thống nhất, kiểm soát contrast |
| Typography | `font_family`, `fallbacks`, `weights`, `type_scale`, `line_height`, `letter_spacing`, `casing` | Không để từng caption dùng font tùy tiện |
| Spacing | thang số `4/8/12/16/24/32/...`, `grid_gap`, `baseline` | Căn lề/cách đều |
| Layout | `columns`, `gutter`, `margins`, `anchor`, `safe_zones`, `max_width`, `aspect_policy` | Responsive theo artboard |
| Shapes | `radii`, `border`, `shadow`, `stroke`, `opacity`, `blend_mode` | Lower thirds/cards/panels đồng nhất |
| Motion | `duration_short/medium/long`, `easing`, `stagger`, `entrance/exit` | Không hoạt họa hỗn loạn |
| Identity | `logo_asset_id`, `logo_clearspace`, `watermark_rules`, `credits` | Nhận diện thương hiệu |
| Accessibility | minimum font size by resolution, contrast goal, reduced-motion, flash policy | Tránh khó đọc và rủi ro accessibility |

**Brand Kit** lưu ở `presets/design_systems/{kit_id}.json` hoặc project store; có `schema_version`, `font_manifest`, `license_refs`, `hash`, `created_by`, `locked_tokens` và quyền chỉnh sửa. Hỗ trợ import/export JSON. Không giả định có quyền phân phối mọi font/logo nhập từ bên ngoài.

**Design components v1:** `title_card`, `lower_third`, `quote_card`, `caption_plate`, `logo_lockup`, `chapter_divider`, `progress_bar`, `counter`, `callout`, `photo_grid`, `split_screen`, `end_card`. V2 có `comparison_table`, `infographic`, `timeline_graphic`, `product_card`, `numbered_steps`, `animated_stat`, `picture_in_picture`.

**Ràng buộc:** `locked_tokens`/style scope và manual overrides có độ ưu tiên cao hơn auto-layout. Khi đổi style, trả diffs và giải thích tại sao vị trí/font thay đổi; người dùng có thể tắt `auto_fix`.

### 33.4. Layout Engine: căn bố cục đúng nghĩa, không chỉ đặt x/y

**Đơn vị:** artboard normalized [0..1] cho logic, convert thành pixel theo profile; đơn vị text không được phụ thuộc tỷ lệ video một cách ngây thơ. Dữ liệu bbox có `(x, y, w, h)` và `space=normalized|pixels|safe_area`, anchor, pivot, z-index và timeline range.

**Bố cục cần hỗ trợ:**

1. Grid 4/8/12 cột, margins/gutters có token.
2. Guides, snapping tới cạnh/tâm/baseline/đường phần ba; tolerance tùy resolution.
3. Constraints: `align_left|right|center`, `above|below`, `equal_gap`, `pin`, `keep_inside`, `avoid_overlap`, `min_gap`, `maintain_aspect`, `max_lines`.
4. Group hierarchy và nested layouts; group transform phải giữ được relative constraints.
5. Responsive rules riêng cho 16:9/9:16/1:1/4:5, không chỉ scale từ layout ngang sang layout dọc.
6. Saliency/face/object/text exclusion zones để tự tránh che chủ thể; không dựa hoàn toàn vào face detector.
7. Chừa safe-area theo platform, profile version; vùng UI là thông số cấu hình, không phải hằng số tuyệt đối.
8. Text fitting: đo glyph thực, thử line-wrap/reflow, giảm font trong giới hạn, thay placement, cuối cùng báo cần can thiệp thay vì thu chữ vô hạn.
9. Auto-layout có **hard constraints** (không tràn khung, không che logo bị khóa) và **soft objectives** (cân bằng thị giác, khoảng trắng, trọng tâm), trả score và violations.
10. Thêm **temporal layout consistency**: title/caption/card không nhảy vị trí ở từng frame khi bboxes của chủ thể dao động; dùng smoothing/hysteresis.

`solve_layout` thực hiện measurement trước, rồi tối ưu với thứ tự ưu tiên xác định (locked anchors > safe bounds > collision avoidance > aesthetic preferences). Nếu infeasible, trả `CONSTRAINT_CONFLICT` + 2–3 phương án với sự đánh đổi rõ ràng. Không được tự cắt mất chữ hoặc làm mất logo.

**Ví dụ schema:**

```json
{
  "node_id": "heading_01", "kind": "text", "track_id": "G1",
  "time_range": {"start_frame": 0, "end_frame": 90},
  "content_ref": "title:day_01", "component": "hero_title",
  "layout": {"anchor": "top_center", "max_width_ratio": 0.82,
    "constraints": [{"type": "inside", "target": "safe_area"},
                    {"type": "avoid", "target": "face_regions", "padding_px": 24}],
    "priority": 70},
  "typography": {"token": "heading.display", "max_lines": 2},
  "z_index": 100, "manual_lock": false
}
```

### 33.5. Typography Engine & Font Manager chuyên dụng

**Không đủ chỉ gọi FFmpeg `drawtext` hoặc chọn font mặc định.** Cần font discovery, family/weight/style resolution, Unicode shaping, measurement, line breaking, fallback và rasterization nhất quán.

**Feature set:**

- Family, weight, italic, variable-font axes (nếu backend hỗ trợ), tracking, kerning, line-height, paragraph alignment, padding, text stroke, shadow, gradient fill, outline, background plate.
- Style hierarchy: display / heading / subheading / body / caption / micro-label. Mỗi preset chỉ dùng 1–2 families có vai trò xác định, không lạm dụng font.
- Hỗ trợ dấu tiếng Việt `ă â đ ê ô ơ ư` và tổ hợp dấu Unicode NFC/NFD, English, số, punctuation, emoji fallback; CJK/RTL là khả năng cần kiểm thử riêng theo môi trường.
- Font resolver theo `family -> weight -> file/hash`, `fallback_chain`, font-license manifest; phát hiện thiếu glyph trước render.
- Phân biệt **subtitle text** (ASS/SRT/VTT, accessibility) và **motion graphics text** (layer được rasterize/animate), tránh cố biểu diễn kinetic typography qua SRT.
- AI kiểm tra line breaks, widow/orphan, biển báo/nhãn quan trọng không che, contrast tại vùng text theo video frame; khi nền di chuyển, ưu tiên thêm background plate, đổi vị trí, hoặc stroke trước khi thay chữ.
- Layout trong preview và final dùng một text shaping path hay có phép kiểm tra equivalence; việc preview khác export là lỗi QA.

**Backend đề xuất:** text shaping qua HarfBuzz/Pango hoặc thư viện renderer có shaping/paragraph engine tương đương; raster bằng Skia/Cairo (chọn một implementation đã benchmark). Skia rendering **không tự giải quyết hết shaping**; font measurement phải là cùng implementation với final output. ASS/libass vẫn phù hợp với karaoke/subtitles phổ thông.

**QA:** font license và glyph coverage; `bbox` thực tế, line-wrap, clipping, minimum readable size, contrast, baseline, style consistency, accent preservation; golden frames ít nhất 12 trường hợp tiếng Việt và 4 bố cục 9:16/16:9.

### 33.6. Advanced Image Editing — non-destructive như photo editor

**Hai lane:** `Basic Local Photo` luôn khả dụng trên CPU và `AI-assisted Retouch` tùy model/GPU. Không mặc định tải model hoặc gửi ảnh lên cloud.

| Nhóm | Tính năng bắt buộc (P1) | Nâng cao (P2/P3) |
|---|---|---|
| Geometry | crop/rotate/flip, straighten, aspect, fit/fill, perspective affine | lens correction, subject-aware outpaint (optional) |
| Tone | exposure, contrast, gamma, black/white points, highlights/shadows | local contrast, highlight reconstruction có giới hạn |
| White balance | temperature/tint, gray-world assist | color checker assist / camera profile |
| Color | saturation, vibrance, HSL/HSL-like selective controls, tone curves | 3-way/4-way color wheels, hue-vs-hue/sat/luma curves |
| Detail | sharpen, denoise, dehaze nhẹ, vignette, grain | edge-aware sharpening, selective denoise, face-aware retouch |
| Mask | linear/radial masks, brush path, alpha compositing | segmentation, subject/skin/background masks, tracked masks |
| Cleanup | heal/clone vùng nhỏ với user approval | generative fill/inpainting (explicit opt-in, GPU) |
| Batch | apply/copy/paste settings, per-image overrides | match/exposure grouping, shared reference shot |

**Important:** `dehaze`, highlight recovery, lens correction, heal không thể đều được xem là "một filter FFmpeg rẻ". Mỗi tính năng có capability flag: `cpu_core`, `cpu_extended`, `gpu_optional`, `experimental`. Khi engine không hỗ trợ, trả `UNSUPPORTED_OPERATION`, không giả lập bằng LUT.

`ImageEditStack` mỗi asset/clip là danh sách operation typed + params + region/mask + enabled/version. Vùng ảnh gốc immutable, stack giữ mọi bước; `image.edit` tạo revision mới. Proxy và final phải dùng cùng thứ tự/color transforms.

**Ví dụ edit stack:**

```json
{
  "target": {"asset_id": "photo_14", "scope": "clip_instance"},
  "operations": [
    {"id": "rotate", "angle_deg": -1.4, "expand_canvas": false},
    {"id": "exposure", "stops": 0.35},
    {"id": "temperature", "kelvin_delta": 250},
    {"id": "curve", "points": [[0,0],[0.25,0.22],[0.65,0.69],[1,1]]},
    {"id": "vignette", "strength": 0.12}
  ],
  "base_revision": 21, "dry_run": true
}
```

**Lưu ý triển khai:** không mặc định kelvin delta hay highlights có cùng công thức giữa các color-space; schema phải chỉ rõ domain của tham số và transform working space.

### 33.7. Color Correction khác Color Grading; cần color management

**Correction (sửa kỹ thuật):** exposure/white balance, giảm ám màu, phục hồi tương phản, tối ưu độ rõ để match shot. **Grading (tạo phong cách):** film look, palette, split tone, creative LUT, highlight rolloff, grain. Agent phải correction trước rồi mới grade.

**Color pipeline đề nghị:**

```text
Decode + orientation + input color metadata/profile
  -> normalize source range/transfer/primaries
  -> convert to explicit working space (linear/light or defined scene/display ref)
  -> technical correction (exposure/WB/tone)
  -> masks & local adjustments
  -> creative grade/LUT + gamut checks
  -> composite graphics in documented domain
  -> view/output transform + encode (Rec.709/sRGB baseline)
```

- Baseline P1: SDR, Rec.709 cho video và sRGB cho stills, color metadata giữ đúng. HDR/log camera profile/HLG/PQ cần capability detection, không mặc nhiên grade như SDR.
- Scope nâng cao: ACES/OpenColorIO integration có config pinned, color-space tagged pixels, render preview/final nhất quán, LUT import `.cube` đã kiểm tra nguồn/license. Không áp LUT sai space hoặc trộn gamma/linear bừa.
- Local adjustments qua mask feather/opacity; color match giữa các shots dựa trên reference và kiểm tra skin-tone/object, không chỉ ép histogram giống nhau gây sai màu.
- `auto_balance` chỉ đề xuất trước/sau với confidence; với ánh sáng nghệ thuật, không ép white balance "chuẩn".
- Color scopes: RGB histogram, luma waveform, RGB parade, vectorscope, clipping coverage, exposure-diff, ΔE nếu có chuẩn so sánh và không gian màu xác định.
- `preview` trả before/after + metadata + metrics; final QA so sánh transform path, tránh clip trắng/đen, banding, gamma mismatch.

**Không khẳng định chỉnh màu "pro" khi mới có brightness/contrast/saturation.** Milestone có ba tier: `basic corrections`, `selective grading + scopes`, `color-managed HDR/ACES`.

### 33.8. Graphics, compositing và advanced motion editing

**Layer primitive:** raster image, text, SVG-derived shape (sanitized), solid/gradient, mask, clip, group, adjustment, video, animation property. Mỗi node có alpha policy, blend mode được whitelist (`normal`, `multiply`, `screen`, `overlay`, `add` với semantics rõ) và bbox.

**V1 motion features:**

- Keyframes cho position, scale, rotation, opacity, crop, text reveal, stroke reveal; `hold`, linear, cubic bezier easing có kiểm tra control points.
- Basic animation presets: fade/slide/pop/lower-third reveal, Ken Burns, progress/count-up, per-word caption reveal.
- Temporal properties dùng frame/tick canonical; interpolation không bị thay theo FPS preview; optional motion blur dựa trên shutter angle riêng.
- Motion-safe zones, maximum speed/acceleration configurable, reduced-motion mode, flashing/strobe checks.
- Mask simple: rectangle, circle, polygon/path, feather, invert; compositing preserve alpha; tracking masks P2/P3.

**P2/P3:** stabilizer (camera motion), optical-flow interpolation khi hợp lệ, planar/object tracking, advanced speed ramp, chroma key, luma key, vector masks, Bézier motion paths, morph shapes, advanced transition. Các tính năng này cần artifact job riêng, confidence và fallback khi tracking thất bại.

**Ranh giới cực quan trọng:** tracking/rotoscope/video inpainting không được xem là tính năng đơn giản như crop. Chúng phụ thuộc nội dung, model, GPU và có thể sai; yêu cầu review ở các clip chứa gương mặt/sản phẩm quan trọng.

### 33.9. AI-assisted Design Director: quyết định như người thiết kế

Pipeline được giới hạn ngân sách và có lý do:

1. `Brief`: platform, audience, tone, brand kit, font/image references (người dùng cấp), accessibility/usage restrictions.
2. `Extract`: visual density, subject/text/face regions, palette, sharpness/skin-tone (không suy diễn danh tính), subtitle locations từ Media Intelligence.
3. `Choose`: component template + layout variant + text hierarchy + baseline technical correction.
4. `Solve`: constraint layout, detect overlap, evaluate contrast, crop safety, shot consistency.
5. `Preview`: thumbnail hoặc clip ngắn ở các key timestamps (đầu/giữa/cuối của đoạn design).
6. `Critique`: xuất `issues[]` kèm `node_id`, `frame_range`, `evidence`, `severity`, `proposed_ops`.
7. `Repair`: chỉ sửa các nodes/segments gây lỗi, tối đa 2–3 vòng hoặc theo budget; không tự sửa nội dung lời thoại/caption gốc.
8. `Approve & commit`: lưu diff, original assets nguyên vẹn; có thể revert.

**Visual-quality score không tự chứng minh đẹp.** Dùng hard QA + human preference tests theo cùng brief, đo với baseline có/không Design Engine. Không dùng VLM để tự tuyên bố "professional".

### 33.10. Data model và persistence v3.2

Các đối tượng thêm vào `Core Domain`:

- `DesignSystem(id, schema_version, tokens, components, font_manifest, license_refs, revision)`.
- `Artboard(profile_id, width, height, safe_areas, pixel_ratio, output_transform)`.
- `LayoutNode(id, group_id, layer_ref, constraints[], box, anchor, z_index, time_range, lock_state)`.
- `TypographyToken(families[], weight, size_policy, line_height, tracking, stroke, contrast_policy, lang)`.
- `ImageEditStack(target_ref, operations[], masks[], scope, source_space, working_space, revision)`.
- `GradeStack(target_ref, corrections[], creative[], input_space, working_space, output_space, masks[])`.
- `MotionProperty(name, keyframes[], interpolation, timebase, clamp_policy)`.
- `DesignIssue(rule, frame_range, node_refs[], severity, evidence, suggestions)`.

**State invariant:**

- File gốc bất biến; edit stack phải có thể serialise/deserialize lossless cho type hỗ trợ.
- Thay đổi `base_revision` phải atomic; cache keys bao gồm design tokens hash, fonts hash, color config hash, mask hash, render profile + backend versions.
- Mọi operation làm thay đổi ảnh/frame đều khai báo working color space, order và source; tránh double apply LUT khi clips kế thừa group grade.
- Design layout theo profile: bố cục 9:16 có thể khác 16:9 trong cùng project, **không** mutate manual overrides của profile khác.
- Không upload source image/brand kit/font/video đến provider/cloud chỉ để tự phân tích design khi chưa được cho phép.

### 33.11. 7 MCP tools mới (optional, ID 27–33)

| # | Tool | Use cases | Contract chính | Pha |
|---|---|---|---|---|
| 27 | `design.system` | inspect/create/import/apply brand kit và design tokens | `action, project_id, kit_ref?, tokens?, scope?, base_revision?, dry_run?` -> design revision/diff | P1 |
| 28 | `layout.compose` | auto-layout, align, distribute, snap, collision/safe solve | `node_refs, constraints, profile, sample_frames, mode=analyze|solve|apply` -> boxes/violations/diff | P1 |
| 29 | `typography.style` | font catalog, typed styles, line wraps, animation typography | `action, text_node_refs, style_tokens, language, overrides, dry_run` -> glyph/line QA + changes | P1 |
| 30 | `image.edit` | non-destructive geometry/tone/detail/mask edits | `target_refs, operations[], scope, dry_run, base_revision` -> edit stack/previews/warnings | P1 |
| 31 | `color.grade` | correction, grade, matching, scoped LUT and scopes | `targets, operations[], input_space?, reference?, masks?, dry_run` -> color stack/scopes/preview | P1–P2 |
| 32 | `graphics.compose` | create/update shapes, text plates, SVG-safe objects, groups, masks | `elements[], layer?, order?, style_ref?, dry_run` -> layout nodes/preview | P2 |
| 33 | `motion.animate` | keyframes, easing, limited tracking, text/card motion | `target_refs, properties[], keyframes[], preset?, dry_run` -> motion diff/preview | P2 |

**Không tạo tool riêng** cho từng filter như sharpen, vignette, temperature, shadow, LUT, center-align hay crop; chúng là **typed operations** trong 7 nhóm trên. `qa.inspect` mở rộng loại `design/layout/type/color/motion`, không sinh `design.qa` thứ 34. `effect.catalog` hiển thị năng lực thực tế và version/compute-cost; tool descriptions giảm theo capability profile. Kết quả nặng (scopes, comparison, renders) chỉ trả artifact references, không nhét mảng pixel vào context.

**API response lỗi tiêu biểu:**

```json
{
  "ok": false,
  "error": {
    "code": "DESIGN_CONSTRAINT_CONFLICT",
    "node_ids": ["heading_01", "logo_02"],
    "frame_range": [0, 90],
    "message_vi": "Tiêu đề và logo bị khóa vào cùng vị trí; không thể giữ tất cả ràng buộc.",
    "alternatives": ["shift_title_below_logo", "reduce_title_max_width"],
    "can_retry": true
  }
}
```

### 33.12. Advanced photo / color / design: đề xuất stack local

| Nhiệm vụ | CPU-first | Optional / lưu ý |
|---|---|---|
| Image I/O, resize, crop, basic curves, histogram | Pillow hoặc **pyvips/libvips** (chọn theo benchmark, install complexity) | libvips lợi thế stream/low-memory, cần packaging native trên Windows |
| Mathematical image ops/filters/masks | OpenCV + NumPy (type/space rõ) | GPU backend chỉ khi có lợi ích thực đo |
| Video processing, compositing, LUTs | FFmpeg backend; `lut3d`, scale/crop, color transforms nếu được test | Không pass raw filter strings từ MCP input |
| Graphic rasterization | Skia hoặc Cairo theo POC | Text shaping/measurement phải pairing với HarfBuzz/Pango hoặc tương đương |
| Subtitle output | libass/ASS | SRT/VTT chỉ metadata/format của caption, không lưu graphic layers phức tạp |
| Full color managed pipeline | **OpenColorIO** phase P3 | ACES/HDR không phải dependency bắt buộc của MVP |
| Smart masks/subject/AI retouch | OpenCV classical + optional local segmentation models | Lazy model download; GPU opt-in; phải có uncertainty/preview |
| QA scopes | NumPy histograms + FFmpeg signal scopes | Histogram không thay thế color-managed preview mắt người |

**Không ghép Skia + Cairo + Pillow + pyvips + OCIO cùng lúc trong M1.** POC chọn **một rasterizer**, **một image processor primary**, FFmpeg bắt buộc; giữ adapter interface nhỏ và benchmark trước khi mở rộng.

### 33.13. QA gates riêng cho Design Engine

**Hard errors (khóa export, có override xác nhận khi phù hợp):**

- Visual node bị tràn canvas hoặc che vùng UI bắt buộc; `logo_lock` sai clearspace; missing font/glyph; caption chữ bị crop.
- Illegal color-space composition, alpha premultiplication không khớp, nonfinite pixel values, unsupported source profile.
- Clip thiếu asset/texture/mask referenced; SVG ngoài whitelist hoặc tham chiếu remote chưa an toàn; oversized decode bị policy block.
- Flashing ở mức vượt safety policy; không được tự động tạo strobe mạnh.

**Soft warnings:**

- Text contrast thấp trên mẫu frame; bố cục rối/không đều spacing; scale bitmap quá mức gây nhòe; gần clipping highlights.
- Color mismatch đáng kể giữa các shots cùng scene; possible skin-tone shifts; animation quá nhanh; nhiều font family không theo brand kit.
- Tỷ lệ crop làm biến mất chủ thể được ưu tiên; technical quality thấp tại đoạn important.

**Bộ benchmark fixtures:**

1. Layout grids/constraints: 100 layouts tạo ngẫu nhiên + 4 aspect profiles, không NaN/tràn ngoài nếu có feasible solution.
2. Vietnamese glyph: 12 strings gồm NFC/NFD, từ dài và dấu chồng; 6 font style tokens; preview vs final bbox tolerance <= 2 px ở fixture 1080p (target ban đầu, xác định lại theo backend).
3. Font fallback: thiếu một glyph, missing regular/bold, variable fonts, Windows/Linux.
4. Image edit: 10 ảnh mẫu; crop/rotate/curve/white balance/shadow mask; golden tolerance theo bit-depth/backend.
5. Color pipeline: sRGB, Rec.709, full/limited range, alpha, mixed camera metadata; neutral gray/skin swatches không có gamma drift ngoài tolerance được định nghĩa.
6. Motion: 24/25/30000:1001/60 FPS, keyframe interpolation, opacity, mask feather; continuity ở boundaries.
7. Text collision/face safe: title biến đổi từ 9:16 sang 16:9 không che vùng subject khóa.
8. Cache: đổi một font chỉ rebuild graphics nodes; thay grade của một clip không invalidate transcript/nhạc.
9. Determinism: cùng config/seed/compiler version tạo tương đương output ở cùng môi trường, kể cả khi heuristic solver nhiều nghiệm.
10. Perceptual/human review: 30 edit briefs, pairwise design preference against simple baseline; confidence interval, không chỉ chọn demo đẹp.

### 33.14. Phân kỳ triển khai thực tế: giữ scope vừa sức

| Phase | Ưu tiên | Deliverables | Exit gate |
|---|---|---|---|
| **D0 / M1** | Bắt buộc | Artboard, safe zone, anchor, basic text/fill, 1 font Việt licensed + fallback, non-destructive crop | Một slideshow có title/card đúng vị trí ở 9:16 và 16:9; không tràn |
| **D1 / M2–M4** | Cao | Brand kit/tokens, constraint solve, 5 layout components, font manager, image correction (exposure/WB/curves), LUT SDR, layout/type QA | 20 ảnh khác tỉ lệ → layout ổn, màu nhất quán; rollback đầy đủ |
| **D2 / M4–M5 hoặc M4-D riêng** | Cao | Mask linear/radial, photo local edits, 5 motions, color scopes cơ bản, graphics cards, smart reframe từ existing analysis | 5 loại content, preview/final khớp; cache invalidation test pass |
| **D3 / sau v1.0** | Có điều kiện | OCIO/ACES/HDR, selective color wheels, tracking masks, stabilizer/flow, AI retouch, advanced compositor | Có GPU/corpus, visual golden, benchmark lợi ích, đóng gói cross-platform |

**Ước lượng thay đổi scope:** một developer làm trọn D1–D2 thường phải dành thêm vài tuần đến nhiều tuần tùy chất lượng mục tiêu, OS và UI/renderer; không cộng tính năng này vào roadmap cũ rồi vẫn giữ deadline 8–12 tuần. Nếu ưu tiên ra beta sớm, chỉ đưa D0 + phần thiết yếu của D1 vào v1.0.

### 33.15. Ba E2E demo bắt buộc của phần mở rộng

**V1 — Travel reel có brand kit:** nạp 20 ảnh dọc/ngang + đoạn video, chọn brand kit, tự crop theo chủ thể và build 9:16. Xuất bản 16:9 dùng cùng nội dung nhưng layout được solve lại; headline/caption không che mặt, font thống nhất; diff khi đổi palette.

**V2 — Product review với correction & graphics:** nạp 3 camera/ánh sáng khác nhau, phân tích white balance/exposure, preview/approve correction, color-match tham chiếu, thêm lower-third/price-card/feature callout; QA kiểm tra text contrast/white clipping.

**V3 — Podcast highlights với motion typography:** từ STT/chọn đoạn, tạo title/captions theo type scale, counter/progress overlays và 2–3 preset animations; thử 24/29.97/30 FPS; keyframes không drift, burned graphics khớp preview/export.

### 33.16. Security & licensing bổ sung

- Chỉ ingest raster/vector/fonts qua format validator; đối với SVG: cấm external references, embedded scripts, event handlers, URI remote, XML entity expansion; rasterize trong isolated worker có resource caps.
- Không tự động cài font từ website ngẫu nhiên. Chỉ bundle font có quyền phân phối; hash/index font và license; project dùng font người dùng cung cấp chỉ trong scope được cấp phép.
- LUT, ICC, OCIO configs, images và masks đều có limits size/dim/timeout; chống decompression bombs, infinite filter graphs và path escape.
- `motion.animate` không chấp nhận code expressions (`eval`, Python snippets, raw FFmpeg) từ untrusted agent.
- Các hàm AI retouch/inpaint được mô tả rõ là thao tác làm thay đổi nội dung hình ảnh, không giả làm correction; ghi provenance và cho người dùng xem trước.

### 33.17. Kết luận sản phẩm và thứ tự ưu tiên

**Cấu trúc tối ưu:** `Local Media Intelligence` quyết định **dùng cảnh nào/khi nào**; `Visual Design Engine` quyết định **trình bày cảnh đó ra sao**; `Timeline Core + Render Engine` đảm bảo thực hiện chính xác; `QA/Agent Critic` xác minh đầu ra. Bốn lớp cùng tồn tại nhưng không phụ thuộc cứng vào một LLM/model/GPU.

**Quyết định:** ship **Design Foundation** ngay từ M1, **Design System + typography + basic local photo/color** ở P1, **full graphics/motion/color-managed workflows** ở P2/P3. Đây là ranh giới để dự án vừa đủ mạnh so với một wrapper FFmpeg, vừa không biến MVP thành một bản sao nửa vời của Photoshop/After Effects/DaVinci Resolve.

**Tài liệu kỹ thuật đối chiếu:**

- libvips/pyvips — https://www.libvips.org/ và https://libvips.github.io/pyvips/
- Skia text shaping/paragraph — https://skia.org/docs/user/tips/ và https://skia.org/docs/user/modules/quickstart/
- FFmpeg filters — https://ffmpeg.org/ffmpeg-filters.html
- OpenColorIO — https://opencolorio.org/

---

## 34. Delta v3.1 → v3.2 và checklist nghiệm thu thay đổi

- [ ] Viết ADR cho `DesignIR`, font text shaping/backend, image processor, color-space pipeline.
- [ ] Tạo schema JSON/Pydantic `DesignSystem`, `LayoutNode`, `ImageEditStack`, `GradeStack`, `MotionProperty`.
- [ ] Chuẩn hóa metadata color/ICC/transfer/range trong ingest và Render IR.
- [ ] Thực hiện D0 trước: safe area, anchors, title, font tiếng Việt, crop không phá hủy.
- [ ] Thêm 7 design MCP tools (ID 27–33) theo capability + dry-run/diff/revision, không expose trước khi implemented.
- [ ] Thêm QA `layout`, `typography`, `color`, `motion`, artifact scopes cho `qa.inspect`.
- [ ] Thêm 3 E2E design fixtures + screenshot/visual golden + font fallback tests.
- [ ] Cập nhật security threat model cho SVG/fonts/LUT/ICC/inpainting.
- [ ] Đo RAM/runtime cho image edit 20 ảnh 4K, re-layout 9:16/16:9, cold vs warm caches.
- [ ] Cập nhật README/roadmap: advanced features phased, không claim tất cả 33 tool cùng sẵn có.

**Nguồn tài liệu:** Bản v3.2 kế thừa đầy đủ v3.1. Các mục 33–34 là **nội dung thiết kế mới** bổ sung để mở rộng phạm vi, chưa phải kết quả thực nghiệm hay code đã chạy.


---

## 35. Effect Ecosystem v3.3: FFmpeg + GLTransitions + local packs + ASS

> Objective: achieve a broad CapCut/Premiere-like *catalog breadth* without pretending to offer full feature parity or writing every pixel algorithm in Python. This section is a proposed architecture, **not an implemented feature list**. Runtime versions and asset licenses must be independently validated at installation and pack import.

### 35.1. Design constraints and correction of four assumptions

1. FFmpeg/libavfilter is the default and tested **CPU-first** execution backend. `xfade` has many built-in transitions, but the supported names MUST be probed from the installed build. Inputs must be constant frame rate and match on resolution, pixel format, FPS and time base; normalize them explicitly before compositing.
2. `zoompan` is useful for image zoom/pan, not a complete general camera-shake engine. Shake, motion blur, 3D transform and animated displacement need their own implementation and capabilities.
3. GLTransitions provides shader source and metadata, **not** an FFmpeg transition filter automatically present in standard builds. Do not declare `pygltransitions` or `ffmpeg-gl-transition` as reliable cross-platform dependencies without proving a maintained, compatible implementation on Windows, Linux and macOS. The original GLTransitions shaders are primarily GLSL/WebGL-oriented; integrate using a controlled GPU renderer or compatibility adapter after an architectural spike.
4. Free-to-use stock footage, SFX and LUT downloads do not automatically grant redistribution in a software asset pack. `Pixabay` forbids standalone redistribution; Mixkit SFX license explicitly restricts supplying an item by itself, within a tool/template or with source files. Bundle only project-authored and redistributable assets with verified evidence; otherwise use user-imported packs or provider-backed downloads for individual output projects.
5. `.ass`/libass handles sophisticated captions including `\t`, scaling, border, fades and karaoke tags. It is not equivalent to a full vector-motion compositor for arbitrary 3D/particle/physics typography. Use DesignIR graphics for features that exceed supported ASS effects.
6. LUT application is not the same as color management. Normalize source input and SDR working space before applying LUT; do not apply a Rec.709 LUT blindly to HDR HLG/PQ footage. A LUT that appears good in a reference screenshot is not necessarily compatible with all cameras.

### 35.2. New conceptual architecture

```text
Agent request: "Give this a restrained travel vlog look and rhythmic cuts"
            |
       edit.plan / style.apply
            |
        effect.catalog  <----------------------------+
            |                                      |
     Typed Effect Requests                  Effect Registry
            |                          |-- FFmpeg filter adapters
     Timeline operations                   |-- GLTransitions GPU adapter [optional]
            |                          |-- ASS caption compiler
     Effect + Asset validation             |-- Local asset pack adapters
            |                          |-- Audio preset processors
      Render IR / Render DAG               +-- Brand/Design token integration
            |
    Backend planner / fallback policy
      | ffmpeg-native | shader | overlay | ass | generated asset |
            |
     Segment render + cache + compositing
            |
      QA -> human approval -> export
```

**Separation of concerns**:
- `Effect Definition`: stable public semantic ID and schema, independent of backend.
- `Effect Implementation`: versioned backend adapter that can declare platform/feature constraints.
- `Asset Pack`: immutable, content-addressed resources and machine-readable license evidence.
- `Effect Instance`: concrete parameter values and targeted time range on a timeline revision.
- `Effect Suggestion`: explainable edit plan, never auto-applied as a background side effect.
- `Render Plan`: explicit backend choice, normalize stages, pre/post color conversions, and fallback history.

### 35.3. Effect Registry: schema and required metadata

Every effect must have at least:

```yaml
id: transition.crossfade
registry_version: 1
version: 1.0.0
label: Crossfade
family: transition
semantic_tags: [subtle, dissolve, continuity]
params:
  duration_frames: {type: int, min: 1, max: 120, default: 12}
requires:
  media: [video, image]
  source_handles: true
  input_normalization: [cfr, fps, dimensions, pix_fmt, timebase]
implementations:
  - backend: ffmpeg_xfade
    filter_id: fade
    status: tested
    priority: 10
cost:
  cpu: low
  gpu: none
  preview: low
safe_use:
  photosensitive: true
  audio_transition: separate
fallback: [transition.cut]
qa:
  golden_fixture: fixtures/xfade_2clp_30fps.json
  check: [boundaries, frame_count, alpha, no_black_gap]
license:
  code: ffmpeg_build_dependent
  external_assets: []
```

Additional registry fields: `effect_id`, `supported_since`, `deprecated_at`, `backend_requirements`, `features`, `supports_alpha`, `supports_hdr`, `supports_speed_change`, `supports_preview`, `supports_export`, `supports_batch`, `edge_behavior`, `param_ranges`, `compatibility`, `determinism`, `cache_fingerprint`, `perceptual_preview_ref`, `security_level`, `documentation`, `pack_ref`, `pack_license_status`.

**States:** `available`, `unavailable`, `experimental`, `deprecated`, `blocked_by_license`, `missing_dependency`, `requires_gpu`, `broken_on_platform`. Never offer a choice as "available" merely because it is present in a YAML file.

### 35.4. Native FFmpeg backend: robust default

- Probe on boot: `ffmpeg -version`, `ffmpeg -filters`, `ffmpeg -h filter=xfade`, encoder/pixel formats; cache the capability fingerprint.
- Do not accept an arbitrary FFmpeg filter string from MCP clients. Effect adapters own the exact filter graph templates; user supplies typed validated parameters only.
- Normalize source to common filter-side FPS, dimensions, pix_fmt and time base in the Render IR. Preserve source audio as a separate branch to prevent accidental track truncation or drift.
- Source clip handles for crossfades need correct `src_in/src_out` semantics and minimum frames; validate rather than silently consuming frames.
- For `xfade`, synchronize video overlap and any `acrossfade`/SFX; handle clips without sound separately.
- For overlays, distinguish alpha-bearing assets from black-background screen-add overlays. `screen` is an artistic blend mode, not a guaranteed transparent compositor; test color-space and black-level assumptions.
- Use `lut3d` only with validated cube dimensions/input domain and supported working color space; fallback to basic color corrections when a LUT fails.
- Include FFmpeg build, effect adapter version, color config and normalized media properties in segment cache keys.

**Initial verified categories** (do not claim all are ready at once): native `xfade` variants, static/dynamic image transforms, `eq`/curves, vignette, LUT3D, crop/scale/pad, `overlay`, `blend`, fade, subtitles, audio fades, EQ and ducking.

### 35.5. GLTransitions adapter (GPU optional; experimental first)

A typical shader uses `vec4 transition(vec2 uv)`, `getFromColor`, `getToColor`, `progress`, `ratio`, plus optional uniforms. It is NOT directly compatible with `xfade=transition=` without a specialized integration. Each shader also carries author/license metadata; preserve it. Treat graphics hardware/driver/browser translation as real operational risk.

**Integration candidates:**
1. Preferred POC: independent GPU worker using a known shader runtime (e.g. ModernGL/OpenGL offscreen where supported), consuming normalized frames and producing a video segment or lossless intermediate. Parent FFmpeg graph composites that segment into the main timeline.
2. Alternative: a separately maintained custom FFmpeg build/plugin if version compatibility and cross-platform packaging are proven.
3. Future: WebGPU/wgpu renderer if it measurably reduces platform pain, not simply because it is modern.

**POC pass gates:** Windows/Linux render 10 selected shaders; fallback when no GPU; preview/final visual consistency; transparent input support; no crash on missing uniforms; 30/60fps timing stable; no unbounded GPU memory; shader timeouts; inventory and notices for shader-specific license; documented packaging. macOS requires a deliberate supported graphics backend and is not presumed compatible with an OpenGL-only worker.

**Security:** ship vetted shader assets with integrity hashes. Untrusted user shaders require a stricter isolated execution model; disable arbitrary shader compilation in v1. No network access from the shader worker and enforce resource/runtime limits.

### 35.6. Local Asset Pack Manager (lawful distribution and install)

Recommended directory layout:

```text
src/vidcraft_mcp/effects/
  registry.py
  catalog.py
  validation.py
  adapters/ffmpeg.py
  adapters/ass.py
  adapters/shader.py
  adapters/overlay.py
  backend_selector.py
src/vidcraft_mcp/packs/
  manager.py
  manifest.py
  licensing.py
  integrity.py
  cache.py
assets/packs/                # vetted first-party or fully redistributable only
  vidcraft-core/
    pack.yaml
    transitions/
    luts/
    overlays/
    sfx/
    subtitle_styles/
    fonts/
projects/<project_id>/assets/imported-packs/
user_data/packs/              # user-managed, not shipped as repository content
user_data/pack-cache/         # fetched with provider-specific rights
```

`pack.yaml` illustration:

```yaml
id: org.vidcraft.core
version: 1.0.0
schema_version: 1
publisher: VIDCraft contributors
redistribution_policy: redistributable
resources:
  - id: sfx.ui.soft_pop
    type: audio
    path: sfx/soft_pop.wav
    sha256: CHECKSUM_REPLACED_AT_BUILD
    license: CC0-1.0
    license_url: https://creativecommons.org/publicdomain/zero/1.0/
    author: Project contributor
    can_bundle: true
    can_use_in_commercial_output: true
    attribution_required: false
  - id: caption.punchy_vi
    type: ass_template
    path: subtitle_styles/punchy_vi.ass
    sha256: CHECKSUM_REPLACED_AT_BUILD
    license: MIT
    can_bundle: true
    attribution_required: true
```

**Do not insert a stock resource into a redistributable pack without verifying its exact governing license and rights for redistribution in software.** A provider item's "free for video" license is not enough. Pexels/Pixabay/Mixkit media can be consumed in user project workflows only when compliant; pack installer should support `reference_only`, `user_imported`, `user_downloaded`, `bundled` modes with different policies. For Mixkit SFX, avoid bundled items absent explicit additional permission. Do not assume DaVinci Resolve's bundled LUTs can be repackaged as VIDCraft resources.

Pack management operations: discover, inspect, verify checksums, install from a vetted catalog or local file, update, pin version, check compatibility, remove unused pack. Never auto-download an untrusted archive into executable paths. Harden against zip traversal, symlink escape, excessive archive size, malformed fonts/LUTs, unknown file types and decompression bombs. `sources.json` should record asset provenance, download time, evidence link and terms version where available.

### 35.7. Four execution tiers, not four disjoint user tools

| Tier | Source | Integration cost | Use | License implications |
|---|---|---|---|---|
| A | Built-in FFmpeg filters | Low | Default transforms, crossfades, basic color/audio | Respect FFmpeg binary and linked libraries licensing |
| B | First-party ASS template compiler | Low-Medium | Animated word/syllable captions, karaoke | Fonts/templates separate from library license |
| C | Vetted local asset packs | Medium | Overlays, whooshes, sound hits, LUTs, title graphic elements | Pack redistribution must be independently permitted |
| D | GLTransitions GPU worker | High | 3D/deformation/stylized advanced transitions | Preserve shader license and backend notices |

**Default policy:** Prefer A/B for fast local reliable preview; C when license verified and effect materially improves video; D only when feature enabled, hardware suitable and QA verifies output. Complex effects can combine tiers, but should preserve a single stable public semantic effect ID.

### 35.8. ASS motion-captions implementation path

1. Speech: local faster-whisper -> optional word-alignment -> stable word list with language and confidence.
2. Timing: map source word time into timeline frame time after trims, cuts, speed edits and transitions. Do not copy raw transcript time into final ASS events.
3. Segmenter: group words with punctuation and line constraints; avoid arbitrary fixed 3-word groups for Vietnamese and English; respect safe area and reading speed.
4. Caption DesignIR: resolve brand typography, font coverage, outline, shadow, contrast, collision constraints and profile.
5. ASS compiler: choose `static`, `pop`, `karaoke_sweep`, `highlight_current_word`, `fade_slide` or `meme_impact` preset. Use ASS time-bound overrides; interpolate scale by `\t` where supported; karaoke uses `\k`/`\kf` durations in centiseconds.
6. Renderer: libass version/font resolution fixed for stable reference rendering. Export styled `.ass` and optional simplified `.srt`; do not pretend plain SRT preserves animation.
7. QA: glyph coverage for Vietnamese accent clusters, long words/line wrapping, readable contrast, safe areas, overlap with logos/faces, caption sync across 23.976/29.97/30fps and speed ramps.

Some ASS transforms only animate a subset of tags; do not treat it as a general keyframe engine. For 3D text, particles, bezier path animation or sophisticated text motion, compile graphics in DesignIR instead.

### 35.9. AI orchestration: choosing effects rather than maximizing quantity

The agent should receive a **capability-filtered catalog**, not thousands of opaque effect strings. Each candidate includes: short description, tags/mood, cost estimate, supported profile, availability, preview URI, failure modes, and evidence that it exists.

Policy decision inputs: user creative intent, subject/camera motion, shot duration, pacing, voice/beat timestamps, safe regions, style constraints, available GPU/CPU, accessibility, output target and commercial licensing. Limit effect density and repeated transition patterns. A crossfade should not be auto-applied where a straight cut has better narrative clarity.

Two-phase protocol:

```text
A. agent -> effect.catalog(filters={family, mood, capability, license, budget})
B. agent -> edit.plan(propose effects with reasons and costs)
C. backend -> timeline.patch(dry_run=true, base_revision, typed effects)
D. backend -> estimate + asset/compile preflight + QA warnings
E. user/agent policy -> approve patch
F. backend -> preview selected ranges + visual/sound QA
G. backend -> export + credits + license manifests
```

Example typed semantic patch (not an executable generic FFmpeg command):

```json
{
  "project_id": "prj_demo",
  "base_revision": 17,
  "dry_run": true,
  "ops": [
    {"op":"set_transition", "left_clip_id":"c12", "right_clip_id":"c13", "effect_id":"transition.crossfade", "params":{"duration_frames":12}},
    {"op":"set_effect", "clip_id":"c13", "effect_id":"look.warm_vlog", "params":{"strength":0.55}},
    {"op":"set_caption_style", "track_id":"T1", "style_id":"caption.punchy_vi", "params":{"max_lines":2}}
  ]
}
```

### 35.10. MCP API changes: do NOT create 50 filter tools

Keep existing `effect.catalog` (**tool 22**) but extend actions/filters: `list`, `inspect`, `recommend`, `capabilities`, `availability`, `preview`; use pagination and `installed_only` defaults. New tool 34 may be added as `effect.pack` for `list|inspect|verify|install|remove` user-owned pack lifecycle. Only add separate `effect.preview` (**tool 35, optional**) if workload and artifact protocol justify it; otherwise use existing `render.preview` with a temporary dry-run revision.

Avoid `list_available_effects()` as an additional synonym for `effect.catalog`. It creates redundant discovery surfaces and inflates the MCP tool inventory.

**Tool 34 contract:**

```json
{
  "action": "inspect",
  "pack_ref": "org.vidcraft.core@1.0.0",
  "fields": ["resources", "licenses", "compatibility", "checksums"]
}
```

Install is explicit and requires user-approved local folder/pack/catalog source. No unrestricted URL downloads. `effect.catalog` can expose pack resources as available effects after integrity and rights checks. Existing `qa.inspect` adds effect license, missing pack, missing GPU, unsupported HDR, layout and flash-risk diagnostics.

Inventory after adoption: **33 existing proposed tools + 1 optional pack lifecycle tool = 34**. Do not mark tool 34 implemented before tests pass. The `effect.preview` idea stays backlog and is not counted in the core inventory.

### 35.11. Dependency, cache, render plans and interop

- Effect key: `(effect ID, registry version, adapter version, resolved params, source asset hashes, pack resource hashes, fonts, color-management config, GPU fallback selection, render profile)`.
- Pack upgrade never silently mutates a project pinned to a previous pack version. Missing pack => actionable error, possible defined fallback, never silently substitute different copyrighted media.
- Transition across clips invalidates relevant boundary segments, not entire project; LUT affects downstream corrected image path; ASS style changes invalidate captions/graphics, not transcript.
- Render worker class advertises capabilities; scheduler selects CPU/GPU constrained by platform/availability and budget; preserve queue, cancellation, timeouts and deterministic graph ordering.
- OTIO/XML export retains editorial timing and best-effort transition descriptions but cannot promise arbitrary GPU shaders, raw SFX licensing, LUTs, and moving typography will round-trip into Premiere/Resolve; render a reference video for visual parity.

### 35.12. Testing and independent acceptance gates

**Required automated tests:**
1. Registry schema, duplicate IDs, semantic versioning and unknown params rejected.
2. Runtime filter availability discovery across two FFmpeg builds; unsupported transition triggers safe fallback, never silent broken output.
3. Native 2-clip `xfade` at 24, 25, 30000/1001 and 60 fps with frame-accurate overlap, no zero frames or audio drift.
4. Mixed footage with VFR/rotations/HDR and mismatched source resolution/color space must normalize or fail with precise explanation.
5. LUT round-trip of neutral/known chart, no accidental double-transform, no unknown LUT domain.
6. Overlays with alpha and with black background; explicit compositing mode and verified preview/export equality.
7. ASS Vietnamese fixture: `đ ơ ư ă â ê ô` + accented combinations; correctly render first/last word, max two lines, no unsafe font substitution.
8. MP3/WAV SFX temporal placement at cuts to within one output audio frame block tolerance; no clipping.
9. Effect catalog filtered by platform, effect status, license and GPU; no nonexistent effects advertised.
10. Pack zip-slip, oversized archive, invalid manifest, malicious SVG/font, SHA mismatch, conflicting versions, forbidden redistribution flag.
11. GPU shader worker fail-stop/no GPU fallback and exported result timing; after crash, user project/revision unchanged.
12. Visual golden suite with at least 10 core transitions + 5 caption styles + 5 LUT/color looks + 3 audio/overlay packs; tolerance metrics and human spot-checks.

**Public release gates**: every shipped core effect has a runnable golden fixture; every bundled file has rights evidence; commercial export blocks unresolved licenses; selected demo results are reproducible on Windows and Linux; every preset's estimated runtime is measured under documented hardware and media load.

### 35.13. Phased implementation plan, independent of effects marketing

| Stage | Deliverable | Gate | Scope rule |
|---|---|---|---|
| E0, with M0-M1 | Effect schema + catalog + probe + 14 legacy P0 implementations; 10 selected native `xfade` variants | All golden frames + timeline timing tests | No GPU shader requirements |
| E1, with M2-M4 | ASS compiler, 5 preset styles, 5 owned/verified SFX, 3 authored overlays, 3 permitted LUT presets; pack manifest + verify/inspect | Vi/En type sync and licensing QA | Never bundle scraped or ambiguous stock packs |
| E2, with M4-M5 | Pack import/install policy, broader native catalog, per-effect previews, automatic cost/scoring | 20 mixed edits without missing assets, verify cache | No false "CapCut parity" claim |
| E3, post-MVP | Optional GLTransitions worker with selected vetted shaders, GPU scheduling, source-specific notices | 10 shader E2E, fallback and crash recovery, Windows/Linux | macOS requires separate acceptance |

Do not convert a large count of supported *catalog IDs* into a release KPI. Prioritize 30 reliable, inspectable effects over 300 nonfunctional names.

### 35.14. Licensing checklist and verified upstream documentation

- FFmpeg filters: https://www.ffmpeg.org/ffmpeg-filters.html ; runtime xfade requirements at https://ffmpeg.org/pipermail/ffmpeg-cvslog/2021-April/127243.html
- GLTransitions project, shader spec and per-shader license: https://github.com/gl-transitions/gl-transitions and https://github.com/gl-transitions/gl-transitions/blob/master/LICENSE
- ASS overrides and supported animation/karaoke: https://aegisub.org/docs/latest/ass_tags/
- Pixabay content and standalone redistribution restrictions: https://pixabay.com/service/license-summary/ and https://pixabay.com/service/terms/
- Pexels rights/restrictions: https://www.pexels.com/license/ and https://www.pexels.com/terms-of-service/
- Mixkit: categories have different licenses: https://mixkit.co/license/ ; SFX specifics: https://mixkit.co/license/modal/sfxFree/

**Status:** The architecture is proposed; the URLs are reference sources, not proof that a particular third-party LUT, shader, overlay or sound can lawfully be bundled. Verify specific resource rights and runtime compatibility individually.

---

## 36. Delta v3.2 -> v3.3: implementation checklist

- [ ] ADR-EFFECT-001: registry and adapter selection, independent from FFmpeg strings.
- [ ] ADR-EFFECT-002: asset pack distribution vs project-only download; legal gating.
- [ ] ADR-EFFECT-003: GPU shader worker vs native CPU fallback; matrix by OS.
- [ ] Add backend capability probe, persistence and API inspection; tested xfade filter list, not hard-coded marketing counts.
- [ ] Extend `effect.catalog` (#22); add **optional** `effect.pack` (#34) with explicit install approval.
- [ ] Implement native `xfade` variants and unit/integration tests before GL shader experiments.
- [ ] Implement templated ASS pipeline through caption DesignIR, local transcript and word-to-timeline mapping.
- [ ] Build first-party/publishable core asset pack with hash/manifest/license evidence and no questionable redistributed LUT/SFX/video.
- [ ] Import per-user LUT/overlay/SFX packs with validation and trust state; keep content immutable.
- [ ] Extend QA for licenses, effect availability, frame boundaries, audio sync, color space, safe areas and photosensitive effects.
- [ ] Update docs and demo to say "extensible effects system", not "full CapCut/Premiere equivalence" until editor-interchange and visual parity are measured.

**Design principle:** Let FFmpeg, ass/libass, legal local packs and optional GPU shaders handle low-level rendering; keep VIDCraft's unique value in semantic understanding, edit decisions, typed timeline, deterministic planning, preview, QA and licensing.
