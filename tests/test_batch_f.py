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
    # this box has neither the extra nor a binary -> honest NEEDS_EXTRA
    import shutil

    if not any(shutil.which(n) for n in ("whisper-cli", "whisper-cpp", "whisper", "main")):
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
