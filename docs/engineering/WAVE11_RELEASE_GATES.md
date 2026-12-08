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

| Gate | Mức | Bằng chứng còn thiếu |
|---|---|---|
| 1 Programmable video | PARTIALLY_VERIFIED | Test build/seek/props/export chạy thật. Cần agent ngoài tác giả sửa source, duyệt hash mới và giao MP4 cùng source. |
| 2 Hybrid compositing | PARTIALLY_VERIFIED | Có hai VCM overlay và ca GLB riêng. Thiếu footage thật, HTML, matte và 3D trong một output. |
| 3 Iterative preview | PARTIALLY_VERIFIED | Props invalidation và cache vùng độc lập đã kiểm tra; draft/source revision chưa có. |
| 4 Multilingual speech | PARTIALLY_VERIFIED | WAV thật VI/EN và lexicon. Thiếu giọng sản xuất và đánh giá người nghe. |
| 5 Voice profiles | NOT_IMPLEMENTED | Chỉ có preset, chưa có hồ sơ người dùng hoặc voice reference. |
| 6 Speech/timeline | NOT_IMPLEMENTED | Chưa có tự động hóa cập nhật phụ thuộc scene và caption khi đổi lời. |
| 7 Agent production | PARTIALLY_VERIFIED | MCP stdio đã dựng, sửa và export một trích đoạn 30 giây. Cần ca sáng tác VCM và narration hoàn chỉnh. |
| 8 Security | PARTIALLY_VERIFIED | Cần browser isolation thật và kiểm tra Windows trên patch mới. |
| 9 Render reliability | PARTIALLY_VERIFIED | Linux đã chạy 630 giây ở 1080p, mở lại ZIP, preview đồng thời, hủy và xuất lại. Cần mật độ lớp cao, hủy khi mux và Windows. |
| 10 Benchmark | PARTIALLY_VERIFIED | Có latency preview và WAV; cần các ca A–E trên brief thật với đánh giá độc lập. |

Ưu tiên handoff source có version và workflow phê duyệt, browser isolation
Linux/Windows và parity trên vùng VCM có xfade/matte. Đo giọng neural VI/EN
với người nghe và thêm STT theo range cùng forced alignment trước khi kiểm
tra tích hợp narration/Director và hoàn thành bốn demo.
