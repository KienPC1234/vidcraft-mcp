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

## Đọc một đoạn nguồn qua MCP

Job `transcript_transcribe` nhận `source_range` half-open với mili giây
nguyên. Khoảng tối đa 60 giây. Cues và word timing trả theo đồng hồ nguồn;
`attached=false` giữ nguyên transcript đã gắn. FFmpeg fixture đã kiểm tra
phần im lặng trước luồng audio có độ trễ.

Faster Whisper Small chạy CPU int8 qua MCP stdio với đoạn 1.500–6.800 ms
của một MKV chứa mẫu Việt–Anh tổng hợp. Job hoàn thành trong 8,40 giây,
có cue 1.500–5.800 ms và 11 từ định thời. Phần lớn tiếng Việt bị nhận nhầm
thành tiếng Anh. Kết quả chưa đánh giá độ chính xác của word alignment.
Trace và báo cáo lưu ở `/tmp/wave11-range-stdio`.

## Đối chứng MMS trên CPU

MMS tiếng Việt chạy từ checkpoint cục bộ
`b58928d033932a49aa8e3d6cf11625b25fe928d2`. Hai tiến trình với cùng seed
tạo WAV giống hệt nhau. Mẫu 4,64 giây, mono PCM 16 kHz, mất 1,13–1,49
giây suy luận, 690 MiB peak RSS và khoảng 9,55 giây import/nạp model.
Đây là đối chứng phi thương mại một ngôn ngữ. VieNeu v3 Turbo vẫn cần SDK
và dữ liệu G2P/giọng preset để chạy lại. [Model card MMS](https://huggingface.co/facebook/mms-tts-vie/tree/b58928d033932a49aa8e3d6cf11625b25fe928d2)

WAV, báo cáo và lệnh tái lập lưu ở `/tmp/vidcraft-wave11-neural-evidence`.

## W11-23/24 · VieNeu neural CPU

Backend opt-in `vieneu-turbo` dùng CPU ONNX, SDK `vieneu==3.8.3`,
`sea-g2p==0.10.0`, ONNX Runtime 1.31.0 trong lượt đo Linux. CLI giữ eSpeak cho
lựa chọn tự động. SDK và weights cài tách riêng do operator quản lý,
cấu hình bằng `VIDCRAFT_VIENEU_PYTHON` và `VIDCRAFT_VIENEU_HUB_CACHE`.
Model và codec dùng snapshot pin và kiểm SHA file. Không cần mạng trong
lượt chạy. [Model card Apache-2.0](https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo)

| PCM 16-bit mono 48 kHz | Độ dài | Wall CLI |
|---|---:|---:|
| Việt | 3,36 s | 11,067 s |
| Anh | 3,44 s | 10,447 s |
| Việt–Anh | 3,60 s | 9,920 s |
| Việt–Anh lặp lại, SHA giống nhau | 3,60 s | 9,921 s |
| Sửa cụm | 4,00 s | 9,531 s |
| Lexicon đã duyệt | 4,00 s | 9,386 s |

Peak RSS từng lượt khoảng 1,16–1,20 GiB và gồm import/model load. Dùng cùng
preset từ SDK cho các mẫu. Dấu hiệu G2P có phân biệt các cụm tiếng Anh.
Chưa nghe đánh giá mù, đo GPU/Windows, hoặc có word alignment đáng tin.
Registry ghi chất lượng experimental và từ chối custom reference.
Kết quả, lệnh tái lập, WAV và mẫu profile ở `/tmp/vidcraft-wave11-vieneu-evidence`.

`vidcraft speech synthesize SCRIPT.json OUT.wav --profile PROFILE.json`
nhận profile preset cục bộ có `schema_version=1`, ID, revision, backend,
model, model_version, voice_id, locales và sample_rate. Tùy chọn rate và
lexicon. Metadata chứa SHA cấu hình chuẩn hóa để nhận biết hai nội dung
dùng cùng ID/revision. Gói đầu ra chỉ xuất bản khi voice/model khớp.
Hai thư mục đầu ra đã dùng chung profile; đổi lexicon đổi WAV và giữ text.
Chưa lưu profile trong MCP project hay nhận quyền đối với mẫu giọng.

## W11-26 · STT chunked với resume

`transcript_transcribe` có cờ opt-in `chunked: true` cho nguồn đầy đủ,
Faster Whisper CPU int8 và model local xác thực. Các lõi dài 56 giây có
context 2 giây mỗi phía. Bản lưu chunk gần seam có thể yêu cầu review.
Checkpoint gắn SHA nguồn, artifact model và options thực tế. Transcript
chỉ gắn khi hoàn thành tất cả chunk và vẫn dùng `footage_search` để đọc trang.

Linux chạy 117 giây audio tổng hợp với Tiny qua FFmpeg thật. Hủy sau
chunk đầu, resume dùng 1/3 chunk, tiến trình MCP mới dùng 3/3 chunk trong
0,734 s. Lần pytest opt-in thực tế đạt 7,21 s và 420.848 KiB RSS. Sau khi
giữ riêng các cửa sổ VAD, bốn cue theo clock nguồn là 2,630–5,090;
54,770–57,130; 72,640–75,120; 112,610–115,090 giây. WER 20% (4/20),
CER 8,33% (12/144) trên mẫu EN tổng hợp. Cue start sớm hơn offset chèn
230–390 ms. Chưa kiểm word timing hoặc forced alignment, tiếng người
có nhãn, accent hỗn hợp và nguồn một giờ.

Hủy là cooperative giữa các lần decode. Ca review độc lập chạy riêng
CPU Tiny, chứng minh khôi phục và không tự tạo timing từ. Bằng chứng gồm
MCP trace, WAV, request, project và runner tái lập ở
`/tmp/vidcraft-wave11-stt-chunk-evidence-release`.

Kiểm PCM bằng sample tuyệt đối trên các mẫu neural VI, EN, mixed và lexicon:
RMS từ −20,76 đến −19,63 dBFS, peak từ −3,81 đến −2,49 dBFS, 0 sample chạm
ngưỡng full-scale. Đây là số đo định dạng/mức âm thanh, phát âm và độ tự
nhiên vẫn cần review nghe.

## Job synthesis và revision narration

`speech_synthesize` nhận request trực tiếp hoặc script cùng voice profile.
`job_get` trả WAV đã xác minh và metadata. Ingest bản WAV được chọn qua
`asset_ingest`. Không ghi nội dung lời thoại hoặc reading vào journal job.
Hủy được xử lý ở ranh giới worker. Inference đang chạy có thể tiếp tục tới
khi trả về hoặc timeout. Lỗi commit journal dọn artifact và trạng thái
không trả completed. Hard crash có thể để lại WAV hoàn chỉnh chưa được
journal công bố.

`director(action="narration_plan")` đối chiếu PCM copy-ingested theo SHA,
tính duration từ sample count và timebase, rồi trả đề xuất typed patch
trong slot cảnh. Thay lời cập nhật cùng ID audio/caption và giữ các clip
bên cạnh. Ở fixture 30000/1001 fps, hai MP4 có 160 frame, H.264 và AAC 48 kHz.
Onset đo lệch khoảng 4,47–4,49 ms và tín hiệu của clip bên cạnh có tương
quan trên 0,9999. Timing caption là timing đoạn từ PCM, word timing null.
