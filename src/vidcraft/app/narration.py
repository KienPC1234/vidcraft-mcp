"""Plan a fixed scene's narration and segment caption using verified PCM audio."""
from __future__ import annotations

import hashlib
import math
import os
import unicodedata
import wave
from fractions import Fraction
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vidcraft.app.assets import _resolve_asset, get_assets_manifest
from vidcraft.domain.errors import err, require_revision
from vidcraft.domain.language import LanguageTag
from vidcraft.domain.models import Clip, Project, Track
from vidcraft.domain.operations import AddText, InsertClip, NewClipId, RemoveClip, ReplaceClip, SetCaptionFont, TrimClip
from vidcraft.settings import Settings
from vidcraft.storage.locks import project_lock
from vidcraft.storage.store import load_project

MAX_PCM_BYTES = 64 * 1024 * 1024
MAX_NARRATION_SECONDS = 120
Sha256 = Annotated[str, Field(pattern=r"^[a-fA-F0-9]{64}$")]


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
    timing_confidence: Literal["measured_pcm_samples"] = "measured_pcm_samples"
    word_timing: None = None


class NarrationPlan(BaseModel):
    slot: NarrationSlot
    mode: Literal["create", "replace"]
    base_revision: int
    max_duration_frames: int
    timing: NarrationTiming


def _verified_pcm(settings: Settings, project_id: str, slot: NarrationSlot) -> tuple[int, int, int]:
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
        raise err("CONFLICT", "Verified narration is longer than the fixed scene slot",
                  location={"clip_id": slot.scene_clip_id},
                  details={"required_frames": duration, "available_frames": max_duration},
                  suggestions=[{"action": "shorten_or_regenerate_narration"}])
    slack = Fraction(duration, 1) / fps - source_seconds
    return NarrationTiming(samples=samples, sample_rate=rate, channels=channels,
                           duration_frames=duration, start_frame=slot.start_frame,
                           end_frame=slot.start_frame + duration,
                           caption_end_slack_num=slack.numerator, caption_end_slack_den=slack.denominator)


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
        timing = _timing(project, slot, *_verified_pcm(settings, project_id, slot))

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
                or caption.words or caption.motion or caption.transform or caption.effects or caption.masks):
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
    plan = NarrationPlan(slot=slot, mode="replace" if audio is not None else "create", base_revision=base_revision,
                         max_duration_frames=slot.end_frame - slot.start_frame, timing=timing)
    return plan, [op.model_dump(mode="json", exclude_none=True) for op in ops]
