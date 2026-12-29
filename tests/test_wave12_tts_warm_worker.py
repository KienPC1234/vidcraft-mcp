from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from vidcraft.ai import tts_espeak, tts_vieneu
from vidcraft.ai.tts import TtsRequest, TtsSpan, synthesize_speech
from vidcraft.app.projects import create_project
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import SpeechSynthesizeIn
from vidcraft.mcp.tools.speech import speech_synthesize_impl
from vidcraft.settings import Settings
from vidcraft.storage import jobs

_REAL_POPEN = subprocess.Popen

# Fake isolated worker script speaking the exact VieNeu JSON-line stdio protocol.
_FAKE_PROTOCOL_WORKER = r"""
import json, os, sys, time, wave

mode = os.environ.get("FAKE_MODE", "normal")
if mode == "bad_sdk":
    sys.exit(2)
if mode == "crash_startup":
    sys.exit(1)

print(json.dumps({
    "ready": True,
    "runtime": "1.31.0",
    "model_revision": sys.argv[5],
    "codec_revision": sys.argv[6],
}), flush=True)

req_count = 0
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    op = msg.get("op")
    if op == "ping":
        if mode == "fail_ping_once" and req_count > 0:
            sys.exit(1)
        print(json.dumps({"ok": True}), flush=True)
    elif op == "shutdown":
        print(json.dumps({"ok": True}), flush=True)
        break
    elif op == "synthesize":
        req_count += 1
        if mode == "crash_on_synth":
            sys.exit(1)
        delay = float(os.environ.get("FAKE_SYNTH_DELAY", "0"))
        if delay > 0:
            time.sleep(delay)
        out = msg["output"]
        samples = 4800
        with wave.open(out, "wb") as w:
            w.setparams((1, 2, 48000, samples, "NONE", "not compressed"))
            # Deterministic PCM payload keyed by text + voice so repeats match identically.
            seed = sum(ord(c) for c in msg["text"]) % 200
            frame = bytes([seed & 0xFF, 0x10]) * samples
            w.writeframes(frame)
        print(json.dumps({"ok": True, "samples": samples}), flush=True)
    else:
        print(json.dumps({"ok": False, "error": "unsupported_op"}), flush=True)
"""


def _request(text: str = "Xin chào Việt Nam.") -> TtsRequest:
    return TtsRequest(voice_id="minh-quan", spans=(TtsSpan(lang="vi", text=text),))


@pytest.fixture(autouse=True)
def _cleanup_warm_worker():
    tts_vieneu.shutdown_warm_worker()
    with tts_vieneu._SDK_CACHE_LOCK:
        tts_vieneu._SDK_AVAILABILITY_CACHE.clear()
    yield
    tts_vieneu.shutdown_warm_worker()
    with tts_vieneu._SDK_CACHE_LOCK:
        tts_vieneu._SDK_AVAILABILITY_CACHE.clear()


@pytest.fixture
def patched_checkpoints(tmp_path, monkeypatch):
    cache = tmp_path / "hub"
    model, codec = tts_vieneu._checkpoints(cache)
    model_hashes = {}
    codec_hashes = {}
    for root, names, target in (
        (model, tuple(tts_vieneu._MODEL_HASHES), model_hashes),
        (codec, tuple(tts_vieneu._CODEC_HASHES), codec_hashes),
    ):
        root.mkdir(parents=True)
        for name in names:
            payload = f"pinned-{name}".encode()
            (root / name).write_bytes(payload)
            target[name] = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(tts_vieneu, "_MODEL_HASHES", model_hashes)
    monkeypatch.setattr(tts_vieneu, "_CODEC_HASHES", codec_hashes)
    monkeypatch.setattr(tts_vieneu, "_sdk_available", lambda python: True)
    monkeypatch.setenv("VIDCRAFT_VIENEU_PYTHON", sys.executable)
    monkeypatch.setenv("VIDCRAFT_VIENEU_HUB_CACHE", str(cache))
    return model, codec, cache


def _install_fake_worker(monkeypatch, *, worker_modes: list[str] | None = None, synth_delay: float = 0.0):
    modes = list(worker_modes or ["normal"])
    spawned: list[dict] = []

    def fake_popen(cmd, **kwargs):
        # Replace only the -c <script> payload with our lightweight protocol worker.
        idx = cmd.index("-c")
        mode = modes.pop(0) if modes else "normal"
        patched_cmd = [*cmd[: idx + 1], _FAKE_PROTOCOL_WORKER, *cmd[idx + 2 :]]
        env = dict(kwargs.get("env") or {})
        env["FAKE_MODE"] = mode
        if synth_delay:
            env["FAKE_SYNTH_DELAY"] = str(synth_delay)
        kwargs["env"] = env
        proc = _REAL_POPEN(patched_cmd, **kwargs)
        spawned.append({"proc": proc, "pid": proc.pid, "mode": mode, "cmd": cmd})
        return proc

    monkeypatch.setattr(tts_vieneu.subprocess, "Popen", fake_popen)
    return spawned


def test_sdk_available_caches_by_path_and_mtime(tmp_path, monkeypatch):
    py = tmp_path / "fake_python"
    py.write_text("#!/bin/sh\n", encoding="utf-8")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(tts_vieneu.subprocess, "run", fake_run)
    assert tts_vieneu._sdk_available(py) is True
    assert tts_vieneu._sdk_available(py) is True
    assert len(calls) == 1

    # Bump mtime_ns -> triggers revalidation.
    st = py.stat()
    os.utime(py, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert tts_vieneu._sdk_available(py) is True
    assert len(calls) == 2

    # Different path -> triggers validation.
    py2 = tmp_path / "fake_python_2"
    py2.write_text("#!/bin/sh\n", encoding="utf-8")
    assert tts_vieneu._sdk_available(py2) is True
    assert len(calls) == 3


def test_lazy_init_warm_reuse_telemetry_and_shutdown(tmp_path, patched_checkpoints, monkeypatch):
    spawned = _install_fake_worker(monkeypatch)
    initial = tts_vieneu.warm_worker_status()
    assert initial["active"] is False
    assert initial["pid"] is None
    assert initial["requests_served"] == 0
    assert initial["model_version"] is None
    assert len(spawned) == 0

    r1 = synthesize_speech(_request("Câu một."), tmp_path / "out1.wav", backend="vieneu-turbo")
    st1 = tts_vieneu.warm_worker_status()
    assert st1["active"] is True
    assert st1["pid"] == spawned[0]["pid"]
    assert st1["requests_served"] == 1
    assert st1["model_version"] == r1.model_version
    assert st1["model_version"].endswith(":sdk-3.8.3:ort-1.31.0")

    r2 = synthesize_speech(_request("Câu hai."), tmp_path / "out2.wav", backend="vieneu-turbo")
    r3 = synthesize_speech(_request("Câu một."), tmp_path / "out3.wav", backend="vieneu-turbo")
    st3 = tts_vieneu.warm_worker_status()
    assert len(spawned) == 1
    assert st3["pid"] == st1["pid"]
    assert st3["requests_served"] == 3
    assert r1.sha256 == r3.sha256
    assert r1.sha256 != r2.sha256

    tts_vieneu.shutdown_warm_worker()
    st_after = tts_vieneu.warm_worker_status()
    assert st_after["active"] is False
    assert st_after["pid"] is None
    assert st_after["requests_served"] == 0
    assert spawned[0]["proc"].poll() == 0


def test_hash_stat_caching_force_rehash_and_tamper_detection(tmp_path, patched_checkpoints, monkeypatch):
    model, _, _ = patched_checkpoints
    _install_fake_worker(monkeypatch)

    hash_calls = []
    real_sha256 = tts_vieneu.sha256_file

    def counting_sha256(path: Path) -> str:
        hash_calls.append(path.name)
        return real_sha256(path)

    monkeypatch.setattr(tts_vieneu, "sha256_file", counting_sha256)

    # Cold startup hashes all 13 files once.
    synthesize_speech(_request("Một"), tmp_path / "w1.wav", backend="vieneu-turbo")
    assert len(hash_calls) == 13

    # Warm reuse does not re-hash unchanged files.
    hash_calls.clear()
    synthesize_speech(_request("Hai"), tmp_path / "w2.wav", backend="vieneu-turbo")
    assert hash_calls == []

    # Forced rehash checks all 13 files.
    monkeypatch.setenv("VIDCRAFT_VIENEU_FORCE_REHASH", "1")
    synthesize_speech(_request("Ba"), tmp_path / "w3.wav", backend="vieneu-turbo")
    assert len(hash_calls) == 13
    monkeypatch.delenv("VIDCRAFT_VIENEU_FORCE_REHASH")

    # Tampering a pinned file before a warm call refuses before worker op and shuts down worker.
    (model / "config.json").write_bytes(b"tampered")
    with pytest.raises(DomainError) as exc:
        synthesize_speech(_request("Bốn"), tmp_path / "w4.wav", backend="vieneu-turbo")
    assert exc.value.payload["code"] == "POLICY"
    assert tts_vieneu.warm_worker_status()["active"] is False


def test_crash_auto_recovery_and_double_failure(tmp_path, patched_checkpoints, monkeypatch):
    # First worker crashes during synthesis; second worker succeeds.
    spawned = _install_fake_worker(monkeypatch, worker_modes=["crash_on_synth", "normal"])
    result = synthesize_speech(_request("Phục hồi"), tmp_path / "recovered.wav", backend="vieneu-turbo")
    assert result.samples == 4800
    assert len(spawned) == 2
    assert spawned[0]["pid"] != spawned[1]["pid"]
    assert tts_vieneu.warm_worker_status()["pid"] == spawned[1]["pid"]

    # Both attempts fail -> raises typed MEDIA error.
    tts_vieneu.shutdown_warm_worker()
    spawned2 = _install_fake_worker(monkeypatch, worker_modes=["crash_on_synth", "crash_on_synth"])
    with pytest.raises(DomainError) as exc:
        synthesize_speech(_request("Lỗi"), tmp_path / "fail.wav", backend="vieneu-turbo")
    assert exc.value.payload["code"] == "MEDIA"
    assert len(spawned2) == 2
    assert tts_vieneu.warm_worker_status()["active"] is False


def test_idle_timeout_expiry_and_zero_disables_reuse(tmp_path, patched_checkpoints, monkeypatch):
    spawned = _install_fake_worker(monkeypatch)
    monkeypatch.setenv("VIDCRAFT_VIENEU_IDLE_SEC", "0.2")
    synthesize_speech(_request("Ngắn"), tmp_path / "idle.wav", backend="vieneu-turbo")
    assert tts_vieneu.warm_worker_status()["active"] is True

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and tts_vieneu.warm_worker_status()["active"]:
        time.sleep(0.05)
    assert tts_vieneu.warm_worker_status()["active"] is False
    assert spawned[0]["proc"].poll() == 0

    # IDLE_SEC=0 closes immediately after each call.
    monkeypatch.setenv("VIDCRAFT_VIENEU_IDLE_SEC", "0")
    synthesize_speech(_request("Lạnh 1"), tmp_path / "cold1.wav", backend="vieneu-turbo")
    assert tts_vieneu.warm_worker_status()["active"] is False
    synthesize_speech(_request("Lạnh 2"), tmp_path / "cold2.wav", backend="vieneu-turbo")
    assert tts_vieneu.warm_worker_status()["active"] is False
    assert len(spawned) == 3
    assert spawned[1]["pid"] != spawned[2]["pid"]


def test_active_cancellation_kills_worker_immediately(tmp_path, patched_checkpoints, monkeypatch):
    spawned = _install_fake_worker(monkeypatch, synth_delay=10.0)
    seen_procs: list[subprocess.Popen | None] = []
    cancel_flag = threading.Event()

    def trigger_cancel():
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not any(p is not None for p in seen_procs):
            time.sleep(0.02)
        time.sleep(0.05)
        cancel_flag.set()

    t = threading.Thread(target=trigger_cancel, daemon=True)
    t.start()
    started = time.monotonic()
    with pytest.raises(DomainError) as exc:
        synthesize_speech(
            _request("Chậm"),
            tmp_path / "cancelled.wav",
            backend="vieneu-turbo",
            on_proc=seen_procs.append,
            cancel=cancel_flag.is_set,
        )
    elapsed = time.monotonic() - started
    t.join(timeout=2)
    assert exc.value.payload["code"] == "INTERRUPTED"
    assert elapsed < 2.0
    assert seen_procs[-1] is None
    assert any(p is not None for p in seen_procs)
    assert spawned[0]["proc"].poll() is not None
    assert tts_vieneu.warm_worker_status()["active"] is False


def test_bounded_queue_rejects_excess_concurrency(tmp_path, patched_checkpoints, monkeypatch):
    _install_fake_worker(monkeypatch, synth_delay=0.6)
    results: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()
    entered = threading.Event()

    orig_on_proc_calls = 0

    def run_one(idx: int) -> None:
        def _on_proc(proc):
            nonlocal orig_on_proc_calls
            if proc is not None:
                orig_on_proc_calls += 1
                entered.set()

        try:
            res = synthesize_speech(
                _request(f"Yêu cầu {idx}"),
                tmp_path / f"q_{idx}.wav",
                backend="vieneu-turbo",
                on_proc=_on_proc,
            )
            with lock:
                results.append(res.sha256)
        except DomainError as exc:
            with lock:
                errors.append(exc.payload["code"])

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(run_one, 0)]
        assert entered.wait(5.0)
        for i in range(1, 6):
            futures.append(pool.submit(run_one, i))
        for fut in futures:
            fut.result(timeout=15)

    assert len(results) == 4
    assert errors == ["INTERRUPTED", "INTERRUPTED"]


def test_espeak_cancel_and_job_cancel_kills_process_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(tts_espeak.shutil, "which", lambda name: sys.executable)
    real_popen = subprocess.Popen
    spawned: list[subprocess.Popen] = []

    def slow_popen(cmd, **kwargs):
        if "--version" in cmd:
            script = "import sys; sys.stdout.write('eSpeak NG text-to-speech: 1.52.0\\n')"
        else:
            script = "import time; time.sleep(10)"
        proc = real_popen([sys.executable, "-c", script], **{k: v for k, v in kwargs.items()})
        spawned.append(proc)
        return proc

    monkeypatch.setattr(tts_espeak.subprocess, "Popen", slow_popen)

    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path,))
    monkeypatch.setattr(jobs, "_MANAGER", jobs._Manager())
    try:
        proj = create_project(settings, "CancelTest", "youtube_landscape")
        accepted = speech_synthesize_impl(
            settings,
            SpeechSynthesizeIn(
                project_id=proj.project_id,
                backend="espeak-ng",
                request={"voice_id": "vi", "spans": [{"lang": "vi", "text": "Xin chào"}]},
            ),
        )
        assert accepted["ok"]
        job_id = accepted["data"]["job_id"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(spawned) < 2:
            time.sleep(0.02)
        assert len(spawned) >= 2
        time.sleep(0.05)
        jobs.cancel_job(settings, proj.project_id, job_id)
        finish_deadline = time.monotonic() + 5.0
        rec = None
        while time.monotonic() < finish_deadline:
            rec = jobs.get_job(settings, proj.project_id, job_id)
            if rec["status"] not in {"queued", "running"}:
                break
            time.sleep(0.02)
        assert rec is not None
        assert rec["status"] == "cancelled"
        assert rec["error"]["code"] == "CANCELLED"
        assert spawned[-1].poll() is not None
    finally:
        jobs._MANAGER._pool.shutdown(wait=True)


def test_real_warm_worker_script_rejects_arbitrary_ops(tmp_path, patched_checkpoints):
    model, codec, _ = patched_checkpoints
    assert "eval(" not in tts_vieneu._WARM_WORKER_SCRIPT
    assert "exec(" not in tts_vieneu._WARM_WORKER_SCRIPT

    # Inject minimal stub packages into a private temp dir only to execute _WARM_WORKER_SCRIPT itself.
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    (stub_dir / "sitecustomize.py").write_text(
        """
import importlib.metadata as md, sys, types
import numpy as np

orig_version = md.version
def fake_version(pkg):
    if pkg == "vieneu":
        return "3.8.3"
    if pkg == "sea-g2p":
        return "0.10.0"
    return orig_version(pkg)
md.version = fake_version

for name in ("huggingface_hub", "onnxruntime", "soundfile", "vieneu"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["onnxruntime"].__version__ = "1.31.0"
sys.modules["huggingface_hub"].hf_hub_download = lambda *a, **k: ""
sys.modules["soundfile"].write = lambda path, audio, sr, subtype=None: None

class FakeEngine:
    sample_rate = 48000
    def infer(self, text, voice="Minh Quân", max_chars=180, batch_size=1):
        return np.ones(120, dtype=np.float32) * 0.1

sys.modules["vieneu"].Vieneu = lambda **kw: FakeEngine()
""",
        encoding="utf-8",
    )
    staging = tmp_path / "staging"
    staging.mkdir()
    proc = subprocess.Popen(
        [
            sys.executable, "-c", tts_vieneu._WARM_WORKER_SCRIPT,
            tts_vieneu._SDK_VERSION, str(model), str(codec),
            json.dumps(tuple(tts_vieneu._CODEC_HASHES)),
            tts_vieneu._MODEL_REVISION, tts_vieneu._CODEC_REVISION, "2", str(staging),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": str(stub_dir)},
        text=True,
    )
    try:
        ready = json.loads(proc.stdout.readline())
        assert ready["ready"] is True
        proc.stdin.write(json.dumps({"op": "eval", "code": "1+1"}) + "\n")
        proc.stdin.flush()
        bad = json.loads(proc.stdout.readline())
        assert bad == {"ok": False, "error": "unsupported_op"}

        proc.stdin.write(json.dumps({"op": "ping"}) + "\n")
        proc.stdin.flush()
        assert json.loads(proc.stdout.readline()) == {"ok": True}

        proc.stdin.write(json.dumps({"op": "shutdown"}) + "\n")
        proc.stdin.flush()
        assert json.loads(proc.stdout.readline()) == {"ok": True}
        assert proc.wait(timeout=5) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_eof_on_cancel_race_raises_interrupted_without_retry(tmp_path, patched_checkpoints, monkeypatch):
    spawned = _install_fake_worker(monkeypatch)
    real_read_json = tts_vieneu._read_json_line
    cancel_flag = threading.Event()
    calls = 0

    def read_race_on_synth(proc, rx_buf, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return real_read_json(proc, rx_buf, **kwargs)
        cancel_flag.set()
        proc.kill()
        raise tts_vieneu._WorkerCrashed("worker closed stdout")

    monkeypatch.setattr(tts_vieneu, "_read_json_line", read_race_on_synth)
    with pytest.raises(DomainError) as exc:
        synthesize_speech(
            _request("Hủy đúng lúc EOF"),
            tmp_path / "race_synth.wav",
            backend="vieneu-turbo",
            cancel=cancel_flag.is_set,
        )
    assert exc.value.payload["code"] == "INTERRUPTED"
    assert len(spawned) == 1
    assert tts_vieneu.warm_worker_status()["active"] is False

    # Also verify EOF-on-cancel race during warm ping raises INTERRUPTED instead of MEDIA.
    monkeypatch.setattr(tts_vieneu, "_read_json_line", real_read_json)
    synthesize_speech(_request("Ấm"), tmp_path / "warm_ok.wav", backend="vieneu-turbo")
    cancel_ping = threading.Event()

    def read_race_on_ping(proc, rx_buf, **kwargs):
        cancel_ping.set()
        proc.kill()
        raise tts_vieneu._WorkerCrashed("worker closed stdout")

    monkeypatch.setattr(tts_vieneu, "_read_json_line", read_race_on_ping)
    with pytest.raises(DomainError) as exc2:
        synthesize_speech(
            _request("Hủy lúc ping"),
            tmp_path / "race_ping.wav",
            backend="vieneu-turbo",
            cancel=cancel_ping.is_set,
        )
    assert exc2.value.payload["code"] == "INTERRUPTED"
    assert len(spawned) == 2
    assert tts_vieneu.warm_worker_status()["active"] is False


def _real_vieneu_paths() -> tuple[str, str] | None:
    py = os.environ.get("VIDCRAFT_VIENEU_PYTHON") or "/tmp/vidcraft-wave11-vieneu-python/bin/python"
    cache = os.environ.get("VIDCRAFT_VIENEU_HUB_CACHE") or "/home/kien/.cache/huggingface/hub"
    if not (Path(py).is_file() and Path(cache).is_dir()):
        return None
    model, codec = tts_vieneu._checkpoints(Path(cache))
    if not (model.is_dir() and codec.is_dir()):
        return None
    return py, cache


@pytest.mark.skipif(
    _real_vieneu_paths() is None,
    reason="real VieNeu isolated Python and HF hub cache not present on host",
)
def test_real_vieneu_warm_reuse_and_determinism(tmp_path, monkeypatch):
    py, cache = _real_vieneu_paths()  # type: ignore[misc]
    monkeypatch.setenv("VIDCRAFT_VIENEU_PYTHON", py)
    monkeypatch.setenv("VIDCRAFT_VIENEU_HUB_CACHE", cache)
    monkeypatch.setenv("VIDCRAFT_VIENEU_IDLE_SEC", "60")

    req = TtsRequest(
        voice_id="minh-quan",
        spans=(
            TtsSpan(lang="vi", text="Xin chào, đây là "),
            TtsSpan(lang="en", text="VIDCraft warm worker."),
        ),
    )
    r1 = synthesize_speech(req, tmp_path / "real1.wav", backend="vieneu-turbo")
    st1 = tts_vieneu.warm_worker_status()
    assert st1["active"] is True
    assert st1["requests_served"] == 1
    pid1 = st1["pid"]

    r2 = synthesize_speech(req, tmp_path / "real2.wav", backend="vieneu-turbo")
    st2 = tts_vieneu.warm_worker_status()
    assert st2["active"] is True
    assert st2["pid"] == pid1
    assert st2["requests_served"] == 2
    assert r1.sha256 == r2.sha256

    with wave.open(str(r2.path), "rb") as reader:
        assert reader.getnchannels() == 1
        assert reader.getsampwidth() == 2
        assert reader.getframerate() == 48000
        assert reader.getnframes() == r2.samples > 24000

    tts_vieneu.shutdown_warm_worker()
    assert tts_vieneu.warm_worker_status()["active"] is False


def test_startup_cancel_still_pairs_proc_notification(tmp_path, patched_checkpoints, monkeypatch):
    """A cancel during worker readiness must emit on_proc(None) after on_proc(proc)."""
    _install_fake_worker(monkeypatch)
    seen_procs: list[subprocess.Popen | None] = []

    def cancel_on_ready(*args, **kwargs):
        raise tts_vieneu._WorkerCancelled()

    monkeypatch.setattr(tts_vieneu, "_read_json_line", cancel_on_ready)
    with pytest.raises(DomainError) as exc:
        synthesize_speech(
            _request("Hủy khởi động"),
            tmp_path / "cancelled_startup.wav",
            backend="vieneu-turbo",
            on_proc=seen_procs.append,
        )
    assert exc.value.payload["code"] == "INTERRUPTED"
    assert seen_procs and seen_procs[0] is not None
    assert seen_procs[-1] is None
