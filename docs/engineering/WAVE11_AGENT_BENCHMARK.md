# Wave 11 · Benchmark

| Ca | Bằng chứng hiện có | Thiếu |
|---|---|---|
| A, dựng truyền thống | Chạy ca chỉnh sửa 30 giây qua MCP stdio với nguồn được pin. Có MP4, SRT, ảnh trước/sau, provenance và ZIP | Chọn shot theo brief độc lập, kiểm tra đồng bộ âm thanh và người dựng chấm |
| B, motion graphics | Fixture HTML seek tại nhiều frame và kiểm tra pixel sau export | Brief độc lập và đánh giá độ mượt |
| C, giáo dục VI/EN | WAV và số đo CLI cho mẫu có span và lexicon | Video dài, word alignment, phiên bản timeline và đánh giá phát âm |
| D, hybrid VFX | Fixture hai overlay browser và fixture Product Orbit có MP4 | Footage thật, tracking, matte và kiểm tra tất cả lớp trong cùng output |
| E, revision | Ca A sửa tiêu đề từ revision 2 lên 3. Frame bị sửa đổi pixel, frame ngoài phạm vi giữ SHA và cache hit | Revision độc lập cho khẩu hình, phát âm, tracking và 3D, tiếp theo là đánh giá mù |

Ca A đầu tiên hoàn thành với 45 lệnh MCP gồm 26 lần poll theo interval,
133,312 giây toàn workflow và 0 job render thất bại. Preview dùng V1 reference
cho ca này. Frame ngoài vùng sửa đã lấy từ cache trong 32,56 ms. FFprobe
xác nhận 900 frame H.264 1920×1080 / 30 fps, YUV 4:2:0, và AAC 48 kHz.
Video và audio dài 30,000 giây. QA không chặn. ZIP có SHA nguồn đúng,
các revision và output. Ca này dùng clip phim hoạt hình làm nguồn dựng.
Chưa có số token, peak RAM toàn workflow hoặc đánh giá chất lượng sáng tạo.

Nguồn phim *Big Buck Bunny*, © 2008 Blender Foundation, CC BY 3.0.
Ca chạy tạo trích đoạn, thêm tiêu đề và mã hóa lại. Trường creator từ
Internet Archive trống trong provenance tự sinh; thông tin tác giả được
đối chiếu với trang gốc. [Nguồn cấp file](https://archive.org/details/BigBuckBunny_328)
[Credit gốc](https://peach.blender.org/about/)

```bash
uv run python bench/wave11_mcp_edit.py --out /tmp/wave11-edit --provider internet_archive --asset BigBuckBunny_328 --source-sha256 3aaecd80a8fa3cbe6df8e79364af0412b7da6fa423d14c8c6bd332b32d7626b7 --start-frame 1440
```

Trace, hai PNG, MP4, báo cáo và ZIP lần chạy đầu nằm ở
`/tmp/vidcraft-wave11-edit-run2`. Runner kiểm SHA-256 sau khi adapter tải
và xác minh asset; khác SHA sẽ dừng trước khi sửa timeline.
Hai lần tải lại có pin gặp timeout tại Internet Archive. Sau khi sửa clock
audio, replay dùng đúng asset đã ghi trong workspace, xuất lại và kiểm QA
thành công. MP4 cập nhật có đường dẫn trong `replay-report.json`; ZIP
`editable-verified.zip` đã kiểm CRC. Replay có trace riêng.

Đo lại benchmark preview ở 1920×1080 canvas, 30 fps, bốn clip tự tạo,
444 frame sau crossfade, chất lượng standard. Linux x86-64, 56 CPU logic,
Python 3.14.6, FFmpeg 8.0.1. Cold P50/P95 178,16/609,39 ms (10 frame),
warm 3,16/3,27 ms (10/10 cache hit), scrub 114,23/171,68 ms. Peak RSS
924,1 MB theo runner hiện có. Số liệu một lần chạy trên fixture V2, chưa có
đối chứng cùng thời điểm hoặc benchmark agent A–E đầy đủ.

```bash
uv run python bench/bench_wave9_preview.py --width 1920 --height 1080 --work /tmp/wave11-preview --out /tmp/wave11-preview.json
```

Báo cáo JSON đã chạy nằm ở `/tmp/vidcraft-wave11-preview-bench.json`.
Fixture và câu lệnh parity ở [báo cáo render](WAVE11_RENDER_PARITY.md).
