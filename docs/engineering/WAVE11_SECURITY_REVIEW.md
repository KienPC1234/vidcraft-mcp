# Wave 11 · Security review

| Ranh giới | Kết quả |
|---|---|
| VCM build | Chẩn đoán có tên file nguồn tương đối, số dòng/cột khi compiler cung cấp và mã lỗi đã định trước. Không chuyển tiếp stdout/stderr. Phát hiện trước đích `dist/` đụng nhau theo tên portable. |
| Browser | Error envelope có stage, entry package-relative và frame. Chuỗi lỗi của composition, log Chromium và đường dẫn tuyệt đối từ Playwright không đi vào envelope. Nếu bộ chặn WebSocket không cài được, runtime từ chối trước khi điều hướng và đóng browser. |
| Environment của Chromium | Launcher chỉ truyền biến host đã cho phép cho đường dẫn chương trình, thư mục tạm, font, locale và bootstrap hệ điều hành. Fixture kiểm tra proxy, credential giả và `NODE_OPTIONS` không đi vào Chromium. Playwright driver vẫn có ranh giới riêng. |
| VCM source handoff | Snapshot chỉ nhận tệp thường, tên portable và định dạng nguồn được phép. Build giữ SHA của toàn gói. Browser nhận bản giải nén đã lược source. Restore ghi vào thư mục mới qua CLI và giữ cổng phê duyệt riêng cho mỗi hash. |
| Cache | Version runtime tham gia key direct frame, V1 reference, intermediate và sidecar delivery/storyboard cho timeline có VCM, kể cả sequence con. Chạy qua cổng trust trước khi dùng direct preview cache. |
| Speech | Binary ngoài gói được phân giải cục bộ, argv cố định, timeout và payload trên stdin. Adapter chỉ truyền các biến Windows cần thiết, loại stderr khỏi lỗi, kiểm tra WAV và publish nguyên tử. Request chỉ nhận preset, chưa có voice reference. |
| License | Giữ nguyên chính sách provenance và chặn commercial export hiện có. TTS model license không thay cho quyền đối với kịch bản hoặc giọng. |

Trong review độc lập, agent authoring phát hiện seed mất bit khi qua JS và hai
đường cache stale. Agent preview phát hiện sai sample clock khi manifest
FPS khác timeline. Review speech phát hiện các trường hợp Unicode và
trace từ điển. Các bản sửa có test hồi quy trên Linux.

Gate security còn PARTIALLY_VERIFIED. Host Linux từ chối khởi động Chromium
khi đặt `VIDCRAFT_CHROMIUM_SANDBOX=1` với lỗi “No usable sandbox”. Browser
helper Linux, giới hạn CPU/RAM cứng, Windows AppContainer/job isolation
và macOS cần bằng chứng riêng. Tất cả fixture Chromium Wave 11 dùng code
kiểm thử do repo kiểm soát. Việc launcher báo tìm thấy bubblewrap không xác
minh browser đã chạy qua helper. Không có chế độ bỏ qua trust mới.
