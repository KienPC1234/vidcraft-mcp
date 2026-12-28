"""Media/footage/AI tools."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from vidcraft.settings import Settings
from vidcraft.storage.jobs import JobContext

from .common import fail, fail_code, load_edit_revision, ok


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

        def run(ctx):
            ctx.progress("analyzing_footage", 0, 1)
            return _ft.analyze(settings, inp.project_id, inp.asset_id, kinds, inp.per_shot_samples)

        return _submit_analysis(settings, inp.project_id, inp, "footage", run)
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

        def run(ctx):
            ctx.progress("selecting_shots", 0, 1)
            return _ft.select(settings, inp.project_id, inp.asset_id,
                              inp.min_len_sec, inp.max_clips, inp.min_sharpness)

        return _submit_analysis(settings, inp.project_id, inp, "select", run)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_track_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import motion_track as _mt

        revision = load_edit_revision(settings, inp.project_id).revision if inp.clip_id else None

        def run(ctx):
            if revision is not None:
                load_edit_revision(settings, inp.project_id, revision)
            ctx.progress("tracking", 0, 1)
            artifacts = _mt.track(settings, inp.project_id, inp.asset_id, inp.mode,
                                  inp.start_sec, inp.end_sec, inp.n, inp.smooth_win,
                                  inp.box or None, inp.clip_id)
            if revision is not None:
                load_edit_revision(settings, inp.project_id, revision)
            return artifacts

        return _submit_analysis(settings, inp.project_id, inp, "track", run, revision=revision)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def _submit_analysis(settings: Settings, project_id: str, inp: BaseModel, kind: str,
                     run: Callable[[JobContext], dict], estimate: float = 10,
                     revision: int | None = None) -> dict:
    from hashlib import sha256

    from vidcraft.storage.jobs import submit

    revision = load_edit_revision(settings, project_id, revision).revision
    digest = sha256(inp.model_dump_json().encode()).hexdigest()
    key = f"analysis:{settings.data_dir.resolve()}:{project_id}:{revision}:{kind}:{digest}"
    record = submit(settings, project_id, f"analysis.{kind}", revision, key, estimate, run)
    return ok(record, revision, next_actions=["job_get"])


def footage_detect_impl(settings, inp) -> dict:
    try:
        from vidcraft.ai import DetectOptions
        from vidcraft.ai.models import resolve_for
        from vidcraft.media import detect as _dt

        preset, model = resolve_for("detect", inp.model)
        if preset is None and model not in ("", _dt.DEFAULT_MODEL):
            return fail_code("POLICY", "Use a detector preset registered on the host",
                             suggestions=[{"action": "vidcraft models register"}])
        if preset is None:
            model = ""
        device = preset.device if preset and inp.device == "auto" else inp.device
        opts = DetectOptions.model_validate({"model": model, "device": device,
                                             "backend": preset.backend if preset else "auto",
                                             "classes": inp.classes, "conf": inp.conf,
                                             "max_frames": inp.max_frames})

        def run(ctx):
            ctx.progress("detecting", 0, 1)
            return _dt.detect_asset(settings, inp.project_id, inp.asset_id,
                                    opts, inp.start_sec, inp.end_sec, ctx=ctx)

        return _submit_analysis(settings, inp.project_id, inp, "detect", run)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def footage_search_impl(settings, inp) -> dict:
    try:
        if inp.mode == "local":
            from vidcraft.media import local_search

            data = local_search.search(
                settings, inp.project_id, inp.query,
                media_type=str(getattr(inp, "media_type", "") or ""),
                filters=dict(getattr(inp, "filters", None) or {}),
                limit=inp.limit,
            )
            return ok(data, warnings=[
                f"{d.get('code')}: {d.get('message')}"
                for d in data.get("diagnostics", [])
            ], next_actions=[])
        if inp.mode == "transcript_semantic":
            from vidcraft.media import transcript_search
            from vidcraft.media.fetch import TEXT_MODEL

            if not inp.query.strip():
                return fail_code("SCHEMA", "Transcript semantic search requires a non-empty query")
            if inp.device not in ("auto", "cpu") or inp.model not in ("", TEXT_MODEL) or inp.arch:
                return fail_code("UNSUPPORTED", "Transcript semantic search uses multilingual MiniLM on CPU")

            def run_text(ctx):
                return transcript_search.search(settings, inp.project_id, inp.query,
                                                asset_id=inp.asset_id, language=inp.language or "",
                                                limit=inp.limit, ctx=ctx)

            return _submit_analysis(settings, inp.project_id, inp, "transcript_semantic", run_text)
        if inp.mode == "semantic":
            from vidcraft.media import semantic as _sem

            if not inp.query.strip():
                return fail_code("SCHEMA", "Semantic search needs a non-empty query")

            def run(ctx):
                return _sem.search(settings, inp.project_id, inp.query,
                                   model=inp.model or None, limit=inp.limit,
                                   device=inp.device or None, arch=inp.arch or None,
                                   asset_id=inp.asset_id, frames_per_video=inp.frames_per_video,
                                   ctx=ctx)

            return _submit_analysis(settings, inp.project_id, inp, "semantic", run)
        from vidcraft.media import transcripts as _tr

        if inp.mode == "transcript":
            return ok(_tr.read_page(settings, inp.project_id, inp.asset_id,
                                    inp.offset, min(inp.limit, 20)))
        return ok(_tr.search(settings, inp.project_id, inp.query, inp.limit, asset_id=inp.asset_id))
    except Exception as e:  # noqa: BLE001
        return fail(e)


def transcript_transcribe_impl(settings, inp) -> dict:
    try:
        from vidcraft.media import stt as _stt
        from vidcraft.media import transcripts as _tr

        if inp.binary:
            return fail_code("POLICY", "Configure the whisper.cpp binary on the host")
        if inp.chunked and inp.source_range is not None:
            return fail_code("SCHEMA", "Chunked transcription cannot be combined with a source range")
        if inp.source_range is not None and inp.replace_existing:
            return fail_code("SCHEMA", "Source-range transcription cannot replace the attached transcript")
        if not inp.replace_existing:
            from vidcraft.app.assets import get_assets_manifest

            # Validate the ID against the manifest before building a transcript path.
            if inp.asset_id not in get_assets_manifest(settings, inp.project_id):
                return fail_code("NOT_FOUND", "Asset is not ingested", location={"asset_id": inp.asset_id})
            if (inp.source_range is None
                    and _tr.transcript_path(settings, inp.project_id, inp.asset_id).exists()):
                return fail_code("CONFLICT", "A transcript is already attached",
                                 location={"asset_id": inp.asset_id},
                                 suggestions=[{"action": "footage_search", "params": {
                                     "project_id": inp.project_id, "asset_id": inp.asset_id,
                                     "mode": "transcript"}}])

        def run(ctx):
            report = _stt.transcribe(settings, inp.project_id, inp.asset_id,
                                     inp.model or None, inp.language or None,
                                     inp.max_sec, inp.device or None, inp.engine or None,
                                     compute_type=inp.compute_type or None,
                                     beam_size=inp.beam_size or None,
                                     vad=inp.vad, word_timestamps=inp.word_timestamps,
                                     temperature=inp.temperature or None,
                                     task=inp.task or None, vad_threshold=inp.vad_threshold or None,
                                     min_silence_ms=inp.min_silence_ms or None,
                                     speech_pad_ms=inp.speech_pad_ms or None,
                                     initial_prompt=inp.initial_prompt or None, ctx=ctx,
                                     mixed_language=inp.mixed_language, hotwords=inp.hotwords,
                                     source_range=inp.source_range, chunked=inp.chunked)
            ctx.check()
            if inp.source_range is not None:
                return report
            return _tr.apply_machine_transcript(settings, inp.project_id, inp.asset_id, report,
                                                replace_existing=inp.replace_existing)

        seconds = inp.source_range.duration_ms / 1000 if inp.source_range is not None else inp.max_sec
        return _submit_analysis(settings, inp.project_id, inp, "transcribe", run, estimate=seconds * 0.15)
    except Exception as e:  # noqa: BLE001
        return fail(e)


def ai_status_impl() -> dict:
    try:
        from vidcraft import ai as _ai
        from vidcraft.media.fetch import status as cached_models
        from vidcraft.remotion.probe import probe_remotion

        return ok({
            **_ai.status(),
            "cached_weights": cached_models(),
            "remotion": probe_remotion(),
        })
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
                    suggestions=[{"action": "pass name and kind=stt|embedding"}])
            existing = _ai.models.get_preset(inp.name)
            if inp.kind == "detect" or (existing and existing.kind == "detect"):
                return fail_code("POLICY", "Register detector presets on the host",
                                 suggestions=[{"action": "vidcraft models register"}])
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
            existing = _ai.models.get_preset(inp.name)
            if existing and existing.kind == "detect":
                return fail_code("POLICY", "Remove detector presets on the host",
                                 suggestions=[{"action": "vidcraft models remove"}])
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
