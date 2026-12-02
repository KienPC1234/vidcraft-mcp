# VIDCraft-MCP — MASTER PLAN v3.6
## Code Video, Unified Compiler & Hybrid Raw Footage

> **Trạng thái:** design proposal, **chưa** phải production feature. Ngày 2026-12-01.
> **Nền tảng tương thích:** v3.4 Editor-First + code hiện tại trong repo này.
> **Phạm vi:** §0–§16 giữ bố cục bản nháp; §17–§32 là phần normative về compiler;
> §33–§50 là phần mở rộng bắt buộc để plan này dựng được trong repo thật.
> Mọi tuyên bố "đã có" phải có test trong `tests/`. Mọi thứ khác ghi `proposed`.

Đọc trước: v3.6 **không** thay Video Editor bằng HTML. Nó bổ sung hai compiler:
(1) VCM source → browser bundle và (2) canonical timeline chứa raw + code →
typed `RenderIR` + `RenderPlan`. Ba đường kết hợp quan trọng: raw V1 + code overlay V2;
raw vào `VideoSlot` do HTML thiết kế; và code scene nối trực tiếp với raw scene.
Video pixel-input effects/transitions chạy bằng shader nằm ở P2, không giả định đã xong.

---

## 0.1. Hiệu chỉnh bắt buộc so với bản nháp

Bản nháp trước có vài chỗ xung đột với repo hiện tại. Giữ nguyên chúng sẽ tạo ra
tài liệu không dựng được. Các điểm sau được hiệu chỉnh xuyên suốt tài liệu:

| # | Bản nháp | Hiệu chỉnh trong v3.6 | Lý do |
|---|---|---|---|
| 1 | Monorepo `packages/`, `src/vidcraft_mcp/` | Giữ `src/vidcraft/`; thêm `web/` (build-time only) và `src/vidcraft/codevideo/` | v3.4 §0.8 đã chốt layout; đổi sẽ phá wheel và API |
| 2 | `"version": 21` | `schema_version: "3.0"` hiện tại → `"3.1"` khi thêm VCM | `domain/models.py` là nguồn sự thật |
| 3 | `start_pts` / `end_pts` dạng chuỗi | `src_in`, `src_out`, `src_rate_num`, `src_rate_den` | Repo dùng frame nguyên + rational rate |
| 4 | `timeline_range: {start_frame, end_frame}` | `start_frame` + `duration_frames` (half-open) | `Clip` hiện tại; một quy ước duy nhất |
| 5 | `codevideo.create`, `.attach`, ... (10 tool) | 2 tool mới + typed ops trong `timeline_patch` | AGENTS §1 "không thêm tool cho một use-case" |
| 6 | `format_version` lúc `1.0.0-draft`, lúc `1.1.0-draft` | Chốt `1.1.0-draft`, có migration từ `1.0.0-draft` | Một phiên bản duy nhất cho §2 |
| 7 | `.vidcraft/motion/title_intro/` | `.vidcraft/modules/<slug>/` + `cache/vcm-build/<hash>/` | `motion/` đã mang nghĩa keyframe motion trong repo |
| 8 | C0–C7 và UC0–UC7 (hai roadmap) | Gộp thành UC0–UC7 | Tránh hai lịch trình lệch nhau |
| 9 | `role: effect/transition` là v1 | `experimental` đến hết UC7 | AGENTS golden rule 8 (effect honesty) |
| 10 | `RenderPlan` phẳng → DAG ngay | `RenderIR v2` sau flag, giữ v1 cho test cũ | Incremental, không big-bang |
| 11 | Diagnostics có `message_vi` là chuẩn | `message` tiếng Anh + `locale` map; `message_vi` chỉ là alias legacy | AGENTS golden rule 12 |
| 12 | `exports/` chứa cả working file | `renders/` = working, `exports/` = deliverable | `storage/store.py` |

Các con số hiệu năng, thời gian render, số effect trong tài liệu này là **ví dụ**
hoặc **mục tiêu cần đo**, không phải kết quả đã đo trên máy nào.

---

# Phần I — Code Video & định dạng composition

## 0. Quyết định kiến trúc

VIDCraft có hai loại media source: **(A) footage file** và **(B) procedural media
sinh bởi code**. Cả hai cùng tham gia một canonical timeline, một Render IR, một
cache, một project versioning và một QA. Code Video **không** tạo timeline thứ hai
làm source-of-truth.

| ID | Quyết định | Trạng thái | Hệ quả |
|---|---|---|---|
| D-01 | `.vidcraft/timeline.json` là source-of-truth của project; `.vcm` là source-of-truth của composition | Đã có / proposed cho VCM | Không có timeline JS song song |
| D-02 | `.vcm` là ZIP có manifest, bundle đã build, assets, license, source tùy chọn | proposed | Build một lần, render nhiều lần |
| D-03 | Hai compiler tách biệt: VCM Build Compiler và Unified Timeline Compiler | proposed | Build lỗi khác render lỗi, chẩn đoán khác nhau |
| D-04 | Browser chỉ render pixel của code; raw decode/composite/encode do FFmpeg (hoặc GPU sau này) | proposed | Không đẩy raw 4K qua Chromium |
| D-05 | `RenderIR` là DAG có type; `RenderPlan` là lịch job; executor chỉ chạy job | proposed | So sánh plan, cache hit, retry được |
| D-06 | Alpha/color có hợp đồng tường minh (straight/premultiplied, SDR Rec.709 baseline) | proposed | Cache key phải chứa policy |
| D-07 | `seek(localFrame)` idempotent; cấm wall-clock, random không seed, network | proposed | Frame random-access tái lập được |
| D-08 | `.vcm` lạ là executable code: cần OS sandbox + trust prompt | proposed | Không có sandbox thì từ chối render gói lạ |
| D-09 | Playwright/Chromium/Node là optional extra, không nằm trong `uv sync` mặc định | proposed | Giữ lời hứa offline, nhẹ, không tải weights |
| D-10 | Bề mặt MCP nhỏ: `codevideo` + `render_compile`; attach là typed op | proposed | Không biến registry thành 200 tool |
| D-11 | Cache key bất biến theo layer/frame/segment; dry-run báo hit/miss | proposed | Sửa text không render lại raw |
| D-12 | Chỉ quảng cáo backend `tested`; browser effect/transition để `experimental` | đã có policy | Không fake success |

## 1. Vì sao không chỉ dùng HTML + chroma key?

Bốn đường, chọn theo loại nội dung:

| Đường | Alpha | Raw decode | Determinism | Dùng khi |
|---|---|---|---|---|
| Chroma key trang HTML | Kém, viền xanh, mất tóc/khói | Browser (nếu có `<video>`) | Kém | Fallback cho hệ thống không hỗ trợ alpha |
| Screenshot RGBA (`omitBackground`) | Tốt cho text/vector/2D | Không cần raw | Trung bình, phụ thuộc package | Overlay, title, scene 2D/3D |
| `VideoSlot` + host composite | Matte do host sinh, không key | FFmpeg | Tốt | Raw nằm trong khung HTML |
| GPU frame-input | Tốt nếu làm đúng | GPU/FFmpeg | Khó | Effect/transition thật sự cần A/B frame (P2) |

Lý do kỹ thuật:

- Trang browser có stage nền trong suốt tạo RGBA trực tiếp; compositor nhận alpha,
  không key xanh, ít viền giả. Chroma key chỉ còn là fallback.
- HTML/CSS phù hợp typography, data, 2D vector, UI. Canvas/WebGL/WebGPU/Three.js
  phù hợp particles, 3D, effect phức tạp. Người thật vẫn cần footage/asset.
- Render timeline phải **seek theo frame**, không quay màn hình realtime.
- Audio narration/nhạc/SFX thuộc audio track của VIDCraft, không phụ thuộc autoplay
  của Chromium.
- Raw footage không nên đi vào browser chỉ để làm nền; decode hai lần và seek trôi
  là lỗi timing, không phải chi tiết nhỏ.

## 2. `.vcm` package spec `1.1.0-draft`

### 2.1. Cấu trúc gói

```text
minimal-product-intro.vcm            # ZIP, không chứa absolute path
  manifest.json                      # schema, exports, ports, deps, assets
  bundle.lock.json                   # hash dependency + build metadata
  src/
    index.html                       # browser stage bootstrap
    scene.js                         # renderAt()/scene definitions
    styles.css                       # CSS đã compile (Tailwind output)
    source.tsx                       # optional editable source
  assets/
    logo.svg
    media/
    fonts/
  voices/
    script.json                      # optional voiceover segments; no secrets
  licenses/
    THIRD_PARTY_NOTICES.txt
  previews/
    poster.png                       # optional convenience preview
```

Trong lúc authoring, làm việc với thư mục đã giải nén trong
`<project>/.vidcraft/modules/<slug>/`. Lúc chia sẻ/export, đóng gói thành một file
`.vcm`. `.vcm` **không phải** project: `.vidcraft/project.json` và `timeline.json`
vẫn quản lý dự án dựng video.

Cơ chế dữ liệu: manifest + resource files + locked build. Không serialize trạng thái
DOM, không ghi frame đầu ra vào manifest.

### 2.2. Manifest tối thiểu

```json
{
  "format": "vidcraft.composition",
  "format_version": "1.1.0-draft",
  "id": "org.vidcraft.templates.product-showcase",
  "version": "0.2.0",
  "runtime": {
    "type": "browser-html",
    "entry": "src/index.html",
    "seek_api": "window.VidCraft.seek",
    "deterministic": true,
    "offline": true
  },
  "canvas": {
    "width": 1920,
    "height": 1080,
    "fps": {"num": 30000, "den": 1001},
    "duration_frames": 180,
    "alpha_mode": "straight",
    "background": "transparent",
    "color_space": "srgb"
  },
  "entrypoints": [{
    "id": "product_card",
    "role": "overlay",
    "entry": "src/index.html",
    "input_ports": [
      {"name": "title", "type": "text", "required": true},
      {"name": "price", "type": "text", "required": false}
    ],
    "output_ports": [
      {"name": "rgba", "type": "video_frame", "alpha": "straight"}
    ]
  }],
  "media_bindings": [{
    "name": "product_video",
    "type": "video_slot",
    "required": false,
    "source": "project_asset_id",
    "render_mode": "host_composite"
  }],
  "design_tokens": "src/tokens.json",
  "dependencies": [],
  "assets": [],
  "capabilities": ["rgba-output", "deterministic-seek", "video-slot"],
  "license": "Apache-2.0 (example package source; dependencies separately licensed)"
}
```

Trường bắt buộc: `format`, `format_version`, `id`, `version`, `runtime`, `canvas`,
`entrypoints`, `media_bindings` (có thể rỗng), `dependencies`, `assets`, `license`.
`id` nên theo reverse-domain. `format_version` quyết định migration.

### 2.3. Entrypoint roles

| Role | Input | Output | Dùng cho | v1.1 |
|---|---|---|---|---|
| `scene` | props, time, assets, signals | RGBA frame, audio cues (metadata) | Shot độc lập | Có |
| `video_source` | props, time, assets | RGBA/RGB frame | Nguồn video sinh bằng code | Có |
| `overlay` | props, time, assets | RGBA | Graphic trên footage | Có |
| `title` | text, brand tokens, time | RGBA | Lower-third/caption tái dùng | Có |
| `generator` | data, props, time | RGBA/video sequence | Chart, dashboard, data story | Có |
| `effect` | upstream frame + props | RGBA/RGB đã xử lý | Effect mỗi frame | Thử nghiệm (UC7) |
| `transition` | frame A, frame B, progress | frame đã composite | Giữa hai source | Thử nghiệm (UC7) |
| `composition` | scene refs, nested data | frames + audio plan | Video hoàn chỉnh | Có (UC3) |
| `audio_visualizer` | RMS/spectrum/beats | RGBA | Hình theo nhạc | Có (UC4) |

Backend phải khai báo capability. Việc ghi `role: effect` vào manifest **không**
tự động tạo ra frame-input backend. Transition thông thường vẫn dùng FFmpeg native.

### 2.4. Port và capability

- `input_ports`/`output_ports` dùng `type` thuộc enum đóng:
  `video_frame`, `frame_sequence`, `audio_samples`, `mask_frame`, `text`, `scalar`,
  `vector2`, `color`, `signal_track`.
- Tên port unique trong một entrypoint; role không được xung đột.
- `capabilities` là tuyên bố, **không phải** bằng chứng. Host probe runtime rồi đối
  chiếu; thiếu capability → `UNSUPPORTED_BACKEND`, không render mò.
- `media_bindings` chỉ là handle do host resolve. Browser không nhận absolute path.

### 2.5. Giới hạn gói (bắt buộc khi mở ZIP)

| Hạng mục | Giới hạn đề xuất |
|---|---|
| Số entry | ≤ 4096 |
| Tổng uncompressed | ≤ 512 MB |
| Một file | ≤ 128 MB |
| Tỉ lệ nén | ≤ 200:1 |
| Độ dài path | ≤ 180 ký tự |
| Manifest | ≤ 1 MB |
| Loại file | allow-list: html/js/mjs/css/json/svg/png/jpg/webp/woff2/gltf/glb/bin/wav/mp3/md/txt |
| Cấm | absolute path, `..`, UNC, ổ đĩa, symlink, hardlink, device file, zip lồng nhau |

ZIP được đọc bằng thư viện chuẩn với kiểm tra tên đã canonicalize; không giải nén
trước rồi mới kiểm tra.

### 2.6. Migration

- `1.0.0-draft` → `1.1.0-draft`: đổi `output_port` thành `output_ports[]`, thêm
  `media_bindings`, thêm `canvas.color_space`, đổi `input_ports[].kind` thành `.type`.
- Migration là hàm thuần trong `codevideo/manifest.py`, có golden fixture
  `tests/fixtures/vcm/manifest_1_0_0.json`.
- Manifest lạ/không hỗ trợ: `VCM_SCHEMA_INVALID`, kèm `source_span` khi parse JSON
  lỗi (dùng `json.JSONDecodeError.pos` để tính dòng/cột).

## 3. Hợp đồng renderer cho mọi framework

### 3.1. Interface

```ts
interface FrameContext {
  frame: number;                 // integer local frame
  fps: {num: number; den: number};
  timeSeconds: number;           // derived; never canonical
  durationFrames: number;
  width: number; height: number;
  seed: number;
  props: Readonly<Record<string, unknown>>;
  assets: Readonly<Record<string, string>>;
  signals?: {rms?: number; bpm?: number; beats?: number[]; words?: unknown[]};
}

interface VCModule {
  preload?(ctx: FrameContext): Promise<void>;
  seek(ctx: FrameContext): Promise<void> | void;
  dispose?(): Promise<void> | void;
}
```

`preload` chạy một lần; `seek` idempotent: cùng frame + cùng input + cùng renderer
version trả ảnh tương đương. Code thuần theo thời gian được ưu tiên.

### 3.2. Determinism (MUST)

Renderer phải chặn hoặc seed các nguồn sau trước khi chạy script của package:

| Nguồn | Cách xử lý |
|---|---|
| `Date`, `Date.now` | Inject shim trả epoch cố định + `frame/fps` |
| `performance.now` | Tính từ frame, không từ wall-clock |
| `Math.random` | PRNG seed theo `(seed, frame)` |
| `crypto.getRandomValues` | Seed lại hoặc từ chối package nếu không patch được |
| `setTimeout`/`setInterval` | Hàng đợi ảo, chỉ chạy khi `seek` flush |
| `requestAnimationFrame` | Không tự chạy; flush theo frame |
| CSS animation/transition | Pause + set `currentTime`; hoặc inject stylesheet tắt |
| `fetch`/XHR/WebSocket/EventSource | Deny; network offline |
| Service worker | Chặn đăng ký |
| Font/image/model | `preload` + `document.fonts.ready` + decode/fence |
| Canvas/WebGL | `gl.finish()` hoặc fence + 2 lần settle trước khi chụp |

Không có shim nào biến script bên thứ ba tùy ý thành deterministic một cách thần kỳ.
Vì vậy package khai báo `deterministic: true` phải vượt qua bài test out-of-order
(70, 5, 70) trước khi được cache random-access.

### 3.3. Ánh xạ timeline → local frame

Với clip VCM đặt tại `start_frame = S`, `duration_frames = D`, composition fps
`(cn, cd)`, project fps `(pn, pd)`:

```text
u_seconds      = (g - S) * pd / pn
src_seconds    = src_in_seconds + speed_integral(u_seconds)
local_frame    = floor(src_seconds * cn / cd)   // làm tròn đúng một lần
```

- `speed_integral` là hằng số `speed * u`, hoặc tích phân `speed_curve`.
- Freeze = speed 0; reverse = cửa sổ source bị đảo; cả hai phải được compiler
  validate trước.
- Code scene luôn nhận **local composition time**, không nhận global project frame,
  trừ khi entrypoint khai báo `signal_track` toàn cục có type rõ ràng.
- Khoảng luôn half-open `[start, end)`.

### 3.4. Chụp frame

Trình tự tối thiểu:

1. `preload` toàn bộ font/asset/model/shader.
2. `seek(localFrame)`.
3. Chờ promise của package, `document.fonts.ready`, decode ảnh, `gl.finish()`.
4. Chờ thêm 2 tick ảo (không phải wall-clock).
5. Screenshot RGBA với `omitBackground: true`.
6. Trả `FrameResult` kèm `frame`, `alphaMode`, `colorSpace`, kích thước.

`FrameResult`:

```ts
interface FrameResult {
  pixelFormat: 'rgba8';
  alphaMode: 'straight' | 'premultiplied';
  colorSpace: 'srgb';
  width: number; height: number;
  frame: number;
  bufferHandle: string;   // opaque, thuộc process renderer có giới hạn
}
```

### 3.5. Sequential-only

Nếu package không tái lập được khi render out-of-order, đánh dấu
`sequential_only: true`, không dùng random-access cache cho entrypoint đó.
Đây là hạ cấp hợp lệ, không phải lỗi bị giấu.

## 4. Scene graph và story composition

Composition chứa chuỗi scene, không export MP4 trung gian:

```json
{
  "kind": "composition",
  "id": "story_01",
  "fps": {"num": 30, "den": 1},
  "canvas": {"width": 1080, "height": 1920},
  "duration_frames": 330,
  "scenes": [
    {"entry": "intro", "start_frame": 0, "duration_frames": 90,
     "props": {"title": "Xin chào"}},
    {"entry": "chart", "start_frame": 90, "duration_frames": 180,
     "props": {"series": [15, 40, 27]}},
    {"entry": "outro", "start_frame": 270, "duration_frames": 60,
     "props": {"cta": "Follow"}}
  ],
  "audio": [{"asset_id": "narration_vi", "start_sample": 0, "gain_db": 0}],
  "transitions": [{"at_frame": 90, "kind": "crossfade", "duration_frames": 12}]
}
```

Quy tắc:

- `start_frame + duration_frames` không vượt composition; scene không chồng nhau
  trừ khi transition khai báo overlap.
- Transition overlap làm **giảm** tổng thời lượng đúng bằng overlap (giống xfade
  hiện tại); handle hai bên phải đủ. Compiler validate trước, không để backend tự cắt.
- Nested scene tối đa 4 cấp (khớp `MAX_SEQUENCE_DEPTH`), phát hiện cycle bằng
  ancestry set.
- Override props theo instance; không sửa source của scene con.
- Hỗ trợ multi-variant 16:9/9:16/1:1 bằng layout tokens, không bằng cách render
  rồi crop mù.
- Safe area, font fallback, alpha mode, color space là thuộc tính của composition,
  không phải biến toàn cục ẩn.

## 5. Hệ sinh thái thư viện: adapter được duyệt trước

Không cho agent tự `npm install` trong lúc render.

| Nhóm | Thư viện | License | Vai trò | Trạng thái |
|---|---|---|---|---|
| Core | HTML/CSS/SVG, TS + esbuild/Vite | MIT/Apache | Composition mặc định | proposed |
| Style | Tailwind CSS v4 CLI | MIT | Compile CSS lúc build | proposed |
| UI | `@vidcraft/ui-video` (nội bộ) | AGPL-3.0-only | Component video | proposed |
| 2D | Motion (motiondivision/motion) | MIT | DOM/React animation, cần adapter seek | proposed |
| 2D | Motion Canvas | MIT | Scene TS + renderer riêng | optional |
| 2D | PixiJS | MIT | WebGL/WebGPU sprite, mask, particle | optional |
| 2D | Konva | MIT | Scene graph shape | optional |
| 2D | Lottie-web | MIT | Vector animation; asset license riêng | optional |
| 3D | Three.js / React Three Fiber | MIT | Mesh, camera, postprocessing | proposed (UC6) |
| Chart | Apache ECharts | Apache-2.0 | Chart/data video | proposed |
| Chart | D3 | ISC | Data-driven interpolation | optional |
| Map | MapLibre | BSD-3 | Map motion; tile/style license riêng | optional |
| Math | KaTeX/MathJax | MIT/Apache | Math scene | optional |
| Diagram | Mermaid | MIT | Diagram scene | optional |
| Runtime | Rive runtime | MIT | Runtime; creator/content license riêng | optional |
| Video | Remotion | Source-available, không OSI | **Không** làm dependency cứng | loại trừ mặc định |
| Editor | Theatre.js core/studio | Apache-2.0 / AGPL-3.0 | UI editor tách riêng | optional, tách process |

Quy tắc license:

- Package chỉ bundle thư viện có quyền redistribute; `THIRD_PARTY_NOTICES.txt`
  liệt kê đầy đủ.
- Font phải có license cho phép nhúng; kiểm tra glyph tiếng Việt trước khi nhận.
- Model 3D, texture, Lottie, nhạc, voice đều có license riêng, không suy ra từ
  license của code.
- Remotion không được là đường bắt buộc của engine AGPL. Nếu dùng, là adapter
  cài riêng, người dùng tự chịu license.

## 6. Design system video-native

Hai lớp:

1. `design-tokens.json`: theme, palette, font, type scale, tracking, letter-case,
   grid, safe margins, glow/shadow, motion duration/easing, adaptation theo aspect.
2. CSS sinh từ Tailwind + tokens; preflight kiểm tra glyph, overflow, collision,
   contrast.

Component chuẩn (không bắt agent viết div tree):
`VC.Title`, `VC.KineticSubtitle`, `VC.LowerThird`, `VC.InfoCard`, `VC.ChartPanel`,
`VC.StepList`, `VC.ProgressRing`, `VC.SocialComment`, `VC.SubscribeCTA`,
`VC.PriceTag`, `VC.TimelineLabel`, `VC.MapMarker`, `VC.Timer`,
`VC.CompareBeforeAfter`, `VC.VideoSlot`.

Layout dùng **logical canvas pixels**, không dùng responsive viewport. `safeTop`,
`safeBottom`, `centerArea` phụ thuộc output profile, không phụ thuộc breakpoint web.
Collision phải kiểm tra **theo thời gian** (nhiều frame), không chỉ một screenshot.

## 7. Narration, music, captions cho video thuần code

- `voices/script.json`: segment theo scene, `lang` BCP-47, voice id, pace, emotion
  hint. Không chứa secret.
- TTS adapter tạo WAV + metadata + license manifest. Duration thật đo bằng
  `soundfile`/`ffprobe`, không ước lượng từ số ký tự.
- Alignment pass tạo segment/word times nếu backend hỗ trợ. Caption animation và
  chart highlight đọc `signals.words`, không tự đoán.
- BGM/SFX là audio track riêng, có ducking/loudness/rights metadata. Key nằm trong
  Settings, không nằm trong package.
- `audio_visualizer` nhận envelope/spectrum/beat đã tính bởi DSP nội bộ, animate
  theo frame cố định.
- Audio do code scene "phát" chỉ là **cue metadata**; mix thật do Audio Engine làm,
  tránh autoplay/volume drift của Chromium.
- Caption có thể đến từ text track của timeline hoặc từ code. Chọn một nguồn cho
  một vùng thời gian; compiler cảnh báo `CAPTION_SOURCE_OVERLAP` nếu cả hai cùng
  bật, không tự chọn thay người dùng.

## 8. Effect/transition/source registration

Manifest khai báo port có type; host validate, không tin lời khai:

```json
{
  "id": "wipe3d",
  "role": "transition",
  "entry": "dist/wipe.html",
  "input_ports": [
    {"name": "A", "type": "video_frame", "required": true},
    {"name": "B", "type": "video_frame", "required": true},
    {"name": "progress", "type": "scalar", "min": 0, "max": 1}
  ],
  "output_ports": [{"name": "out", "type": "video_frame"}],
  "capabilities": ["frame-input", "browser-webgl"],
  "fallback": "ffmpeg:xfade:wipeleft"
}
```

`effect.registry` mở rộng `EffectDef` hiện tại bằng: `roles`, `ports`, `runtime`,
`determinism`, `sandbox_level`, `cost`. Chỉ entry có implementation `tested` mới
xuất hiện trong `effect_catalog`. Effect nhận decoded frame cần texture upload/
reuse, giới hạn VRAM, color pipeline và alpha thật; chưa có thì trả
`unavailable`/`experimental`, không giả thành công.

Bắt đầu bằng FFmpeg-native effect. GPU frame-input chỉ thêm sau khi có benchmark
đo được lợi ích, không dựa vào tên gọi.

## 9. Kiến trúc render frame

```text
.vcm (manifest + bundle + assets)        .vidcraft/timeline.json
            |                                      |
   Package validator + registry            Unified Timeline Compiler
            |                                      |
   Browser Renderer Adapter  <------------ RenderIR (typed DAG)
     (Chromium + Playwright)                     |
       preload assets/fonts/models               |
       seek(local frame) -> settle               |
       screenshot RGBA                           v
            |                            RenderPlan (jobs/segments)
            +-----------------------> Executor + compositor
                                      (FFmpeg alpha/color, audio mix)
                                              |
                                        mux -> export/QA
```

Process model trong repo hiện tại:

```text
MCP server (fastmcp)
  -> job queue (1 worker, jobs.py)
       -> browser executor child process (1 Chromium, bounded)
       -> ffmpeg executor (subprocess.run, list argv)
```

Không mở pool browser song song giữa nhiều job. Trong một job có thể pipeline
2–4 frame với backpressure, nhưng tổng RAM/VRAM phải nằm trong budget khai báo.

Với video nhỏ, PNG RGBA là đủ. Với 4K/high FPS, dùng chunk cache, pipe RGBA hoặc
intermediate có alpha; không ghi hàng triệu PNG mặc định. Mọi con số benchmark
phải ghi rõ CPU/GPU, RAM, codec, độ phân giải.

Color: baseline SDR Rec.709/sRGB. HDR/P3/10-bit là giai đoạn sau, cần conversion
và parity test tường minh. 3D có thể lệch pixel giữa driver; định nghĩa tolerance
và seed nội dung, không đòi bit-identical giữa vendor.

## 10. Security & supply chain

`.vcm` là **executable JavaScript**, không phải asset thụ động. Browser context
một mình **không** phải sandbox đầy đủ.

Mô hình mối đe dọa:

| Mối đe dọa | Kiểm soát |
|---|---|
| Path traversal / zip-slip | Canonicalize, từ chối `..`, absolute, UNC, symlink |
| Zip bomb | Giới hạn entry, byte, ratio; stream check |
| Network exfil | Deny network, CSP, service worker off, allowlist chỉ khi user bấm |
| Đọc file/secret | OS sandbox, chỉ mount package read-only + temp |
| Command execution | Không shell; không npm lifecycle script; không node hook |
| GPU/RAM DoS | Quota thời gian, VRAM, số frame, kích thước output |
| Prompt injection qua README/manifest | Nội dung package không được hiểu là instruction |
| Supply chain | Lockfile + hash, build provenance, trust store |
| Log lộ dữ liệu | Không log transcript/PII/đường dẫn tuyệt đối/secret |

Sandbox theo nền tảng (proposed, phải probe thật):

| Nền tảng | Cơ chế | Nếu thiếu |
|---|---|---|
| Linux | bubblewrap/nsjail, `--unshare-all`, read-only bind | `SANDBOX_UNAVAILABLE`, từ chối gói lạ |
| Windows | AppContainer + Job Object qua helper riêng | Gói third-party bị từ chối; gói bundled/local có cảnh báo rõ |
| macOS | `sandbox-exec` profile hoặc từ chối | `SANDBOX_UNAVAILABLE` |

Trust level:

- **L0 bundled**: template do VIDCraft phát hành, hash pin trong repo.
- **L1 local authored**: do người dùng tạo trong workspace; vẫn chạy trong sandbox.
- **L2 third-party trusted**: người dùng xác nhận hash trong Settings GUI; agent
  không tự duyệt.
- **L3 untrusted**: chỉ validate/build trong sandbox, không render vào project.

Chữ ký (Ed25519 detached) là tùy chọn; chưa có PKI thì hash + trust prompt là mức
tối thiểu. Hash đổi → trust mất hiệu lực.

## 11. Bề mặt MCP đề xuất (đã đối chiếu repo)

Repo hiện có ~20 tool snake_case. Không thêm 10 tool dot-name. Đề xuất **2 tool mới**,
1 tool mở rộng, phần còn lại là typed ops:

| Nhu cầu | Cách làm trong repo |
|---|---|
| Tạo/describe/validate/build/register/library | Tool `codevideo` với `action` discriminated |
| Attach vào timeline | Typed op `add_vcm_clip` trong `timeline_patch` |
| Sửa props/binding | Typed op `set_vcm_props`, `set_vcm_binding` |
| Compile/dry-run | Tool `render_compile` |
| Submit render | Giữ `render_preview`, `render_export` |
| Inspect job/diagnostics | Mở rộng `job_get` (plan_id, diagnostics, cache report) |

`codevideo` action tối thiểu:

```text
describe | validate | build | create | register | library | trust_request | revoke
```

- `build` cần Node/esbuild; thiếu binary → `NEEDS_EXTRA`, không tự tải.
- `create` chỉ ghi vào `<project>/.vidcraft/modules/`, không nhận path tùy ý.
- `trust_request` chỉ tạo yêu cầu; GUI hiển thị hash/signature và người dùng quyết.
- `validate` chạy schema, zip safety, license, port, asset, font.
- `library` trả capability + role + hash, không dump toàn bộ source.

`timeline.compile` trong bản nháp trở thành `render_compile`:

```json
{
  "ok": true,
  "timeline_revision": 22,
  "render_plan_id": "plan_abc123",
  "range_frames": [0, 180],
  "backends": [
    {"kind": "raw", "engine": "ffmpeg"},
    {"kind": "overlay", "engine": "chromium"}
  ],
  "cache": {"reusable_nodes": 7, "invalidated_nodes": 2},
  "warnings": [],
  "estimated_peak_memory_mb": null
}
```

`estimated_peak_memory_mb` chỉ có giá trị sau khi probe thật; trả `null` tốt hơn
bịa số. `render_preview`/`render_export` gọi cùng compiler, không có đường render
thứ hai.

## 12. Workflow agent

### A. Video giáo dục 100% code, có voice

brief → storyboard outline → data/diagram → 6 code scene → voiceover tiếng Việt →
đo duration → align scene cut → caption + nhạc → contact sheet → QA typography/motion
→ export MP4.

### B. Quảng cáo 3D sản phẩm

glTF + texture có license → Three.js scene → keyframe camera/light → text overlay →
CTA → SFX/BGM → color/export. Không giả định model 3D tự xuất hiện.

### C. Transition như module

Cài `.vcm` đã tin cậy → `codevideo validate` → `codevideo register` role transition
→ probe capability → attach tại cut → render A/B frame vào GPU → transition(progress)
→ composite. Thiếu frame-input backend → fallback transition FFmpeg đã đăng ký.

### D. Dashboard thành video

CSV/JSON → data story → ECharts + UI card → scene composition → annotation + voice
→ export 16:9 và 9:16.

### E. Trộn code và raw

Raw V1 → map/label/3D overlay V2 → voice/caption A1/A2 → export. Overlay vẫn sửa
được đến lúc render/cache cuối.

## 13. Milestone và exit gate (gộp C/UC)

| Milestone | Deliverable | Exit gate | Repo artifact |
|---|---|---|---|
| UC0 Format | `.vcm` schema, packager, validator, migration | import/export/migrate/invalid-path tests xanh | `codevideo/manifest.py`, `codevideo/package.py`, fixtures |
| UC1 RenderIR | Typed DAG, passes, plan cho raw+title+WAV | plan hợp lệ, chưa cần output | `render/ir_v2.py`, `compiler/passes/*` |
| UC2 Hybrid | Chromium seek + RGBA + FFmpeg composite | 20s raw + HTML title động, audio sync | `render/executors/browser.py`, golden browser |
| UC3 VideoSlot | Host media slot, rounded matte, token layout | raw trong card HTML + overlay alpha | `render/videoslot.py`, Pillow matte test |
| UC4 Multiscene | Nhiều scene + raw + TTS + caption | phim 60–90s trộn code/raw/voice/nhạc | `codevideo/story.py`, audio adapter |
| UC5 Cache | Invalidation theo layer, segment, dry-run | đổi text chỉ render lại overlay | cache key tests, `render_compile` report |
| UC6 3D | Three.js adapter, asset local | 3D overlay trên raw, memory bounded | `web/adapters/three/`, browser golden |
| UC7 Frame-input FX | GPU texture port A/B, registry | shader transition thật, fallback rõ | gated, benchmark bắt buộc |

Không mở UC sau khi UC trước chưa xanh. Không dùng số effect làm KPI.

## 14. Acceptance benchmark và rủi ro chất lượng

- Manifest validate 100% trên bộ mẫu; lỗi có `source_file` + span.
- Frame random-access: n, m, n; so sánh pixel với tolerance ghi trong test.
- FPS 24/25/30/30000:1001/60; biên scene đúng frame.
- Audio/video sync khi voice duration đổi, transition overlap, raw VFR.
- Alpha trên chữ tiếng Việt antialiased, glow, shadow mờ; không viền xanh.
- 1080×1920 safe area + font fallback; so sánh cross-platform.
- Cold/warm benchmark, p50/p95 frame time, peak RAM/VRAM, GPU→CPU transfer.
- Memory bounded cho 3D + replay; seed cố định; cache invalidation đúng.
- Script lỗi/không tin cậy không đọc được file, network, key; crash cô lập.
- Build tái lập với hash khóa; license manifest khớp asset thật.

Sai lệch chấp nhận: định nghĩa bằng test (ví dụ PSNR/SSIM cho frame, MSE cho alpha),
không hứa "giống hệt" giữa browser và FFmpeg hay giữa các GPU.

## 15. Non-goals

- Không hứa pixel parity giữa browser và FFmpeg hoặc mọi GPU.
- Không đưa raw editing vào browser; NLE vẫn là FFmpeg.
- Không chạy mọi thư viện mặc định; adapter lazy, preset tối thiểu.
- Không biến `.vcm` thành npm runner tùy ý.
- Không thêm visual editor mạnh trước khi renderer đúng và portable.
- Không tuyên bố "chất lượng như After Effects" khi chưa có motion blur, sampling,
  color management và QA.
- Không tự động tải model/thư viện/browser.

## 16. Tài liệu tham chiếu

- esbuild Build API: https://esbuild.github.io/api/
- Tailwind CSS v4 CLI: https://tailwindcss.com/docs/installation/tailwind-cli
- Playwright screenshot: https://playwright.dev/docs/api/class-page#page-screenshot
- Playwright browser context: https://playwright.dev/docs/api/class-browsercontext
- FFmpeg filters: https://ffmpeg.org/ffmpeg-filters.html
- FFmpeg xfade CFR/FPS/timebase: https://ffmpeg.org/pipermail/ffmpeg-cvslog/2021-April/127243.html
- Motion Canvas: https://github.com/motion-canvas/motion-canvas
- Motion: https://github.com/motiondivision/motion
- PixiJS: https://github.com/pixijs/pixijs
- Konva: https://github.com/konvajs/konva
- React Three Fiber: https://github.com/pmndrs/react-three-fiber
- Theatre.js: https://github.com/theatre-js/theatre
- ECharts: https://github.com/apache/echarts
- D3: https://github.com/d3/d3
- Remotion license: https://www.remotion.dev/docs/license/faq
- OpenTimelineIO rational time: https://opentimelineio.readthedocs.io/
- Piper voices: đọc `MODEL_CARD` của từng model trước khi redistribute.

---

# Phần II — Unified Compiler & Hybrid Raw Footage (normative)

Các mục 17–32 ưu tiên áp dụng hơn mô tả compiler/render trong bản nháp cũ nếu
xuất hiện khác biệt. Đây vẫn là đặc tả đề xuất, không phải tuyên bố đã triển khai.
Mục tiêu đầu: raw V1 + nhiều HTML/SVG overlay V2/V3 + voice/audio A1/A2, khớp frame,
sửa độc lập.

## 17. Hai compiler, không phải một bộ chuyển HTML sang video

### A. VCM Build Compiler (source → executable composition)

- Input: `.vcm` source, `manifest.json`, TS/JS/JSX/HTML/CSS/Tailwind, assets, tokens,
  dependency lock.
- Output: bundle JS/CSS/HTML, source map (dev only), build manifest, hash, renderer
  metadata, preview artifact khi cần.
- Không decode raw footage, không sở hữu project time, không export MP4.
- Build riêng `title.vcm` không cần project video.

### B. Unified Timeline Compiler (timeline → render graph)

- Input: `timeline.json`, asset registry, các `.vcm` đã build, effect registry,
  output profile.
- Output: `RenderIR` (typed DAG), `RenderPlan` (job/segment/dependency), cache key,
  diagnostics, cost estimate.
- Quyết định backend: FFmpeg native, browser frame, shader, cached media.
- Dùng cùng logic cho preview 4 giây, một shot 2 phút, hay toàn phim.

### C. Render Executor (plan → buffer/file)

- Chạy job, giữ buffer có giới hạn, cancel/retry/resume, báo progress.
- FFmpeg filtergraph chỉ là một output backend của RenderIR, không phải định dạng
  nội bộ duy nhất.
- Tách plan khỏi executor để so sánh plan, dự đoán cache hit, debug, test.

Bất biến: `timeline.json` là source-of-truth của project; `.vcm` là source-of-truth
của composition. `dist/`, `RenderIR`, preview, intermediate đều dựng lại được.

## 18. Pipeline compiler

| Pass | Input → Output | Việc bắt buộc |
|---|---|---|
| 00 Discovery | `.vcm`, library → package ref | Trust/signature, format version, traversal, size |
| 01 Schema | manifest → typed AST | Role/entrypoint, port type, props, asset/license |
| 02 Dependency | lockfile → immutable graph | Exact version + hash; không CDN lúc render |
| 03 Web build | TS/JSX/CSS → bundle | esbuild/Vite adapter, Tailwind, tree shaking |
| 04 Contract | bundle → runtime descriptor | preload/seek/dispose, capability, font |
| 05 Media | asset → media descriptor | ffprobe codec, PTS, stream, source handle |
| 06 Normalize | editor state → time-aligned node | Rational FPS, trim, speed, reverse, VFR, track order |
| 07 Lowering | VCM ref → scene/overlay node | Props, clock, nested scene, binding |
| 08 RenderIR | media → DAG | Source, decode, generate, effect, blend, audio, encode |
| 09 Optimize | DAG → optimized DAG | CSE, dead-node elimination, segment boundary, reuse |
| 10 Backend | optimized DAG → job | Browser, FFmpeg CPU/GPU, shader, fallback + cost |
| 11 Cache | job → content key | Chỉ invalidate layer/segment bị ảnh hưởng |
| 12 Execute/QA | job → frame/audio/export | Frame/PTS, alpha/text/sync, reproducibility report |

Diagnostic type:

```text
{code, severity, source_file, source_span?, node_id?,
 message, locale?, fix_hint}
```

`message` tiếng Anh là canonical; `locale` chứa bản dịch (ví dụ `{"vi": "..."}`);
`message_vi` chỉ giữ như alias legacy.

Mã lỗi tối thiểu: `VCM_SCHEMA_INVALID`, `VCM_UNTRUSTED`, `MISSING_ASSET`,
`UNSUPPORTED_BACKEND`, `PORT_MISMATCH`, `TRANSITION_HANDLE_TOO_SHORT`,
`VFR_MAPPING_AMBIGUOUS`, `ALPHA_FORMAT_UNSUPPORTED`, `FONT_MISSING`,
`NONDETERMINISTIC_ANIMATION`, `TIMEBASE_MISMATCH`, `OUT_OF_BUDGET`.

Compiler optimization không được đổi nội dung hoặc timing ngoài tolerance đã định.
Không tự xóa scene "vì ít hấp dẫn", không tự tăng FPS để khớp nhạc. Quyết định biên
tập thuộc Planner/timeline patch.

## 19. Cấu trúc repo và runtime sau nâng cấp

Giữ layout v3.4, thêm phần code-video:

```text
vidcraft-mcp/                          # repo mã nguồn; không chứa footage cá nhân
  web/                                 # build-time workspace (Node), optional
    vcm-schema/                        # JSON Schema + migration fixtures
    vcm-runtime/                       # seek contract, shims
    vc-ui-kit/                         # component + tokens
    adapters/                          # motion, pixi, three, canvas
  src/vidcraft/
    codevideo/
      manifest.py                      # parse/validate/migrate
      package.py                       # ZIP read/write, safety
      build.py                         # gọi esbuild/Tailwind, offline lock
      registry.py                      # installed modules, trust level, roles
      story.py                         # composition/scene lowering
      diagnostics.py
    compiler/
      timeline_frontend.py             # Project → editor AST
      media_resolver.py                # asset_id → descriptor
      vcm_linker.py                    # module + entrypoint → node
      render_ir.py                     # IR v2
      passes/                          # normalize, optimize, validate, cache
      backend_selector.py
      planner.py
    render/
      executors/
        ffmpeg_executor.py
        browser_executor.py
        shader_executor.py             # P2
      compositor.py
      frame_buffer.py
      audio_mixer.py
    tools/
      codevideo.py
      timeline.py
      render.py
  tests/
```

Workspace:

```text
USER_WORKSPACE/
  projects/MyTravel/
    source/                            # original immutable
    .vidcraft/
      project.json
      timeline.json                    # canonical duy nhất
      media_index.json
      modules/                         # source .vcm đang authoring
        title_intro/
      history/
    renders/                           # working preview/storyboard/segment
    exports/                           # deliverable
  cache/
    vcm-build/{bundle_hash}/
    render/{node_hash}/{segment}/
    media-proxy/{asset_hash}/
```

`.vcm` archive vẫn portable để chia sẻ; khi authoring thì làm trong thư mục đã giải
nén. Package/relink theo v3.4; `.vcm` tham chiếu raw qua `asset_id`, không qua path
tuyệt đối.

## 20. Typed data model

Các kind/port cơ bản (chỉ thêm khi có backend thật):

- `VideoFrame`: `{width,height,format,color_space,alpha_mode,time_pts}`.
- `FrameSequence`: stream frame theo FPS/timebase khai báo.
- `AudioSamples`: `{sample_rate,channels,layout,start_sample}`.
- `MaskFrame`: matte một kênh, có transform.
- `Scalar`, `Vector2`, `Color`, `Text`, `SignalTrack` (RMS, beat, word times).
- `MediaRef`: `{asset_id,stream?,source_range?}`; không phải path hay URL tùy ý.

RenderIR node chính:
`MediaDecode`, `ImageDecode`, `CodeScene`, `CodeOverlay`, `Transform2D`,
`ColorCorrect`, `FrameEffect`, `Transition`, `Mask`, `Blend`, `Composite`,
`AudioDecode`, `AudioEffect`, `AudioMix`, `ColorConvert`, `FrameRateConvert`,
`Encode`, `Mux`, `CacheRead`, `CacheWrite`.

Nối port phải type-check. `CodeOverlay.rgba + MediaDecode.rgba → Blend.video`;
`AudioSamples` không được nối vào `video_frame`; `SignalTrack` được điều khiển
tham số `CodeScene`, không thay audio track.

Alpha/color policy:

- P0: SDR Rec.709 output, decode/transfer tường minh, browser overlay chuyển về
  sRGB có chủ đích. Không mặc định PNG sRGB blend == linear-light blend.
- Compositor contract: RGBA khai báo straight/premultiplied; working representation
  là premultiplied; chuyển đổi có chủ đích.
- Overlay mặc định trong suốt. CodeScene có thể chọn nền đục. Raw video là đục
  trừ khi có alpha thật.
- Không chroma-key trừ khi asset thiếu alpha và người dùng yêu cầu rõ.
- Cache key chứa color/alpha policy.
- HDR/float16/ACES sau; chưa có I/O và scope test thì chưa claim.

## 21. Năm workflow hybrid

### H1 — Raw nền + HTML overlay (P0)

V1 raw crop/trim/grade. V2 `.vcm` title/chart/2D alpha. FFmpeg decode raw, Chromium
render overlay, composite đúng frame. Overlay move/scale/mask như clip bình thường.
Audio track riêng. Không đưa raw frame vào browser.

### H2 — Raw trong khung HTML (P0)

Layout mô tả `video_slot` (x/y/w/h, radius, fit, shadow). Compiler sinh
`VideoSlot`/`Composite`: Chromium render UI/nền/trang trí; FFmpeg composite raw vào
slot đã transform. Không cần `<video>` autoplay. Rounded corner dùng alpha matte
sinh từ layout, không chroma key. Hạn chế: `mix-blend-mode`, filter phức tạp, 3D
occlusion cần backend khác; phải báo fallback, không render sai.

### H3 — Code scene nối raw scene (P0)

Code V1 0–120 → raw V1 120–300; xfade native nhận frame chuẩn hóa khi handle đủ.
Cùng rule effect/transition cho cả hai loại source. Code scene vẫn sửa được.

### H4 — 3D product trên raw (P1)

Three.js render RGBA nền trong suốt, composite lên raw. Không tự động đổ bóng
chính xác lên bề mặt live-action; projection/occlusion/light matching cần input
và constraint bổ sung. Shadow đơn giản có thể "trông ổn" nhưng không scene-aware.

### H5 — `.vcm` transition/effect nhận hai video (P2)

Không giải quyết bằng alpha screenshot. Cần typed `FrameInput`/GPU texture adapter,
A/B frame, seek tái lập. Ưu tiên FFmpeg native nếu có effect tương đương; GPU chỉ
khi thật sự cần và đo được lợi ích. Không shuttle 4K CPU → browser → CPU mặc định.

## 22. Manifest v3.6 (mở rộng tương thích)

Dùng manifest ở §2.2. Các điểm normative bổ sung:

- `format_version` `1.1.0-draft`, migrate từ `1.0.0-draft`.
- `entrypoints[].input_ports[].type` (không dùng `kind`).
- `output_ports[]` (không dùng `output_port`).
- `media_bindings[]` cho `video_slot`/`image_slot`; host bind `asset_id` khi attach,
  không nhúng media riêng vào gói chia sẻ.
- `capabilities[]` phải được probe; khai báo thừa không được tin.
- Schema phát hiện: role xung đột, port trùng tên, asset thiếu, capability không hỗ trợ.
- Manifest không chứa absolute path, secret, hay lệnh shell.

## 23. Timeline canonical trộn raw/code/audio

```json
{
  "schema_version": "3.1",
  "project_id": "MyTravel",
  "revision": 22,
  "timebase": {"fps_num": 30, "fps_den": 1},
  "canvas": {"width": 1920, "height": 1080},
  "tracks": [
    {
      "id": "V1", "type": "video", "clips": [
        {
          "id": "raw_a", "asset_id": "footage_laptop_01", "track_id": "V1",
          "src_in": 0, "src_out": 180,
          "src_rate_num": 30000, "src_rate_den": 1001,
          "start_frame": 0, "duration_frames": 180
        },
        {
          "id": "code_outro", "asset_id": "", "track_id": "V1",
          "vcm": {
            "module_id": "org.vidcraft.logo.outro",
            "module_hash": "sha256:...",
            "entrypoint": "scene",
            "props": {}
          },
          "start_frame": 180, "duration_frames": 90
        }
      ]
    },
    {
      "id": "V2", "type": "overlay", "clips": [
        {
          "id": "code_specs", "asset_id": "", "track_id": "V2",
          "vcm": {
            "module_id": "org.vidcraft.templates.product-showcase",
            "module_hash": "sha256:...",
            "entrypoint": "product_card",
            "props": {"title": "Laptop 14 inch", "price": "22.900.000 VND"},
            "bindings": {"product_video": "footage_laptop_01"}
          },
          "start_frame": 30, "duration_frames": 120
        }
      ]
    },
    {
      "id": "A1", "type": "audio", "clips": [
        {
          "id": "voice", "asset_id": "narration_01", "track_id": "A1",
          "start_frame": 0, "duration_frames": 270, "gain_db": 0
        }
      ]
    }
  ]
}
```

Ghi chú:

- `src_rate_num/den` là rate của source; giá trị thật lấy từ `ffprobe`, không đoán.
- Clip VCM dùng `src_in`/`src_out` làm cửa sổ local frame trong composition, cùng
  semantics trim. `asset_id` rỗng khi có `vcm`; đúng một trong ba nguồn
  (`asset_id`, `sequence_id`, `vcm`) được set.
- `module_id` phải resolve tới package đã tin cậy, hash pin. Đổi hash = đổi module.
- Trim/ripple/speed trên clip VCM cập nhật timeline; compiler tự suy local clock.
  Không sửa source code chỉ vì clip di chuyển.
- `revision` là optimistic lock của repo, không phải version của `.vcm`.

## 24. RenderIR — ví dụ DAG có type

```text
MediaDecode(asset=footage_laptop_01, stream=v0)
  -> Trim(src_range)
  -> RateMap(project_frames)
  -> ScaleCrop(1920x1080)
  -> ColorCorrect()
      -> Composite.base

CodeOverlay(module=product-showcase, entry=product_card, props_hash=...)
  -> BrowserFrameSeek(local_frame)
  -> AlphaNormalize(premultiplied)
      -> Composite.over

Composite -> EncodeVideo(profile=1080p_h264)
AudioDecode(narration_01) -> Gain -> AudioMix -> EncodeAudio(aac)
EncodeVideo + EncodeAudio -> Mux(output.mp4)
```

Rewrite quan trọng:

- Overlay không đổi, chỉ raw đổi màu → reuse overlay cache, composite lại.
- Chỉ text đổi → reuse raw decode/proxy, render lại title, composite lại.
- Một text đổi ở frame 30–90 không invalidate cả phim 2 giờ.
- Global filter, color transform, transition overlap, audio mix, output profile đổi
  có thể invalidate rộng hơn — chấp nhận, nhưng phải báo trong dry-run.

## 25. Hợp đồng browser renderer

```ts
export type Rational = {num: number; den: number};

export interface RenderFrameRequest {
  compositionHash: string;
  entrypoint: string;
  localFrame: number;
  fps: Rational;
  width: number;
  height: number;
  seed: number;
  props: Record<string, unknown>;
  signals?: Record<string, unknown>;
}
```

- `preload` resolve font/ảnh/model/shader trước khi render.
- `seek(localFrame)` map tới clock cố định.
- Chặn timer ẩn, network, random không seed, state phi deterministic.
- Chờ font/canvas/WebGL xong trước khi chụp; GPU có thể lệch giữa driver, test theo
  tolerance.
- P0: Playwright PNG `omitBackground`; PNG/RGBA chỉ là internal, không phải deliverable.
- Video dài: stream RGBA có backpressure hoặc intermediate alpha; không ghi hàng
  triệu PNG mặc định.
- Renderer nhận frame theo thứ tự bất kỳ; nếu (70, 5, 70) khác nhau → đánh dấu
  `sequential_only`, cô lập khỏi cache random-access.

## 26. Video slot compiler

```tsx
<VC.Scene>
  <VC.VideoSlot
    name="product_video"
    x={120} y={180} width={820} height={480}
    radius={32} fit="cover" shadow="soft"
  />
  <VC.Title text="Product overview" position="top" />
</VC.Scene>
```

VCM compiler xuất `VideoSlotIR`: transform, crop policy, corner radius/shape matte,
draw order. Slot **không** phải `<video>` cho render cuối; nó là placeholder cho
media binding + compositor operation. Preview trực tiếp có thể dùng proxy-backed
`<video>` cho tương tác, nhưng export đi qua unified media pipeline.

Phạm vi:

- P0: rectangle/rounded rectangle, affine cố định, z-order, alpha mask, fit/cover,
  shadow tách lớp.
- P1: keyframed motion, shape mask.
- P2: perspective/3D occlusion, arbitrary CSS clipping, CSS filter/mix blending khi
  backend có semantics tương đương.
- CSS không hỗ trợ → diagnostic, không render sai.

## 27. Timing rules và transition

- Mọi interval là `[start_frame, end_frame)`. 29.97 lưu `30000/1001`, không float.
- VFR dùng source PTS + project frame index; trim/speed ảnh hưởng mapping. Không
  dùng raw frame index làm clock cho footage điện thoại.
- `timeline_time = start_frame * fps_den / fps_num`; `source_time = src_start +
  f(timeline_time)`; định nghĩa rõ interpolation/hold/drop.
- Transition compiler validate handle, overlap, resolution, pixel format, FPS,
  timebase, rồi normalize cho xfade hoặc backend khác.
- Audio schedule theo sample offset (thường 48 kHz), độc lập video clock; kiểm tra
  PTS cuối và sync voice.
- Layer order: track stacking trước, effect stack trong track sau; mask khai báo
  local hay canvas coordinates.
- Code scene có thể retime/trim nhưng `seek()` luôn nhận local composition time,
  trừ khi opt-in typed global signal.
- Audio cue từ scene là metadata; mix thật qua Audio Engine.

## 28. Cache và incremental build

```text
VCMBundleKey    = H(source_tree_hash, package_lock, compiler_version,
                    target_runtime, target_profile)
SceneFrameKey   = H(VCMBundleKey, entrypoint, frame, props, asset_hashes,
                    signals, font_hashes, renderer_version)
RawFrameKey     = H(asset_hash, stream, source_pts, transform, color_profile,
                    proxy_quality, decoder_version)
CompositeKey    = H(ordered_input_keys, blend/mask, output_frame, output_colorspace)
OutputSegmentKey= H(composite_frames, audio_segment, encoder_settings)
```

- Đổi raw trim không rebuild Tailwind bundle.
- Cache theo layer/frame/chunk/profile; CacheManager giới hạn disk, reference-count
  job đang chạy.
- Transition đổi chỉ invalidate handle liên quan, trừ khi đổi tổng duration.
- `dry_run` báo hit/miss, byte ước tính, backend selection trước khi render.
- Không hash secret, env credential, hay absolute host path vào artifact portable.

## 29. CLI và MCP

| Nhu cầu | Repo tool | Kết quả |
|---|---|---|
| validate/build/link/inspect | `codevideo` | `build_id`, capability, diagnostics |
| attach scene/overlay/title/slot | `timeline_patch` op `add_vcm_clip` | diff + revision |
| compile dry-run/commit | `render_compile` | IR summary, plan id, cache report |
| render | `render_preview` / `render_export` | job id, progress, output |
| diagnostics/graph | `job_get` mở rộng | warning có lý do, node graph |

CLI đề xuất (chưa implement):

```bash
vidcraft vcm validate ./modules/product_showcase
vidcraft vcm build ./modules/product_showcase --mode release
vidcraft project compile ./MyVideoProject --range 0:180 --profile preview --dry-run
vidcraft project render ./MyVideoProject --profile 1080p --range 0:180
vidcraft project inspect ./MyVideoProject --graph --diagnostics
```

Không có `run_ffmpeg(command)` hay `npm install` cho agent.

## 30. Build/runtime/package security

- Build compiler là ranh giới rủi ro cao: esbuild/Tailwind không tự chạy npm
  lifecycle script từ `.vcm` lạ; dependency đến từ lockfile/offline cache hoặc môi
  trường dev tin cậy. Node build hook tắt mặc định.
- Browser renderer chạy JS không tin cậy trong worker/container/OS sandbox, không
  có workspace cá nhân, shell, secret, network tùy ý. Browser context một mình
  không đủ.
- `media_bindings` do host resolve trong project scope. Browser không nhận absolute
  path; chỉ nhận frame handle, URL ngắn hạn đã sanitize cho preview, hoặc lệnh
  compositor.
- FFmpeg filtergraph sinh từ typed filter + param validate. Không nhận chuỗi shell,
  path escape, script injection.
- Giới hạn file/byte; chặn ZIP traversal, symlink, loại file lạ; quota GPU/RAM/
  thread/I/O/output.
- Build provenance: compiler/runtime version, dependency hash, font hash, asset
  hash, license. Export có thể kèm provenance report, không lộ key.

## 31. Roadmap, demo, benchmark, gate

| Milestone | Việc chính | Exit gate |
|---|---|---|
| UC0 Core compiler | validator, esbuild/Tailwind, release bundle, migration | starter build offline, lỗi có span |
| UC1 Typed RenderIR | media/code/blend/audio nodes, passes | raw + title + WAV → plan hợp lệ |
| UC2 Hybrid | Chromium seek + RGBA + FFmpeg composite | 20s raw + title động + audio |
| UC3 VideoSlot/UI | host slot, rounded matte, token | raw trong card + overlay alpha |
| UC4 Multiscene/narration | nhiều scene + raw + TTS + caption | phim 60–90s trộn code/raw/voice/nhạc |
| UC5 Smart cache | invalidation, segment, dry-run, resume | đổi text chỉ render overlay |
| UC6 3D | Three.js local asset, transparent | 3D overlay trên raw, memory bounded |
| UC7 Frame-input FX | GPU port A/B, plugin registry | shader transition thật, fallback |

### 31.1. Critical acceptance requirement

Một project chứa: 1 clip VFR quay điện thoại, 1 overlay text HTML/SVG động, 1 code
scene 3D, 1 WAV voiceover, 1 music bed, 1 transition FFmpeg native **phải** compile
thành một RenderIR nhất quán và export **không** cần pre-render code scene thành MP4
thủ công. Preview và final có thể khác resolution/codec, nhưng timing/layout/
compositing phải khớp trong tolerance định nghĩa.

### 31.2. Không overbuild sớm

Thứ tự: VCM bundle compiler → typed RenderIR → raw+HTML overlay → video_slot →
multi-scene+audio → incremental cache. Trì hoãn GPU shader nhận raw frame buffer,
CSS video filter trên live footage, 3D occlusion phức tạp cho đến khi pipeline hybrid
nền tảng qua golden test.

## 32. Tài liệu kỹ thuật upstream

Xem §16. Bổ sung: FFmpeg `overlay`, `alphamerge`, `xfade`; Playwright
`page.screenshot({omitBackground:true})`; esbuild code-splitting/hashed chunks.

---

# Phần III — Mở rộng để dựng được trong repo này

Phần này là phần mở rộng thực sự: biến proposal thành thay đổi cụ thể, có file, có
test, có thứ tự PR. Không có phần nào ở đây được coi là "đã xong".

## 33. Đối chiếu repo hiện tại

| Thành phần | Hiện tại | v3.6 cần | Khoảng cách |
|---|---|---|---|
| Package | `src/vidcraft/` (v3.4 §0.8) | Giữ nguyên, thêm `codevideo/` | Không đổi layout |
| Timeline schema | `SCHEMA_VERSION = "3.0"` | `"3.1"` + `Clip.vcm` | Migration + test |
| Clip source | `asset_id` hoặc `sequence_id` | thêm `vcm` (exactly one) | Validate + ops |
| RenderPlan | flat `IRNode` list, kind đóng | DAG có port + backend + policy | Module mới, flag |
| Compiler | `render/compiler.py` (362 dòng) | thêm passes, linker | Refactor có kiểm soát |
| Backend | FFmpeg + Pillow + libass | thêm browser executor | Optional extra |
| Job | 1 worker, `jobs.py` | browser child process, cancel | Mở rộng executor |
| Effects | `presets/effects.yaml`, `tested` only | thêm role/ports/runtime | Schema mở rộng |
| Tools | ~20 snake_case | +2 tool, +3 op | Ít va chạm |
| Cache | content-hashed, segment | thêm VCM/frame key | Key module mới |
| QA | preflight/post-export | thêm alpha/determinism/sync | Test mới |
| Docs | v3.3, v3.4 | v3.6 (tài liệu này) | Đã tạo |

Lưu ý: mô tả "P2 later" trong v3.4 §5 đã lệch với AGENTS (speed curve, tracked mask
đã shipped). Khi có xung đột, **code + test + AGENTS** thắng tài liệu cũ. v3.6 không
được dùng để "rollback" tính năng đã có.

## 34. Timeline schema 3.1

Thêm model:

```python
class VcmRef(BaseModel):
    module_id: str                  # reverse-domain
    module_hash: str                # sha256 của bundle đã build
    entrypoint: str = "scene"
    props: dict = Field(default_factory=dict)
    bindings: dict[str, str] = Field(default_factory=dict)  # port -> asset_id
    # optional: local offset khi trim; có thể dùng src_in thay thế
    local_offset_frames: int = 0
```

`Clip` thêm `vcm: VcmRef | None = None`. Bất biến:

- Đúng một trong `asset_id != ""`, `sequence_id != ""`, `vcm != None`.
- `vcm.entrypoint` tồn tại trong module; `bindings` chỉ trỏ asset trong project;
  port type khớp asset kind (`video_slot` ← video, `image_slot` ← image).
- `duration_frames <= composition.duration_frames - src_in` (sau khi map fps).
- `module_hash` khớp build đã đăng ký và trust level cho phép.
- `props` validate theo JSON Schema của entrypoint; không nhận key lạ nếu schema
  đặt `additionalProperties: false`.
- Split/move/trim giữ nguyên `vcm`; split chia `src_in` theo local frame.
- `replace_clip` không dùng để đổi module; có op riêng.

Migration 3.0 → 3.1:

- `vcm = None` cho mọi clip cũ.
- Không đổi field khác.
- Test round-trip: load 3.0 → save 3.1 → load lại, diff rỗng ngoài `schema_version`.

## 35. Typed operations mới

Thêm vào `domain/operations.py` và union `Op`:

```python
class AddVcmClip(BaseModel):
    op: Literal["add_vcm_clip"] = "add_vcm_clip"
    track_id: str
    module_id: str
    module_hash: str
    entrypoint: str = "scene"
    at_frame: int | None = None
    duration_frames: int
    src_in: int = 0
    props: dict = Field(default_factory=dict)
    bindings: dict[str, str] = Field(default_factory=dict)
    snap_frames: int = 0

class SetVcmProps(BaseModel):
    op: Literal["set_vcm_props"] = "set_vcm_props"
    clip_id: str
    props: dict                      # merge nông; None = xóa key
    mode: str = "merge"              # merge | replace

class SetVcmBinding(BaseModel):
    op: Literal["set_vcm_binding"] = "set_vcm_binding"
    clip_id: str
    port: str
    asset_id: str = ""               # rỗng = bỏ binding

class SetVcmModule(BaseModel):
    op: Literal["set_vcm_module"] = "set_vcm_module"
    clip_id: str
    module_id: str
    module_hash: str
    entrypoint: str = "scene"        # revalidate duration/ports
```

Quy tắc:

- `add_vcm_clip` chỉ nhận module đã build + trust; nếu chưa, trả
  `VCM_UNTRUSTED` kèm `trust_request` gợi ý, không tự build.
- `set_vcm_props` là merge một cấp; nested object thay nguyên, không deep-merge
  ngầm. `mode="replace"` thay toàn bộ.
- `set_vcm_binding` validate port tồn tại + type + asset enabled.
- `set_vcm_module` giữ timing nếu entrypoint mới cùng canvas/fps; nếu khác, reject
  và yêu cầu tạo clip mới hoặc explicit retime.
- Mọi op chạy qua transaction hiện có: `base_revision`, `request_id`, `dry_run`,
  atomic, diff. Không có đường ghi tắt.
- Impact trả về: `touched`, `invalidated` (node/segment), `warnings`.

Ví dụ:

```json
{
  "project_id": "MyTravel",
  "base_revision": 21,
  "request_id": "req_7f3",
  "dry_run": true,
  "ops": [{
    "op": "add_vcm_clip",
    "track_id": "V2",
    "module_id": "org.vidcraft.templates.product-showcase",
    "module_hash": "sha256:...",
    "entrypoint": "product_card",
    "at_frame": 30,
    "duration_frames": 120,
    "props": {"title": "Laptop 14 inch", "price": "22.900.000 VND"},
    "bindings": {"product_video": "footage_laptop_01"}
  }]
}
```

## 36. RenderIR v2

Mục tiêu: typed DAG, không phá RenderPlan v1 đang dùng.

```python
PortType = Literal[
    "video_frame", "frame_sequence", "audio_samples", "mask_frame",
    "text", "scalar", "vector2", "color", "signal_track",
]

class IRPort(BaseModel):
    name: str
    type: PortType
    optional: bool = False

class IRNodeV2(BaseModel):
    id: str
    kind: str
    inputs: dict[str, str] = Field(default_factory=dict)   # port -> node_id
    params: dict = Field(default_factory=dict)
    start_frame: int = 0
    duration_frames: int = 0
    timebase: Timebase | None = None
    alpha_mode: Literal["straight", "premultiplied", "opaque"] = "opaque"
    color_space: Literal["srgb", "rec709"] = "srgb"
    backend_hint: str = ""

class RenderPlanV2(BaseModel):
    schema_version: str = "2.0"
    project_revision: int
    width: int
    height: int
    timebase: Timebase
    nodes: list[IRNodeV2]
    outputs: list[str]
    diagnostics: list[dict] = Field(default_factory=list)
```

Node kind tối thiểu cho UC1–UC3:

| Kind | Input | Output | Backend |
|---|---|---|---|
| `media_decode` | asset ref | video_frame | ffmpeg |
| `image_decode` | asset ref | video_frame | ffmpeg/Pillow |
| `code_scene` | props hash, module ref | video_frame | browser |
| `code_overlay` | props hash, module ref | video_frame (alpha) | browser |
| `transform2d` | video_frame | video_frame | ffmpeg |
| `color_correct` | video_frame | video_frame | ffmpeg |
| `blend` | base, over | video_frame | ffmpeg |
| `composite` | layers | video_frame | ffmpeg |
| `audio_decode` | asset ref | audio_samples | ffmpeg |
| `audio_mix` | audio_samples[] | audio_samples | ffmpeg/numpy |
| `encode` | video_frame | file | ffmpeg |
| `mux` | video + audio | file | ffmpeg |

Type checking là bắt buộc trước khi plan được đưa vào queue. Node thiếu input,
sai type, cycle → `SCHEMA`/`PORT_MISMATCH`, không chạy executor.

Chuyển đổi:

- `compile_project()` hiện tại giữ nguyên cho test v1.
- Thêm `compile_project_v2()`; `render_preview/export` chọn v2 khi project có
  `vcm` hoặc khi `settings.render_ir = "v2"`.
- Khi v2 ổn định qua UC2–UC3, có thể chuyển mặc định; v1 giữ ít nhất một release.

## 37. Compiler passes và file map

| Pass | File đề xuất | Test |
|---|---|---|
| Package discovery | `codevideo/registry.py` | `test_codevideo_registry.py` |
| Schema/semantic | `codevideo/manifest.py` | `test_vcm_manifest.py` |
| Dependency/lock | `codevideo/build.py` | `test_vcm_lock.py` |
| Web build | `codevideo/build.py` | `test_vcm_build.py` (skip nếu no node) |
| Contract | `codevideo/runtime.py` | `test_vcm_contract.py` |
| Media discovery | `compiler/media_resolver.py` | `test_media_resolver.py` |
| Normalize/lower | `compiler/timeline_frontend.py`, `codevideo/story.py` | `test_compile_vcm_plan.py` |
| RenderIR | `compiler/render_ir.py` | `test_render_ir_v2.py` |
| Optimize | `compiler/passes/optimize.py` | `test_ir_optimize.py` |
| Backend select | `compiler/backend_selector.py` | `test_backend_select.py` |
| Cache key | `compiler/passes/cache_keys.py` | `test_cache_keys.py` |
| Plan | `compiler/planner.py` | `test_plan_jobs.py` |

Không đưa logic mới vào `render/compiler.py` nếu có thể tách module; file hiện tại
đã 362 dòng và đang làm quá nhiều việc.

## 38. Browser executor và job integration

- `browser_executor.py` chạy như **child process** do job worker khởi tạo. Một
  Chromium cho một job; không pool toàn cục.
- Giao thức frame: request/response qua stdin/stdout JSON hoặc thư mục temp có
  tên theo job; ảnh RGBA trả qua file/pipe, không qua base64 trong log.
- Warm-up: mở page, `preload`, đóng băng clock; mỗi frame `seek` + settle + capture.
- Timeout mặc định: preload 60s, mỗi frame 10s (cấu hình theo profile); quá hạn →
  kill process tree, job `failed`, partial output bị xóa hoặc đánh dấu.
- Cancel: job worker gửi tín hiệu; executor kill Chromium; không để zombie.
- Crash: restart tối đa 1 lần cho cùng segment; nếu lặp → fail với log đã redact.
- Memory: giới hạn số frame in-flight (2–4), kích thước canvas, texture; vượt →
  `OUT_OF_BUDGET`.
- Khi thiếu Playwright/Chromium: `NEEDS_EXTRA` kèm hướng dẫn cài, không fallback
  sang render sai.

`job_get` thêm:

```json
{
  "job_id": "...",
  "status": "running",
  "stage": "code_overlay:frames_30_150",
  "plan_id": "plan_abc123",
  "cache": {"hit": 5, "miss": 2},
  "diagnostics": [
    {"code": "FONT_MISSING", "severity": "warn", "node_id": "code_specs",
     "message": "Font 'Be Vietnam Pro' not found; fallback used.",
     "fix_hint": "Bundle the font or choose an installed family."}
  ]
}
```

## 39. VideoSlot matte và compositing

P0 (không cần browser cho phần matte):

1. Layout adapter đọc `x,y,w,h,radius,fit,shadow` từ `VideoSlotIR`.
2. Sinh matte ở resolution output bằng Pillow: vẽ rounded rect với supersampling
   4×, downsample LANCZOS; lưu PNG 8-bit alpha.
3. FFmpeg: decode raw → `scale`/`crop` theo `fit` → `format=rgba` →
   `alphamerge` với matte → `overlay` tại `(x,y)`.
4. Shadow: blur alpha (gblur) thành layer dưới, composite trước video.
5. QA: kiểm tra 4 góc, cạnh antialias, không viền đen/trắng.

P1: keyframed slot → matte theo frame hoặc transform matte đã render; không scale
matte bằng nearest.

P2: perspective/occlusion/CSS blend → cần backend khác; compiler trả
`UNSUPPORTED_BACKEND` nếu layout yêu cầu.

Lưu ý alpha: browser xuất **straight** RGBA; compositor chuyển sang working
premultiplied nếu cần; khi giao FFmpeg `overlay`, dùng straight RGBA8 và test bằng
golden alpha. Không trộn lẫn hai convention trong cùng graph.

## 40. Audio, TTS và sync

- `voices/script.json`:

```json
{
  "lang": "vi-VN",
  "segments": [
    {"id": "s1", "scene": "intro", "text": "Xin chào", "voice": "local:piper-vi",
     "pace": 1.0, "emotion": "neutral"}
  ]
}
```

- Adapter interface: `synthesize(segment, out_path) -> {wav, duration_samples,
  license_manifest}`; backend lỗi → `PROVIDER_ERROR` đã redact.
- Local Piper/ONNX là optional extra; model do người dùng cung cấp, không tải ngầm.
- Cloud TTS: key trong Settings; package không chứa key; test provider mock.
- Sau khi có WAV: đo duration, cập nhật scene duration **qua timeline patch** (không
  sửa file timeline trực tiếp), rồi align caption.
- Sync: audio schedule theo sample; video frame theo timebase; kiểm tra drift cuối
  phim. VFR raw + speed curve + transition overlap là bộ test bắt buộc.
- Ducking/loudness dùng `audio_duck`/`audio_loudness` hiện có; không viết mixer thứ hai.

## 41. Cache, artifact, GC

```text
<workspace>/cache/
  vcm-build/<bundle_hash>/            # bundle, lock, manifest chuẩn hóa
  render/<node_hash>/<segment>/       # frame/segment, metadata.json
  media-proxy/<asset_hash>/           # proxy preview
```

- Mỗi artifact có `meta.json`: key inputs, version, created_at, size, refcount.
- GC chỉ xóa mục refcount=0 và quá LRU threshold; không xóa source, không xóa export.
- `render_compile` trả cache report; `render_export` ghi report cạnh output.
- Cache key không chứa absolute path; path trong metadata là relative.
- Đổi `VCMBundleKey` → invalidate scene frame; đổi `SceneFrameKey` → invalidate
  composite; đổi `OutputSegmentKey` → chỉ segment.
- Test: sửa text → overlay miss, raw hit; đổi màu raw → overlay hit, composite miss;
  đổi alpha policy → tất cả miss.

## 42. Trust, install, signature

Luồng cài gói:

1. `codevideo action="validate"` trên thư mục/file; trả hash, manifest summary,
   license, capability, diagnostics.
2. Nếu chưa trust: `trust_request` tạo pending record (hash, nguồn, license).
3. Settings GUI hiển thị hash + signer (nếu có) + quyền yêu cầu; người dùng bấm
   Trust. Agent không thể tự duyệt.
4. Trust record: `{package_id, hash, level, signer?, created_at}` trong config
   (0600). Hash đổi → trust invalid.
5. `register` gắn role vào project registry; chỉ role đã validate.
6. `add_vcm_clip` kiểm tra trust lần nữa tại thời điểm patch.

Chữ ký:

- Detached Ed25519 trên `manifest.json` + `bundle.lock.json`; public key trong
  trust store.
- Không có PKI/CRL trong v1.1; không claim "verified publisher" khi chỉ có hash.
- Gói không chữ ký vẫn dùng được nếu người dùng trust hash, với cảnh báo rõ.

## 43. Dependency và packaging

Đề xuất extras:

```toml
[project.optional-dependencies]
codevideo-build = ["esbuild"]        # placeholder; thực tế có thể là binary pinned
codevideo-render = ["playwright>=1.50"]
```

Nhưng Python package `esbuild` không đủ; build cần Node + esbuild binary. Quyết định
đề xuất:

- **Build**: dùng Node LTS + esbuild/Tailwind CLI cài sẵn trong môi trường dev hoặc
  toolchain VIDCraft đóng gói riêng, version pin + hash. Không tải lúc render.
- **Render**: Playwright Python + Chromium pinned; cài qua `playwright install
  chromium` trong bước setup có chủ đích, không tự động.
- `uv sync` mặc định vẫn không kéo browser/node. Thiếu → tool trả `NEEDS_EXTRA`.
- CI: job mặc định `pytest -m "not browser and not build"`; job riêng có image pin
  cho browser/build.
- Windows: kiểm tra path dài, font system, sandbox; chưa có helper sandbox →
  third-party bị chặn, gói bundled/local vẫn chạy với cảnh báo.
- Không bundle Chromium vào wheel; không bundle Node; không tải weights.

## 44. QA, golden test, CI

Test bắt buộc (tên đề xuất):

| Test | Nội dung | Browser? |
|---|---|---|
| `test_vcm_manifest.py` | schema, role, port, migration, span | Không |
| `test_vcm_package.py` | zip-slip, bomb, symlink, path, size | Không |
| `test_vcm_lock.py` | dependency hash, offline | Không |
| `test_timeline_vcm_ops.py` | add/set props/binding, dry-run, conflict, idempotency | Không |
| `test_timeline_migration_3_1.py` | 3.0 → 3.1 round-trip | Không |
| `test_render_ir_v2.py` | type check, cycle, port mismatch | Không |
| `test_compile_vcm_plan.py` | raw+overlay+audio → plan, cache key | Không |
| `test_video_slot_matte.py` | Pillow matte, corner alpha, fit/cover | Không |
| `test_alpha_composite.py` | FFmpeg overlay alpha, no fringe | Không (ffmpeg) |
| `test_codevideo_tools.py` | tool schema, trust refusal, no secret | Không |
| `test_browser_determinism.py` | 70,5,70; clock/RNG; fonts | Có |
| `test_browser_hybrid_golden.py` | 20s raw + title, sync | Có |
| `test_cache_vcm.py` | text change → overlay only | Có/Không tùy |
| `test_timing_matrix.py` | 24/25/30/29.97/60, VFR | Không |

Fixture: PNG/WAV/MP4 nhỏ tự sinh, < 2 MB, không network. Golden browser chạy trong
CI image pin; kết quả lưu hash + report, không commit frame lớn.

QA gate bổ sung:

- `VCM_SCHEMA_INVALID` (block), `VCM_UNTRUSTED` (block), `VCM_HASH_MISMATCH` (block).
- `PORT_MISMATCH` (block), `MISSING_BINDING` (block nếu required), `FONT_MISSING`
  (warn/block theo `title`), `NONDETERMINISTIC_ANIMATION` (warn + sequential_only).
- `ALPHA_FRINGE` (warn nếu biên có pixel lệch), `SYNC_DRIFT` (warn/fail theo ms).
- `CAPTION_SOURCE_OVERLAP` (warn), `OUT_OF_BUDGET` (block).

## 45. Error code → envelope hiện có

Repo dùng `err(code, message, message_vi, location, details, suggestions)`. Map:

| Code | Severity | Khi nào | Gợi ý |
|---|---|---|---|
| `VCM_SCHEMA_INVALID` | block | manifest/schema sai | sửa file/span |
| `VCM_UNTRUSTED` | block | chưa trust hash | `trust_request` |
| `VCM_HASH_MISMATCH` | block | hash không khớp build | build lại |
| `PORT_MISMATCH` | block | nối sai type | xem port |
| `MISSING_BINDING` | block | thiếu binding required | bind asset |
| `MISSING_ASSET` | block | asset không tồn tại/offline | relink |
| `UNSUPPORTED_BACKEND` | block | thiếu capability | fallback/khác profile |
| `TRANSITION_HANDLE_TOO_SHORT` | block | handle < overlap | giảm overlap |
| `VFR_MAPPING_AMBIGUOUS` | block | không map được PTS | chọn CFR/proxy |
| `ALPHA_FORMAT_UNSUPPORTED` | block | backend không alpha | đổi backend |
| `FONT_MISSING` | warn/block | thiếu font/glyph | bundle font |
| `NONDETERMINISTIC_ANIMATION` | warn | out-of-order khác | sequential_only |
| `TIMEBASE_MISMATCH` | block | fps khác không convert được | đổi fps |
| `OUT_OF_BUDGET` | block | RAM/VRAM/thời gian | giảm profile |
| `NEEDS_EXTRA` | block | thiếu Playwright/Node | cài extra |

Mỗi lỗi có `location` (`module_id`, `clip_id`, `node_id`, `source_file`) và
`suggestions` dạng action, không phải prose dài.

## 46. Roadmap PR chi tiết

Thứ tự đề xuất, mỗi PR một concern:

1. **docs+models**: tài liệu này; `VcmRef`, `SCHEMA_VERSION="3.1"`; migration;
   test round-trip. Chưa có hành vi mới.
2. **package**: `codevideo/manifest.py`, `package.py`; đọc/validate/ghi `.vcm`;
   zip safety; fixture. Tool `codevideo` action `validate/describe` (read-only).
3. **timeline ops**: `add_vcm_clip`, `set_vcm_props`, `set_vcm_binding`,
   `set_vcm_module`; transaction tests; chưa render.
4. **IR v2**: model + type check + lowering cho VCM (không browser); `render_compile`
   trả plan/diagnostics/cache report; test plan.
5. **browser executor**: optional extra; child process; determinism shims; frame
   capture; test out-of-order; chưa composite final.
6. **hybrid composite**: FFmpeg RGBA overlay; alpha/color policy; golden 20s;
   `render_preview/export` dùng v2.
7. **video slot**: Pillow matte + ffmpeg alphamerge; layout adapter; golden.
8. **multi-scene + audio**: story lowering; TTS adapter optional; caption sync;
   golden 60–90s.
9. **cache**: keys, GC, dry-run; test invalidation.
10. **3D**: Three.js adapter; asset budget; golden.
11. **frame-input FX**: gated, benchmark, registry; chỉ khi có nhu cầu thật.

Mỗi PR phải xanh `uv run pytest -q` (trừ browser được đánh dấu) và
`uv run ruff check src tests`.

## 47. Rủi ro và kill criteria

| Rủi ro | Dấu hiệu | Kill/fallback |
|---|---|---|
| Determinism không đạt | 70,5,70 khác nhau | đánh dấu sequential_only, bỏ random-access cache |
| Browser quá nặng | RAM/VRAM vượt budget 1080p | giới hạn resolution/length, báo `OUT_OF_BUDGET` |
| Sandbox không có trên Windows | không tạo được AppContainer | chặn third-party trên Windows, chỉ L0/L1 |
| Alpha fringe | viền trắng/đen ở text | kiểm tra lại straight/premult; fallback Pillow composite |
| VFR mapping sai | drift frame cuối | ép CFR/proxy, báo `VFR_MAPPING_AMBIGUOUS` |
| Cache sai | reuse sau đổi color/alpha | thêm policy vào key, xóa cache theo version |
| Playwright packaging | wheel/quá lớn | giữ optional extra, không bundle |
| 3D không khớp sáng | overlay "dán" | giới hạn ở product turn, không claim scene-aware |
| Tool sprawl | thêm tool cho từng việc | giữ 2 tool + typed ops, review hàng quý |

## 48. Quyết định cần chốt (open)

Các câu này cần người dùng trả lời trước khi code vượt UC1:

1. **Browser extra**: chấp nhận optional extra Playwright/Chromium (~150–300 MB)
   hay chỉ hỗ trợ khi người dùng tự cài? Đề xuất: optional, không auto-install.
2. **OS ưu tiên**: Windows-first (repo hiện target Windows) hay Linux CI-first?
   Đề xuất: Linux CI cho test, Windows cho acceptance thủ công trước khi tuyên bố.
3. **Chữ ký gói**: v1.1 chỉ hash + trust prompt, hay cần Ed25519 ngay? Đề xuất:
   hash + trust trước, chữ ký khi có kênh phân phối thật.
4. **TTS**: local-only (Piper/ONNX) hay cho phép cloud provider? Đề xuất: local
   mặc định, cloud là extra có key trong Settings.
5. **Schema bump**: lên 3.1 ngay ở PR 1 hay chờ UC2? Đề xuất: lên ngay, vì migration
   rẻ và test được.
6. **JS workspace**: giữ `web/` riêng hay chuyển hẳn sang monorepo `packages/`?
   Đề xuất: giữ `web/`, không phá Python packaging.
7. **Ngôn ngữ tài liệu**: tiếp tục song ngữ Việt + identifier Anh như tài liệu này?
   Đề xuất: giữ; `message` API vẫn tiếng Anh.
8. **Effect role**: có mở `role: effect` cho package bên thứ ba ở UC6 không, hay chỉ
   nội bộ đến hết UC7? Đề xuất: chỉ nội bộ đến khi có sandbox + benchmark.

## 49. Glossary

- **VCM**: VIDCraft Composition Module, gói ZIP executable composition.
- **Entrypoint**: hàm/role cụ thể trong package (`scene`, `overlay`, ...).
- **RenderIR**: DAG trung gian có type, backend-neutral.
- **RenderPlan**: lịch job/segment cụ thể từ IR.
- **VideoSlot**: placeholder trong layout HTML cho raw video do host composite.
- **Straight alpha**: RGB chưa nhân alpha; **premultiplied**: RGB đã nhân alpha.
- **VFR**: variable frame rate; mapping theo PTS, không theo frame index.
- **Trust level**: L0 bundled, L1 local, L2 third-party trusted, L3 untrusted.
- **Sequential-only**: package không tái lập được khi render out-of-order.

## 50. Tóm tắt quyết định

1. Build code lúc authoring, không build video; bundle phải seek được.
2. Một timeline, một typed RenderIR; raw và procedural đều là clip hạng nhất.
3. Không ép raw vào browser; composite raw + HTML bằng FFmpeg/GPU, video slot
   compile thành lệnh compositor.
4. Phân biệt overlay nhanh và effect/transition pixel-input; loại sau là P2, không
   thể "giả" bằng cách khai báo role.
5. Clock, color/alpha contract, cache dependency là correctness, không phải polish.
6. Ra demo hybrid nhỏ end-to-end trước khi mở rộng hệ effect.
7. Mọi tuyên bố phải có test; không có test thì ghi `proposed`.

---

# Phụ lục A — Trạng thái triển khai trên nhánh hiện tại

Cập nhật 2026-12-01. Đây là phần duy nhất của tài liệu mô tả code đã có; các mục
§0–§50 vẫn là đặc tả proposal trừ khi được nêu ở đây.

| Hạng mục | Trạng thái | File chính | Test |
|---|---|---|---|
| Schema 3.1, `VcmRef`, migration 3.0→3.1 | Đã có | `domain/models.py` | `test_timeline_migration_3_1.py` |
| Typed ops `add_vcm_clip`, `set_vcm_props`, `set_vcm_binding`, `set_vcm_module` | Đã có | `domain/operations.py`, `timeline/transaction.py` | `test_timeline_vcm_ops.py` |
| Preflight VCM: trust/browser/bindings/feature gate; nested sequence vẫn bị chặn | Đã có | `render/qa.py` | `test_timeline_vcm_ops.py`, `test_hybrid_vcm_render.py` |
| `.vcm` manifest 1.1.0-draft + migration 1.0 | Đã có | `codevideo/manifest.py` | `test_vcm_manifest.py` |
| ZIP safety, giới hạn, build deterministic, kiểm tra file tham chiếu | Đã có | `codevideo/package.py` | `test_vcm_package.py` |
| `codevideo` tool: `validate`, `describe`, `library`, `build`, trust request/status, preview (chọn entrypoint) | Đã có | `app/codevideo.py`, `mcp/server.py` | `test_codevideo_service.py`, `test_codevideo_tool.py`, `test_codevideo_preview.py` |
| `RenderIR v2`: model, port contract, type-check, toposort | Đã có | `render/ir_v2.py` | `test_render_ir_v2.py` |
| `color_source` + `concat` cho timeline tuần tự | Đã có | `render/ir_v2.py` | `test_render_ir_v2.py` |
| Lowering phẳng + `render_compile` dry-run | Đã có (partial) | `render/lowering.py`, `mcp/server.py` | `test_render_compile.py` |
| Range slicing `[start,end)`, plan time range-relative, trailing black | Đã có | `render/lowering.py` | `test_render_compile.py` |
| VideoSlot FFmpeg compositor primitive (`compose_slot`) | Đã có (standalone) | `render/ffmpeg_backend.py` | `test_slot_composite.py` |
| Cache key builders + plan fingerprint/report | Đã có (pure) | `render/cache_keys.py` | `test_cache_keys.py` |
| Content-addressed cache store + LRU GC | Đã có | `render/cache_store.py` | `test_cache_store.py` |
| Segment planner + per-segment dependency-closure keys | Đã có | `render/planner.py` | `test_planner.py` |
| `codevideo build` cho package plain HTML/JS/CSS + `bundle.lock.json` | Đã có (copy-build) | `codevideo/build.py` | `test_codevideo_build.py` |
| `codevideo library` cache summary theo source-tree hash | Đã có | `app/codevideo.py` | `test_codevideo_service.py` |
| Trust hash-only: request qua MCP, approve qua CLI, gate `timeline_patch` | Đã có | `codevideo/trust.py`, `cli.py`, `mcp/server.py` | `test_codevideo_trust.py` |
| Playwright managed-Chromium executor: seek frame, shim clock/RNG, block network, RGBA | Đã có | `render/browser_executor.py` | `test_browser_executor.py` |
| `codevideo preview`: một frame thật từ package đã trust | Đã có | `app/codevideo.py`, `mcp/server.py` | `test_codevideo_preview.py` |
| `project_health` kiểm tra module VCM thiếu/hash mismatch/module lỗi | Đã có | `app/maintain.py` | `test_project_health_vcm.py` |
| VideoSlot geometry + alpha matte | Đã có (chưa nối compositor) | `render/videoslot.py` | `test_videoslot.py` |
| Capability probe build/render/sandbox | Đã có | `codevideo/runtime.py` | `test_codevideo_runtime.py` |
| Ghép package → timeline → preflight → plan | Đã có | — | `test_vcm_integration.py` |
| H1 hybrid overlay: trusted VCM → QTRLE alpha → FFmpeg composite | Đã có | `render/codevideo_render.py`, `ffmpeg_backend.py` | `test_hybrid_vcm_render.py` |
| VCM Build Compiler (Node/esbuild/Tailwind) | Chưa | — | — |
| H2 VideoSlot compositor / raw inside HTML frame | Chưa (mới có `compose_slot`) | `render/ffmpeg_backend.py` | `test_slot_composite.py` |
| Disk cache lookup + segment job planner nối executor | Chưa (store/planner đã có) | `render/cache_store.py`, `planner.py` | `test_cache_store.py`, `test_planner.py` |
| TTS/voice adapter, caption sync | Chưa | — | — |
| Trust signature/GUI, OS sandbox runtime wrapping | Chưa (hash-only + CLI) | `codevideo/trust.py` | `test_codevideo_trust.py` |
| 3D adapter, frame-input shader (UC6–UC7) | Chưa | — | — |

Giới hạn đã biết của phần đã có:

- `add_vcm_clip` lưu `src_in`/`duration_frames` bằng **project frame**; lúc render
  `prepare_codevideo_project` map sang local frame bằng `floor((src_in+i) *
  comp_fps/project_fps)` và chặn `VCM_FRAME_RANGE` nếu vượt `canvas.duration_frames`.
  Nhờ vậy split/trim đổi cửa sổ module đúng như clip thường. `set_vcm_module`
  vẫn chưa revalidate canvas/fps khi đổi entrypoint.
- `set_vcm_binding` chưa kiểm tra port tồn tại/type và asset tồn tại; H1 chặn mọi
  binding/video slot trước khi chạy browser nên chưa thể bind sai mà render.
- `codevideo` đã có `build/trust_request/trust_status/preview`; `create`,
  `register` và chữ ký/GUI trust vẫn chưa mở. Build vẫn là copy-build, không
  transpile/bundle TS/JSX/Tailwind.
- `codevideo library` validate source dir bằng cách build tạm một `.vcm`; đây là
  kiểm tra read-only nhưng có chi phí I/O. Module lỗi được báo inline.
- Preflight cho phép VCM clip phẳng khi hash đã trust và managed Chromium sẵn
  sàng; chặn untrusted, bindings/video slot, nested sequence, browser thiếu và
  các thuộc tính overlay chưa được H1 áp (speed, speed curve, effect, tracked
  mask, fade in/out). Đây là gate thật, không phải placeholder.
- H1 đã chạy end-to-end: `render_preview`/`render_export` tự gọi
  `prepare_codevideo_project` trong job worker, pre-render VCM clip đã trust
  thành QTRLE alpha, thay bằng overlay asset và composite lên raw V1. Overlay
  full-canvas mặc định đặt 1:1 tại (0,0); `transform` x/y/scale/flip và motion
  x/y/scale/opacity được áp; scale là tỉ lệ của canvas module (không phải hộp
  PiP 480px); x/y mặc định (0,0) kể cả khi chỉ có motion một trục. Các thuộc
  tính chưa an toàn với alpha (speed, EQ/grade motion, effect, mask, fade,
  rotation/axis scale, blend khác normal) bị preflight chặn. Package được copy-và-hash vào cache trước khi
  extract, nên đổi file giữa inspect và extract bị `VCM_UNTRUSTED`. Cache nằm ở
  `<workspace>/cache/render/vcm/<key>/`.
- `RenderIR v2` chưa có node nào phát `frame_sequence`; `composite.layers` và
  `mux.video` đang dùng widening/ordering đã ghi trong docstring. `concat` là
  nối tuần tự theo thời gian, không phải crossfade.
- Lowering hiện chỉ lấy **video track đầu tiên**; bỏ qua track video phụ với
  cảnh báo. Effects, masks, motion, speed khác 1, transform, speed curve,
  transition, text/caption, adjustment track và nested sequence đều trả
  `UNSUPPORTED_FEATURE`; VCM trả `VCM_RENDER_NOT_IMPLEMENTED`. Overlay chỉ được
  coi là executable khi phủ trọn plan; overlay lệch cửa sổ trả
  `OVERLAY_WINDOW_NOT_LOWERED` (block) vì chưa có node slice để giữ base ngoài
  cửa sổ.
- Range `[start,end)` đã cắt thật; plan time là **range-relative** (plan frame 0 =
  project frame `start`), `src_in` tiến theo mép trái bị cắt, và base được pad
  bằng `color_source` đen nếu range kết thúc trong gap. Range không hợp lệ là
  `SCHEMA`, không fallback im lặng. Project duration 0 không compile được với
  range mặc định (cần clip trước).
- Audio gain envelope (`motion`), speed curve, audio effects, project ducking và
  loudness hiện bị chặn ở lowering; track audio muted được bỏ qua.
- `render_compile` đọc `CacheStore` ở chế độ read-only và báo segment
  hit/miss; vì chưa có executor ghi segment, lần chạy đầu vẫn miss toàn bộ.
  Đây là báo cáo trung thực, không phải cache hit giả.
- `cache_store` đã có atomic put/get/LRU GC; chưa có executor/job planner nối
  vào. `segment_key` chỉ hash node trong segment + dependency closure, nên sửa
  một đoạn không invalidate toàn phim.
- `codevideo build` là **copy-build**: không transpile/bundle/minify, chỉ đóng
  gói plain HTML/JS/CSS và tạo `bundle.lock.json`. Source có TS/TSX/JSX,
  Tailwind/Vite/PostCSS config hoặc `package.json` build script trả
  `NEEDS_EXTRA`; `npm`/`npx`/`esbuild` không được chạy. Gói tạo ra vẫn chưa
  được trust/sign.
- `project_health` gọi `codevideo library` để đối chiếu module, nên source
  module lớn có thể làm health chậm hơn; đây là kiểm tra read-only, không sửa
  gì. Module lỗi được báo `VCM_MODULE_INVALID`; nếu không đọc được thư mục
  module, health trả warning `VCM_HEALTH_UNAVAILABLE` thay vì crash.
- `codevideo library` cache summary theo `source_tree_hash` trong
  `<workspace>/cache/vcm-inspect`; sửa file là miss, cache lỗi chỉ mất
  optimization. Cache này chưa có GC riêng và key chưa gồm version của
  build/package writer, nên đổi pipeline build phải xóa cache thủ công.
- Cache alpha movie `<workspace>/cache/render/vcm/<key>/` cũng chưa có GC/LRU
  riêng: `CacheStore.gc` chỉ quét layout fanout hex của nó. Đổi
  `RENDERER_VERSION` hoặc xóa thư mục là cách dọn hiện tại; đừng coi đây là
  cache có quota.
- Trust hiện là **hash-only**, chưa có chữ ký/PKI; `signer` chỉ là nhãn.
  Agent chỉ được `trust_request`/`trust_status`; approve phải qua CLI
  `vidcraft codevideo trust <hash>` (GUI prompt chưa làm). `timeline_patch`
  chặn `add_vcm_clip`/`set_vcm_module` nếu hash chưa được approve. Trust file
  mặc định `~/.config/vidcraft/codevideo_trust.json` (hoặc
  `VIDCRAFT_TRUST_FILE`), atomic write + 0600 trên POSIX.
- Browser executor chỉ dùng **Playwright managed Chromium**; không fallback
  Chromium hệ thống. Cài bằng `uv sync --extra codevideo-render` +
  `playwright install chromium`. `codevideo preview` render **một frame**,
  không phải video export; yêu cầu hash đã trust. Timers (`setTimeout`/
  `setInterval`) và CSS animation chưa được virtualize; WebGL/font có thể lệch
  theo driver/OS. Chromium sandbox đang bật; OS sandbox helper (bwrap/nsjail/
  sandbox-exec) mới là hardening, chưa wrap tiến trình Chromium.
- `codevideo preview` chạy đồng bộ trong MCP call (một frame); chưa đưa vào job
  queue. Video dài/preview nhiều frame vẫn cần planner/executor job sau.
- `VideoSlot` sinh matte/crop math và `compose_slot()` composite được base +
  slot source + matte PNG bằng một argv ffmpeg cố định (ảnh/video, cover/contain,
  audio base optional). Primitive này **chưa** được nối vào `render_project`,
  typed ops hay timeline; nó là UC3 groundwork, không phải tính năng export đầy
  đủ. Với `contain`, vùng pad là đen đục (alphamerge lấy alpha từ matte), không
  trong suốt. LANCZOS có thể tạo ringing rất nhỏ ngoài cạnh cứng (đã ghi trong
  test).
- `codevideo.runtime` đọc `browsers.json` + cache của Playwright để tìm managed
  Chromium, không chạy driver/browser. Host `chromium`/`chrome` bị bỏ qua. Trên
  máy này `render.configured = true` (Playwright 1.65.2 + Chromium 1255 +
  bwrap); `build.configured = false` vì thiếu `esbuild`.
- `create`, `register` chưa mở; `validate/describe/library/build/trust_request/
  trust_status/preview` đã có.
- Trust hash-only, chưa có GUI prompt; approve qua CLI. `codevideo preview`
  chạy một frame đồng bộ, chưa qua job queue.

Chạy kiểm tra gần nhất (2026-12-01): **682 passed, 3 skipped** (685 collected);
`uv run ruff check src tests` sạch; wheel build chứa các module mới.

```bash
uv run pytest -q
uv run ruff check src tests
```
