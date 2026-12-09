# Wave 11 · Render parity

| Ca | Kết quả Linux |
|---|---|
| Hai VCM overlay, composition 60 fps trên timeline 30 fps | Chromium thật và MP4 V1 so tại frame 1, 2, 5, 6. Mỗi kênh RGB trong hai vùng kiểm tra có sai số tối đa 18 khi so với màu mong đợi, cho phép chuyển đổi YUV 4:2:0. Frame 2 vào lớp trên, frame 6 ra khỏi lớp đó. Sửa props làm đổi cache riêng tại vùng ảnh hưởng. |
| Biên frame ở 30 và 30000/1001 | MP4 FFmpeg 34 frame. Chỉ số frame nguyên đặt đúng biên đầu và cuối của lớp VCM trên timeline không có xfade. Thiếu đối chiếu mới cho đường xfade. |
| Browser frame context | Seek 300, 5, 300 tại 30000/1001, cung cấp FPS dạng phân số, kích thước, seed và thời gian hiển thị. Seed truyền cho JS bằng 32 bit chính xác kể cả đầu vào vượt 2^53. |
| Product Orbit v3 | GLB fixture với tịnh tiến và scale keyframe. Vùng alpha xác nhận đổi vị trí/kích thước. Preview standalone ghép với nền và MP4 khớp ở frame 0 và 6, sai số trung bình mỗi kênh dưới 8 toàn ảnh và dưới 12 ở vùng gần opaque. |
| Hồi quy | Product Orbit GLB, Director, VFR và hybrid export chạy FFmpeg thật. Parity cho 3D chồng 2D có matte, caption, video slot động và transition trong cùng một direct path vẫn cần fixture. |

V2 direct dùng tối đa hai lớp VCM đơn giản, theo thứ tự track và clip của
delivery. Browser xử lý từng lớp, sau đó compositor preview ghép alpha.
Khi từ chối, V1 reference được dùng nếu caller bật fallback. V1 vẫn xuất MP4.
Hủy giữa hai lớp không publish ảnh dở.

Fixture hai lớp 640×360 có cold 889–1.774 ms với hai lớp đồng thời ở
1.607–1.774 ms trong lần đo. Hai warm hit ở revision đầu đạt 3,07–3,32 ms;
một warm hit qua revision khác đạt 68,52 ms. Chạy trực tiếp có cả chi phí
khởi động Chromium, và số đo này không đủ để suy ra P95.

```bash
uv run pytest -o addopts= -o junit_family=xunit1 -q tests/test_wave5_hybrid_export.py tests/test_browser_executor.py tests/test_model_3d.py tests/test_vfr_e2e.py
```

Bằng chứng giữ ở `/tmp/wave11-final-targets` (hai lớp, trước/sau props),
`/tmp/vidcraft-wave11-media-evidence` (GLB, Director và VFR) và
`/tmp/wave11-final-targets.xml` (thời gian từng frame của test hai lớp).
Bằng chứng Product Orbit v3 nằm ở `/tmp/vidcraft-wave11-orbit-parity2`.

## Ca xuất dài và A/V

Mở lại ZIP của ca MCP 30 giây trong workspace mới, sửa timeline qua dry-run
và commit lên 18.900 frame, preview V2 khi export chạy, rồi hủy ở bước
segment. Job hủy không công bố artifact. Lần xuất đầu sau hủy phát hiện
FFmpeg graph dùng lại đầu ra của `atempo` khi hai clip dùng cùng nguồn.
Nhánh audio hiện dùng các output `asplit` riêng trước trim và tempo.

So tín hiệu đầu ra với nguồn phát hiện lỗi thứ hai. Audio trên track trực
tiếp đã dùng nhầm FPS dự án để đọc footage 24 fps. Compiler nay truyền stamp
khi FPS đã lưu khớp probe video. WAV/MP3 và clip không có stamp được xác
thực vẫn dùng clock dự án. Export audio-only qua MCP nhận cùng manifest.
Hồi quy chạy file MP4 24 fps và WAV đạt dãy 440/880/440 Hz dự kiến.

Lần chạy lại sau khi mở lại revision 4 tạo H.264 1920×1080/30 fps và AAC
48 kHz dài 630,000 giây. FFprobe đếm được 18.900 frame. Job dùng lại segment
và hoàn thành trong 110,19 giây. `/usr/bin/time` ghi max RSS 1.156.944 KiB
cho lượt replay. Bốn cửa sổ audio 2 giây ở 5, 305, 318 và 620 giây có tương
quan 0,885–0,999 với nguồn và lệch 0,5–3,75 ms.

QA không chặn delivery, nhưng ghi hai đoạn đen cùng xuất phát từ
299,083–300,458 giây của nguồn. Phân tích audio toàn file vượt ngưỡng 600
giây của QA. Đã kiểm tra bốn cửa sổ nêu trên; hủy ở bước mux, clipping trên
toàn file và stress với các lớp VCM chưa kiểm chứng.

Trace, báo cáo và MP4 ở `/tmp/vidcraft-wave11-long-evidence`. Script
tái lập lượt chạy tại `/tmp/vidcraft-wave11-long.py`; chạy lại bước xuất
trên project đã có dùng `--resume`.

## Hồi quy frame V1 sau checkpoint

Ca bàn giao dự án TSX phát hiện lịch 8 frame xuất ra 9 frame. Sau khi
giới hạn đầu ra cùng timebase theo số frame, FFprobe đếm đúng 8 frame,
192×192, 0,266667 giây. Một ca độc lập dùng hai đoạn màu và khoảng trống
ở giữa từng xuất 8/9/7 frame. Sau khi gap được cắt theo số frame nguyên,
kết quả là 8/8/8 ở cả 30 và 30000/1001 fps. Hai ca này kiểm tra nhịp V1
và bảo toàn điểm cắt qua gap.

## W11-21/22 · Crossfade gốc với VCM và caption

Fixture `tests/test_wave11_render_parity.py` dùng hai nguồn CFR có audio,
source trims, crossfade 8 frame, overlay RGBA, caption và timeline 30 hoặc
30000/1001 fps. VCM chạy 60 hoặc 60000/1001 fps. Mỗi MP4 xuất đúng 40 frame,
PTS được kiểm toàn clip. So 17 frame chọn ngoài thứ tự, gồm biên crossfade
và nội đoạn. Sai số trung bình tuyệt đối theo kênh lớn nhất lần lượt
2,307/255 và 2,281/255. Kiểm hai tần số trong overlap và một ở mỗi phía.
AAC cho phép tối đa một packet padding.

FFmpeg lấy PTS nguyên cho overlay sau khi fold và dùng cửa sổ half-open.
Overlay kết thúc đúng biên outgoing vẫn hiện trên phần outgoing có hình.
Cửa sổ bị fold làm rỗng trả `UNSUPPORTED`. Ca crossing còn frame giữ
semantics V1 hiện hành. V2 từ chối tổ hợp này và MCP báo V1 reference rõ ràng.

| Đo trên Linux, một lượt mỗi FPS | 30 | 30000/1001 |
|---|---:|---:|
| Cold V1 reference | 1.010,97 ms | 963,47 ms |
| Median seek mới dùng lại V1 reference | 208,07 ms | 202,72 ms |
| Warm PNG | 20,79 ms | 19,01 ms |

Fixture đã thất bại trước bản sửa ở cả hai FPS. Bộ regression đạt 27 test;
review độc lập kiểm thêm trường hợp hai fold rời nhau với seek/trim studio.
Bằng chứng ở `/tmp/vidcraft-wave11-parity-final`, báo cáo JUnit cùng tên
và `/tmp/vidcraft-render-review-final`. Alpha/luma mattes, VFR và 3D trong
cùng project preview trực tiếp vẫn cần phép đo riêng.
