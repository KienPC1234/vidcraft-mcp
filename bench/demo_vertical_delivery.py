"""Build and verify a 24-second vertical edit from licensed footage.

Use --footage for a local video you have rights to use or --provider with
--provider-asset-id for licensed stock. Narration is synthesized locally
with eSpeak NG; the music is an original procedural bed.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
import soundfile as sf

from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.edit_plan import compile_brief
from vidcraft.mcp.contracts import PatchIn, QAInspectIn
from vidcraft.mcp.tools import render, timeline
from vidcraft.media.audio_dsp import decode_mono
from vidcraft.media.probe import probe
from vidcraft.providers import service
from vidcraft.providers.contracts import AcquireRequest
from vidcraft.render.captions import parse_srt
from vidcraft.settings import Settings

FPS = 30
SECONDS = 24
CUES = (
    (30, "Hãy nhìn kỹ vào từng khung hình."),
    (210, "Một nhịp cắt có thể thay đổi cả câu chuyện."),
    (390, "Phụ đề và tiếng nói cần đi cùng nhau."),
    (570, "Đoạn phim kết thúc khi nhạc dịu xuống."),
)


def authored_audio(directory: Path) -> tuple[Path, Path, list[dict]]:
    executable = shutil.which("espeak-ng")
    if executable is None:
        raise RuntimeError("Install eSpeak NG with Vietnamese voice data (vi).")
    directory.mkdir(parents=True)
    samples = []
    sample_rate = 0
    for index, (_frame, text) in enumerate(CUES):
        line = directory / f"line-{index}.wav"
        subprocess.run([executable, "-v", "vi", "-s", "148", "-w", str(line), text],
                       check=True, shell=False, capture_output=True, timeout=15)
        data, rate = sf.read(line, dtype="float32")
        if sample_rate and rate != sample_rate:
            raise RuntimeError("Narration voices use different sample rates.")
        sample_rate = rate
        samples.append(data)

    voice = np.zeros(sample_rate * SECONDS, dtype=np.float32)
    captions = []
    for (frame, text), data in zip(CUES, samples, strict=True):
        start = frame * sample_rate // FPS
        end = start + len(data)
        voice[start:end] = data * 0.65
        captions.append({
            "text": text, "lang": "vi", "start_frame": frame,
            "duration_frames": (len(data) * FPS + sample_rate - 1) // sample_rate,
        })
    voice_path = directory / "voice.wav"
    sf.write(voice_path, voice, sample_rate)

    clock = np.arange(len(voice)) / sample_rate
    bed = np.zeros_like(clock)
    for second in range(SECONDS):
        position = slice(second * sample_rate, (second + 1) * sample_rate)
        t = clock[position] - second
        frequencies = (220.0, 261.6256, 329.6276, 293.6648)
        pitch = frequencies[(second // 2) % len(frequencies)]
        envelope = np.minimum(t * 25, 1.0) * np.exp(-3 * t) * np.minimum((1 - t) * 25, 1.0)
        bed[position] = 0.06 * envelope * (
            np.sin(2 * np.pi * pitch * t) + 0.35 * np.sin(4 * np.pi * pitch * t))
    music_path = directory / "music.wav"
    sf.write(music_path, bed, sample_rate)
    return voice_path, music_path, captions


def data(response: dict) -> dict:
    if not response.get("ok"):
        raise RuntimeError(response)
    return response["data"]


def wait_for_job(settings: Settings, project_id: str, response: dict) -> dict:
    receipt = data(response)
    interval = receipt["poll_interval_ms"] / 1000
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        time.sleep(interval)
        job = data(timeline.job_get_impl(settings, project_id, receipt["job_id"]))["job"]
        if job["status"] == "completed":
            return job["artifacts"]
        if job["status"] not in {"queued", "running"}:
            raise RuntimeError(job)
    raise TimeoutError(f"Render job did not finish: {receipt['job_id']}")


def check_audio_sync(settings: Settings, output: Path, voice: Path, captions: list[dict]) -> list[int]:
    """Match 10 ms speech energy blocks across resampling and AAC encoding."""
    sample_rate = 8000
    block = sample_rate // 100
    envelopes = []
    for path in (output, voice):
        samples, _ = decode_mono(settings, path, sr=sample_rate)
        length = len(samples) // block * block
        envelopes.append(np.linalg.norm(samples[:length].reshape(-1, block), axis=1))
    actual, reference = envelopes
    offsets = []
    for cue in captions:
        start = cue["start_frame"] * 100 // FPS
        duration = cue["duration_frames"] * 100 // FPS
        template = reference[start:start + duration]
        radius = 10
        search = actual[start - radius:start + duration + radius]
        scores = np.correlate(search, template, mode="valid")
        offset = int(np.argmax(scores)) - radius
        shifted = search[offset + radius:offset + radius + len(template)]
        correlation = np.corrcoef(template, shifted)[0, 1]
        if not np.isfinite(correlation) or correlation < 0.8 or abs(offset) > 100 // FPS:
            raise RuntimeError(f"Voice/caption mismatch at frame {cue['start_frame']}: {offset}, {correlation}")
        offsets.append(offset * 10)
    return offsets


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--footage", type=Path, help="Local footage, at least 24 seconds")
    source.add_argument("--provider-asset-id", help="Provider's ID of a licensed video")
    parser.add_argument("--provider", default="internet_archive", choices=("internet_archive", "wikimedia"))
    parser.add_argument("--source-start", type=int, default=0, help="Start time in whole source seconds")
    parser.add_argument("--output", type=Path, help="New output directory (default: a temporary directory)")
    args = parser.parse_args()
    if args.source_start < 0:
        parser.error("--source-start must be nonnegative")
    root = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix="vidcraft-vertical-"))
    if args.output:
        root.mkdir(parents=True, exist_ok=False)
    roots = (root, args.footage.resolve().parent) if args.footage else (root,)
    settings = Settings(data_dir=root / "workspace", allowed_roots=roots)
    project = create_project(settings, "Vertical delivery")
    project_id = project.project_id
    trust = TrustStore(root / "trust.json")

    if args.footage:
        footage_id = ingest_local(settings, project_id, args.footage.resolve())["asset_id"]
    else:
        footage_id = service.acquire(settings, AcquireRequest(
            project_id=project_id, provider=args.provider, provider_asset_id=args.provider_asset_id,
            intended_use="personal_noncommercial", max_bytes=45_000_000, preferred_width=960,
        )).asset_id
    voice, music, captions = authored_audio(root / "authored")
    voice_id = ingest_local(settings, project_id, voice)["asset_id"]
    music_id = ingest_local(settings, project_id, music)["asset_id"]
    manifest = get_assets_manifest(settings, project_id)
    footage = manifest[footage_id]
    if footage.get("kind") != "video" or float(footage.get("duration", 0)) < args.source_start + SECONDS:
        raise RuntimeError("The demo needs at least 24 seconds of video after the start time.")
    source_rate = Fraction(footage["fps_num"], footage["fps_den"])
    source_start = round(args.source_start * source_rate)
    source_mid = round((args.source_start + 12) * source_rate)
    brief = {
        "goal": "Vertical edit with Vietnamese narration and captions",
        "lang": "vi", "aspect": "9:16", "target_duration_frames": SECONDS * FPS,
        "footage": [{"asset_id": footage_id, "src_in": source_start},
                    {"asset_id": footage_id, "src_in": source_mid}],
        "captions": captions, "duck": {"voice_track": "A1", "music_tracks": ["A2"]},
    }
    _, edl = compile_brief(brief, asset_ids=set(manifest))
    ops = [
        {"op": "add_track", "track_id": "A2", "type": "audio"},
        {"op": "insert_clip", "track_id": "A1", "asset_id": voice_id,
         "at_frame": 0, "duration_frames": SECONDS * FPS},
        {"op": "insert_clip", "track_id": "A2", "asset_id": music_id,
         "at_frame": 0, "duration_frames": SECONDS * FPS},
        *edl.to_ops(),
    ]
    patch = PatchIn(project_id=project_id, base_revision=project.revision, ops=ops,
                    request_id="vertical-delivery-layout", dry_run=True)
    data(timeline.timeline_patch_impl(settings, trust, patch))
    committed = timeline.timeline_patch_impl(settings, trust, patch.model_copy(update={"dry_run": False}))
    data(committed)

    preview = wait_for_job(settings, project_id, render.render_preview_impl(
        settings, trust, project_id, resolution="360x640", preset="veryfast"))
    storyboard = data(render.render_storyboard_impl(settings, trust, project_id, n=8))
    qa = data(render.qa_inspect_impl(settings, trust, QAInspectIn(project_id=project_id, strict=True)))
    if not qa["preflight"]["ok"]:
        raise RuntimeError(qa)
    exported = wait_for_job(settings, project_id, render.render_export_impl(
        settings, trust, project_id, strict=True, subtitles=True,
        resolution="540x960", preset="veryfast"))
    artifact = Path(exported["export"])
    subtitles = artifact.parent / f"export_r{committed['revision']}.srt"
    cues, skipped = parse_srt(subtitles.read_text(encoding="utf-8"))
    if skipped or [cue["text"] for cue in cues] != [cue["text"] for cue in captions]:
        raise RuntimeError("The SRT does not match the Vietnamese source cues.")
    if any(abs(srt["start_ms"] - 1000 * cue["start_frame"] / FPS) > 1
           for srt, cue in zip(cues, captions, strict=True)):
        raise RuntimeError("SRT start times differ from the timeline.")
    media = probe(settings, artifact)
    if (media["width"], media["height"]) != (540, 960) or not media["has_audio"]:
        raise RuntimeError(f"Incorrect export streams: {media}")
    if abs(media["duration"] - SECONDS) > 1 / FPS:
        raise RuntimeError(f"Incorrect export duration: {media['duration']}")
    offsets = check_audio_sync(settings, artifact, voice, captions)
    audio = wait_for_job(settings, project_id, render.render_export_impl(
        settings, trust, project_id, audio_only=True, strict=True))
    audio_offsets = check_audio_sync(settings, Path(audio["audio"]), voice, captions)
    for delivery in (exported, audio):
        license_report = json.loads(Path(delivery["asset_provenance"]).read_text(encoding="utf-8"))
        if {entry["asset_id"] for entry in license_report["assets"]} != {footage_id, voice_id, music_id}:
            raise RuntimeError("The delivered provenance does not match the edited sources.")
        if not Path(delivery["credits"]).is_file():
            raise RuntimeError("The delivered credit sidecar is missing.")
    report = {
        "project_id": project_id, "revision": committed["revision"], "dry_run": True,
        "storyboard": storyboard["sheet"], "preview": preview["preview"],
        "subtitles": str(subtitles), "artifacts": exported, "media": media,
        "voice_caption_offset_ms": offsets, "audio_only_voice_offset_ms": audio_offsets,
        "audio_export": audio, "preflight": qa["preflight"],
    }
    report_path = root / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(report_path)


if __name__ == "__main__":
    main()
