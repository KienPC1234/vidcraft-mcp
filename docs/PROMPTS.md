# 20 Copy-Paste Prompts for VidCraft

Every prompt below maps to workflows that exist and run in VidCraft today. Prompts marked **Optional** note any extra packages or local weights required.

> Note: Prompts show what you can send to an MCP-connected AI agent; underlying MCP operations are verified in tests, while individual AI clients interpret natural language slightly differently. See [Simple MCP](SIMPLE_MCP.md) and [MCP Modes](MCP_MODES.md) for using these workflows with the 10-tool Simple Mode surface.

---

## Basic Editing

### 1. Trim a Video

- **English**: *"Open project `my_project`, trim the first 2 seconds and last 1.5 seconds off the first clip on V1, preview a frame, then commit."*
- **Vietnamese**: *"Mở project `my_project`, cắt bỏ 2 giây đầu và 1.5 giây cuối của clip đầu tiên trên track V1, xem trước một frame rồi lưu thay đổi."*
- **Required capabilities**: Core offline (`project_open`, `timeline_get`, `timeline_patch` with `trim`, `preview`).
- **Expected result**: Clip `src_in`/`src_out` and `duration_frames` updated atomically with a frame preview PNG.
- **Optional dependencies**: None.
- **Limitations**: Frame boundaries are integers in the project's rational timebase.

### 2. Merge Multiple Clips

- **English**: *"Import `intro.mp4`, `main.mp4`, and `outro.mp4` into a new `youtube_landscape` project, arrange them back-to-back on V1 with a 0.5-second crossfade between clips, and preview the cut."*
- **Vietnamese**: *"Nhập `intro.mp4`, `main.mp4` và `outro.mp4` vào một project `youtube_landscape` mới, ghép nối tiếp trên V1 kèm chuyển cảnh crossfade 0.5 giây giữa các clip và xem trước."*
- **Required capabilities**: Core offline (`project_create`, `asset_ingest`, `timeline_patch` with `insert_clip` + `set_transition`, `render_storyboard`).
- **Expected result**: Sequential V1 timeline with folded crossfade transitions and a 6-frame contact sheet.
- **Optional dependencies**: None.
- **Limitations**: Video crossfades fold timeline duration; by default audio tracks remain mixed without crossfade. Opt in with `set_transition(..., params={"audio_crossfade": true})` for complementary source-audio fades across the video overlap on the V1 render path (silent v2 preview strips the audio-only params and serves `v2-slice`; v2 export lowering refuses it explicitly).

### 3. Remove Silence

- **English**: *"Scan `speech.wav` for silence gaps below -38 dB lasting at least 0.6 seconds, preview the suggested cuts with `remove_silence` dry-run, and apply if clean."*
- **Vietnamese**: *"Quét các khoảng lặng dưới -38 dB kéo dài ít nhất 0.6 giây trong `speech.wav`, chạy thử `remove_silence` bằng dry-run để xem trước rồi áp dụng."*
- **Required capabilities**: Core offline (`media_scan`, `timeline_patch` with `remove_silence` + `dry_run=true`).
- **Expected result**: Silent ranges removed via ripple cut while preserving non-silent speech clips.
- **Optional dependencies**: None.
- **Limitations**: Threshold-based signal detection; review dry-run impact before committing.

### 4. Add a Title

- **English**: *"Add a bold lower-third title reading 'Episode 01: Getting Started' from 0s to 4s on T1, and render a preview frame at 1.5s."*
- **Vietnamese**: *"Thêm tiêu đề lower-third 'Tập 01: Bắt đầu' từ 0 giây đến 4 giây trên track T1, rồi xuất ảnh preview tại giây 1.5."*
- **Required capabilities**: Core offline (`timeline_patch` with `add_text`, `preview`).
- **Expected result**: Burned-in ASS subtitle clip on `T1` verified via PNG frame preview.
- **Optional dependencies**: FFmpeg compiled with `libass`.
- **Limitations**: Requires at least one configured Unicode font in `VIDCRAFT_FONTS` or an attached `.ttf`/`.otf`.

---

## Captions

### 5. Add Vietnamese Captions

- **English**: *"Import `captions_vi.srt` onto track T1 with `lang='vi'` and style `caption.lower_third`, then verify diacritics on a preview frame."*
- **Vietnamese**: *"Nhập file `captions_vi.srt` vào track T1 với `lang='vi'` và kiểu `caption.lower_third`, sau đó kiểm tra hiển thị dấu tiếng Việt trên ảnh preview."*
- **Required capabilities**: Core offline (`timeline_patch` with `import_srt`, `preview`).
- **Expected result**: Timed UTF-8 Vietnamese captions (`đ ơ ư ă â ê ô`) rendered cleanly inside safe zones.
- **Optional dependencies**: FFmpeg with `libass` + Vietnamese-capable font (`DejaVu Sans`, `Be Vietnam Pro`, `Noto Sans`).
- **Limitations**: Complex fonts not installed system-wide should be attached via `project_maintain(action="font_attach")`.

### 6. Style Captions

- **English**: *"Attach `BeVietnamPro-Bold.ttf` to this project, set the caption font on T1 to `'Be Vietnam Pro'` at size 64, and inspect frame 30."*
- **Vietnamese**: *"Gắn font `BeVietnamPro-Bold.ttf` vào project, đặt font phụ đề trên T1 thành `'Be Vietnam Pro'` cỡ 64 và kiểm tra frame 30."*
- **Required capabilities**: Core offline (`asset_ingest`, `project_maintain` `font_attach`, `timeline_patch` `set_caption_font`, `preview`).
- **Expected result**: Project-bundled font persists across revisions and portable ZIP handoff.
- **Optional dependencies**: `libass`.
- **Limitations**: Two base ASS styles exist today (`caption.punchy_vi` and `caption.lower_third`); full template presets arrive in P04.

### 7. Export SRT

- **English**: *"Run strict QA on the current revision and export the final MP4 together with an external `.srt` subtitle sidecar."*
- **Vietnamese**: *"Chạy kiểm tra QA strict trên revision hiện tại và xuất video MP4 cuối cùng kèm file phụ đề rời `.srt`."*
- **Required capabilities**: Core offline (`qa_inspect`, `render_export(..., subtitles=true)`, `job_get`).
- **Expected result**: Delivered MP4 under `exports/` plus matching `.srt` file in `artifacts.subtitles`.
- **Optional dependencies**: None for `.srt` sidecar; `libass` for burned-in video captions.
- **Limitations**: Video export SRT timings reflect folded transitions automatically.

### 8. Edit Caption Timing

- **English**: *"Shift caption clip `cap_1` on T1 to start at frame 45 with duration 90 frames, preview frame 60, and update the text to 'Updated Title'."*
- **Vietnamese**: *"Dời clip phụ đề `cap_1` trên T1 sang bắt đầu tại frame 45 với thời lượng 90 frame, xem trước frame 60 và sửa nội dung thành 'Tiêu đề mới'."*
- **Required capabilities**: Core offline (`timeline_get`, `timeline_patch` with `move_clip`/`trim`/`replace_clip` or `remove_clip`+`add_text`, `preview`).
- **Expected result**: Caption timing and text updated cleanly with frame-accurate preview confirmation.
- **Optional dependencies**: None.
- **Limitations**: Text replacement on an existing `T1` clip uses `remove_clip` + `add_text` or `replace_clip` depending on op fields.

---

## Audio

### 9. Add Background Music

- **English**: *"Add `music_bed.wav` on track A1 matching the video duration, lower its gain to -10 dB, and add a 1-second fade-in and 1.5-second fade-out."*
- **Vietnamese**: *"Đưa `music_bed.wav` vào track A1 khớp thời lượng video, giảm âm lượng xuống -10 dB và thêm fade-in 1 giây, fade-out 1.5 giây."*
- **Required capabilities**: Core offline (`asset_ingest`, `timeline_patch` with `insert_clip`, `set_gain`, `set_fade`).
- **Expected result**: Balanced audio bed without abrupt start/end pops.
- **Optional dependencies**: None.
- **Limitations**: Uses integer frames (`30` frames = 1s at 30 fps).

### 10. Reduce Music Under Dialogue

- **English**: *"Keep voice narration on A1, put background music on A2, and apply sidechain ducking (`threshold_db=-28`, `ratio=4.0`) so music lowers automatically during speech."*
- **Vietnamese**: *"Giữ lời thoại trên A1, đặt nhạc nền trên A2 và áp dụng sidechain ducking (`threshold_db=-28`, `ratio=4.0`) để nhạc tự nhỏ xuống khi có người nói."*
- **Required capabilities**: Core offline (`add_track`, `insert_clip`, `set_ducking`, `render_preview`).
- **Expected result**: Music drops smoothly under voice segments and recovers during pauses.
- **Optional dependencies**: None.
- **Limitations**: Mixed on a single master bus; verify levels by listening to `render_preview` or `qa_inspect`.

### 11. Enhance Speech When Supported

- **English**: *"Check available audio cleanup backends and apply speech denoising (`set_audio_clean`) to the dialogue clip on A1, then export a quick audio preview."*
- **Vietnamese**: *"Kiểm tra backend lọc nhiễu giọng nói hiện có, áp dụng `set_audio_clean` cho clip thoại trên A1 và xuất preview âm thanh để kiểm tra."*
- **Required capabilities**: Core offline (`rnnoise` via FFmpeg `arnndn` or `spectral` via `afftdn`; `gtcrn` via `--extra audio-ai`).
- **Expected result**: Reduced background noise on speech track while preserving natural cadence.
- **Optional dependencies**: `--extra audio-ai` (`onnxruntime`) for bundled GTCRN ONNX model.
- **Limitations**: V1-only effect (V2 direct preview routes to V1 preview automatically).

---

## Motion

### 12. Add Zoom Animation

- **English**: *"Apply a subtle Ken Burns zoom-in from scale `1.0` to `1.08` across the first image clip on V1 and render a 3-frame check."*
- **Vietnamese**: *"Thêm hiệu ứng zoom nhẹ Ken Burns từ scale `1.0` lên `1.08` cho ảnh đầu tiên trên V1 và kiểm tra qua preview."*
- **Required capabilities**: Core offline (`timeline_patch` with `motion_add`, `render_preview`).
- **Expected result**: Smooth linear zoom across clip frames.
- **Optional dependencies**: None.
- **Limitations**: `motion_add` `scale` zooms still images; on video clips `qa_inspect` warns `MOTION_VIDEO_2D_ONLY` (use `motion.x/y` with fill transform for video pan).

### 13. Add Picture-in-Picture

- **English**: *"Create overlay track V2, place `logo.png` from frame 0 to 120, scale it to 0.25 in the top-right corner with `set_transform`, and preview frame 15."*
- **Vietnamese**: *"Tạo track overlay V2, đặt `logo.png` từ frame 0 đến 120, thu nhỏ tỷ lệ 0.25 ở góc trên phải bằng `set_transform` và xem trước frame 15."*
- **Required capabilities**: Core offline (`add_track`, `insert_clip`, `set_transform`, `preview`).
- **Expected result**: Clean PiP overlay composited over V1 and verified in PNG frame preview.
- **Optional dependencies**: None.
- **Limitations**: Non-normal blend modes route preview to `v1-preview`.

### 14. Add Animated Lower Third

- **English**: *"Add a fade-in/fade-out lower-third caption on T1 using `motion_add` opacity keyframes (`0 -> 1 -> 1 -> 0`) and inspect mid-fade frame."*
- **Vietnamese**: *"Thêm caption lower-third trên T1 có hiệu ứng hiện dần và mờ dần bằng `motion_add` opacity (`0 -> 1 -> 1 -> 0`) và kiểm tra frame giữa hiệu ứng."*
- **Required capabilities**: Core offline (`add_text`, `motion_add`, `preview`).
- **Expected result**: Smooth ASS `\fad` fade-in/out on the caption overlay.
- **Optional dependencies**: FFmpeg with `libass`.
- **Limitations**: ASS text motion supports `x`, `y`, `opacity`, and `scale` keyframes.

---

## Content Creation

### 15. Create a Vertical Video

- **English**: *"Create a `short_vertical` (1080x1920) project, ingest two clips, fit them to fill the vertical frame cleanly, add safe-area captions, and export."*
- **Vietnamese**: *"Tạo project `short_vertical` (1080x1920), nhập hai clip, căn khung dọc vừa màn hình, thêm phụ đề trong vùng an toàn và xuất MP4."*
- **Required capabilities**: Core offline (`project_create`, `asset_ingest`, `timeline_patch` with `set_transform`/`add_text`, `qa_inspect`, `render_export`).
- **Expected result**: Decodable `1080x1920` H.264/AAC MP4 ready for Shorts/Reels/TikTok.
- **Optional dependencies**: `libass` for burned-in captions.
- **Limitations**: Automated subject-tracking reframe (YOLO/flow) requires manual keyframe review until P07.

### 16. Create a Product Introduction

- **English**: *"Use `edit_plan` to compile a 3-shot product intro brief with captions and background music ducking, apply the layout ops first, then add crossfades and export."*
- **Vietnamese**: *"Dùng `edit_plan` biên dịch brief giới thiệu sản phẩm 3 cảnh kèm phụ đề và nhạc nền có ducking, commit layout trước rồi thêm crossfade và xuất video."*
- **Required capabilities**: Core offline (`edit_plan`, `timeline_patch`, `qa_inspect`, `render_export`).
- **Expected result**: Deterministic shot plan + EDL applied cleanly in two transactional patches.
- **Optional dependencies**: None.
- **Limitations**: Brief inputs must reference already-ingested `asset_id`s (or acquire stock via `director`).

### 17. Create an Editable Montage

- **English**: *"Analyze `raw_footage.mp4` for high-sharpness candidate segments (`footage_select`), let me review the storyboard, then assemble the chosen cuts with dip-to-black transitions."*
- **Vietnamese**: *"Phân tích `raw_footage.mp4` để đề xuất các đoạn nét (`footage_select`), hiển thị storyboard cho tôi duyệt rồi ghép các đoạn đã chọn kèm chuyển cảnh dip-to-black."*
- **Required capabilities**: Core offline (`footage_analyze`, `footage_storyboard`, `footage_select`, `timeline_patch`, `render_export`).
- **Expected result**: Classical signal-ranked shot proposals reviewed before committing an editable montage.
- **Optional dependencies**: None (`footage_analyze` and `footage_select` use OpenCV/FFmpeg signals without ML weights).
- **Limitations**: Visual quality signals are technical measurements; semantic scene search requires `--extra vision`.

---

## Review and Delivery

### 18. Review and Correct a Timeline

- **English**: *"Run `director(action='post_edit_qa', strict=true)` with sample frames `[10, 90, 180]`, summarize any blocks or warnings, and propose a dry-run fix."*
- **Vietnamese**: *"Chạy `director(action='post_edit_qa', strict=true)` lấy mẫu tại frame `[10, 90, 180]`, tóm tắt các cảnh báo/lỗi kỹ thuật và đề xuất bản sửa bằng dry-run."*
- **Required capabilities**: Core offline (`director`, `preview`, `qa_inspect`, `timeline_patch`).
- **Expected result**: Structured technical QA findings + sampled frame inspections + dry-run repair diff.
- **Optional dependencies**: None.
- **Limitations**: Creative composition checks are advisory; technical QA blocks missing assets, unverified media, and license violations.

### 19. Revert a Previous Edit

- **English**: *"List all committed revisions on this project and revert cleanly back to revision 2 without touching source assets."*
- **Vietnamese**: *"Liệt kê tất cả các revision đã lưu của project này và khôi phục nguyên trạng về revision 2 mà không làm mất file gốc."*
- **Required capabilities**: Core offline (`timeline_history` with `list` and `revert`).
- **Expected result**: New monotonic revision created with exact timeline and asset edit state from revision 2.
- **Optional dependencies**: None.
- **Limitations**: Legacy snapshots created before asset-history support keep current image edit stacks and report this explicitly.

### 20. Export a Video and Package the Project

- **English**: *"Run strict QA to obtain a `review_token`, export the final 1080p MP4 with SRT captions and provenance credits, and package the entire project into a portable ZIP."*
- **Vietnamese**: *"Chạy QA strict để lấy `review_token`, xuất bản MP4 1080p hoàn chỉnh kèm phụ đề SRT và file credits bản quyền, sau đó đóng gói toàn bộ project thành file ZIP."*
- **Required capabilities**: Core offline (`qa_inspect`, `render_export`, `job_get`, `project_maintain(action='package')`).
- **Expected result**: Verified MP4 + `.srt` + `asset_provenance`/`credits` + portable ZIP containing `.vidcraft/`, `source/`, and checksums.
- **Optional dependencies**: None.
- **Limitations**: Link-mode external assets outside `source/` must be relinked on the receiving machine (`project_maintain(action='relink')`).
