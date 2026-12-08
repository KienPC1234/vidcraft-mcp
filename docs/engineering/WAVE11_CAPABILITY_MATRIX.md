# Kiểm kê năng lực Wave 11

Baseline `bab48ff7e4d05ab9e5d48fc286fe17f23633d7e3`. Các mục đã kiểm chứng
dựa trên fixture hoặc kiểm thử đã ghi ở các báo cáo Wave 11.

| Câu hỏi kiểm kê | Trạng thái | Bằng chứng và giới hạn |
|---|---|---|
| Tác giả có thể làm gì với VCM? | ALREADY_VERIFIED | Build HTML/CSS/JS, TS/TSX bằng esbuild, Tailwind theo toolchain, SVG/Canvas trong trình duyệt. Scene graph staging hỗ trợ bố cục nhiều cảnh. [Hợp đồng VCM](../../skills/vidcraft-code-video/references/vcm-contract.md) |
| Vai trò và tổ hợp nào chạy được? | PARTIALLY_IMPLEMENTED | Browser raster cho `scene`, `video_source`, `overlay`, `title`, `generator`, `composition`, `audio_visualizer`. `effect` và `transition` dùng frame input và ràng buộc cổng riêng; dynamic neighbor, shared side và nhiều tổ hợp speed/effect bị từ chối. Audio visualizer là vai trò hình ảnh, chưa có cổng tín hiệu audio chuẩn. [Frame FX](../../skills/vidcraft-code-video/references/frame-fx.md) |
| Tổ hợp nào cần V1? | PARTIALLY_IMPLEMENTED | Preview nhanh dùng V2 cho phần được hỗ trợ và tối đa hai lớp VCM đơn giản. Transition, mask, blend, thay đổi transform và các tổ hợp ngoài phạm vi direct path dùng V1 reference nếu được phép. V1 giữ vai trò delivery. [Parity](WAVE11_RENDER_PARITY.md) |
| Có thể sửa module đang dùng? | PARTIALLY_IMPLEMENTED | Sửa nguồn trong thư mục được phép, build, kiểm tra hash, yêu cầu người dùng phê duyệt, patch một revision mới. Chẩn đoán VCM có vị trí nguồn. Còn thiếu draft session, lưu nguồn TS/TSX trong handoff và đổi hash đã duyệt có lịch sử dành riêng cho nguồn. [Build](../../src/vidcraft/codevideo/build.py) |
| Có thể dùng nhiều footage input? | ALREADY_VERIFIED | Host cung cấp nhiều media slot được khai báo, hoặc cặp video frame cho transition. Standalone module preview chỉ có binding GLB và timeline renderer hỗ trợ tập cổng khác. Không có cổng depth, motion track, audio signal và matte tổng quát đã kiểm chứng. [Media slots](../VCM_MEDIA_SLOTS.md) |
| Overlay có mask và motion? | PARTIALLY_IMPLEMENTED | Native overlay có motion và mask; direct VCM từ chối các biến thể chưa có parity. Cần ca delivery VCM chuyên biệt cho matte/luma, chuyển động và 2D/3D chồng lớp. [Render](../../src/vidcraft/render/ffmpeg_backend.py) |
| 3D seek ở frame bất kỳ? | ALREADY_VERIFIED | Product Orbit có GLB tĩnh, keyframe camera/yaw/ánh sáng, tịnh tiến và tỷ lệ, WebGL2 và seek ngoài thứ tự đã chạy. Skeletal animation, morph, video texture và extension phức tạp chưa có bằng chứng. [3D](VIDEO_3D.md) |
| Audio V1 và V2? | PARTIALLY_IMPLEMENTED | V1 chạy mixing, duck, loudnorm và xử lý audio của timeline. V2 slice có gain, duck/loudness trong các tập đã thử; tổ hợp audio với xfade có giới hạn. [Trạng thái](../STATUS.md) |
| Có production TTS? | CONFIRMED_GAP | eSpeak NG là baseline chạy thật trên Linux với các span VI/EN. Cần backend giọng sản xuất, mô hình pin và kiểm thử người nghe. [Speech](WAVE11_SPEECH_EVAL.md) |
| STT có tăng dần theo nguồn? | CONFIRMED_GAP | Job nền, VAD và word timing đã có với Faster Whisper. WAV phân tích vẫn trích theo toàn nguồn trong giới hạn cấu hình. Chưa có index phát triển qua từng chunk, resume, forced alignment hoặc diarization. [STT](../../src/vidcraft/media/stt.py) |
| Director có chỉnh revision? | PARTIALLY_IMPLEMENTED | Director biên dịch Brief/Plan/EDL. Timeline patch chỉnh shot, caption, VCM props và giữ lịch sử. Thiếu revision plan tích hợp QA, speech và render lại vùng phụ thuộc. [Director](WAVE9_DIRECTOR_WORKFLOW.md) |
| Browser đã xác minh ranh giới nào? | NEEDS_VERIFICATION | Có exact-hash trust, kiểm tra đường dẫn, service worker/request guard và fixture browser Linux. Native Chromium sandbox, OS helper wrapper, ngân sách CPU/RAM cứng và Windows AppContainer còn thiếu bằng chứng. [Security](WAVE11_SECURITY_REVIEW.md) |
