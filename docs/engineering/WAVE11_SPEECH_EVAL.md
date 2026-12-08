# Wave 11 · Speech

`vidcraft speech synthesize REQUEST.json OUTPUT.wav --backend espeak-ng`
chạy eSpeak NG từ PATH cục bộ. Yêu cầu gồm `voice_id`, `rate` và `spans`
với `text` cùng tag BCP-47. Lexicon tùy chọn chứa mục phê duyệt, ID, phiên
bản, ngôn ngữ và phạm vi preset. API giữ nguyên văn bản phụ đề. Backend
nhận SSML do adapter tạo từ văn bản đã escape. File WAV PCM được kiểm tra
trước khi xuất bản nguyên tử. CLI chỉ in tag ngôn ngữ và metadata đầu ra.
Không cần tải model cho đường chạy này.

| Backend | Trạng thái | Ngôn ngữ và giấy phép theo nguồn |
|---|---|---|
| eSpeak NG 1.52.0 | Đã chạy Linux, preset so sánh | `vi`, `vi-VN`, `en`, `en-US`, `en-GB`; GPL-3.0-or-later, binary ngoài gói. [Nguồn](https://github.com/espeak-ng/espeak-ng) |
| VieNeu v3 Turbo | Có weights trong cache; SDK và inference chưa xác minh | Tài liệu model công bố VI/EN, Apache-2.0 và tùy chọn ONNX CPU. [Model card](https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo) |
| MOSS-TTS v1.5 | Chưa đo | Tài liệu công bố EN/VI và Apache-2.0 cho bản này. [Nguồn](https://github.com/OpenMOSS/MOSS-TTS) |
| Qwen3-TTS | Chưa đo | Tài liệu công bố EN trong tập ngôn ngữ hiện có, chưa liệt kê VI. [Nguồn](https://github.com/QwenLM/Qwen3-TTS) |
| Chatterbox Multilingual | Chưa đo | Danh sách ngôn ngữ của bản mở có EN, chưa liệt kê VI. [Nguồn](https://github.com/resemble-ai/chatterbox) |
| Piper | Chưa đo | Engine GPL và giọng `vi_VN/vais1000`; kiểm tra model card cho từng giọng. [Engine](https://github.com/OHF-Voice/piper1-gpl) [Model card](https://huggingface.co/rhasspy/piper-voices/blob/main/vi/vi_VN/vais1000/medium/MODEL_CARD) |

| Mẫu | Số sample / giây | Median CLI |
|---|---:|---:|
| VI với span EN | 92.355 / 4,188435 | 322,3 ms |
| Baseline một span VI | 85.399 / 3,872971 | 343,7 ms |
| Sửa một cụm | 97.046 / 4,401179 | 353,2 ms |
| Có lexicon | 98.901 / 4,485306 | 358,4 ms |

Linux x86-64, Xeon Gold 5120T, PCM 16-bit mono 22.050 Hz. Ba lần CLI cho mỗi
mẫu có cùng SHA-256; FFprobe xác nhận stream. Trace phoneme của span EN khác
baseline. Chưa có đánh giá mù về phát âm, độ rõ hoặc độ nhất quán giọng.
WAV, JSON đầu vào và báo cáo ở `/tmp/vidcraft-wave11-speech-evidence`.

Chỉ có preset. Voice reference, cloning, model thiết kế giọng, cache TTS,
cancel/resume và thời gian theo từ chưa triển khai. Chưa có workflow
narration tự cập nhật caption hoặc scene theo độ dài mới.

## STT trên mẫu tổng hợp

Faster Whisper 1.2.1, CTranslate2 4.9.2, CPU INT8 và weights có sẵn.
Mỗi cột là một câu do eSpeak tạo. WER chia theo từ cách trắng. CER bỏ
dấu câu và khoảng trắng, giữ dấu tiếng Việt.

| Model | Việt WER / CER | Anh WER / CER | Việt–Anh WER / CER | RSS đỉnh |
|---|---:|---:|---:|---:|
| Tiny | 42,9% / 28,9% | 0% / 0% | 521,4% / 253,3% | 313 MiB |
| Small | 100% / 326,7% | 0% / 0% | 71,4% / 46,7% | 938 MiB |

Lỗi chèn chuỗi lặp làm tỷ lệ vượt 100%. Tiny gán tag VI đúng cho mẫu Việt,
Small phát hiện nhầm Latin. Mẫu gộp có một tag cấp transcript và bộ giải mã
phát hiện ngôn ngữ đầu vào đơn lẻ; không suy ra độ chính xác của từng span.
Đo trên ba câu tổng hợp không đại diện cho tiếng người, và không có nhãn
word timing để đo sai số. JSON mục tiêu, dự đoán, timing và RTF từng mẫu ở
`/tmp/vidcraft-wave11-speech-evidence/stt-{tiny,small}.json`.
