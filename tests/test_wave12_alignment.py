from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.media import align, stt, transcripts
from vidcraft.render import subtitle_ass, subtitles
from vidcraft.settings import Settings

WHISPER_PY = Path("/home/kien/miniconda3/envs/whisper/bin/python")
HUB_CACHE = Path("/home/kien/.cache/huggingface/hub")
VIENEU_PY = Path("/tmp/vidcraft-wave11-vieneu-python/bin/python")


def _write_speech_wav(path: Path, segments_ms: list[tuple[int, int]], total_ms: int, sr: int = 16000) -> None:
    audio = np.zeros(sr * total_ms // 1000, dtype=np.float32)
    t = np.arange(len(audio), dtype=np.float32) / float(sr)
    for st_ms, en_ms in segments_ms:
        i0 = max(0, sr * st_ms // 1000)
        i1 = min(len(audio), sr * en_ms // 1000)
        audio[i0:i1] = 0.25 * np.sin(2.0 * np.pi * 220.0 * t[i0:i1])
    sf.write(str(path), audio, sr, subtype="PCM_16")


def test_alignment_refuses_with_needs_extra_when_backend_absent(tmp_path, monkeypatch):
    monkeypatch.delenv("VIDCRAFT_WHISPER_PYTHON", raising=False)
    monkeypatch.setattr(align, "_has_in_process_faster_whisper", lambda: False)
    wav = tmp_path / "sample.wav"
    _write_speech_wav(wav, [(100, 900)], 1000)

    status = align.alignment_available(model="small")
    assert status["available"] is False
    assert status["backend"] is None

    with pytest.raises(DomainError) as exc:
        align.align_script_to_audio(wav, "Hello world", lang="en", model="small")
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


def test_alignment_rejects_non_english_on_en_only_model(tmp_path, monkeypatch):
    wav = tmp_path / "vi.wav"
    _write_speech_wav(wav, [(100, 900)], 1000)
    monkeypatch.setattr(align, "_has_in_process_faster_whisper", lambda: False)
    with pytest.raises(DomainError) as exc:
        align.align_script_to_audio(wav, "Xin chào", lang="vi", model="small.en")
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_alignment_dp_vietnamese_diacritics_spans_interpolation_and_unmatched(tmp_path, monkeypatch):
    wav = tmp_path / "mixed.wav"
    # Active energy windows at [500..1500] and [2000..3000]; [1500..2000] is gap; [3000..5000] is silence.
    _write_speech_wav(wav, [(500, 1500), (2000, 3000)], 5000)
    model_dir = tmp_path / "fw_model"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    # ASR drops tone marks on "được", splits "WebGL2" into ["WebGL", "2"], and misses middle & trailing words.
    class _FakeModel:
        supported_languages = ["vi", "en"]

        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, **kwargs):
            words = [
                SimpleNamespace(word="Xin", start=0.50, end=0.75, probability=0.95),
                SimpleNamespace(word="chao", start=0.75, end=1.05, probability=0.80),
                # Gap [1050..2000] will cover missing anchor "được"
                SimpleNamespace(word="WebGL", start=2.00, end=2.35, probability=0.90),
                SimpleNamespace(word="2", start=2.35, end=2.55, probability=0.88),
                # Trailing word "nhanh" in script is missing from ASR -> unmatched outside anchors
                # Add a word landing in silence [3500..3800] if matched? Let's test "sớm" in silence too.
            ]
            return ([SimpleNamespace(start=0.5, end=2.6, text="Xin chao WebGL 2", words=words)], SimpleNamespace(language="vi"))

    stub = types.ModuleType("faster_whisper")
    stub.WhisperModel = _FakeModel
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)

    script = "Xin chào được WebGL2 nhanh"
    spans = [{"start_char": script.index("WebGL2"), "end_char": script.index("WebGL2") + 6, "lang": "en"}]
    res = align.align_script_to_audio(
        wav,
        script,
        lang="vi",
        language_spans=spans,
        model=str(model_dir),
        source_offset_ms=1000,
    )
    assert res.timing_source == "forced_alignment"
    assert [w.text for w in res.words] == ["Xin", "chào", "được", "WebGL2", "nhanh"]
    assert [w.lang for w in res.words] == ["vi", "vi", "vi", "en", "vi"]

    # Check matched words & split merge for WebGL2
    assert res.words[0].aligned is True and res.words[0].start_ms == 1500 and res.words[0].end_ms == 1750
    assert res.words[1].aligned is True and res.words[1].start_ms == 1750 and res.words[1].end_ms == 2050
    # Interior unmatched word "được" interpolated strictly inside [2050, 3000]
    assert res.words[2].aligned is False
    assert res.words[2].confidence == 0.0
    assert "alignment_interpolated" in res.words[2].review_flags
    assert res.words[2].start_ms == 2050 and res.words[2].end_ms == 3000
    # Merged 1-to-2 "WebGL2"
    assert res.words[3].aligned is True and res.words[3].start_ms == 3000 and res.words[3].end_ms == 3550
    # Trailing unmatched word "nhanh" stays anchored right after 3550, NOT stretched to 6000!
    assert res.words[4].aligned is False
    assert res.words[4].confidence == 0.0
    assert "alignment_unmatched" in res.words[4].review_flags
    assert res.words[4].start_ms == 3550 and res.words[4].end_ms < 3600
    # Strictly sorted, non-overlapping, bounded inside [source_offset_ms, source_offset_ms + duration_ms]
    for prev, nxt in zip(res.words, res.words[1:]):
        assert prev.end_ms > prev.start_ms
        assert nxt.start_ms >= prev.end_ms
    assert res.words[0].start_ms >= 1000
    assert res.words[-1].end_ms <= 6000
    assert res.matched_ratio == 0.6


def test_alignment_zero_matches_never_fabricates_linear_timestamps(tmp_path, monkeypatch):
    wav = tmp_path / "nomatch.wav"
    _write_speech_wav(wav, [(100, 900)], 4000)
    model_dir = tmp_path / "fw_model"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    class _EmptyModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, **kwargs):
            return ([], SimpleNamespace(language="en"))

    stub = types.ModuleType("faster_whisper")
    stub.WhisperModel = _EmptyModel
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)

    res = align.align_script_to_audio(wav, "alpha beta gamma delta", lang="en", model=str(model_dir))
    assert res.matched_ratio == 0.0
    assert all(not w.aligned and w.confidence == 0.0 and "alignment_unmatched" in w.review_flags for w in res.words)
    # Packed tightly near start (total span == 4ms, NOT 4000ms uniform linear!)
    assert res.words[-1].end_ms <= 10


def test_alignment_flags_low_speech_energy_in_silence(tmp_path, monkeypatch):
    wav = tmp_path / "silence_flag.wav"
    # Speech energy only at [100..600], silence from [600..3000]
    _write_speech_wav(wav, [(100, 600)], 3000)
    model_dir = tmp_path / "fw_model"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    class _GhostWordModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, **kwargs):
            words = [
                SimpleNamespace(word="hello", start=0.15, end=0.50, probability=0.9),
                SimpleNamespace(word="ghost", start=2.00, end=2.40, probability=0.7),
            ]
            return ([SimpleNamespace(start=0.15, end=2.40, text="hello ghost", words=words)], SimpleNamespace(language="en"))

    stub = types.ModuleType("faster_whisper")
    stub.WhisperModel = _GhostWordModel
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)

    res = align.align_script_to_audio(wav, "hello ghost", lang="en", model=str(model_dir))
    assert "low_speech_energy" not in res.words[0].review_flags
    assert "low_speech_energy" in res.words[1].review_flags
    assert "low_speech_energy" in res.review_flags


def test_stt_and_transcripts_preserve_confidence_lang_aligned_and_non_overlap(tmp_path, monkeypatch):
    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.media import model_cache as _mc
    from vidcraft.timeline.handlers.validators import validate_words

    class _OverlapModel:
        def __init__(self, *a, **k):
            pass

        def transcribe(self, wav, **k):
            sg = SimpleNamespace(
                start=0.0,
                end=2.0,
                text="xin chào",
                avg_logprob=-0.2,
                words=[
                    SimpleNamespace(start=0.10, end=0.60, word="xin", probability=0.91234),
                    SimpleNamespace(start=0.50, end=1.10, word="chào", probability=0.84567),
                ],
            )
            return ([sg], SimpleNamespace(language="vi"))

    stub = types.ModuleType("faster_whisper")
    stub.WhisperModel = _OverlapModel
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)
    monkeypatch.setattr(stt, "_has_faster_whisper", lambda: True)

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "stt_meta", "square_social")
    src = tmp_path / "a.wav"
    _write_speech_wav(src, [(100, 1100)], 2000)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    model_dir = tmp_path / "tiny"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    _mc.clear()
    try:
        rep = stt.transcribe(s, p.project_id, aid, model=str(model_dir), language="vi")
        words = rep["cues"][0]["words"]
        assert words == [
            {"start_ms": 100, "end_ms": 600, "text": "xin", "confidence": 0.9123},
            {"start_ms": 600, "end_ms": 1100, "text": "chào", "confidence": 0.8457},
        ]
        # Directly compatible with timeline caption_words validator
        assert len(validate_words(words, "c1")) == 2

        # Transcript attach + read_page preserve extended word metadata
        cues = [{
            "start_ms": 0,
            "end_ms": 2000,
            "text": "xin Kubernetes",
            "lang": "vi",
            "words": [
                {"start_ms": 100, "end_ms": 500, "text": "xin", "confidence": 0.91, "lang": "vi", "aligned": True},
                {"start_ms": 500, "end_ms": 1200, "text": "Kubernetes", "confidence": 0.0, "lang": "en",
                 "aligned": False, "review_flags": ["alignment_unmatched"]},
            ],
        }]
        transcripts.attach_transcript(s, p.project_id, aid, lang="vi", cues=cues)
        page = transcripts.read_page(s, p.project_id, aid, 0, 10)
        stored_words = page["cues"][0]["words"]
        assert stored_words[0]["confidence"] == 0.91
        assert stored_words[0]["lang"] == "vi"
        assert stored_words[0]["aligned"] is True
        assert stored_words[1]["lang"] == "en"
        assert stored_words[1]["aligned"] is False
        assert stored_words[1]["review_flags"] == ["alignment_unmatched"]
    finally:
        _mc.clear()


def test_ass_karaoke_lead_in_gaps_spacing_instant_and_unicode(tmp_path):
    # Lead-in 1000ms, inter-word pause 500ms, stripped tokens, Vietnamese diacritics + punctuation
    words = [
        {"text": "Xin", "start_ms": 1000, "end_ms": 1400},
        {"text": "chào", "start_ms": 1900, "end_ms": 2300},
        {"text": ",", "start_ms": 2300, "end_ms": 2350},
        {"text": "đ", "start_ms": 2400, "end_ms": 2500},
        {"text": "ơ", "start_ms": 2500, "end_ms": 2600},
        {"text": "ư", "start_ms": 2600, "end_ms": 2700},
        {"text": "ă", "start_ms": 2700, "end_ms": 2800},
        {"text": "â", "start_ms": 2800, "end_ms": 2900},
        {"text": "ê", "start_ms": 2900, "end_ms": 3000},
        {"text": "ô", "start_ms": 3000, "end_ms": 3100},
    ]
    line = subtitle_ass._karaoke_text(words, "fallback")
    assert line.startswith("{\\k100}{\\kf40}Xin{\\k50} {\\kf40}chào{\\kf5},")
    plain = re.sub(r"\{[^}]*\}", "", line)
    assert plain == "Xin chào, đ ơ ư ă â ê ô"

    # Stripped English tokens never collapse into "Helloworld"
    en_line = subtitle_ass._karaoke_text(
        [{"text": "Hello", "start_ms": 0, "end_ms": 500}, {"text": "world", "start_ms": 500, "end_ms": 1000}],
        "fallback",
    )
    assert re.sub(r"\{[^}]*\}", "", en_line) == "Hello world"

    # Instant highlight mode emits \k instead of \kf
    inst_line = subtitle_ass._karaoke_text(
        [{"text": "Hello", "start_ms": 200, "end_ms": 500}, {"text": "world", "start_ms": 500, "end_ms": 900}],
        "fallback",
        highlight="instant",
    )
    assert inst_line == "{\\k20}{\\k30}Hello {\\k40}world"


def test_remap_captions_clamps_and_rescales_karaoke_words_on_xfade():
    project = Project(
        project_id="xfade_k",
        timebase=Timebase(fps_num=30, fps_den=1),
        tracks=[
            Track(id="T1", type="text", clips=[
                Clip(
                    id="crossing",
                    asset_id="",
                    track_id="T1",
                    start_frame=25,
                    duration_frames=12,  # 400 ms -> becomes 10 frames (333 ms)
                    text="qua cảnh",
                    words=[
                        {"text": "qua", "start_ms": 0, "end_ms": 200},
                        {"text": "cảnh", "start_ms": 200, "end_ms": 400},
                    ],
                ),
                Clip(
                    id="after",
                    asset_id="",
                    track_id="T1",
                    start_frame=42,
                    duration_frames=10,  # stays 333 ms
                    text="sau cảnh",
                    words=[
                        {"text": "sau", "start_ms": 0, "end_ms": 150},
                        {"text": "cảnh", "start_ms": 150, "end_ms": 380},  # clamped to 333 ms
                    ],
                ),
            ]),
        ],
    )
    remapped = subtitles.remap_captions(project, [(30, 10)])
    c_cross, c_after = remapped.tracks[0].clips
    assert (c_cross.start_frame, c_cross.duration_frames) == (20, 10)
    assert [w["text"] for w in c_cross.words] == ["qua", "cảnh"]
    assert c_cross.words[0]["start_ms"] == 0
    assert c_cross.words[-1]["end_ms"] <= 333
    assert c_cross.words[0]["end_ms"] <= c_cross.words[1]["start_ms"]

    assert (c_after.start_frame, c_after.duration_frames) == (32, 10)
    assert c_after.words == [
        {"text": "sau", "start_ms": 0, "end_ms": 150},
        {"text": "cảnh", "start_ms": 150, "end_ms": 333},
    ]


def test_ass_karaoke_ffmpeg_burn_smoke(tmp_path):
    ffmpeg_bin = shutil.which(Settings().ffmpeg_bin)
    ffprobe_bin = shutil.which(Settings().ffprobe_bin)
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("FFmpeg and ffprobe required for ASS burn smoke test")

    project = Project(
        project_id="ass_burn",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=320, height=180),
        tracks=[
            Track(id="T1", type="text", clips=[
                Clip(
                    id="k1",
                    asset_id="",
                    track_id="T1",
                    start_frame=0,
                    duration_frames=60,
                    text="Xin chào thế giới",
                    words=[
                        {"text": "Xin", "start_ms": 300, "end_ms": 600},
                        {"text": "chào", "start_ms": 700, "end_ms": 1000},
                        {"text": "thế", "start_ms": 1100, "end_ms": 1400},
                        {"text": "giới", "start_ms": 1400, "end_ms": 1800},
                    ],
                ),
            ]),
        ],
    )
    ass_path = tmp_path / "subs.ass"
    out_mp4 = tmp_path / "burned.mp4"
    assert subtitle_ass.write_ass(project, ass_path) == ass_path
    proc = subprocess.run(
        [
            ffmpeg_bin, "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=2",
            "-vf", "ass=subs.ass",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_mp4),
        ],
        cwd=tmp_path, capture_output=True, text=True, timeout=60, shell=False, check=False,
    )
    assert proc.returncode == 0, proc.stderr[:400]
    assert out_mp4.is_file() and out_mp4.stat().st_size > 0


@pytest.mark.skipif(
    not (WHISPER_PY.is_file() and HUB_CACHE.is_dir() and shutil.which("espeak-ng") is not None),
    reason="Requires local Whisper Python, offline HuggingFace cache, and espeak-ng",
)
def test_real_whisper_alignment_on_espeak_and_vieneu(tmp_path):
    from vidcraft.ai.tts import TtsRequest, TtsSpan, synthesize_speech

    espeak_wav = tmp_path / "espeak_en.wav"
    espeak_script = "Deterministic rational timebase prevents drift"
    synthesize_speech(
        TtsRequest(voice_id="en-US", spans=(TtsSpan(lang="en-US", text=espeak_script),)),
        espeak_wav,
        backend="espeak-ng",
    )
    res_en = align.align_script_to_audio(
        espeak_wav,
        espeak_script,
        lang="en",
        model="tiny",
        whisper_python=WHISPER_PY,
        hub_cache=HUB_CACHE,
    )
    assert res_en.timing_source == "forced_alignment"
    assert res_en.matched_ratio >= 0.6
    assert [w.text for w in res_en.words] == espeak_script.split()
    for prev, nxt in zip(res_en.words, res_en.words[1:]):
        assert prev.end_ms > prev.start_ms and nxt.start_ms >= prev.end_ms

    if VIENEU_PY.is_file():
        old_py = os.environ.get("VIDCRAFT_VIENEU_PYTHON")
        old_cache = os.environ.get("VIDCRAFT_VIENEU_HUB_CACHE")
        os.environ["VIDCRAFT_VIENEU_PYTHON"] = str(VIENEU_PY)
        os.environ["VIDCRAFT_VIENEU_HUB_CACHE"] = str(HUB_CACHE)
        try:
            mixed_script = "Hệ thống đang đọc Kubernetes và FFmpeg."
            mixed_wav = tmp_path / "vieneu_mixed.wav"
            synthesize_speech(
                TtsRequest(
                    voice_id="minh-quan",
                    spans=(
                        TtsSpan(lang="vi", text="Hệ thống đang đọc "),
                        TtsSpan(lang="en", text="Kubernetes"),
                        TtsSpan(lang="vi", text=" và "),
                        TtsSpan(lang="en", text="FFmpeg."),
                    ),
                ),
                mixed_wav,
                backend="vieneu-turbo",
            )
            spans = [
                {"start_char": mixed_script.index("Kubernetes"), "end_char": mixed_script.index("Kubernetes") + 10, "lang": "en"},
                {"start_char": mixed_script.index("FFmpeg"), "end_char": mixed_script.index("FFmpeg") + 6, "lang": "en"},
            ]
            res_mix = align.align_script_to_audio(
                mixed_wav,
                mixed_script,
                lang="vi",
                language_spans=spans,
                model="small",
                whisper_python=WHISPER_PY,
                hub_cache=HUB_CACHE,
            )
            assert res_mix.matched_ratio >= 0.7
            assert [w.lang for w in res_mix.words] == ["vi", "vi", "vi", "vi", "en", "vi", "en"]
            assert res_mix.words[4].text == "Kubernetes"
            assert res_mix.words[6].text == "FFmpeg."
        finally:
            from vidcraft.ai import tts_vieneu

            tts_vieneu.shutdown_warm_worker()
            if old_py is None:
                os.environ.pop("VIDCRAFT_VIENEU_PYTHON", None)
            else:
                os.environ["VIDCRAFT_VIENEU_PYTHON"] = old_py
            if old_cache is None:
                os.environ.pop("VIDCRAFT_VIENEU_HUB_CACHE", None)
            else:
                os.environ["VIDCRAFT_VIENEU_HUB_CACHE"] = old_cache
