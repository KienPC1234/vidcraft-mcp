# Wave 11 · Task ledger

Base chung `bab48ff7e4d05ab9e5d48fc286fe17f23633d7e3`.
Nhánh tích hợp `feat/wave11-foundations`, worktree
`/tmp/vidcraft-wave11-foundations`. Ba agent làm đồng thời theo ownership
file riêng trong worktree này. Không tạo thêm nhánh con vì thay đổi dùng
chung test/integration và đã phân vùng file từ lúc giao việc.
Slot độc lập thứ tư bị giới hạn bởi runtime. Review chéo giữa các agent và
coordinator. Checkout master ban đầu có thay đổi README của người dùng.
Các checkpoint đều commit cục bộ qua hook, không push hoặc merge.

| ID | Chủ trì / review | Phụ thuộc | Trạng thái, phạm vi, kiểm tra và việc tiếp theo |
|---|---|---|---|
| W11-01 | Coordinator / authoring, preview, speech | HEAD và CI | ALREADY_VERIFIED. Git HEAD/log/branches/worktrees, lock, sync frozen, baseline test, CI core Linux/Windows và bốn shard integration Linux. [Ma trận](WAVE11_CAPABILITY_MATRIX.md) |
| W11-02 | Authoring / coordinator | 01 | PARTIALLY_IMPLEMENTED. `codevideo/worker/compiler.py`, build/MCP fixtures. 35 test kể cả esbuild/Tailwind thật; structured errors và từ chối va chạm dist. Bổ sung giữ nguồn TS/TSX khi handoff. |
| W11-03 | Coordinator / authoring, preview | 02 | PARTIALLY_IMPLEMENTED. Browser executor, renderer versions, cache keys, VCM contract và fixtures. Đã thử seek ngoài thứ tự, rational clock và FPS khác timeline; cần helper và đánh giá composition stateful. |
| W11-04 | Preview / coordinator | 03, 14 | PARTIALLY_IMPLEMENTED. Hai lớp VCM tĩnh theo track order. Cần multi-input matte/luma và motion. |
| W11-05 | Preview / coordinator | 03, 14 | PARTIALLY_IMPLEMENTED. `preview/evaluator.py`, `preview/signature.py`, parity fixture, cancel/cache regressions. Bước sau kiểm tra caption/transition và 3D trong cùng tổ hợp. |
| W11-06 | Coordinator / authoring | 04, 14 | PARTIALLY_IMPLEMENTED. `model_scene.py`, `orbit.js`, test 3D. Tịnh tiến và scale có keyframe, test preview và MP4 thật, giữ v1/v2. Material và video texture đang mở. |
| W11-07 | Authoring / coordinator | 02, 15 | CONFIRMED_GAP. Có exact-hash build/approval và chẩn đoán. Cần draft session có revision và cache nguồn. |
| W11-08 | Speech / authoring, coordinator | 01 | PARTIALLY_IMPLEMENTED. `ai/tts*.py`, registry, CLI và test TTS. eSpeak Linux thực tế; cần model neural và phép đo độc lập. |
| W11-09 | Speech / authoring, coordinator | 08 | PARTIALLY_IMPLEMENTED. Span chủ động, lexicon Unicode có version và audit trace. Cần language-ID, phoneme input, chuẩn hóa số/ngày và QA nghe. |
| W11-10 | Chưa giao | 08, 09 | CONFIRMED_GAP. Preset hoạt động, chưa nhận mẫu giọng. Xác lập authorization và lưu provenance trước khi thêm backend cloning. |
| W11-11 | Speech audit / coordinator | 01 | PARTIALLY_IMPLEMENTED. Đo Faster Whisper Tiny/Small thật trên ba câu thử VI/EN/mixed. Thiếu range, resume, alignment và corpus tiếng người. [Speech](WAVE11_SPEECH_EVAL.md) |
| W11-12 | Chưa giao | 08–11 | CONFIRMED_GAP. Dùng timeline/QA audio hiện có sau khi có word timing tin cậy. |
| W11-13 | Chưa giao | 02, 05, 12 | PARTIALLY_IMPLEMENTED. Director EDL cũ và revision timeline hoạt động; cần revision plan tích hợp. |
| W11-14 | Preview / coordinator | 03 | PARTIALLY_IMPLEMENTED. Fixture màu ở biên và nội đoạn, 60/30 fps, xuất FFmpeg thật. Cần xfade/matte/VFR/3D phối hợp. [Parity](WAVE11_RENDER_PARITY.md) |
| W11-15 | Coordinator / authoring, preview | 01 | PARTIALLY_IMPLEMENTED. Giảm chi tiết lỗi browser, kiểm trust/cache. Cần sandbox native và thử nghiệm Windows. [Security](WAVE11_SECURITY_REVIEW.md) |
| W11-16 | Coordinator / authoring | 14, 15 | PARTIALLY_IMPLEMENTED. 630 giây/1080p qua MCP, mở lại ZIP và hủy/khôi phục. Sửa graph audio dùng chung và clock video qua compiler/backend, cache và audio-only export. [Parity](WAVE11_RENDER_PARITY.md) |
| W11-17 | Coordinator | 05, 12–16 | PARTIALLY_IMPLEMENTED. Runner chỉnh sửa MCP stdio và benchmark preview chạy lặp. Cần brief và số đo A–E có chung môi trường. [Benchmark](WAVE11_AGENT_BENCHMARK.md) |
| W11-18 | Coordinator | 06, 12–17 | CONFIRMED_GAP. Có MP4 fixture và WAV thật. Bốn demo đầy đủ đang mở. [Gate](WAVE11_RELEASE_GATES.md) |

Phụ thuộc được giữ từ code hiện có: frame index của preview là clock đầu
ra, VCM timeline dùng frame local theo FPS manifest, RPC preserve typed
revision và exact-hash approval, speech dùng AI registry hiện hành và gửi
sample duration theo số nguyên. Không thêm renderer, công cụ MCP hay bề
mặt auto-approve.

## Checkpoint tiếp theo

Base `9b4f2e94af2776847f2f9aa62c4845feb68cfae2`. Tích hợp cục bộ trên
`feat/wave11-foundations`. STT được chuẩn bị trong
`/tmp/vidcraft-wave11-stt-range`; thay đổi Chromium được chuẩn bị trong
`/tmp/vidcraft-wave11-browser-env`.

| ID | Chủ trì / review | Phạm vi và bằng chứng |
|---|---|---|
| W11-02/07 | Coordinator / authoring, preview | `codevideo/authoring.py`, build/package, MCP Build và CLI. TSX đã qua build thật, lưu trong gói theo SHA-256, bàn giao qua ZIP, khôi phục, sửa, duyệt hash mới, preview, export và revert. Draft session dùng chung vẫn đang mở. |
| W11-11 | Speech / coordinator | Request `source_range`, FFmpeg, STT job và transcript guards. Faster Whisper Small thật qua MCP stdio trả 11 từ có timing. Cần resume, forced alignment và phép đo có nhãn. |
| W11-08 | Authoring / coordinator | Đối chứng MMS tiếng Việt từ weights cục bộ. Giấy phép phi thương mại và phạm vi một ngôn ngữ; backend chưa đăng ký trong ứng dụng. |
| W11-14 | Coordinator / authoring | Ca TSX 8 frame phát hiện V1 xuất 9 frame. Ca gap phát hiện chín frame đen thay vì tám. Giới hạn phần hình và gap theo số frame nguyên, cache mới gắn với timebase. |
| W11-15 | Preview / coordinator | Kiểm thử environment của tiến trình Chromium. Native OS sandbox, driver isolation, giới hạn cứng và Windows vẫn cần bằng chứng. |

## Wave 11 completion

Base local và remote `c0997294eae903db2e8bf51ff44e5198914c964d`.
Master sạch. Run [48026205712](https://github.com/KienPC1234/vidcraft-mcp/actions/runs/48026205712)
hoàn thành 6/6 ở lần hai, gồm Linux và Windows core, bốn shard Linux
integration. Baseline Linux 1.534 pass, 4 skip. Lock, frozen sync, Ruff,
mypy, build và doctor đạt. Nhánh tích hợp cục bộ `feat/wave11-completion`
ở `/tmp/vidcraft-wave11-completion`. Các nhánh độc lập dùng SHA gốc, trừ voice profiles nối tiếp checkpoint
VieNeu, narration nối tiếp Director, và TTS jobs nối tiếp nhánh tích hợp.

| ID | Phân loại trước thay đổi | Nhánh / chủ trì | Phạm vi, phụ thuộc và bằng chứng |
|---|---|---|---|
| W11-19 | PARTIALLY_IMPLEMENTED | `feat/wave11-completion`, coordinator | Chromium launcher Linux, Code Video preview và ảnh MCP. Giữ trust chính xác theo hash; phần giới hạn vẫn mở trong [Security](WAVE11_SECURITY_REVIEW.md). Reviewer drafts. |
| W11-20 | CONFIRMED_GAP | `feat/wave11-drafts`, drafts | Draft service, CLI và hooks chính sách build. Preview cần build đã duyệt theo W11-19; [lệnh và evidence](WAVE11_CAPABILITY_MATRIX.md). |
| W11-21 | CONFIRMED_BUG | `feat/wave11-render-evidence`, render_evidence | Backend FFmpeg và cache v1. Sai cửa sổ VCM khi fold crossfade; thêm typed refusal cho cửa sổ bị mất hết. Reviewer drafts, có reproduction độc lập. |
| W11-22 | PARTIALLY_IMPLEMENTED | Cùng nhánh với W11-21 | Fixture V1 30/30000÷1001 với caption, alpha, trims, transition và âm thanh, 27 regression tests. [Parity](WAVE11_RENDER_PARITY.md) |
| W11-23 | CONFIRMED_GAP | `feat/wave11-speech-completion`, speech_completion | VieNeu CPU ONNX trong registry với môi trường và weights do operator quản lý. Nhánh tiếp theo `feat/wave11-tts-jobs` nối API vào worker hiện có. Review chéo render_evidence và speech_completion kiểm WAV, hủy và lỗi ghi journal. Chờ nghe đánh giá. |
| W11-24 | CONFIRMED_GAP | `feat/wave11-voice-profiles`, speech_completion | Voice preset JSON cục bộ có identity/digest; lexicon không sửa lời phụ đề. Reviewer render_evidence. Voice reference còn thiếu quyền và kiểm chứng. |
| W11-25 | CONFIRMED_GAP | `feat/wave11-narration-slots`, drafts | app/narration.py và typed Director plan. PCM pin hash, ceil frame, thay WAV/caption trong slot và giữ clip khác. Reviewer speech_completion. Timing từ/cue vẫn mở. |
| W11-26 | PARTIALLY_IMPLEMENTED | `feat/wave11-stt-chunks`, speech_completion | Thêm resume, kiểm artifact model, VAD và seam flags. Reviewer render_evidence. Cần kiểm phẩm tiếng người, xem [Speech](WAVE11_SPEECH_EVAL.md). |
| W11-27 | CONFIRMED_GAP | `feat/wave11-director-qa`, coordinator | Action `revision_plan`, QA nền và patch dry-run. Reviewer drafts. Thẩm định phát âm, hoạt họa và bản dựng sau thay đổi cần bằng chứng riêng. |
| W11-28 | PARTIALLY_IMPLEMENTED | `feat/wave11-director-evidence`, coordinator | Runner Demo C 45 giây, nguồn Canvas/SVG, hai revision đã xuất MP4 và ZIP. Reviewer render_evidence kiểm độc lập timeline, SHA từng gói và stream. [Benchmark](WAVE11_AGENT_BENCHMARK.md) |

Các thay đổi này dùng lại managed Chromium và trust store, V1 FFmpeg,
timeline revision và idempotency, registry AI, job worker, manifest
asset và ZIP handoff. Chi tiết triển khai và evidence ở các mục trên.
