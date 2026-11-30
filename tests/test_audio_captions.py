"""Audio DSP (numpy) + SRT captions + ffmpeg scan, all without ML."""
import wave

import numpy as np
import soundfile as sf

from vidcraft.media.audio_dsp import analyze, peak_envelope
from vidcraft.render.captions import cues_to_ops, parse_srt
from vidcraft.settings import Settings


def _tone_wav(path, sr=16000, sections=((440.0, 0.5), (None, 0.6), (440.0, 0.9))):
    data = []
    for freq, dur in sections:
        n = int(sr * dur)
        if freq is None:
            data.append(np.zeros(n, dtype=np.float32))
        else:
            t = np.arange(n) / sr
            data.append((0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32))
    sf.write(str(path), np.concatenate(data), sr)


def test_silence_detection_signal_based(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    wav = tmp_path / "t.wav"
    _tone_wav(wav)
    rep = analyze(s, wav)
    assert rep["seconds"] == 2.0
    assert rep["clipping"] is False
    assert len(rep["silence"]) == 1
    gap = rep["silence"][0]
    assert abs(gap["start"] - 0.5) < 0.05 and abs(gap["duration"] - 0.6) < 0.1
    env = peak_envelope(np.zeros(16000, dtype=np.float32), 16000)
    assert all(v == 0.0 for v in env)


def test_clipping_and_dc_reported_not_judged(tmp_path):
    s = Settings(data_dir=tmp_path / "ws")
    wav = tmp_path / "hot.wav"
    sf.write(str(wav), np.full(1600, 1.2, dtype=np.float32), 16000, subtype="FLOAT")
    rep = analyze(s, wav)
    assert rep["clipping"] is True and rep["peak_dbfs"] > 0
    assert rep["dc_offset"] > 1.0


def test_srt_parse_and_frame_mapping():
    text = ("1\n00:00:01,000 --> 00:00:02,500\nXin chào\n\n"
            "garbage block\n\n"
            "2\n00:00:03,000 --> 00:00:03,000\nempty timing\n\n"
            "3\n00:00:05,000 --> 00:00:06,000\nTạm biệt\n")
    cues, skipped = parse_srt(text)
    assert len(cues) == 2 and skipped == 2
    assert cues[0]["text"] == "Xin chào"
    ops = cues_to_ops(cues, "T1", 30, 1, "caption.punchy_vi")
    assert ops[0]["start_frame"] == 30 and ops[0]["duration_frames"] == 45
    assert ops[0]["op"] == "add_text" and ops[1]["start_frame"] == 150


def test_scan_silence_via_ffmpeg_filter(tmp_path):
    from vidcraft.render import scan as _scan

    s = Settings(data_dir=tmp_path / "ws")
    wav = tmp_path / "s.wav"
    with wave.open(str(wav), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        import struct

        frames = b"".join(struct.pack("<h", int(10000 * np.sin(2 * np.pi * 440 * i / 8000)))
                          for i in range(4000))
        frames += b"\x00\x00" * 4800
        frames += b"".join(struct.pack("<h", int(10000 * np.sin(2 * np.pi * 440 * i / 8000)))
                           for i in range(4000))
        w.writeframes(frames)
    out = _scan.scan_media(s, wav, ["silence"])
    gaps = out["findings"]["silence"]
    assert len(gaps) == 1
    assert abs(gaps[0]["start"] - 0.5) < 0.1 and abs(gaps[0]["duration"] - 0.6) < 0.15
    assert _scan.scan_media(s, wav, ["nope"])["findings"] == {}
