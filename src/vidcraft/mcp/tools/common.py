"""Shared MCP helpers (pure delegation targets, no new global state beyond relocated cache)."""
from __future__ import annotations

import hashlib
from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Project
from vidcraft.render.provenance import ExportProvenance

_DELIVERY_FRAME_CLOCK = 1


def load_edit_revision(settings, project_id: str, revision: int | None = None):
    from vidcraft.domain.errors import err, require_revision
    from vidcraft.storage.store import load_project

    try:
        p = load_project(settings, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", "Project does not exist in this workspace",
                  location={"project_id": project_id},
                  suggestions=[{"action": "project_list"}]) from None
    require_revision(project_id, p.revision, revision)
    return p


def ok(data: dict, revision: int = 0, warnings: list | None = None,
       next_actions: list | None = None) -> dict:
    return {"ok": True, "data": data, "revision": revision,
            "warnings": warnings or [], "next_actions": next_actions or []}


def fail_code(code: str, message: str, location: dict | None = None,
              details: dict | None = None, suggestions: list | None = None,
              recoverable: bool = True, message_vi: str = "") -> dict:
    """Canonical early-return envelope (same shape as DomainError.envelope).

    Replaces inline ``{"ok": False, "error": {...}}`` literals so every tool
    error carries code/message/location/details/recoverable/suggestions.
    """
    from vidcraft.domain.errors import err

    return fail(err(code, message, message_vi=message_vi, location=location,
                    details=details, recoverable=recoverable,
                    suggestions=suggestions))


def fail(e: Exception) -> dict:
    import sys
    import uuid

    from vidcraft.domain.errors import scrub_secrets
    if isinstance(e, DomainError):
        return e.envelope()
    # Unexpected failure: log server-side with correlation id, return a
    # stable sanitized envelope. Never echo raw tracebacks or secrets.
    cid = uuid.uuid4().hex[:12]
    try:
        print(f"vidcraft INTERNAL cid={cid}: {type(e).__name__}: {e!r}",
              file=sys.stderr)
    except Exception:  # noqa: BLE001 — logging must not break the envelope
        pass
    return {"ok": False, "error": {"code": "INTERNAL",
            "message": scrub_secrets(f"Unexpected internal error (ref {cid})"),
            "correlation_id": cid, "recoverable": False,
            "suggestions": [{"action": "retry once; if it persists, report ref "
                             + cid + " with server logs"}]}}


# Which executor backend owns each lowered node kind. Read-only map.
BACKEND_BY_KIND: dict[str, str] = {
    "media_decode": "ffmpeg",
    "image_decode": "ffmpeg",
    "color_source": "ffmpeg",
    "code_scene": "chromium",
    "code_overlay": "chromium",
    "concat": "ffmpeg",
    "transform2d": "ffmpeg",
    "color_correct": "ffmpeg",
    "blend": "ffmpeg",
    "composite": "ffmpeg",
    "mask": "ffmpeg",
    "transition": "ffmpeg",
    "audio_decode": "ffmpeg",
    "audio_mix": "ffmpeg",
    "encode": "ffmpeg",
    "mux": "ffmpeg",
}

# Relocated encoder-capability cache (was server._CAPS_CACHE; same semantics).
CAPS_CACHE: dict[str, tuple[float, dict]] = {}


def ffmpeg_caps_cached(settings) -> dict:
    """Encoder capabilities, cached per ffmpeg path+mtime."""
    from vidcraft.config import diagnostics

    bin_path = settings.ffmpeg_bin
    try:
        stamp = Path(bin_path).stat().st_mtime
    except OSError:
        stamp = 0.0
    hit = CAPS_CACHE.get(bin_path)
    if hit and hit[0] == stamp:
        return hit[1]
    caps = diagnostics.ffmpeg_caps(settings)
    CAPS_CACHE[bin_path] = (stamp, caps)
    return caps


def seq_context(settings, p) -> dict:
    """Nested-sequence render context (projects + merged assets/meta)."""
    from vidcraft.app import sequences as _seq

    ctx = _seq.build_render_context(settings, p)
    if not ctx["projects"]:
        return {}
    return ctx


def delivery_request(inp):
    from vidcraft.render import ffmpeg_backend as _fb

    return _fb.DeliveryRequest(**inp.model_dump())


def timeline_assets_sha(p, meta: dict) -> tuple[str, str]:
    """Content hashes identifying a timeline+manifest state.

    Shared by the render cache sidecar (queue_render) and the storyboard
    lookup (find_existing_preview) so the two cannot drift apart.
    """
    import json as _json

    try:
        timeline_sha = hashlib.sha256(
            p.model_dump_json().encode("utf-8")).hexdigest()
    except Exception:  # noqa: BLE001
        timeline_sha = f"rev:{p.revision}"
    try:
        assets_sha = hashlib.sha256(_json.dumps(
            meta, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    except Exception:  # noqa: BLE001
        assets_sha = "unknown"
    return timeline_sha, assets_sha


def _media_usable(settings, path: Path) -> bool:
    """True when a cached media file is non-empty and ffprobe-decodable.

    A sidecar only proves *which* inputs produced a file; it says nothing
    about the bytes. A killed render can leave a truncated preview with an
    older matching sidecar, so reuse must probe the media itself (doubt =
    miss = re-render, never a false hit).
    """
    from vidcraft.media import probe as _probe

    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
        info = _probe.probe(settings, path)
        return float(info.get("duration", 0) or 0) > 0
    except Exception:  # noqa: BLE001 - any doubt means re-render
        return False


def _sequence_tag(seq: dict) -> str:
    if not seq:
        return ""
    revisions = sorted(f"{pid}@r{project.revision}" for pid, project in seq["projects"].items())
    return "seq:" + ",".join(revisions)


def _vcm_render_tag(project: Project, seq: dict) -> str:
    if any(clip.enabled and clip.vcm is not None
           for timeline in (project, *seq.get("projects", {}).values())
           for track in timeline.tracks for clip in track.clips):
        from vidcraft.render.codevideo_render import FX_RENDERER_VERSION, RENDERER_VERSION
        from vidcraft.render.ffmpeg_backend import VCM_OVERLAY_CLOCK_VERSION

        return f"vcm_runtime:{RENDERER_VERSION},{FX_RENDERER_VERSION},{VCM_OVERLAY_CLOCK_VERSION}"
    return ""


def _audio_render_tag(project: Project, meta: dict) -> str:
    from vidcraft.render.compiler import direct_audio_source_rate

    rate = Fraction(project.timebase.fps_num, max(project.timebase.fps_den, 1))
    if any(clip.enabled and clip.src_in > 0
           and direct_audio_source_rate(clip, meta.get(clip.asset_id, {})) not in (None, rate)
           for track in project.tracks if track.type == "audio" and not track.muted
           for clip in track.clips):
        return "audio_source_clock:1"
    return ""


def find_existing_preview(settings, project_id: str, p, meta: dict,
                          seq: dict | None = None) -> Path | None:
    """Newest preview file for this revision whose sidecar matches content.

    The default render writes ``preview_r{N}.mp4``; explicit delivery
    overrides write ``preview_r{N}_{tag}.ext`` (see queue_render). The old
    storyboard lookup only saw the default name and queued a redundant
    default render even when a usable tagged preview existed. Any profile
    shows the same timeline, so a sidecar-matching tagged preview is
    reusable for the contact sheet. Returns None when nothing verifiable
    exists (the caller queues a render).
    """
    import json as _json

    renders = settings.project_dir(project_id) / "renders"
    seq = seq or {}
    timeline_sha, assets_sha = timeline_assets_sha(p, {**meta, **seq.get("meta", {})})
    seq_tag = _sequence_tag(seq)
    vcm_render_tag = _vcm_render_tag(p, seq)
    audio_render_tag = _audio_render_tag(p, meta)
    caption_timing_sensitive = bool(p.transitions and any(
        clip.enabled for track in p.tracks if track.type == "text" for clip in track.clips))

    def _matches(sidecar: Path) -> bool:
        try:
            recorded = _json.loads(sidecar.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(recorded, dict) or (caption_timing_sensitive and recorded.get("caption_clock") != 2):
            return False
        if recorded.get("frame_clock") != _DELIVERY_FRAME_CLOCK:
            return False
        parts = str(recorded.get("key", "")).split("|")
        return (len(parts) >= 3 and parts[0] == "preview"
                and parts[1] == project_id and parts[2] == f"r{p.revision}"
                and (not vcm_render_tag or vcm_render_tag in parts)
                and (not audio_render_tag or audio_render_tag in parts)
                and (seq_tag in parts if seq_tag else
                     not any(part.startswith("seq:") for part in parts))
                and recorded.get("timeline_sha") == timeline_sha
                and recorded.get("assets_sha") == assets_sha)

    default = renders / f"preview_r{p.revision}.mp4"
    if (default.exists() and _media_usable(settings, default)
            and _matches(default.with_name(default.name + ".sig.json"))):
        return default
    candidates = [c for c in renders.glob(f"preview_r{p.revision}_*")
                  if c.is_file() and not c.name.endswith(".sig.json")
                  and not c.name.endswith(".seqrev.json")
                  and _media_usable(settings, c)
                  and _matches(c.with_name(c.name + ".sig.json"))]
    if not candidates:
        return None
    return max(candidates, key=lambda c: c.stat().st_mtime)


def queue_render(settings, trust_store, project_id: str, p, assets: dict, meta: dict,
                 out: Path, crf: int, preset: str, kind: str, delivery=None, *,
                 provenance: ExportProvenance | None = None,
                 sequence_context: dict | None = None, subtitles: bool = False) -> dict:
    """Shared submit path: preflight already passed by the caller."""
    from vidcraft.render import ffmpeg_backend as _fb
    from vidcraft.render import ffmpeg_backend
    from vidcraft.storage import jobs as _jm
    from vidcraft.storage.jobs import estimate_render, submit

    seq = seq_context(settings, p) if sequence_context is None else sequence_context
    if seq:
        merged_assets = dict(assets)
        merged_assets.update(seq["assets"])
        merged_meta = dict(meta)
        merged_meta.update(seq["meta"])
        assets, meta = merged_assets, merged_meta

    req = delivery or _fb.DeliveryRequest()
    caps = None
    if req.hwaccel == "auto" or req.codec.lower() != "h264" or req.ten_bit:
        caps = ffmpeg_caps_cached(settings)
    plan = _fb.resolve_delivery(
        req, canvas=(int(p.canvas.width), int(p.canvas.height)),
        timebase=(int(p.timebase.fps_num), int(p.timebase.fps_den)),
        caps=caps, default_crf=crf, default_preset=preset)
    explicit = not req.is_default()
    if explicit:
        out = out.with_name(f"{out.stem}_{plan['tag']}.{plan['container']}")

    key = f"{kind}|{project_id}|r{p.revision}|{preset}|{crf}"
    if seq:
        key += f"|{_sequence_tag(seq)}"
    import json as _json

    vcm_tags = []
    for _t in p.tracks:
        for _c in _t.clips:
            if _c.enabled and _c.vcm is not None:
                props = _json.dumps(
                    _c.vcm.props or {}, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, default=str)
                props_hash = hashlib.sha256(props.encode("utf-8")).hexdigest()
                vcm_tags.append(f"{_c.id}:{_c.vcm.module_hash}:{props_hash}")
    if vcm_tags:
        key = f"{key}|vcm:" + ",".join(sorted(vcm_tags))
    vcm_render_tag = _vcm_render_tag(p, seq)
    if vcm_render_tag:
        key += f"|{vcm_render_tag}"
    audio_render_tag = _audio_render_tag(p, meta)
    if audio_render_tag:
        key += f"|{audio_render_tag}"
    if explicit:
        key = f"{key}|{plan['signature']}"
    delivery_meta = {
        "codec": plan["codec"], "encoder": plan["encoder"],
        "hardware": plan["hardware"], "pix_fmt": plan["pix_fmt"],
        "width": plan["width"], "height": plan["height"],
        "fps": f"{plan['fps_num']}/{plan['fps_den']}",
        "container": plan["container"], "audio_bitrate": plan["audio_bitrate"],
        "warnings": list(plan["warnings"]),
    }

    def _content_signature() -> dict:
        timeline_sha, assets_sha = timeline_assets_sha(p, meta)
        return {"key": key, "timeline_sha": timeline_sha,
                "assets_sha": assets_sha,
                "delivery_signature": plan.get("signature", ""), "caption_clock": 2,
                "frame_clock": _DELIVERY_FRAME_CLOCK}

    def _read_sidecar(sidecar: Path, sig: dict) -> dict | None:
        import json as _jj

        try:
            if not sidecar.exists():
                return None
            recorded = _jj.loads(sidecar.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(recorded, dict) or any(recorded.get(k) != v for k, v in sig.items()):
            return None
        return recorded

    sig = _content_signature()
    job_key = f"{key}|{sig['assets_sha']}|srt:{subtitles}"
    if provenance is not None:
        provenance_sha = hashlib.sha256(provenance.model_dump_json().encode("utf-8")).hexdigest()
        job_key = f"{job_key}|{provenance_sha}"
    sidecar = out.with_name(out.name + ".sig.json")
    stored = _read_sidecar(sidecar, sig)
    if (stored is not None and (not subtitles or isinstance(stored.get("caption_windows"), dict))
            and out.exists() and _media_usable(settings, out)):
        note = ("output already existed for this content signature; no re-encode"
                if not seq else
                "output already existed for these nested revisions; no re-encode")
        cached_telemetry = {
            "export_renderer": "v1-ffmpeg-reference",
            "plan_renderer": "v2-ir",
            "cache_hit": True,
            "fallback_reason": "",
            "incremental_used": None,
            "revision": p.revision,
            "kind": kind,
        }
        artifacts: dict[str, Any] = {
            "preview" if kind == "preview" else "export": str(out),
            "revision": p.revision,
            "cached": True,
            "renderer_telemetry": cached_telemetry,
        }
        if provenance is not None:
            artifacts.update(provenance.publish(out))
        if subtitles:
            artifacts["subtitles"] = _write_export_subtitles(p, out, stored["caption_windows"])
        rec = _jm.record_completed(
            settings, project_id, f"render.{kind}", p.revision,
            f"{job_key}|cached", artifacts,
        )
        rec = dict(rec)
        rec["delivery"] = delivery_meta
        rec["renderer_telemetry"] = cached_telemetry
        rec["note"] = note
        actions = ["render_storyboard", "render_export"] if kind == "preview" else ["qa_inspect"]
        rec["next_actions"] = actions
        return ok(rec, p.revision, warnings=plan["warnings"], next_actions=actions)

    total_sec = max(0.1, p.duration_frames() / (p.timebase.fps_num / max(p.timebase.fps_den, 1)))
    n_seg = sum(1 for t in p.tracks for c in t.clips
                if c.enabled and t.type in ("video", "audio"))

    def _work(ctx):
        import json as _json

        from vidcraft.render.codevideo_render import prepare_codevideo_project

        mgr = _jm._MANAGER
        ctx.progress("codevideo", 0, 1)
        prepared, prepared_assets, prepared_meta, cv_report = prepare_codevideo_project(
            settings, p, assets, meta, trust_store=trust_store,
            cancel=lambda: ctx.cancelled)
        ctx.progress("codevideo", 1, 1)
        # The backend alone knows the exact applied xfade fold (handle and
        # adjacency rules live in `_apply_transitions`); the record carries
        # it out so the check below cannot drift from the render.
        render_record: dict = {}
        out_path = ffmpeg_backend.render_project(
            settings, prepared, prepared_assets, out, crf=crf, preset=preset,
            asset_meta=prepared_meta,
            progress=ctx.progress,
            cancel=lambda: ctx.cancelled,
            on_proc=lambda proc: mgr.register_proc(ctx.job_id, proc),
            sequences=seq["projects"] if seq else None,
            delivery=plan if explicit else None,
            record=render_record)
        # Post-render delivery verification against the requested profile.
        # A decodable file with the wrong codec/size/fps is a failed export,
        # not a success: blocks fail the job; warns ride along.
        from vidcraft.render import qa as _qa

        fps_rate = (p.timebase.fps_num / max(p.timebase.fps_den, 1))
        applied_fold = float(render_record.get("xfade_applied_sec", 0.0) or 0.0)
        expected = {
            "vcodec": plan["codec"], "width": plan["width"],
            "height": plan["height"], "fps": f"{plan['fps_num']}/{plan['fps_den']}",
            # Overlap transitions shrink the output (backend folds them);
            # the applied fold comes from the render record, never re-derived.
            "duration_sec": prepared.duration_frames() / fps_rate - applied_fold,
            "duration_tolerance": 2.0 / fps_rate + 0.1,
        }
        if plan.get("pix_fmt"):
            expected["pix_fmt"] = plan["pix_fmt"]
        # The backend records the exact color tags it applied (HD SDR
        # BT.709); verify them so a future regression cannot slip past QA.
        expected.update(render_record.get("delivery_color") or {})
        try:
            delivery_qa = _qa.post_export(settings, out_path, "final",
                                          expected=expected)
        except Exception as exc:  # noqa: BLE001 — QA must not hide the artifact
            delivery_qa = {"ok": False, "blocks": [f"DELIVERY_QA_ERROR: {exc}"[:200]],
                           "warns": [], "checks": [], "issues": []}
        if delivery_qa.get("blocks"):
            from vidcraft.domain.errors import err as _err

            raise _err("PREFLIGHT",
                       "delivery verification failed: "
                       + "; ".join(delivery_qa["blocks"])[:600],
                       location={"artifact": out.name},
                       details={"checks": delivery_qa.get("checks", [])[:10]},
                       suggestions=[{"action": "render_export",
                                     "hint": "fix the delivery mismatch, then retry"}])
        inc_info = render_record.get("incremental") or {}
        renderer_telemetry = {
            "export_renderer": "v1-ffmpeg-reference",
            "plan_renderer": "v2-ir",
            "cache_hit": False,
            "incremental_used": inc_info.get("used"),
            "fallback_reason": str(inc_info.get("fallback_reason") or ""),
            "incremental": inc_info,
            "revision": p.revision,
            "kind": kind,
        }
        artifacts = {"preview" if kind == "preview" else "export": str(out_path),
                "revision": p.revision, "delivery": delivery_meta,
                "codevideo": cv_report, "delivery_qa": delivery_qa,
                "renderer_telemetry": renderer_telemetry}
        ctx.check()
        if provenance is not None:
            artifacts.update(provenance.publish(out_path))
        if subtitles:
            artifacts["subtitles"] = _write_export_subtitles(
                p, out_path, render_record.get("caption_windows"))
        if "caption_windows" in render_record:
            sig["caption_windows"] = render_record["caption_windows"]
        try:
            sidecar.write_text(_json.dumps(sig, ensure_ascii=False), encoding="utf-8")
            if seq:
                out.with_suffix(".seqrev.json").write_text(
                    _json.dumps({"key": key}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        return artifacts

    rec = submit(settings, project_id, f"render.{kind}", p.revision, job_key,
                 estimate_render(total_sec * float(plan["estimate_factor"]),
                                 n_seg, preset), _work)
    rec = dict(rec)
    rec["delivery"] = delivery_meta
    rec["renderer_telemetry"] = {
        "export_renderer": "v1-ffmpeg-reference",
        "plan_renderer": "v2-ir",
        "cache_hit": False,
        "fallback_reason": "pending",
        "revision": p.revision,
        "kind": kind,
    }
    rec["poll_hint"] = (f"poll job_get no faster than every "
                        f"{rec.get('poll_interval_ms', 2000)}ms")
    rec["next_actions"] = ["job_get (poll)", "render_storyboard"]
    return ok(rec, p.revision, warnings=plan["warnings"])


def queue_audio_export(settings, project_id: str, p, assets: dict, seq: dict,
                       exports: Path, audio_bitrate: str, channels: int,
                       subtitles: bool, *, provenance: ExportProvenance,
                       asset_meta: dict | None = None) -> dict:
    """Audio-only delivery on the same single worker, distinct dedupe key."""
    from vidcraft.render import audio_export
    from vidcraft.storage import jobs as _jm
    from vidcraft.storage.jobs import estimate_render, submit
    from vidcraft.domain.errors import err

    audio_export.validate_options(audio_bitrate, channels)
    sequences = seq["projects"] if seq else None
    if not audio_export.usable_audio_nodes(p, assets, sequences,
                                           asset_meta=asset_meta):
        raise err("MEDIA", "no usable audio in this project; audio-only export "
                  "needs at least one enabled audio clip with a present source",
                  location={"project_id": project_id},
                  suggestions=[{"op": "insert_clip", "track_id": "A1"},
                               {"audio_only": False}])

    seq_tag = ""
    if seq:
        seq_tag = "|seq:" + ",".join(sorted(f"{pid}@r{pr.revision}"
                                            for pid, pr in seq["projects"].items()))
    key = (f"audio|{project_id}|r{p.revision}|{audio_bitrate}"
           f"|ch{channels}{seq_tag}")
    audio_render_tag = _audio_render_tag(p, asset_meta or {})
    if audio_render_tag:
        key += f"|{audio_render_tag}"
    provenance_sha = hashlib.sha256(provenance.model_dump_json().encode("utf-8")).hexdigest()
    key = f"{key}|{provenance_sha}|srt:{subtitles}"
    fps = p.timebase.fps_num / max(p.timebase.fps_den, 1)
    total_sec = max(0.1, p.duration_frames() / fps)
    out = exports / f"audio_r{p.revision}.m4a"

    def _work(ctx):
        mgr = _jm._MANAGER
        path = audio_export.render_audio_only(
            settings, p, assets, out, bitrate=audio_bitrate, channels=channels,
            loudness=getattr(p, "audio_loudness", None) or None,
            duck=getattr(p, "audio_duck", None) or None,
            on_proc=lambda proc: mgr.register_proc(ctx.job_id, proc),
            is_cancelled=lambda: ctx.cancelled, sequences=sequences, asset_meta=asset_meta)
        artifacts = {
            "audio": str(path), "revision": p.revision,
            "renderer_telemetry": {
                "export_renderer": "v1-ffmpeg-reference-audio",
                "plan_renderer": "v2-ir",
                "cache_hit": False,
                "fallback_reason": "",
                "revision": p.revision,
                "kind": "audio",
            },
        }
        ctx.check()
        artifacts.update(provenance.publish(path))
        if subtitles:
            artifacts["subtitles"] = _write_export_subtitles(p, path)
        return artifacts

    rec = submit(settings, project_id, "render.audio", p.revision, key,
                 estimate_render(total_sec * 0.25, 1, "veryfast"), _work)
    rec = dict(rec)
    rec["poll_hint"] = (f"poll job_get no faster than every "
                        f"{rec.get('poll_interval_ms', 2000)}ms")
    rec["next_actions"] = ["job_get (poll)", "render_export"]
    return ok(rec, p.revision)


def _write_export_subtitles(project, output: Path, windows: dict | None = None) -> str:
    from fractions import Fraction

    from vidcraft.render.subtitles import write_srt

    rate = Fraction(project.timebase.fps_num, project.timebase.fps_den)
    return str(write_srt(project, rate, output.with_suffix(".srt"), windows=windows))


def artifact_scopes(art: Path, samples: int = 3) -> list[dict]:
    """Measure scopes on evenly spaced frames (measurements, never verdicts)."""
    from vidcraft.app.execution import artifact_scopes as _impl

    return _impl(art, samples)
