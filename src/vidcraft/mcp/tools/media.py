"""Media/footage/AI tools."""
from __future__ import annotations

from pathlib import Path

from .common import fail, fail_code, ok


def media_scan_impl(settings, inp) -> dict:
    try:
        from vidcraft.render import scan as _scan
        from vidcraft.app.service import asset_paths

        allowed = {"silence", "black", "freeze", "loudness", "beats"}
        kinds = [k for k in inp.kinds if k in allowed]
        if not kinds:
            return fail_code("SCHEMA",
                "kinds must be a non-empty subset of silence|black|freeze|loudness|beats",
                suggestions=[{"action": "pass kinds=[silence|black|freeze|loudness|beats]"}])
        paths = asset_paths(settings, inp.project_id)
        src = paths.get(inp.asset_id)
        if src is None or not Path(src).exists():
            return fail_code("NOT_FOUND", f"Asset {inp.asset_id} missing (relink first)",
                location={"asset_id": inp.asset_id},
                suggestions=[{"action": "project_maintain relink"}])
        return ok(_scan.scan_media(settings, src, kinds))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_analyze_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import footage as _ft

        allowed = {"shots", "quality", "motion", "duplicates", "frozen", "black"}
        kinds = [k for k in inp.kinds if k in allowed] or ["shots"]
        return ok(_ft.analyze(settings, inp.project_id, inp.asset_id,
                               kinds, inp.per_shot_samples))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_storyboard_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import footage as _ft

        return ok(_ft.storyboard(settings, inp.project_id, inp.asset_id,
                                  inp.max_frames, inline=inp.inline))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_inspect_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import footage as _ft

        return ok(_ft.inspect_range(settings, inp.project_id, inp.asset_id,
                                     inp.start_sec, inp.end_sec, inp.n,
                                     inline=inp.inline))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_select_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import footage as _ft

        return ok(_ft.select(settings, inp.project_id, inp.asset_id,
                              inp.min_len_sec, inp.max_clips, inp.min_sharpness))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_track_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import motion_track as _mt

        return ok(_mt.track(settings, inp.project_id, inp.asset_id, inp.mode,
                             inp.start_sec, inp.end_sec, inp.n, inp.smooth_win,
                             inp.box or None, inp.clip_id))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_detect_impl(settings, inp) -> dict:
    try:
        from vidcraft.ai import DetectOptions
        from vidcraft.media import detect as _dt

        opts = DetectOptions(model=inp.model, device=inp.device,
                             classes=inp.classes, conf=inp.conf,
                             max_frames=inp.max_frames)
        return ok(_dt.detect_asset(settings, inp.project_id, inp.asset_id,
                                    opts, inp.start_sec, inp.end_sec))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_search_impl(settings, inp) -> dict:
    try:
        if inp.mode == "semantic":
            from vidcraft.media import semantic as _sem

            return ok(_sem.search(settings, inp.project_id, inp.query,
                                   model=inp.model or None, limit=inp.limit,
                                   device=inp.device or None,
                                   arch=inp.arch or None))
        if inp.mode != "keyword":
            return fail_code("SCHEMA", "mode must be keyword|semantic",
                suggestions=[{"action": "pass mode=keyword (or semantic with the vision extra)"}])
        from vidcraft.media import transcripts as _tr

        return ok(_tr.search(settings, inp.project_id, inp.query, inp.limit))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def transcript_transcribe_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import stt as _stt
        from vidcraft.media import transcripts as _tr

        rep = _stt.transcribe(settings, inp.project_id, inp.asset_id,
                              inp.model or None, inp.language or None,
                              inp.max_sec, inp.device or None,
                              inp.engine or None, inp.binary or None,
                              compute_type=inp.compute_type or None,
                              beam_size=inp.beam_size or None,
                              vad=inp.vad,
                              word_timestamps=inp.word_timestamps,
                              temperature=inp.temperature or None,
                              task=inp.task or None,
                              vad_threshold=inp.vad_threshold or None,
                              min_silence_ms=inp.min_silence_ms or None,
                              speech_pad_ms=inp.speech_pad_ms or None,
                              initial_prompt=inp.initial_prompt or None)
        tag = _stt.lang_tag(inp.language, rep.get("language"))
        if rep["cues"]:
            attached = _tr.attach_transcript(settings, inp.project_id, inp.asset_id,
                                              lang=tag, cues=rep["cues"])
            chars = attached["chars"]
        else:
            attached = _tr.attach_transcript(settings, inp.project_id, inp.asset_id,
                                             lang=tag,
                                             text="(no speech detected)")
            chars = attached["chars"]
        return ok({"asset_id": inp.asset_id, "cues": len(rep["cues"]),
                    "words": int(rep.get("words", 0) or 0),
                    "chars": chars, "model": rep["model"],
                    "engine": rep["engine"],
                    "backend": rep.get("backend", "?"),
                    "language": rep.get("language", "und"),
                    "note": rep["note"]})
    except Exception as e:  # noqa: BLE001
        return fail(e)


def ai_status_impl() -> dict:
    try:
        from vidcraft import ai as _ai

        return ok(_ai.status())
    except Exception as e:  # noqa: BLE001
        return fail(e)


def ai_model_impl(inp) -> dict:
    try:
        from vidcraft import ai as _ai

        action = (inp.action or "status").strip().lower()
        if action == "status":
            return ok({"models": _ai.models.overview(),
                        "file": str(_ai.models.presets_path())})
        if action == "backends":
            return ok({"backends": _ai.describe()})
        if action == "inspect":
            preset = _ai.models.get_preset(inp.name)
            if preset is None:
                return fail_code("NOT_FOUND", f"model preset '{inp.name}' not found",
                    location={"preset": inp.name},
                    suggestions=[{"action": "vidcraft models presets"}])
            return ok(_ai.models.status(preset))
        if action == "register":
            if not inp.name or not inp.kind:
                return fail_code("SCHEMA", "register needs name and kind=stt|embedding",
                    suggestions=[{"action": "pass name and kind=stt|embedding|detect"}])
            item = _ai.models.ModelPreset(
                name=inp.name, kind=inp.kind, backend=inp.backend or "auto",
                path=inp.path, repo=inp.repo,
                arch=inp.arch or "ViT-B-32", pretrained=inp.pretrained,
                device=inp.device,
                language=inp.language, license=inp.license,
                options=dict(inp.options or {}))
            path = _ai.models.save_preset(item)
            return ok({"saved": str(path), **_ai.models.status(item)})
        if action == "remove":
            removed = _ai.models.delete_preset(inp.name)
            if not removed:
                return fail_code("NOT_FOUND", f"model preset '{inp.name}' not found",
                    location={"preset": inp.name},
                    suggestions=[{"action": "vidcraft models presets"}])
            return ok({"removed": inp.name})
        return fail_code("SCHEMA", "action must be status|backends|inspect|register|remove",
            suggestions=[{"action": "pass a valid ai_model action"}])
    except Exception as e:  # noqa: BLE001
        return fail(e)
