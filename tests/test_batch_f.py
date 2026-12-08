"""No-NVIDIA AI: engine/date plumbing, whisper.cpp unit behavior, CPU-first defaults."""
import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.media import stt as STT
from vidcraft.media import stt_cpp as CPP
from vidcraft.media import semantic as SEM


def test_pick_device_cpu_first():
    dev, compute = STT._pick_device(None)
    assert (dev, compute) in (("cuda", "float16"), ("cpu", "int8"))
    assert STT._pick_device("cpu") == ("cpu", "int8")
    assert STT._pick_device("AUTO") in (("cuda", "float16"), ("cpu", "int8"))
    with pytest.raises(DomainError) as e:
        STT._pick_device("tpu")
    assert e.value.payload["code"] == "SCHEMA"


def test_pick_engine_validation_and_auto():
    with pytest.raises(DomainError):
        STT._pick_engine("neural-magic")
    assert STT._pick_engine("faster-whisper") == "faster-whisper"
    assert STT._pick_engine("whisper.cpp") == "whisper.cpp"
    # What "auto" resolves to depends on what is actually installed, so assert
    # the real priority instead of assuming a bare box: faster-whisper, then a
    # whisper.cpp binary, then the honest NEEDS_EXTRA error.
    if STT._has_faster_whisper():
        assert STT._pick_engine("auto") == "faster-whisper"
        return
    from vidcraft.media import stt_cpp as _CPP

    # NOTE: raw shutil.which("main") matches C:\Windows\System32\main.CPL on
    # Windows (a Control Panel applet, not an executable). Auto-selection must
    # use the real binary probe, which rejects non-executable suffixes.
    if _CPP.find_binary(None) is not None:
        assert STT._pick_engine("auto") == "whisper.cpp"
        return
    with pytest.raises(DomainError) as e:
        STT._pick_engine("auto")
    assert e.value.payload["code"] == "NEEDS_EXTRA"


def test_cpp_resolve_and_argv(monkeypatch, tmp_path):
    monkeypatch.delenv("WHISPER_CPP_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    with pytest.raises(DomainError) as e:
        CPP.resolve_binary(None)
    assert e.value.payload["code"] == "NEEDS_BINARY"
    assert CPP.find_binary(None) is None
    # Windows trap: main.CPL is not an executable binary
    monkeypatch.setattr("shutil.which",
                        lambda n, *a, **k: r"C:\WINDOWS\system32\main.CPL" if n == "main" else None)
    assert CPP.find_binary(None) is None
    with pytest.raises(DomainError):
        CPP.resolve_binary(str(tmp_path / "nope.exe"))
    argv = CPP.build_argv("wbin", "m.bin", "a.wav", "en", "/tmp/o")
    assert argv == ["wbin", "-m", "m.bin", "-f", "a.wav", "-l", "en",
                    "-oj", "-of", "/tmp/o", "--no-prints"]


def test_cpp_parse_both_json_shapes():
    doc = {"transcription": [
        {"offsets": {"from": 0, "to": 1500}, "text": "hello"},
        {"timestamps": {"from": "00:00:01,500", "to": "00:00:03,000"},
         "text": "world"},
        {"text": ""}, "junk"]}
    cues = CPP.parse_output(doc)
    assert cues == [{"start_ms": 0, "end_ms": 1500, "text": "hello"},
                    {"start_ms": 1500, "end_ms": 3000, "text": "world"}]
    assert CPP.parse_output({}) == [] and CPP.parse_output([]) == []
    assert CPP._ts_to_ms("00:01:02,345") == 62345
    assert CPP._ts_to_ms("nope") is None
    assert CPP.detect_backend("using Vulkan backend ready") == "vulkan"
    assert CPP.detect_backend("") == "unknown"


def test_semantic_device_validation():
    with pytest.raises(DomainError) as e:
        SEM._pick_device("tpu", None)
    assert e.value.payload["code"] == "SCHEMA"
    assert SEM._pick_device("cpu", None) == "cpu"
    assert SEM._pick_device(None, None) == "cpu"  # no torch here -> CPU
    with pytest.raises(DomainError) as e2:
        SEM._pick_device("cuda", None)
    assert e2.value.payload["code"] == "NO_CUDA"


def test_model_cache_load_once_and_evict():
    from vidcraft.media import model_cache as _mc

    _mc.clear()
    calls = []
    a = _mc.get_or_load(("k", "a"), lambda: calls.append("a") or object())
    b = _mc.get_or_load(("k", "a"), lambda: calls.append("a2") or object())
    assert a is b and calls == ["a"]
    _mc.get_or_load(("k", "b"), lambda: object())
    _mc.get_or_load(("k", "c"), lambda: object())  # evicts ("k", "a")
    c = _mc.get_or_load(("k", "a"), lambda: calls.append("a3") or object())
    assert c is not a and calls == ["a", "a3"]
    _mc.clear()


def test_stt_stub_model_cached_and_empty_ok(monkeypatch, tmp_path):
    """Stub faster-whisper: model is reused and silence leaves no transcript."""
    import sys
    import time
    import types

    import numpy as np
    import soundfile as sf

    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.media import model_cache as _mc

    inits = []

    class _FakeModel:
        def __init__(self, *a, **k):
            inits.append((a, k))

        def transcribe(self, wav, **k):
            return ([], None)  # silence: no segments

    stub = types.ModuleType("faster_whisper")
    stub.WhisperModel = _FakeModel
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)
    # find_spec ignores spec-less stubs: force the presence check instead
    monkeypatch.setattr(STT, "_has_faster_whisper", lambda: True)

    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "stub", "square_social")
    src = tmp_path / "a.wav"
    sf.write(str(src), (0.2 * np.ones(16000, dtype=np.float32)), 16000)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    model_dir = tmp_path / "tiny"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    _mc.clear()
    try:
        r1 = STT.transcribe(s, p.project_id, aid, model=str(model_dir))
        r2 = STT.transcribe(s, p.project_id, aid, model=str(model_dir))
        assert r1["cues"] == [] and r2["cues"] == []
        assert len(inits) == 1  # second call reused the cached model
        assert "cpu" in r1["model"] or "cuda" in r1["model"]
        import vidcraft.mcp.server as m
        from vidcraft.media import transcripts
        from vidcraft.storage.jobs import get_job

        monkeypatch.setattr(m, "SETTINGS", s)
        got = m.transcript_transcribe(m.TranscriptTranscribeIn(
            project_id=p.project_id, asset_id=aid, model=str(model_dir)))
        assert got["ok"] and got["next_actions"] == ["job_get"], got
        job = got["data"]
        for _ in range(5):
            time.sleep(job["poll_interval_ms"] / 1000)
            job = get_job(s, p.project_id, job["job_id"])
            if job["status"] not in ("queued", "running"):
                break
        assert job["status"] == "completed", job
        assert job["artifacts"]["cues"] == 0 and job["artifacts"]["attached"] is False
        assert not transcripts.transcript_path(s, p.project_id, aid).exists()
    finally:
        _mc.clear()


def test_stt_word_timings_flow_to_transcript(monkeypatch, tmp_path):
    """Stub segments with word timings: cues carry words, attach preserves
    them for caption_words karaoke; junk words are dropped, never fatal."""
    import sys
    import types
    from types import SimpleNamespace

    import numpy as np
    import soundfile as sf

    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.media import model_cache as _mc
    from vidcraft.media import transcripts as _tr

    class _FakeModel:
        def __init__(self, *a, **k):
            pass

        def transcribe(self, wav, **k):
            assert k.get("word_timestamps") is True
            sg = SimpleNamespace(
                start=1.0, end=2.0, text="hello world",
                avg_logprob=-1.2,
                words=[SimpleNamespace(start=1.0, end=1.4, word="hello"),
                       SimpleNamespace(start=1.5, end=1.9, word="world"),
                       SimpleNamespace(start=9.0, end=8.0, word="junk"),
                       SimpleNamespace(start=1.2, end=1.3, word="  ")])
            return ([sg], None)

    stub = types.ModuleType("faster_whisper")
    stub.WhisperModel = _FakeModel
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)
    monkeypatch.setattr(STT, "_has_faster_whisper", lambda: True)

    from vidcraft.settings import Settings

    s = Settings(data_dir=tmp_path / "ws")
    p = create_project(s, "words", "square_social")
    src = tmp_path / "b.wav"
    sf.write(str(src), (0.2 * np.ones(32000, dtype=np.float32)), 16000)
    aid = ingest_local(s, p.project_id, src)["asset_id"]
    model_dir = tmp_path / "tiny"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    _mc.clear()
    try:
        rep = STT.transcribe(s, p.project_id, aid, model=str(model_dir))
        assert rep["words"] == 2, rep
        assert [w["text"] for w in rep["cues"][0]["words"]] == ["hello", "world"]
        attached = _tr.apply_machine_transcript(s, p.project_id, aid, rep)
        assert attached["cues"] == 1
        assert attached["flagged_cues"] == 1
        stored = _tr._load_transcript(s, p.project_id, aid)
        assert [w["text"] for w in stored["cues"][0]["words"]] == ["hello", "world"]
        assert stored["cues"][0]["review_flags"] == ["low_decode_score"]
        # malformed words list never breaks attach
        bad = [{"start_ms": 0, "end_ms": 100, "text": "x", "words": "nope"}]
        assert _tr.attach_transcript(s, p.project_id, aid, cues=bad)["cues"] == 1
    finally:
        _mc.clear()


def test_audio_space_op_and_bypass():
    from vidcraft.domain.models import Clip, Project, Track
    from vidcraft.timeline.transaction import apply_ops

    p = Project(project_id="p1", tracks=[
        Track(id="A1", type="audio", clips=[
            Clip(id="c1", asset_id="a1", track_id="A1",
                 start_frame=0, duration_frames=30, src_in=0, src_out=30)])])
    nxt, _ = apply_ops(p, [{"op": "set_audio_space", "clip_id": "c1",
                            "echo": 0.5, "reverb": 0.25, "delay_ms": 200}])
    assert nxt.tracks[0].clips[0].audio_space["echo"] == 0.5
    from vidcraft.render import compiler

    plan = compiler.compile_project(nxt)
    assert plan.audio_nodes[0].params["audio_space"]["delay_ms"] == 200.0
    with pytest.raises(Exception):
        apply_ops(nxt, [{"op": "set_audio_space", "clip_id": "c1",
                         "echo": 9.0}])
    # Batch J: room/damping shape the tail; out-of-range rejected
    nxt2, _ = apply_ops(p, [{"op": "set_audio_space", "clip_id": "c1",
                             "room": 0.8, "damping": 0.2}])
    assert nxt2.tracks[0].clips[0].audio_space["room"] == 0.8
    with pytest.raises(Exception):
        apply_ops(nxt, [{"op": "set_audio_space", "clip_id": "c1",
                         "damping": 2.0}])
    # old 6-arg reverb form is gone: graph compiles to valid 4-opt aecho
    import ffmpeg as _ff

    au = _ff.input("dummy.wav").audio
    from vidcraft.render import ffmpeg_backend as _be

    for space in ({"echo": 0.5}, {"reverb": 0.4}, {"room": 0.8, "damping": 0.2},
                  {"echo": 0.3, "reverb": 0.3, "room": 0.5, "damping": 0.5}):
        g = _be._apply_audio_space(au, space)
        cmd = _ff.output(g, "out.wav").compile()
        assert any("aecho" in a for a in cmd)
    g0 = _be._apply_audio_space(au, {})
    assert g0 is au  # bypass is identity


def test_fetch_status_offline_and_schema():
    from vidcraft.domain.errors import DomainError
    from vidcraft.media import fetch as _f

    st = _f.status()
    assert "stt_cached" in st and "clip_cached" in st
    with pytest.raises(DomainError):
        _f.fetch_stt("xxl")
