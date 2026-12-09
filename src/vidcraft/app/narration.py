"""Plan a fixed scene's narration and segment caption using verified PCM audio."""
from __future__ import annotations

import hashlib
import math
import os
import tempfile
import unicodedata
import wave
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vidcraft.app.assets import _resolve_asset, get_assets_manifest
from vidcraft.domain.errors import err, require_revision
from vidcraft.domain.language import LanguageTag
from vidcraft.domain.models import Clip, Project, Track
from vidcraft.domain.operations import (
    AddText,
    CaptionWords,
    InsertClip,
    NewClipId,
    RemoveClip,
    ReplaceClip,
    SetCaptionFont,
    SetVcmProps,
    TrimClip,
)
from vidcraft.settings import Settings, is_path_allowed
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project

MAX_PCM_BYTES = 64 * 1024 * 1024
MAX_NARRATION_SECONDS = 120
Sha256 = Annotated[str, Field(pattern=r"^[a-fA-F0-9]{64}$")]
_SENTENCE_END_CHARS = frozenset(".!?…`。！？")
_CLOSING_QUOTE_CHARS = "\"'”’»)]}"


class AlignedWordIn(BaseModel):
    """Validated word-level timing aligned to a narration WAV."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    start_ms: int = Field(ge=0, strict=True)
    end_ms: int = Field(gt=0, strict=True)
    lang: LanguageTag | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    aligned: bool = True

    @model_validator(mode="after")
    def _validate_word(self) -> AlignedWordIn:
        if not self.text.strip() or any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in self.text):
            raise ValueError("Aligned word text must be non-empty printable text")
        if self.end_ms <= self.start_ms:
            raise ValueError("Aligned word end_ms must be greater than start_ms")
        return self


class NarrationCueSpec(BaseModel):
    """Typed narration-driven cue projected into timeline and VCM local frames."""

    model_config = ConfigDict(extra="forbid")

    cue_id: str = Field(min_length=1, max_length=64)
    trigger_kind: Literal["term", "sentence", "word_index"] = "term"
    match_text: str = ""
    occurrence: int = Field(default=0, ge=0, strict=True)
    word_index: int | None = Field(default=None, ge=0, strict=True)
    lead_frames: int = Field(default=0, ge=-300, le=300, strict=True)
    hold_frames: int = Field(default=12, ge=1, le=3600, strict=True)
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_cue(self) -> NarrationCueSpec:
        if not self.cue_id.strip():
            raise ValueError("cue_id must be non-empty")
        if self.trigger_kind == "term" and not self.match_text.strip():
            raise ValueError("term cue requires non-empty match_text")
        if self.trigger_kind == "word_index" and self.word_index is None:
            raise ValueError("word_index cue requires word_index")
        return self


class NarrationLanguageSpan(BaseModel):
    """Half-open Python Unicode character offsets into the displayed script."""

    model_config = ConfigDict(extra="forbid")

    start_char: int = Field(ge=0, strict=True)
    end_char: int = Field(gt=0, strict=True)
    lang: LanguageTag


class NarrationSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_clip_id: NewClipId
    start_frame: int = Field(ge=0, strict=True)
    end_frame: int = Field(gt=0, strict=True)
    audio_track_id: str = Field(min_length=1, max_length=64)
    caption_track_id: str = Field(min_length=1, max_length=64)
    audio_clip_id: NewClipId
    caption_clip_id: NewClipId
    asset_id: str = Field(min_length=1, max_length=128)
    asset_sha256: Sha256
    script: str = Field(min_length=1, max_length=4000)
    lang: LanguageTag
    language_spans: list[NarrationLanguageSpan] = Field(default_factory=list, max_length=128)
    previous_audio_asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    caption_style_id: str | None = Field(default=None, min_length=1, max_length=128)
    word_timings: list[AlignedWordIn] | None = None
    alignment_backend: str | None = Field(default=None, min_length=1, max_length=64)
    target_vcm_clip_id: NewClipId | None = None
    animation_cues: list[NarrationCueSpec] = Field(default_factory=list, max_length=128)
    align_with_backend: bool = False

    @model_validator(mode="after")
    def _validate_anchors_and_script(self) -> NarrationSlot:
        if self.end_frame <= self.start_frame:
            raise ValueError("The narration slot needs a nonempty half-open frame interval")
        if len({self.scene_clip_id, self.audio_clip_id, self.caption_clip_id}) != 3:
            raise ValueError("Scene, narration and caption clip IDs must differ")
        if self.audio_track_id == self.caption_track_id:
            raise ValueError("Narration and captions require different tracks")
        if not self.script.strip() or any(
            unicodedata.category(char) in {"Cc", "Cs"} and char not in "\r\n\t" for char in self.script
        ):
            raise ValueError("The narration script must be nonblank text")
        end = 0
        for span in self.language_spans:
            if span.start_char != end or not span.start_char < span.end_char <= len(self.script):
                raise ValueError("Language spans must cover the original script in order and without gaps")
            end = span.end_char
        if self.language_spans and end != len(self.script):
            raise ValueError("Language spans must cover the original script in order and without gaps")
        if len({cue.cue_id for cue in self.animation_cues}) != len(self.animation_cues):
            raise ValueError("animation_cues cue_id values must be unique")
        return self


class NarrationTiming(BaseModel):
    samples: int
    sample_rate: int
    channels: int
    duration_frames: int
    start_frame: int
    end_frame: int
    rounding: Literal["ceil_to_project_frame"] = "ceil_to_project_frame"
    caption_end_slack_num: int
    caption_end_slack_den: int
    timing_confidence: Literal["measured_pcm_samples", "forced_alignment_and_pcm"] = "measured_pcm_samples"
    word_timing: list[dict[str, Any]] | None = None
    alignment_backend: str | None = None
    animation_cues: list[dict[str, Any]] = Field(default_factory=list)


class NarrationPlan(BaseModel):
    slot: NarrationSlot
    mode: Literal["create", "replace"]
    base_revision: int
    max_duration_frames: int
    timing: NarrationTiming


def _verified_pcm_info(settings: Settings, project_id: str, slot: NarrationSlot) -> tuple[Path, int, int, int]:
    expected = slot.asset_sha256.lower()
    info = get_assets_manifest(settings, project_id).get(slot.asset_id)
    if info is None:
        raise err("NOT_FOUND", "Narration must reference an ingested audio asset",
                  location={"asset_id": slot.asset_id})
    if info.get("kind") != "audio" or info.get("media_mode") != "copy" or not info.get("rel"):
        raise err("UNSUPPORTED", "Narration requires a copy-ingested PCM WAV audio asset",
                  location={"asset_id": slot.asset_id})
    if info.get("sha256") != expected:
        raise err("CONFLICT", "Narration source hash does not match its ingest record",
                  location={"asset_id": slot.asset_id})
    path = _resolve_asset(settings, project_id, info)
    source_root = settings.data_dir.resolve() / project_id / "source"
    if (source_root.resolve() != source_root or not path.is_relative_to(source_root)
            or path.suffix.lower() != ".wav"):
        raise err("POLICY", "Narration audio must be a project-owned WAV under source/",
                  location={"asset_id": slot.asset_id})
    try:
        if not path.is_file() or not 0 < path.stat().st_size <= MAX_PCM_BYTES:
            raise ValueError("Missing or oversized source")
        with path.open("rb", buffering=0) as raw:
            opened = os.fstat(raw.fileno())
            if not 0 < opened.st_size <= MAX_PCM_BYTES:
                raise ValueError("Missing or oversized open source")
            digest = hashlib.sha256()
            remaining = opened.st_size
            while remaining:
                chunk = raw.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise err("CONFLICT", "Narration source changed during verification",
                              location={"asset_id": slot.asset_id})
                digest.update(chunk)
                remaining -= len(chunk)
            if raw.read(1):
                raise err("CONFLICT", "Narration source changed during verification",
                          location={"asset_id": slot.asset_id})
            if digest.hexdigest() != expected:
                raise err("CONFLICT", "Narration source bytes changed after ingest",
                          location={"asset_id": slot.asset_id})
            raw.seek(0)
            with wave.open(raw, "rb") as pcm:
                samples, rate, channels = pcm.getnframes(), pcm.getframerate(), pcm.getnchannels()
                stride = pcm.getsampwidth() * channels
                if (samples <= 0 or rate <= 0 or samples > rate * MAX_NARRATION_SECONDS
                        or channels not in (1, 2) or pcm.getsampwidth() != 2
                        or samples * stride > opened.st_size):
                    raise ValueError("Invalid or oversized PCM16")
                remaining = samples
                while remaining:
                    count = min(remaining, 65_536)
                    if len(pcm.readframes(count)) != count * stride:
                        raise ValueError("Truncated PCM")
                    remaining -= count
            latest = os.fstat(raw.fileno())
        if (not os.path.samestat(opened, path.stat())
                or (opened.st_size, opened.st_mtime_ns) != (latest.st_size, latest.st_mtime_ns)):
            raise err("CONFLICT", "Narration source changed during verification",
                      location={"asset_id": slot.asset_id})
    except (OSError, ValueError, EOFError, wave.Error):
        raise err("MEDIA", "Cannot verify a bounded, mono or stereo PCM16 WAV narration asset",
                  location={"asset_id": slot.asset_id}) from None
    return path, samples, rate, channels


def _verified_pcm(settings: Settings, project_id: str, slot: NarrationSlot) -> tuple[int, int, int]:
    _path, samples, rate, channels = _verified_pcm_info(settings, project_id, slot)
    return samples, rate, channels


def _require_scene(project: Project, slot: NarrationSlot) -> None:
    try:
        track, scene = project.find_clip(slot.scene_clip_id)
    except KeyError:
        raise err("NOT_FOUND", "Narration scene anchor does not exist",
                  location={"clip_id": slot.scene_clip_id}) from None
    if (track.type != "video" or track.muted or not scene.enabled
            or not scene.start_frame <= slot.start_frame < slot.end_frame <= scene.start_frame + scene.duration_frames):
        raise err("CONFLICT", "Narration slot must be inside its enabled video scene",
                  location={"clip_id": slot.scene_clip_id, "start_frame": slot.start_frame,
                            "end_frame": slot.end_frame})
    if any(scene.id in (transition.left_clip_id, transition.right_clip_id) for transition in project.transitions):
        raise err("UNSUPPORTED", "Fixed narration slots on transition sides require separate timing verification",
                  location={"clip_id": scene.id})


def _track(project: Project, track_id: str, kind: str) -> Track:
    try:
        track = project.track(track_id)
    except KeyError:
        raise err("NOT_FOUND", "Narration target track does not exist", location={"track_id": track_id}) from None
    if track.type != kind or track.muted or track.locked:
        raise err("CONFLICT", "Narration target track must have the requested type and be active and unlocked",
                  location={"track_id": track_id}, details={"expected_type": kind})
    return track


def _peer(project: Project, track: Track, clip_id: str, slot: NarrationSlot) -> Clip | None:
    try:
        owner, peer = project.find_clip(clip_id)
    except KeyError:
        peer = None
    if slot.previous_audio_asset_id is None:
        if peer is not None:
            raise err("CONFLICT", "A new narration anchor already exists", location={"clip_id": clip_id})
    elif (peer is None or owner.id != track.id or not peer.enabled or peer.start_frame != slot.start_frame
          or not 0 < peer.duration_frames <= slot.end_frame - slot.start_frame):
        raise err("CONFLICT", "An existing narration anchor does not match the requested slot",
                  location={"clip_id": clip_id, "track_id": track.id})
    for clip in track.clips:
        if (clip.id != clip_id and clip.enabled and
                clip.start_frame < slot.end_frame and slot.start_frame < clip.start_frame + clip.duration_frames):
            raise err("CONFLICT", "The fixed narration slot overlaps another clip on the target track",
                      location={"clip_id": clip.id, "track_id": track.id},
                      suggestions=[{"action": "choose_a_shorter_or_different_slot"}])
    return peer


def _timing(project: Project, slot: NarrationSlot, samples: int, rate: int, channels: int) -> NarrationTiming:
    fps = Fraction(project.timebase.fps_num, project.timebase.fps_den)
    source_seconds = Fraction(samples, rate)
    duration = math.ceil(source_seconds * fps)
    max_duration = slot.end_frame - slot.start_frame
    if duration > max_duration:
        actual_seconds = round(float(source_seconds), 4)
        available_seconds = round(float(Fraction(max_duration, 1) / fps), 4)
        raise err(
            "CONFLICT",
            "Verified narration is longer than the fixed scene slot",
            location={"clip_id": slot.scene_clip_id},
            details={
                "required_frames": duration,
                "actual_duration_frames": duration,
                "available_frames": max_duration,
                "available_duration_frames": max_duration,
                "overflow_frames": duration - max_duration,
                "actual_seconds": actual_seconds,
                "available_seconds": available_seconds,
                "requires_approval": True,
            },
            suggestions=[
                {"action": "extend_scene_slot", "required_end_frame": slot.start_frame + duration},
                {"action": "shorten_or_regenerate_narration"},
                {"action": "split_across_scenes"},
            ],
        )
    slack = Fraction(duration, 1) / fps - source_seconds
    return NarrationTiming(samples=samples, sample_rate=rate, channels=channels,
                           duration_frames=duration, start_frame=slot.start_frame,
                           end_frame=slot.start_frame + duration,
                           caption_end_slack_num=slack.numerator, caption_end_slack_den=slack.denominator)


def _clean_match_form(text: str) -> str:
    nfc = unicodedata.normalize("NFC", text).casefold()
    return "".join(ch for ch in nfc if unicodedata.category(ch)[0] in ("L", "N"))


def _hash_hex(value: str) -> str:
    raw = str(value or "").strip().lower()
    if raw.startswith("sha256:"):
        raw = raw[len("sha256:"):]
    if len(raw) == 64 and all(ch in "0123456789abcdef" for ch in raw):
        return raw
    return ""


def _validate_word_timings(
    words: list[AlignedWordIn],
    samples: int,
    rate: int,
    audio_clip_id: str,
) -> None:
    max_word_ms = math.ceil(Fraction(samples * 1000, rate)) + 50
    prev_end = 0
    for idx, word in enumerate(words):
        if word.end_ms <= word.start_ms:
            raise err(
                "SCHEMA",
                "word_timings must have end_ms > start_ms",
                location={"audio_clip_id": audio_clip_id},
                details={"word_index": idx, "start_ms": word.start_ms, "end_ms": word.end_ms},
            )
        if idx > 0 and word.start_ms < prev_end:
            raise err(
                "SCHEMA",
                "word_timings must be strictly sorted and non-overlapping",
                location={"audio_clip_id": audio_clip_id},
                details={"word_index": idx, "start_ms": word.start_ms, "prev_end_ms": prev_end},
            )
        if word.end_ms > max_word_ms:
            raise err(
                "SCHEMA",
                "word_timings exceed verified PCM audio duration",
                location={"audio_clip_id": audio_clip_id},
                details={"word_index": idx, "end_ms": word.end_ms, "max_word_ms": max_word_ms},
            )
        prev_end = word.end_ms


def _resolve_vcm_target(project: Project, slot: NarrationSlot) -> Clip | None:
    if slot.target_vcm_clip_id is not None:
        try:
            track, clip = project.find_clip(slot.target_vcm_clip_id)
        except KeyError:
            raise err(
                "NOT_FOUND",
                "Target VCM clip does not exist",
                location={"clip_id": slot.target_vcm_clip_id},
            ) from None
        if clip.vcm is None:
            raise err(
                "SCHEMA",
                "target_vcm_clip_id must reference a VCM clip",
                location={"clip_id": clip.id},
            )
        if track.type not in ("video", "overlay") or track.muted or track.locked or not clip.enabled:
            raise err(
                "CONFLICT",
                "Target VCM clip must be enabled on an active, unlocked video or overlay track",
                location={"clip_id": clip.id, "track_id": track.id},
            )
        return clip
    _, scene = project.find_clip(slot.scene_clip_id)
    if scene.vcm is not None:
        return scene
    return None


def _resolve_vcm_timing(settings: Settings, project: Project, vcm_clip: Clip) -> tuple[Fraction, int]:
    assert vcm_clip.vcm is not None
    project_fps = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
    vcm_ref = vcm_clip.vcm
    target_hash = _hash_hex(vcm_ref.module_hash)
    fallback_dur = int(vcm_ref.local_offset_frames) + int(vcm_clip.src_in) + int(vcm_clip.duration_frames)
    modules_dir = settings.project_dir(project.project_id) / ".vidcraft" / "modules"
    if modules_dir.is_symlink() or not modules_dir.is_dir():
        return project_fps, fallback_dur
    project_dir = settings.project_dir(project.project_id).resolve()
    resolved_modules = modules_dir.resolve()
    if not resolved_modules.is_relative_to(project_dir) or not is_path_allowed(settings, resolved_modules):
        return project_fps, fallback_dur

    from vidcraft.codevideo.build import requires_toolchain
    from vidcraft.codevideo.package import build_package, inspect_package

    entries = [
        entry for entry in sorted(modules_dir.iterdir(), key=lambda item: item.name)
        if not entry.name.startswith(".") and not entry.is_symlink() and is_path_allowed(settings, entry)
    ]

    def _from_info(info: dict[str, Any]) -> tuple[Fraction, int] | None:
        manifest = info.get("manifest")
        if manifest is None or manifest.id != vcm_ref.module_id:
            return None
        if target_hash and _hash_hex(info.get("sha256", "")) != target_hash:
            return None
        comp_fps = Fraction(manifest.canvas.fps.num, max(manifest.canvas.fps.den, 1))
        manifest_dur = int(manifest.canvas.duration_frames)
        if manifest_dur > 0:
            return comp_fps, manifest_dur
        scaled_dur = int(vcm_ref.local_offset_frames) + math.ceil(
            Fraction(vcm_clip.src_in + vcm_clip.duration_frames) * comp_fps / project_fps
        )
        return comp_fps, scaled_dur

    for entry in entries:
        if entry.is_file() and entry.suffix.lower() == ".vcm":
            try:
                resolved = _from_info(inspect_package(entry))
            except Exception:  # noqa: BLE001 — broken neighbour package never hides valid module
                continue
            if resolved is not None:
                return resolved

    for entry in entries:
        if not entry.is_dir() or not (entry / "manifest.json").is_file():
            continue
        try:
            if requires_toolchain(entry):
                continue
            with tempfile.TemporaryDirectory(prefix="vidcraft-vcm-narration-") as td:
                built = Path(td) / f"{entry.name or 'module'}.vcm"
                build_package(entry, built)
                resolved = _from_info(inspect_package(built))
        except Exception:  # noqa: BLE001 — broken source dir never breaks fallback
            continue
        if resolved is not None:
            return resolved

    return project_fps, fallback_dur


def _ms_to_project_interval(start_frame: int, project_fps: Fraction, start_ms: int, end_ms: int) -> tuple[int, int]:
    proj_start = start_frame + math.floor(Fraction(start_ms, 1000) * project_fps)
    proj_end = max(proj_start + 1, start_frame + math.ceil(Fraction(end_ms, 1000) * project_fps))
    return proj_start, proj_end


def _project_to_vcm_local(
    proj_start: int,
    proj_end: int,
    vcm_clip: Clip,
    comp_fps: Fraction,
    project_fps: Fraction,
    comp_duration: int,
    *,
    lead_frames: int = 0,
    hold_frames: int = 0,
) -> tuple[int, int]:
    assert vcm_clip.vcm is not None
    clip_start = int(vcm_clip.start_frame)
    clip_end = clip_start + int(vcm_clip.duration_frames)
    if proj_end <= clip_start:
        return 0, 0
    if proj_start >= clip_end:
        bounded_end = max(0, comp_duration)
        return bounded_end, bounded_end

    clipped_start = max(proj_start, clip_start)
    clipped_end = min(proj_end, clip_end)
    offset = int(vcm_clip.vcm.local_offset_frames)
    s_val = Fraction(clipped_start - clip_start + vcm_clip.src_in) * comp_fps / project_fps
    e_last_val = Fraction(clipped_end - 1 - clip_start + vcm_clip.src_in) * comp_fps / project_fps
    raw_start = offset + math.floor(s_val) + lead_frames
    raw_end = offset + math.floor(e_last_val) + 1 + hold_frames
    if raw_end <= 0:
        return 0, 0
    if comp_duration <= 0:
        clamped_start = max(0, raw_start)
        return clamped_start, max(clamped_start + 1, raw_end)
    local_start = max(0, min(comp_duration, raw_start))
    if local_start >= comp_duration:
        return comp_duration, comp_duration
    local_end = min(comp_duration, max(local_start + 1, raw_end))
    return local_start, local_end


def _sentence_spans(words: list[AlignedWordIn]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start = 0
    for idx, word in enumerate(words):
        trimmed = word.text.rstrip().rstrip(_CLOSING_QUOTE_CHARS)
        if trimmed and trimmed[-1] in _SENTENCE_END_CHARS:
            spans.append((start, idx + 1))
            start = idx + 1
    if start < len(words):
        spans.append((start, len(words)))
    return spans


def _match_cue_words(cue: NarrationCueSpec, words: list[AlignedWordIn]) -> tuple[int, int, str]:
    if cue.trigger_kind == "word_index":
        assert cue.word_index is not None
        if cue.word_index >= len(words):
            raise err(
                "SCHEMA",
                f"Animation cue {cue.cue_id!r} word_index {cue.word_index} is out of range",
                location={"cue_id": cue.cue_id},
                details={"word_index": cue.word_index, "word_count": len(words)},
            )
        return cue.word_index, cue.word_index + 1, words[cue.word_index].text

    if cue.trigger_kind == "sentence":
        spans = _sentence_spans(words)
        query = unicodedata.normalize("NFC", cue.match_text.strip()).casefold()
        if query:
            matched_spans = [
                (st, en) for st, en in spans
                if query in unicodedata.normalize("NFC", " ".join(w.text for w in words[st:en])).casefold()
            ]
        else:
            matched_spans = spans
        if cue.occurrence >= len(matched_spans):
            raise err(
                "NOT_FOUND",
                f"Animation cue {cue.cue_id!r} sentence occurrence {cue.occurrence} did not match",
                location={"cue_id": cue.cue_id},
                details={"match_text": cue.match_text, "occurrence": cue.occurrence, "matches_found": len(matched_spans)},
            )
        st, en = matched_spans[cue.occurrence]
        return st, en, " ".join(w.text for w in words[st:en])

    term_tokens = [tok for raw in cue.match_text.split() if (tok := _clean_match_form(raw))]
    word_tokens = [_clean_match_form(w.text) for w in words]
    matches: list[tuple[int, int]] = []
    if term_tokens:
        k = len(term_tokens)
        for idx in range(len(word_tokens) - k + 1):
            if word_tokens[idx:idx + k] == term_tokens:
                matches.append((idx, idx + k))
        if not matches and k == 1:
            needle = term_tokens[0]
            for idx, wt in enumerate(word_tokens):
                if needle in wt:
                    matches.append((idx, idx + 1))
    else:
        raw_needle = unicodedata.normalize("NFC", cue.match_text.strip()).casefold()
        for idx, w in enumerate(words):
            if raw_needle in unicodedata.normalize("NFC", w.text).casefold():
                matches.append((idx, idx + 1))

    if cue.occurrence >= len(matches):
        raise err(
            "NOT_FOUND",
            f"Animation cue {cue.cue_id!r} term {cue.match_text!r} (occurrence {cue.occurrence}) did not match",
            location={"cue_id": cue.cue_id},
            details={"match_text": cue.match_text, "occurrence": cue.occurrence, "matches_found": len(matches)},
        )
    st, en = matches[cue.occurrence]
    return st, en, " ".join(w.text for w in words[st:en])


def plan_narration(settings: Settings, project_id: str, base_revision: int,
                   slot: NarrationSlot) -> tuple[NarrationPlan, list[dict]]:
    """Return typed ops only. The timeline transaction is their only writer."""
    with project_lock(settings, project_id):
        try:
            project = load_project(settings, project_id, recover=False)
        except FileNotFoundError:
            raise err("NOT_FOUND", "Narration project does not exist", location={"project_id": project_id}) from None
        require_revision(project_id, project.revision, base_revision)
        _require_scene(project, slot)
        audio = _peer(project, _track(project, slot.audio_track_id, "audio"), slot.audio_clip_id, slot)
        caption = _peer(project, _track(project, slot.caption_track_id, "text"), slot.caption_clip_id, slot)
        wav_path, samples, rate, channels = _verified_pcm_info(settings, project_id, slot)
        timing = _timing(project, slot, samples, rate, channels)
        vcm_clip = _resolve_vcm_target(project, slot)

        if slot.animation_cues and not slot.word_timings and not slot.align_with_backend:
            raise err(
                "SCHEMA",
                "Animation cues require validated word_timings (never fabricated from sentence timing)",
                location={"audio_clip_id": slot.audio_clip_id},
            )

        words: list[AlignedWordIn] | None = None
        resolved_backend: str | None = slot.alignment_backend
        if slot.word_timings is not None:
            if len(slot.word_timings) == 0:
                raise err(
                    "SCHEMA",
                    "Animation cues require validated word_timings (never fabricated from sentence timing)"
                    if slot.animation_cues else "word_timings must not be empty when provided",
                    location={"audio_clip_id": slot.audio_clip_id},
                )
            words = list(slot.word_timings)
        elif slot.align_with_backend:
            from vidcraft.media.align import align_script_to_audio

            align_res = align_script_to_audio(
                wav_path,
                slot.script,
                lang=slot.lang,
                language_spans=[sp.model_dump(mode="json") for sp in slot.language_spans]
                if slot.language_spans else None,
                model=getattr(settings, "whisper_model", "small") or "small",
            )
            words = [
                AlignedWordIn(
                    text=w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    lang=w.lang,
                    confidence=w.confidence,
                    aligned=w.aligned,
                )
                for w in align_res.words
            ]
            resolved_backend = slot.alignment_backend or align_res.backend

        projected_words: list[dict[str, Any]] = []
        projected_cues: list[dict[str, Any]] = []
        if words is not None:
            _validate_word_timings(words, samples, rate, slot.audio_clip_id)
            project_fps = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
            vcm_timing = _resolve_vcm_timing(settings, project, vcm_clip) if vcm_clip is not None else None

            for idx, word in enumerate(words):
                proj_start, proj_end = _ms_to_project_interval(
                    slot.start_frame, project_fps, word.start_ms, word.end_ms,
                )
                word_entry: dict[str, Any] = {
                    "index": idx,
                    "text": word.text,
                    "start_ms": word.start_ms,
                    "end_ms": word.end_ms,
                    "proj_start_frame": proj_start,
                    "proj_end_frame": proj_end,
                    "aligned": word.aligned,
                }
                if word.lang is not None:
                    word_entry["lang"] = word.lang
                if word.confidence is not None:
                    word_entry["confidence"] = word.confidence
                if vcm_clip is not None and vcm_timing is not None:
                    comp_fps, comp_duration = vcm_timing
                    loc_start, loc_end = _project_to_vcm_local(
                        proj_start, proj_end, vcm_clip, comp_fps, project_fps, comp_duration,
                    )
                    word_entry["local_start_frame"] = loc_start
                    word_entry["local_end_frame"] = loc_end
                projected_words.append(word_entry)

            for cue in slot.animation_cues:
                w_start_idx, w_end_idx, matched_text = _match_cue_words(cue, words)
                c_start_ms = words[w_start_idx].start_ms
                c_end_ms = words[w_end_idx - 1].end_ms
                proj_start, proj_end = _ms_to_project_interval(
                    slot.start_frame, project_fps, c_start_ms, c_end_ms,
                )
                cue_entry: dict[str, Any] = {
                    "cue_id": cue.cue_id,
                    "trigger_kind": cue.trigger_kind,
                    "match_text": cue.match_text,
                    "occurrence": cue.occurrence,
                    "word_index": cue.word_index,
                    "word_start_index": w_start_idx,
                    "word_end_index": w_end_idx - 1,
                    "matched_text": matched_text,
                    "start_ms": c_start_ms,
                    "end_ms": c_end_ms,
                    "proj_start_frame": proj_start,
                    "proj_end_frame": proj_end,
                    "lead_frames": cue.lead_frames,
                    "hold_frames": cue.hold_frames,
                    "payload": dict(cue.payload),
                }
                if vcm_clip is not None and vcm_timing is not None:
                    comp_fps, comp_duration = vcm_timing
                    loc_start, loc_end = _project_to_vcm_local(
                        proj_start,
                        proj_end,
                        vcm_clip,
                        comp_fps,
                        project_fps,
                        comp_duration,
                        lead_frames=cue.lead_frames,
                        hold_frames=cue.hold_frames,
                    )
                    cue_entry["local_start_frame"] = loc_start
                    cue_entry["local_end_frame"] = loc_end
                projected_cues.append(cue_entry)

            timing = timing.model_copy(update={
                "timing_confidence": "forced_alignment_and_pcm",
                "word_timing": [w.model_dump(mode="json", exclude_none=True) for w in words],
                "alignment_backend": resolved_backend,
                "animation_cues": projected_cues,
            })
        elif resolved_backend is not None:
            timing = timing.model_copy(update={"alignment_backend": resolved_backend})

    ops: list[BaseModel] = []
    if audio is None or caption is None:
        ops.append(InsertClip(track_id=slot.audio_track_id, clip_id=slot.audio_clip_id,
                              asset_id=slot.asset_id, at_frame=slot.start_frame,
                              duration_frames=timing.duration_frames))
    else:
        if (audio.asset_id != slot.previous_audio_asset_id or audio.duration_frames != caption.duration_frames
                or audio.src_in != 0 or audio.src_out != audio.duration_frames
                or audio.speed != 1 or audio.speed_curve or audio.motion or audio.effects
                or audio.fade_in_frames + audio.fade_out_frames > timing.duration_frames
                or caption.motion or caption.transform or caption.effects or caption.masks):
            raise err("CONFLICT", "Existing narration anchors no longer match a plain synchronized caption and PCM clip",
                      location={"audio_clip_id": audio.id, "caption_clip_id": caption.id})
        ops.extend([
            ReplaceClip(clip_id=audio.id, asset_id=slot.asset_id),
            TrimClip(clip_id=audio.id, duration_frames=timing.duration_frames),
            RemoveClip(clip_id=caption.id),
        ])
    style = slot.caption_style_id or (caption.style_id if caption else "caption.punchy_vi")
    ops.append(AddText(track_id=slot.caption_track_id, clip_id=slot.caption_clip_id,
                       text=slot.script, lang=slot.lang, start_frame=slot.start_frame,
                       duration_frames=timing.duration_frames, style_id=style))
    if caption and caption.font_family:
        ops.append(SetCaptionFont(clip_id=caption.id, family=caption.font_family))
    if words is not None:
        ops.append(CaptionWords(
            clip_id=slot.caption_clip_id,
            words=[{"text": w.text, "start_ms": w.start_ms, "end_ms": w.end_ms} for w in words],
            mode="replace",
        ))
        if vcm_clip is not None:
            ops.append(SetVcmProps(
                clip_id=vcm_clip.id,
                mode="merge",
                props={
                    "narration_cues": projected_cues,
                    "narration_words": projected_words,
                    "narration_revision_key": slot.asset_sha256[:16].lower(),
                },
            ))
    elif (
        audio is not None
        and caption is not None
        and vcm_clip is not None
        and vcm_clip.vcm is not None
        and any(
            key in (vcm_clip.vcm.props or {})
            for key in ("narration_cues", "narration_words", "narration_revision_key")
        )
    ):
        ops.append(SetVcmProps(
            clip_id=vcm_clip.id,
            mode="merge",
            props={
                "narration_cues": [],
                "narration_words": [],
                "narration_revision_key": None,
            },
        ))
    plan = NarrationPlan(slot=slot, mode="replace" if audio is not None else "create", base_revision=base_revision,
                         max_duration_frames=slot.end_frame - slot.start_frame, timing=timing)
    return plan, [op.model_dump(mode="json", exclude_none=True) for op in ops]
