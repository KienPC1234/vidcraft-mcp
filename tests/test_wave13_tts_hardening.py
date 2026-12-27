"""W13-06: Cross-platform VieNeu TTS hardening, RSS lifecycle, and disk cache tests."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from vidcraft.ai import tts_vieneu
from vidcraft.ai.tts import PronunciationOverride, TtsRequest, TtsSpan, synthesize_speech
from vidcraft.app.projects import create_project
from vidcraft.app.speech import queue_speech
from vidcraft.domain.errors import DomainError
from vidcraft.settings import Settings
from vidcraft.storage import jobs

_REAL_POPEN = subprocess.Popen

_FAKE_PROTOCOL_WORKER = r"""
import json, os, sys, time, wave

mode = os.environ.get("FAKE_MODE", "normal")
if mode == "crash_startup":
    sys.exit(1)

print(json.dumps({
    "ready": True,
    "runtime": "1.31.0",
    "model_revision": sys.argv[5],
    "codec_revision": sys.argv[6],
}), flush=True)

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    op = msg.get("op")
    if op == "ping":
        print(json.dumps({"ok": True}), flush=True)
    elif op == "shutdown":
        print(json.dumps({"ok": True}), flush=True)
        break
    elif op == "synthesize":
        if mode == "crash_on_synth":
            sys.exit(1)
        delay = float(os.environ.get("FAKE_SYNTH_DELAY", "0"))
        if delay > 0:
            time.sleep(delay)
        out = msg["output"]
        samples = 4800
        with wave.open(out, "wb") as w:
            w.setparams((1, 2, 48000, samples, "NONE", "not compressed"))
            seed = sum(ord(c) for c in msg["text"]) % 200
            frame = bytes([seed & 0xFF, 0x10]) * samples
            w.writeframes(frame)
        print(json.dumps({"ok": True, "samples": samples}), flush=True)
    else:
        print(json.dumps({"ok": False, "error": "unsupported_op"}), flush=True)
"""


def _request(text: str = "Xin chào Việt Nam.", *, voice_id: str = "minh-quan") -> TtsRequest:
    return TtsRequest(voice_id=voice_id, spans=(TtsSpan(lang="vi", text=text),))


def _wait_job(settings: Settings, project_id: str, record: dict) -> dict:
    job_id = record["job_id"]
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        current = jobs.get_job(settings, project_id, job_id)
        if current["status"] not in {"queued", "running"}:
            return current
        time.sleep(0.02)
    pytest.fail(f"Job {job_id} did not finish in time")


@pytest.fixture(autouse=True)
def _cleanup_worker():
    tts_vieneu.shutdown_warm_worker()
    with tts_vieneu._SDK_CACHE_LOCK:
        tts_vieneu._SDK_AVAILABILITY_CACHE.clear()
    yield
    tts_vieneu.shutdown_warm_worker()
    with tts_vieneu._SDK_CACHE_LOCK:
        tts_vieneu._SDK_AVAILABILITY_CACHE.clear()


@pytest.fixture
def patched_checkpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cache = tmp_path / "hub"
    model, codec = tts_vieneu._checkpoints(cache)
    model_hashes: dict[str, str] = {}
    codec_hashes: dict[str, str] = {}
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


def _install_fake_worker(
    monkeypatch: pytest.MonkeyPatch,
    *,
    worker_modes: list[str] | None = None,
    synth_delay: float = 0.0,
) -> list[dict]:
    modes = list(worker_modes or ["normal"])
    spawned: list[dict] = []

    def fake_popen(cmd, **kwargs):
        idx = cmd.index("-c")
        mode = modes.pop(0) if modes else "normal"
        patched_cmd = [*cmd[: idx + 1], _FAKE_PROTOCOL_WORKER, *cmd[idx + 2 :]]
        env = dict(kwargs.get("env") or {})
        env["FAKE_MODE"] = mode
        if synth_delay:
            env["FAKE_SYNTH_DELAY"] = str(synth_delay)
        popen_kwargs = dict(kwargs)
        popen_kwargs["env"] = env
        # Strip Windows-only creationflags when running the test subprocess on POSIX.
        if os.name == "posix":
            popen_kwargs.pop("creationflags", None)
        proc = _REAL_POPEN(patched_cmd, **popen_kwargs)
        spawned.append({
            "proc": proc,
            "pid": proc.pid,
            "mode": mode,
            "cmd": cmd,
            "popen_kwargs": kwargs,
        })
        return proc

    monkeypatch.setattr(tts_vieneu.subprocess, "Popen", fake_popen)
    return spawned


def test_cross_platform_reader_thread_no_selector_and_cancel_latency():
    assert not hasattr(tts_vieneu, "selectors")

    # 1. Multi-line reads over an anonymous OS pipe (no selectors used).
    r_fd, w_fd = os.pipe()
    r_stream = os.fdopen(r_fd, "rb", buffering=0)
    w_stream = os.fdopen(w_fd, "wb", buffering=0)
    try:
        fake_proc = SimpleNamespace(stdout=r_stream, pid=os.getpid(), poll=lambda: None)
        rx_buf = bytearray()
        w_stream.write(b'{"ready":true}\n{"ok":true,"n":2}\n')
        w_stream.flush()
        assert tts_vieneu._read_json_line(
            fake_proc, rx_buf, timeout=1.0, cancel=None, max_mb=None,
        ) == {"ready": True}
        assert tts_vieneu._read_json_line(
            fake_proc, rx_buf, timeout=1.0, cancel=None, max_mb=None,
        ) == {"ok": True, "n": 2}

        # 2. Cancel latency <= 0.05s + small scheduling margin while pipe is idle.
        cancel_ev = threading.Event()

        def trigger() -> None:
            time.sleep(0.03)
            cancel_ev.set()

        t = threading.Thread(target=trigger, daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(tts_vieneu._WorkerCancelled):
            tts_vieneu._read_json_line(
                fake_proc, rx_buf, timeout=5.0, cancel=cancel_ev.is_set, max_mb=None,
            )
        elapsed = time.monotonic() - t0
        t.join(timeout=1.0)
        assert elapsed < 0.25

        # 3. EOF-on-cancel raises _WorkerCancelled rather than _WorkerCrashed.
        w_stream.close()
        with pytest.raises(tts_vieneu._WorkerCancelled):
            tts_vieneu._read_json_line(
                fake_proc, rx_buf, timeout=1.0, cancel=lambda: True, max_mb=None,
            )
    finally:
        for stream in (w_stream, r_stream):
            try:
                stream.close()
            except OSError:
                pass

    # 4. In-memory BytesIO/StringIO mocks work identically without fileno.
    mem_proc = SimpleNamespace(
        stdout=io.BytesIO(b'{"ok":true}\n'),
        pid=None,
        poll=lambda: None,
    )
    assert tts_vieneu._read_json_line(
        mem_proc, bytearray(), timeout=1.0, cancel=None, max_mb=None,
    ) == {"ok": True}

    str_proc = SimpleNamespace(
        stdout=io.StringIO('{"ok":true,"kind":"str"}\n'),
        pid=None,
        poll=lambda: None,
    )
    assert tts_vieneu._read_json_line(
        str_proc, bytearray(), timeout=1.0, cancel=None, max_mb=None,
    ) == {"ok": True, "kind": "str"}


def test_windows_mock_job_object_binding_and_teardown(tmp_path: Path, patched_checkpoints, monkeypatch):
    job_events: list[tuple[str, object]] = []

    class FakeJobObject:
        def __init__(self, *, memory_mb=None, max_processes=None, kill_on_close=True) -> None:
            job_events.append(("init", (memory_mb, kill_on_close)))

        def assign(self, proc) -> None:
            job_events.append(("assign", proc.pid))

        def terminate(self, exit_code: int = 1) -> None:
            job_events.append(("terminate", exit_code))

        def close(self) -> None:
            job_events.append(("close", None))

    spawned = _install_fake_worker(monkeypatch)
    monkeypatch.setattr(tts_vieneu, "_is_windows", lambda: True)
    monkeypatch.setattr(tts_vieneu, "WindowsJobObject", FakeJobObject)
    monkeypatch.setenv("VIDCRAFT_VIENEU_MAX_RSS_MB", "1024")
    monkeypatch.setenv("VIDCRAFT_VIENEU_IDLE_SEC", "60")

    res = synthesize_speech(_request("Kiểm tra Windows job"), tmp_path / "win.wav", backend="vieneu-turbo")
    assert res.samples == 4800
    assert len(spawned) == 1
    flags = spawned[0]["popen_kwargs"].get("creationflags", 0)
    assert flags & tts_vieneu._CREATE_NO_WINDOW
    assert flags & tts_vieneu._CREATE_NEW_PROCESS_GROUP
    assert ("init", (1024, True)) in job_events
    assert ("assign", spawned[0]["pid"]) in job_events

    # Graceful shutdown closes job cleanly without terminate.
    tts_vieneu.shutdown_warm_worker()
    assert ("close", None) in job_events

    # Force kill (used on cancel/abort) terminates job and closes handle.
    job_events.clear()
    synthesize_speech(_request("Kiểm tra force kill"), tmp_path / "win2.wav", backend="vieneu-turbo")
    tts_vieneu._WARM_WORKER.force_kill()
    assert ("terminate", 1) in job_events
    assert ("close", None) in job_events

    # Job assign OSError falls back gracefully and closes job handle without leak.
    class FailingAssignJobObject(FakeJobObject):
        def assign(self, proc) -> None:
            job_events.append(("assign_fail", proc.pid))
            raise OSError("nested job denied")

    job_events.clear()
    monkeypatch.setattr(tts_vieneu, "WindowsJobObject", FailingAssignJobObject)
    res_fb = synthesize_speech(_request("Fallback khi assign lỗi"), tmp_path / "win3.wav", backend="vieneu-turbo")
    assert res_fb.samples == 4800
    assert ("assign_fail", spawned[-1]["pid"]) in job_events
    assert ("close", None) in job_events


def test_read_json_line_drains_queued_line_after_exit(tmp_path: Path):
    r_fd, w_fd = os.pipe()
    r_stream = os.fdopen(r_fd, "rb", buffering=0)
    w_stream = os.fdopen(w_fd, "wb", buffering=0)
    try:
        # Process reports exited while one buffered JSON line is already in the reader queue.
        fake_proc = SimpleNamespace(stdout=r_stream, pid=os.getpid(), poll=lambda: 0)
        reader = tts_vieneu._PipeLineReader(r_stream)
        w_stream.write(b'{"ok":true,"drained":1}\n')
        w_stream.close()
        time.sleep(0.05)
        assert not reader.is_alive()
        assert tts_vieneu._read_json_line(
            fake_proc, bytearray(), timeout=0.5, cancel=None, max_mb=None, reader=reader,
        ) == {"ok": True, "drained": 1}
    finally:
        for s in (w_stream, r_stream):
            try:
                s.close()
            except OSError:
                pass


def test_disk_cache_rejects_bool_rate_and_purges_orphans(tmp_path: Path):
    import wave

    cache_dir = tmp_path / "tts_cache"
    cache = tts_vieneu.TtsDiskCache(cache_dir)
    key = "a" * 64
    src = tmp_path / "src.wav"
    with wave.open(str(src), "wb") as wf:
        wf.setparams((1, 2, 48000, 120, "NONE", "not compressed"))
        wf.writeframes(b"\x01\x10" * 120)

    entry = cache.put(
        key, src,
        backend="vieneu-turbo", model="m", model_version="v1",
        model_revision="r1", codec_revision="c1", voice_id="minh-quan",
        sample_rate=48000, lexicon_digest="d1",
    )
    # Bool sample_rate in meta.json must be rejected (bool is a subclass of int in Python).
    meta = json.loads(entry.meta_path.read_text(encoding="utf-8"))
    meta["sample_rate"] = True
    entry.meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert cache.get(key) is None
    assert not entry.wav_path.exists() and not entry.meta_path.exists()

    # Orphan .wav without .meta.json must be purged cleanly.
    orphan_wav = cache_dir / f"{key}.wav"
    orphan_wav.write_bytes(b"orphan")
    assert cache.get(key) is None
    assert not orphan_wav.exists()


def test_unauthorized_voice_profile_and_custom_voice_rejected(tmp_path: Path, patched_checkpoints, monkeypatch):
    spawned = _install_fake_worker(monkeypatch)
    backend = tts_vieneu.VieneuTurboTts()
    valid_spans = (TtsSpan(lang="vi", text="Xin chào"),)

    # Unknown voice preset rejected with POLICY without spawning worker.
    bad_preset = SimpleNamespace(voice_id="unapproved-speaker", rate=1.0, lexicon=())
    with pytest.raises(DomainError) as exc1:
        backend.synthesize(bad_preset, valid_spans, tmp_path / "bad1.wav")  # type: ignore[arg-type]
    assert exc1.value.payload["code"] == "POLICY"

    # Path traversal / arbitrary file path rejected with POLICY.
    bad_path = SimpleNamespace(voice_id="../voices/custom.wav", rate=1.0, lexicon=())
    with pytest.raises(DomainError) as exc2:
        backend.synthesize(bad_path, valid_spans, tmp_path / "bad2.wav")  # type: ignore[arg-type]
    assert exc2.value.payload["code"] == "POLICY"

    # Custom reference audio attribute rejected with POLICY.
    custom_ref = SimpleNamespace(voice_id="minh-quan", rate=1.0, lexicon=(), ref_audio="/tmp/clone.wav")
    with pytest.raises(DomainError) as exc3:
        backend.synthesize(custom_ref, valid_spans, tmp_path / "bad3.wav")  # type: ignore[arg-type]
    assert exc3.value.payload["code"] == "POLICY"

    # Blank voice_id rejected with SCHEMA.
    blank_voice = SimpleNamespace(voice_id="   ", rate=1.0, lexicon=())
    with pytest.raises(DomainError) as exc4:
        backend.synthesize(blank_voice, valid_spans, tmp_path / "bad4.wav")  # type: ignore[arg-type]
    assert exc4.value.payload["code"] == "SCHEMA"

    assert len(spawned) == 0


def test_content_addressed_cache_hit_miss_corrupt_recovery_and_opt_out(
    tmp_path: Path, patched_checkpoints, monkeypatch: pytest.MonkeyPatch,
):
    spawned = _install_fake_worker(monkeypatch)
    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path,))
    monkeypatch.setattr(jobs, "_MANAGER", jobs._Manager())
    try:
        proj = create_project(settings, "CacheTest", "youtube_landscape")
        secret_text = "Nội dung bí mật để kiểm tra cache."
        req = _request(secret_text)

        # 1. Cache miss -> synthesizes and populates shared_cache_dir / tts_cache.
        rec1 = _wait_job(settings, proj.project_id, queue_speech(settings, proj.project_id, req, backend="vieneu-turbo"))
        assert rec1["status"] == "completed", rec1
        assert rec1["artifacts"]["cache_hit"] is False
        assert len(spawned) == 1

        cache_dir = settings.shared_cache_dir / "tts_cache"
        wav_files = list(cache_dir.glob("*.wav"))
        meta_files = list(cache_dir.glob("*.meta.json"))
        assert len(wav_files) == 1
        assert len(meta_files) == 1
        assert list(cache_dir.glob("*.tmp")) == []
        # Secret transcript text never written into cache metadata or jobs.json.
        assert secret_text not in meta_files[0].read_text(encoding="utf-8")
        assert secret_text not in (settings.project_dir(proj.project_id) / "meta" / "jobs.json").read_text(encoding="utf-8")

        # 2. Shutdown warm worker -> second call STILL hits disk cache without spawning worker.
        tts_vieneu.shutdown_warm_worker()
        proj2 = create_project(settings, "CacheTest2", "youtube_landscape")
        rec2 = _wait_job(settings, proj2.project_id, queue_speech(settings, proj2.project_id, req, backend="vieneu-turbo"))
        assert rec2["status"] == "completed", rec2
        assert rec2["artifacts"]["cache_hit"] is True
        assert rec2["artifacts"]["sha256"] == rec1["artifacts"]["sha256"]
        assert len(spawned) == 1

        # 3. Corrupt / truncated cached WAV -> rejected transparently, re-synthesized, and healed.
        wav_files[0].write_bytes(b"RIFFcorrupt")
        rec3 = _wait_job(settings, proj2.project_id, queue_speech(settings, proj2.project_id, req, backend="vieneu-turbo"))
        assert rec3["status"] == "completed", rec3
        assert rec3["artifacts"]["cache_hit"] is False
        assert rec3["artifacts"]["sha256"] == rec1["artifacts"]["sha256"]
        assert len(spawned) == 2

        # 4. Corrupt meta.json -> rejected transparently, re-synthesized, and healed.
        meta_files[0].write_text("{broken json", encoding="utf-8")
        rec4 = _wait_job(settings, proj2.project_id, queue_speech(settings, proj2.project_id, req, backend="vieneu-turbo"))
        assert rec4["status"] == "completed", rec4
        assert rec4["artifacts"]["cache_hit"] is False
        assert len(spawned) == 2  # warm worker reused for re-synthesis

        # 5. Opt-out via use_cache=False and VIDCRAFT_TTS_CACHE=0.
        rec5 = _wait_job(
            settings, proj2.project_id,
            queue_speech(settings, proj2.project_id, req, backend="vieneu-turbo", use_cache=False),
        )
        assert rec5["status"] == "completed", rec5
        assert rec5["artifacts"]["cache_hit"] is False
        assert tts_vieneu.warm_worker_status()["requests_served"] == 3

        monkeypatch.setenv("VIDCRAFT_TTS_CACHE", "0")
        rec6 = _wait_job(
            settings, proj2.project_id,
            queue_speech(settings, proj2.project_id, req, backend="vieneu-turbo"),
        )
        assert rec6["status"] == "completed", rec6
        assert rec6["artifacts"]["cache_hit"] is False
        assert tts_vieneu.warm_worker_status()["requests_served"] == 4
    finally:
        jobs._MANAGER._pool.shutdown(wait=True)


def test_cache_key_sensitivity_across_dimensions():
    base_digest = tts_vieneu.compute_lexicon_digest(())
    k_base = tts_vieneu.compute_tts_cache_key(
        backend_id="vieneu-turbo",
        model_revision="rev1",
        codec_revision="crev1",
        voice_id="minh-quan",
        normalized_text="Tiếng Việt",
        sample_rate=48000,
        lexicon_digest=base_digest,
    )
    # NFD vs NFC normalizes identically.
    k_nfd = tts_vieneu.compute_tts_cache_key(
        backend_id="vieneu-turbo",
        model_revision="rev1",
        codec_revision="crev1",
        voice_id="minh-quan",
        normalized_text="Tie\u0302\u0301ng Vie\u0323\u0302t",
        sample_rate=48000,
        lexicon_digest=base_digest,
    )
    assert k_base == k_nfd

    lex_digest = tts_vieneu.compute_lexicon_digest((
        PronunciationOverride(
            id="ov1", version=1, term="API", reading="ây pi ai", lang="vi", approved=True,
        ),
    ))
    variants = [
        dict(cache_version="2"),
        dict(backend_id="espeak-ng"),
        dict(model_revision="rev2"),
        dict(codec_revision="crev2"),
        dict(voice_id="other"),
        dict(normalized_text="Tiếng Anh"),
        dict(sample_rate=22050),
        dict(lexicon_digest=lex_digest),
    ]
    base_args = dict(
        cache_version="1",
        backend_id="vieneu-turbo",
        model_revision="rev1",
        codec_revision="crev1",
        voice_id="minh-quan",
        normalized_text="Tiếng Việt",
        sample_rate=48000,
        lexicon_digest=base_digest,
    )
    keys = {
        tts_vieneu.compute_tts_cache_key(**{**base_args, **override})
        for override in variants
    }
    assert k_base not in keys
    assert len(keys) == len(variants)


def test_rss_cap_env_monitor_and_post_synthesis_recycle(
    tmp_path: Path, patched_checkpoints, monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("VIDCRAFT_VIENEU_MAX_RSS_MB", raising=False)
    monkeypatch.delenv("VIDCRAFT_VIENEU_MAX_MB", raising=False)
    assert tts_vieneu._max_rss_mb() == 3072

    monkeypatch.setenv("VIDCRAFT_VIENEU_MAX_RSS_MB", "2048")
    assert tts_vieneu._max_rss_mb() == 2048
    monkeypatch.setenv("VIDCRAFT_VIENEU_MAX_RSS_MB", "0")
    assert tts_vieneu._max_rss_mb() is None

    # 1. Post-synthesis RSS > cap_mb delivers valid audio AND recycles worker cleanly.
    spawned = _install_fake_worker(monkeypatch)
    monkeypatch.setenv("VIDCRAFT_VIENEU_MAX_RSS_MB", "500")
    monkeypatch.setenv("VIDCRAFT_VIENEU_IDLE_SEC", "60")

    rss_calls = 0

    def fake_rss_post_exceeds(pid: int) -> float:
        nonlocal rss_calls
        rss_calls += 1
        # During startup/synthesize polling return safe RSS; right after copyfile return > 500 MiB.
        return 620.0 if rss_calls >= 3 else 120.0

    monkeypatch.setattr(tts_vieneu, "process_rss_mb", fake_rss_post_exceeds)
    res1 = synthesize_speech(_request("Kiểm tra recycle"), tmp_path / "rec1.wav", backend="vieneu-turbo")
    assert res1.samples == 4800
    st1 = tts_vieneu.warm_worker_status()
    assert st1["active"] is False
    assert st1["rss_recycles"] >= 1

    # Next request spawns a brand new worker PID.
    rss_calls = 0
    monkeypatch.setattr(tts_vieneu, "process_rss_mb", lambda pid: 120.0)
    synthesize_speech(_request("Worker mới"), tmp_path / "rec2.wav", backend="vieneu-turbo")
    assert len(spawned) == 2
    assert spawned[0]["pid"] != spawned[1]["pid"]

    # 2. Mid-inference RSS > cap_mb fails with MEDIA and kills worker.
    monkeypatch.setattr(tts_vieneu, "process_rss_mb", lambda pid: 999.0)
    with pytest.raises(DomainError) as exc:
        synthesize_speech(_request("Quá RAM"), tmp_path / "oom.wav", backend="vieneu-turbo")
    assert exc.value.payload["code"] == "MEDIA"
    assert tts_vieneu.warm_worker_status()["active"] is False


def test_concurrent_determinism_crash_recovery_and_cancel(
    tmp_path: Path, patched_checkpoints, monkeypatch: pytest.MonkeyPatch,
):
    spawned = _install_fake_worker(monkeypatch, worker_modes=["normal", "crash_on_synth", "normal"])
    monkeypatch.setenv("VIDCRAFT_VIENEU_IDLE_SEC", "60")

    texts = ["Câu A", "Câu B", "Câu A", "Câu B"]

    def run_item(idx: int):
        return synthesize_speech(
            _request(texts[idx]),
            tmp_path / f"conc_{idx}.wav",
            backend="vieneu-turbo",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_item, range(4)))

    assert len(spawned) == 1
    assert results[0].sha256 == results[2].sha256
    assert results[1].sha256 == results[3].sha256
    assert results[0].sha256 != results[1].sha256
    assert tts_vieneu.warm_worker_status()["requests_served"] == 4

    # Crash recovery: kill current worker PID, next request auto-recovers with matching SHA-256.
    old_pid = spawned[0]["pid"]
    os.kill(old_pid, 9)
    time.sleep(0.05)
    recovered = synthesize_speech(_request("Câu A"), tmp_path / "rec.wav", backend="vieneu-turbo")
    assert recovered.sha256 == results[0].sha256
    assert tts_vieneu.warm_worker_status()["pid"] != old_pid

    # Mid-inference cancel: slow worker killed immediately.
    tts_vieneu.shutdown_warm_worker()
    _install_fake_worker(monkeypatch, synth_delay=8.0)
    cancel_ev = threading.Event()
    seen: list[subprocess.Popen | None] = []

    def cancel_soon() -> None:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not any(p is not None for p in seen):
            time.sleep(0.01)
        time.sleep(0.05)
        cancel_ev.set()

    t = threading.Thread(target=cancel_soon, daemon=True)
    t.start()
    t0 = time.monotonic()
    with pytest.raises(DomainError) as exc:
        synthesize_speech(
            _request("Hủy giữa chừng"),
            tmp_path / "cancel.wav",
            backend="vieneu-turbo",
            on_proc=seen.append,
            cancel=cancel_ev.is_set,
        )
    elapsed = time.monotonic() - t0
    t.join(timeout=1.0)
    assert exc.value.payload["code"] == "INTERRUPTED"
    assert elapsed < 1.5
    assert tts_vieneu.warm_worker_status()["active"] is False


def _real_vieneu_ready() -> tuple[str, str] | None:
    if os.environ.get("VIDCRAFT_TEST_VIENEU") != "1":
        return None
    py = os.environ.get("VIDCRAFT_VIENEU_PYTHON") or "/tmp/vidcraft-wave11-vieneu-python/bin/python"
    cache = os.environ.get("VIDCRAFT_VIENEU_HUB_CACHE") or "/home/kien/.cache/huggingface/hub"
    if not (Path(py).is_file() and Path(cache).is_dir()):
        return None
    model, codec = tts_vieneu._checkpoints(Path(cache))
    if not (model.is_dir() and codec.is_dir()):
        return None
    return py, cache


@pytest.mark.skipif(
    _real_vieneu_ready() is None,
    reason="requires VIDCRAFT_TEST_VIENEU=1 with pinned local VieNeu python and HF hub cache",
)
def test_real_vieneu_hardening_cache_and_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    py, cache = _real_vieneu_ready()  # type: ignore[misc]
    monkeypatch.setenv("VIDCRAFT_VIENEU_PYTHON", py)
    monkeypatch.setenv("VIDCRAFT_VIENEU_HUB_CACHE", cache)
    monkeypatch.setenv("VIDCRAFT_VIENEU_IDLE_SEC", "60")
    monkeypatch.delenv("VIDCRAFT_TTS_CACHE", raising=False)

    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path,))
    monkeypatch.setattr(jobs, "_MANAGER", jobs._Manager())
    try:
        proj = create_project(settings, "RealVieNeuW13", "youtube_landscape")
        req = TtsRequest(
            voice_id="minh-quan",
            spans=(
                TtsSpan(lang="vi", text="Xin chào, kiểm tra bộ nhớ đệm "),
                TtsSpan(lang="en", text="VIDCraft TTS."),
            ),
        )
        raw = synthesize_speech(req, tmp_path / "raw.wav", backend="vieneu-turbo")
        st = tts_vieneu.warm_worker_status()
        assert st["active"] is True
        assert st["max_rss_mb"] == 3072

        # Queue speech miss -> stores verified PCM16 WAV in shared_cache_dir / tts_cache.
        rec_miss = _wait_job(settings, proj.project_id, queue_speech(settings, proj.project_id, req, backend="vieneu-turbo"))
        assert rec_miss["status"] == "completed", rec_miss
        assert rec_miss["artifacts"]["cache_hit"] is False
        assert rec_miss["artifacts"]["sha256"] == raw.sha256

        # Queue speech hit after shutting down worker.
        tts_vieneu.shutdown_warm_worker()
        rec_hit = _wait_job(settings, proj.project_id, queue_speech(settings, proj.project_id, req, backend="vieneu-turbo"))
        assert rec_hit["status"] == "completed", rec_hit
        assert rec_hit["artifacts"]["cache_hit"] is True
        assert rec_hit["artifacts"]["sha256"] == raw.sha256
        assert tts_vieneu.warm_worker_status()["active"] is False

        # Opt-out bypasses disk cache cleanly.
        rec_nocache = _wait_job(
            settings, proj.project_id,
            queue_speech(settings, proj.project_id, req, backend="vieneu-turbo", use_cache=False),
        )
        assert rec_nocache["status"] == "completed", rec_nocache
        assert rec_nocache["artifacts"]["cache_hit"] is False
        assert rec_nocache["artifacts"]["sha256"] == raw.sha256

        # Mid-inference cancel kills real VieNeu worker promptly.
        cancel_ev = threading.Event()
        seen: list[subprocess.Popen | None] = []

        def trigger_cancel() -> None:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not any(p is not None for p in seen):
                time.sleep(0.01)
            time.sleep(0.05)
            cancel_ev.set()

        t = threading.Thread(target=trigger_cancel, daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(DomainError) as exc:
            synthesize_speech(
                _request("Một câu đủ dài để kiểm tra hủy giữa chừng trên worker thật của hệ thống."),
                tmp_path / "real_cancel.wav",
                backend="vieneu-turbo",
                on_proc=seen.append,
                cancel=cancel_ev.is_set,
            )
        cancel_elapsed = time.monotonic() - t0
        t.join(timeout=2.0)
        assert exc.value.payload["code"] == "INTERRUPTED"
        assert cancel_elapsed < 2.0
        assert tts_vieneu.warm_worker_status()["active"] is False
    finally:
        jobs._MANAGER._pool.shutdown(wait=True)
