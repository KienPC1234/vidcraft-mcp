"""Content-addressed dependency signatures for preview frames.

Why not hash only ``project.revision``? A revision bump from an audio tweak or
an unrelated text clip must not throw away every visual frame, while a source
replacement or a timing change must never reuse a stale frame.

The signature has three parts:

* **timing** — spans of every visual clip, the full transition list, canvas and
  timebase. Any edit that can shift frame identity invalidates all frames
  (correctness over hit rate).
* **visible content** — full visual bodies of only the clips active at the
  requested frame. A transform/text/effect edit invalidates the frames where
  that clip is visible, not the whole timeline.
* **asset provenance** — manifest SHA-256 / edit-stack for every referenced
  asset (including VCM bindings), so replacing bytes under the same id misses.

Audio-only clip fields are stripped for the visual signature: a gain or EQ
tweak never invalidates an unaffected picture. The backend renders the same
composition; the caller appends the backend/renderer tag to the cache key.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from vidcraft.domain.models import Clip, Project

#: Bump when the composition semantics for a frame change.
FRAME_SIGNATURE_VERSION = "preview-frame/8"

_AUDIO_ONLY_CLIP_KEYS = frozenset({
    "gain_db", "fade_in_frames", "fade_out_frames", "audio_layout", "eq",
    "audio_space", "audio_clean",
})
_AUDIO_ONLY_TRANSITION_KEYS = frozenset({
    "audio_crossfade", "audio_crossfade_tracks",
})
_VISUAL_TRACK_TYPES = frozenset({"video", "overlay", "text", "adjustment"})
_TIMING_TRACK_TYPES = frozenset({"video", "overlay", "adjustment"})


def _is_audio_only_asset(meta: dict, asset_id: str) -> bool:
    info = meta.get(asset_id, {}) if asset_id else {}
    return isinstance(info, dict) and str(info.get("kind") or "") == "audio"


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)


def _asset_stamp(meta: dict, asset_id: str,
                 assets: dict[str, Any] | None = None) -> dict:
    info = meta.get(asset_id, {}) if asset_id else {}
    stamp = {
        "id": asset_id,
        "sha256": info.get("sha256", ""),
        "edit_stack": info.get("edit_stack", []),
        "edit_stack_version": info.get("edit_stack_version", 0),
        "kind": info.get("kind", ""),
        "width": info.get("width", 0),
        "height": info.get("height", 0),
    }
    # Manifest SHA-256 can go stale if bytes on disk are replaced without a
    # manifest update; include the live file identity so such replacements
    # still invalidate preview frames.
    if asset_id and assets:
        path = assets.get(asset_id)
        if path:
            try:
                st = Path(path).stat()
                stamp["stat"] = [int(st.st_size), int(st.st_mtime_ns),
                                 int(st.st_ctime_ns),
                                 int(getattr(st, "st_dev", 0)),
                                 int(getattr(st, "st_ino", 0))]
            except OSError:
                stamp["stat"] = ["missing"]
    return stamp


def _extract_asset_refs(value: Any, out: set[str]) -> None:
    """Collect any ``asset:<id>`` references inside effect/transform/mask dicts."""
    if isinstance(value, str):
        if value.startswith("asset:"):
            aid = value.removeprefix("asset:").strip()
            if aid:
                out.add(aid)
    elif isinstance(value, dict):
        for item in value.values():
            _extract_asset_refs(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _extract_asset_refs(item, out)


def _visual_clip_payload(clip: Clip, meta: dict,
                         assets: dict[str, Any] | None = None) -> dict:
    body = clip.model_dump(mode="json")
    for key in _AUDIO_ONLY_CLIP_KEYS:
        body.pop(key, None)
    body["_asset"] = _asset_stamp(meta, clip.asset_id, assets)
    if clip.vcm is not None:
        body["_vcm_bindings"] = {
            port: _asset_stamp(meta, aid, assets)
            for port, aid in sorted((clip.vcm.bindings or {}).items())
        }
    matte = getattr(clip, "matte", None)
    if matte is not None and getattr(matte, "asset_id", None):
        body["_matte_asset"] = _asset_stamp(meta, matte.asset_id, assets)
    extra_ids: set[str] = set()
    _extract_asset_refs(clip.effects, extra_ids)
    _extract_asset_refs(clip.masks, extra_ids)
    _extract_asset_refs(clip.transform, extra_ids)
    if extra_ids:
        body["_extra_assets"] = {
            aid: _asset_stamp(meta, aid, assets)
            for aid in sorted(extra_ids)
        }
    return body


def _font_stamps(meta: dict,
                 assets: dict[str, Any] | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for aid, info in sorted((meta or {}).items()):
        if not isinstance(info, dict) or info.get("kind") != "font":
            continue
        fam = str(info.get("font_family") or "").strip()
        if not fam:
            continue
        stamp = _asset_stamp(meta, aid, assets)
        stamp["font_family"] = fam
        out[aid] = stamp
    return out


def _is_active(clip: Clip, frame: int, *, max_fold: int = 0,
               inclusive_end: bool = False) -> bool:
    if not bool(clip.enabled):
        return False
    end = clip.start_frame + clip.duration_frames
    if inclusive_end:
        return clip.start_frame - max_fold <= frame <= end
    return clip.start_frame - max_fold <= frame < end


def _timing_payload(project: Project) -> dict:
    tracks: list[dict] = []
    for track in project.tracks:
        if track.type not in _TIMING_TRACK_TYPES:
            continue
        tracks.append({
            "id": track.id,
            "type": track.type,
            "muted": track.muted,
            "clips": sorted(
                ({"id": c.id, "start": c.start_frame, "dur": c.duration_frames,
                  "src_in": c.src_in, "src_out": c.src_out,
                  "enabled": bool(c.enabled)}
                 for c in track.clips),
                key=lambda item: (item["start"], item["id"]),
            ),
        })
    transitions = []
    for t in project.transitions:
        body = t.model_dump(mode="json")
        params = body.get("params") or {}
        if params:
            body["params"] = {
                k: v for k, v in params.items()
                if k not in _AUDIO_ONLY_TRANSITION_KEYS
            }
        transitions.append(body)
    transitions.sort(
        key=lambda t: (t.get("left_clip_id", ""), t.get("right_clip_id", ""))
    )
    return {
        "version": FRAME_SIGNATURE_VERSION,
        # Effective authored duration includes audio tracks; the v1 reference
        # timeline (and frame validity) depends on it, so trimming an audio
        # clip below/above the video end must invalidate cached frames.
        "duration_frames": int(project.duration_frames()),
        "canvas": [int(project.canvas.width), int(project.canvas.height)],
        "timebase": [int(project.timebase.fps_num), int(project.timebase.fps_den)],
        "profile_id": project.profile_id,
        "policy_id": project.policy_id,
        "brand_kit": project.brand_kit,
        "template_id": project.template_id,
        "tracks": tracks,
        "transitions": transitions,
        "multicam_groups": project.multicam_groups,
    }


def _visible_payload(project: Project, frame: int, meta: dict,
                     assets: dict[str, Any] | None = None) -> dict:
    visible: list[dict] = []
    has_video = False
    has_text = False
    # A transition can show the incoming clip at an output frame before its
    # authored start (overlap fold), and shifts downstream clips earlier by up
    # to the sum of transition durations. Treat transition endpoints and any
    # clip within the fold window as visible for signature purposes so an edit
    # never reuses a stale frame.
    transition_ids = {t.left_clip_id for t in project.transitions}
    transition_ids.update(t.right_clip_id for t in project.transitions)
    max_fold = sum(max(0, int(t.duration_frames)) for t in project.transitions)
    for track in project.tracks:
        if track.type not in _VISUAL_TRACK_TYPES:
            continue
        # V1 preserves list order for same-start overlay clips on a track.
        # Reversing this tie changes the composited frame and must miss cache.
        for clip in sorted(track.clips, key=lambda c: (c.start_frame, "" if track.type == "overlay" else c.id)):
            active = _is_active(
                clip,
                frame,
                max_fold=max_fold,
                inclusive_end=(
                    track.type == "text"
                    or (track.type == "overlay" and clip.vcm is None)
                ),
            )
            if not active and clip.id not in transition_ids:
                continue
            if track.type == "video":
                has_video = True
            if track.type == "text" and not track.muted and (clip.text or "").strip():
                has_text = True
            visible.append({
                "track": track.id,
                "track_type": track.type,
                "track_muted": track.muted,
                "clip": _visual_clip_payload(clip, meta, assets),
            })
    out: dict[str, Any] = {
        "frame": int(frame),
        "video_present": has_video,
        "visible": visible,
    }
    if has_text:
        out["fonts"] = _font_stamps(meta, assets)
    return out


def _sequences_payload(sequences: dict[str, Project] | None,
                       meta: dict, assets: dict[str, Any] | None = None) -> dict:
    """Nested project content + nested asset stamps.

    A parent mount clip alone does not capture edits inside the mounted
    project; without this a nested edit returns a stale parent frame.
    """
    out: dict = {}
    for pid, seq in sorted((sequences or {}).items()):
        out[pid] = {
            # Revisions/audio-only parameters inside a mounted sequence cannot
            # change parent pixels; keep visual content + audio timing only.
            "project": _reference_project_payload(seq),
            "assets": {
                aid: _asset_stamp(meta, aid, assets)
                for aid in sorted(_referenced_assets(seq))
                if not _is_audio_only_asset(meta, aid)
            },
        }
    return out


def frame_dependency_signature(project: Project, meta: dict, frame: int,
                               *, sequences: dict[str, Project] | None = None,
                               assets: dict[str, Any] | None = None
                               ) -> str:
    """SHA-256 of everything that can change the pixels of ``frame``."""
    payload = {
        "timing": _timing_payload(project),
        "visible": _visible_payload(project, int(frame), meta, assets),
        "sequences": _sequences_payload(sequences, meta, assets),
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _referenced_assets(project: Project) -> set[str]:
    ids: set[str] = set()
    for track in project.tracks:
        for clip in track.clips:
            if clip.asset_id:
                ids.add(clip.asset_id)
            if clip.vcm is not None:
                ids.update(aid for aid in (clip.vcm.bindings or {}).values()
                           if aid)
            matte = getattr(clip, "matte", None)
            if matte is not None and getattr(matte, "asset_id", None):
                ids.add(matte.asset_id)
            _extract_asset_refs(clip.effects, ids)
            _extract_asset_refs(clip.masks, ids)
            _extract_asset_refs(clip.transform, ids)
    return ids


def project_content_signature(project: Project, meta: dict,
                              assets: dict[str, Any] | None = None,
                              sequences: dict[str, Project] | None = None) -> str:
    """Cheap identity of the compiled project graph for the spec cache.

    Includes the canonical visual project (revision and audio-only parameters,
    policies and transition params normalized away), the referenced visual
    asset stamps and the resolved paths, so reloading the same content reuses a
    compiled v2 spec while a moved/replaced visual source or a nested visual
    edit recompiles. This is a performance key only; frame cache correctness
    still rides :func:`frame_dependency_signature`.
    """
    ids = set(_referenced_assets(project))
    for seq in (sequences or {}).values():
        ids.update(_referenced_assets(seq))
    if any(t.type == "text" and c.enabled for t in project.tracks for c in t.clips):
        ids.update(_font_stamps(meta).keys())
    visual_ids = sorted(aid for aid in ids if not _is_audio_only_asset(meta, aid))
    payload = {
        "version": "preview-project/4",
        # Normalize away revision bumps and audio-only parameters/policies so
        # silent single-frame spec compilation is not re-keyed by audio edits.
        "project": _reference_project_payload(project),
        "assets": {aid: _asset_stamp(meta, aid, assets) for aid in visual_ids},
        "paths": {
            aid: str((assets or {}).get(aid, ""))
            for aid in visual_ids
        },
        "sequences": {
            pid: _reference_project_payload(seq)
            for pid, seq in sorted((sequences or {}).items())
        },
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _reference_project_payload(project: Project) -> dict:
    """Project dump without audio-only *parameters* for the video reference key.

    The v1 reference preview is rendered with ``include_audio=False``, so clip
    gain/fades/EQ/space/cleanup, project duck/loudness and audio-only transition
    params cannot change its pixels. Track/clip timing, captions, visual
    transition fields and every visual field stay in the key, so duration or
    layout edits still invalidate it.
    """
    data = project.model_dump(mode="json")
    # Revisions advance on every committed edit (including audio-only ones);
    # the reference key is content-addressed, so omit the revision counter.
    data.pop("revision", None)
    for track in data.get("tracks", []) or []:
        is_audio_track = track.get("type") == "audio"
        if is_audio_track:
            # Muting an audio track cannot change video pixels.
            track.pop("muted", None)
        clips = track.get("clips", []) or []
        for i, clip in enumerate(clips):
            if is_audio_track:
                # Audio clip timing can extend the project duration, so keep
                # only timing/identity fields; gain/speed/src offsets do not
                # affect the video-only reference pixels or length.
                clips[i] = {k: clip[k] for k in
                            ("id", "start_frame", "duration_frames", "enabled")
                            if k in clip}
                continue
            for key in _AUDIO_ONLY_CLIP_KEYS:
                clip.pop(key, None)
    for key in ("audio_duck", "audio_loudness"):
        data.pop(key, None)
    for tr in data.get("transitions", []) or []:
        params = tr.get("params")
        if isinstance(params, dict) and params:
            tr["params"] = {
                k: v for k, v in params.items()
                if k not in _AUDIO_ONLY_TRANSITION_KEYS
            }
    return data


def reference_preview_signature(project: Project, assets: dict[str, Path],
                                meta: dict, *, delivery_tag: str = "",
                                sequences: dict[str, Project] | None = None
                                ) -> str:
    """Identity of a full v1 reference preview (fallback path).

    Uses the exact project graph (already VCM-prepared by the caller) plus a
    per-asset content stamp. Manifest SHA-256 is trusted when present (ingest
    records it); otherwise size+mtime_ns is a bounded last resort. Nested
    mounted projects participate so a nested edit never reuses a stale
    reference. Audio-only parameters are excluded because the reference video
    is rendered without audio.
    """
    stamps: dict[str, dict] = {}
    for aid, path in sorted(assets.items()):
        if _is_audio_only_asset(meta, aid):
            # The reference preview is rendered with include_audio=False, so
            # audio-only asset bytes/replacements cannot change its pixels.
            continue
        info = meta.get(aid, {}) or {}
        stamp = {"sha256": info.get("sha256", ""),
                 "edit_stack": info.get("edit_stack", []),
                 "edit_stack_version": int(info.get("edit_stack_version", 0) or 0),
                 "kind": info.get("kind", ""),
                 "font_family": info.get("font_family", "")}
        try:
            st = Path(path).stat()
            stamp["stat"] = [int(st.st_size), int(st.st_mtime_ns),
                             int(st.st_ctime_ns),
                             int(getattr(st, "st_dev", 0)),
                             int(getattr(st, "st_ino", 0))]
        except OSError:
            stamp["stat"] = ["missing"]
        stamps[aid] = stamp
    payload = {
        "version": "preview-reference/4",
        "project": _reference_project_payload(project),
        "assets": stamps,
        "delivery": delivery_tag,
        "sequences": {
            pid: _reference_project_payload(seq)
            for pid, seq in sorted((sequences or {}).items())
        },
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
