# Wave 11 · Release gates

**NOT_READY**. Gate Windows và Linux của baseline đã được kiểm tra độc lập
qua GitHub Actions. Các commit Wave 11 chỉ có bằng chứng Linux cục bộ.
macOS vẫn NOT_VERIFIED. [CI baseline](https://github.com/KienPC1234/vidcraft-mcp/actions/runs/47976633528)

## Kiểm tra checkpoint

- Frozen sync, lock, Ruff, mypy, build sdist/wheel, clean-wheel smoke và
  doctor đều đạt trên Linux.
- Bốn shard Linux đạt 1.519 test, skip 5. Sau khi bổ sung trường hợp MP4
  chỉ có audio, cả ba ca hồi quy clock đều đạt. Kết quả chưa gộp lại thành
  một số full-suite mới. Các skip do font hệ thống, Dear PyGui, test chậm
  opt-in, hợp đồng Windows và fixture sandbox cần quyền root.
- Managed Chromium, esbuild, Tailwind, GLB, FFmpeg export và MCP stdio
  đều đã chạy trên Linux. Native Chromium sandbox được yêu cầu và host
  từ chối khởi động. Profile và reload Windows trên nhánh này chưa chạy.

## Kiểm tra sau checkpoint

- Bốn shard Linux đạt 1.532 test, skip 5 trước bản sửa gap cuối cùng.
  Sau bản sửa, 46 test render, cache và bàn giao đã đạt, gồm gap tại
  30 và 30000/1001 fps. Nhóm Chromium, WebGL và preview đạt 33 test.
- Lock, sync frozen, Ruff, mypy, doctor, build và cài wheel cô lập đạt.
  Windows và macOS chưa chạy trên nhánh này.

| Gate | Mức | Bằng chứng còn thiếu |
|---|---|---|
| 1 Programmable video | PARTIALLY_VERIFIED | Fixture TSX đã qua bàn giao, sửa nguồn, duyệt hash mới, preview, export và revert. Cần ca độc lập trên footage thật. |
| 2 Hybrid compositing | PARTIALLY_VERIFIED | Có hai VCM overlay và ca GLB riêng. Thiếu footage thật, HTML, matte và 3D trong một output. |
| 3 Iterative preview | PARTIALLY_VERIFIED | Props invalidation và cache vùng độc lập đã kiểm tra. Draft TSX cục bộ lưu revision, giữ hash và dùng preview đã duyệt. |
| 4 Multilingual speech | PARTIALLY_VERIFIED | VieNeu CPU tạo WAV VI/EN và câu trộn, qua CLI và MCP. Chờ người nghe, Windows, và kiểm chất lượng trên tập giọng nói đa dạng. |
| 5 Voice profiles | PARTIALLY_VERIFIED | Profile preset do người dùng lưu, pin backend/model/voice và có digest. Voice reference và cloning còn ngoài phạm vi hỗ trợ. |
| 6 Speech/timeline | PARTIALLY_VERIFIED | Tính slot theo PCM thực, thay lời và caption qua typed patch, giữ clip bên cạnh. Cần word alignment và cue animation theo lời. |
| 7 Agent production | PARTIALLY_VERIFIED | MCP stdio xuất motion graphics 45 giây và phim giáo dục neural 60 giây với revision. Ca footage và VFX toàn bộ vẫn mở. |
| 8 Security | PARTIALLY_VERIFIED | Linux standalone VCM có namespace đã kiểm tra. Cần Windows, đường delivery và budget tổng tiến trình. |
| 9 Render reliability | PARTIALLY_VERIFIED | Linux đã chạy 630 giây ở 1080p, mở lại ZIP, preview đồng thời, hủy và xuất lại. Cần mật độ lớp cao, hủy khi mux và Windows. |
| 10 Benchmark | PARTIALLY_VERIFIED | Có latency preview và WAV; cần các ca A–E trên brief thật với đánh giá độc lập. |

## Completion checkpoint

**NOT_READY.** Đã tích hợp cục bộ W11-19 đến W11-28 theo từng thay đổi có
kiểm thử và review. Demo motion 45 giây và phim giáo dục Việt–Anh 60 giây
đã qua MCP, strict postflight và ZIP có nguồn chỉnh sửa. Demo giáo dục
dùng timing mức đoạn. Benchmark có số đo chức năng theo từng fixture,
chưa so sánh công cụ hoặc có hội đồng review chất lượng hình và tiếng.

Các gate Linux delivery isolation, Windows integration, giới hạn tổng
của cây tiến trình, hybrid 3D có matte và word alignment vẫn cần bằng
chứng. Demo A và D còn thiếu workflow đầy đủ. Bản ghi Linux của các thay
đổi mới tách biệt với [CI baseline](https://github.com/KienPC1234/vidcraft-mcp/actions/runs/48026205712).

### Kiểm tra cục bộ cuối

Mã đã kiểm tra tại `c13505319cd4f2e27479ffadbc6e493ff92e91c6`.
Bốn shard Linux Python 3.14.6 đạt 1.585 pass, 7 skip, 0 fail. Shard 3
bị ngắt (exit 143) ở lần đầu rồi đạt 361 pass khi chạy lại cùng SHA.
Python 3.11 đạt 211 test core/Director/narration/job. Lượt tùy chọn
riêng đạt 16 test VieNeu/job và 7 test Whisper chunk, gồm hai model chạy thật.
Các nhóm này có phần trùng bộ mặc định.

Ruff, mypy, lock, frozen sync, doctor, sdist và wheel đạt. Wheel đã cài vào
môi trường cô lập, kiểm package resources và import MCP contracts qua bản
cài Python 3.11. Kết quả không bao gồm Windows hoặc macOS của SHA mới.
