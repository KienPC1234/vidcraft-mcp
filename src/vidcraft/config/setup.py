"""Unified P02 setup engine: inspect -> plan -> apply -> verify -> repair.

Separated from Click terminal presentation so every phase is pure/testable without a TTY.
Never installs global system packages, never runs sudo, never edits shell profiles,
never auto-downloads AI weights, and never mutates workspace or client configs on dry-run.
"""
from __future__ import annotations

import os
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from vidcraft.config import diagnostics, manager, mcp_clients
from vidcraft.config.secrets import SecretsStore, scrub
from vidcraft.settings import SETTINGS, Settings
from vidcraft.storage.atomic import write_text

SCHEMA_VERSION = "1.0"

PROFILES: tuple[str, ...] = ("basic", "creator", "studio", "custom")

CUSTOM_CAPABILITY_SPECS: dict[str, dict[str, Any]] = {
    "core": {
        "label": "Core editing & export",
        "depends_on": (),
        "extras": (),
        "system_tools": ("ffmpeg", "ffprobe"),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": False,
    },
    "captions": {
        "label": "Burned-in captions & subtitles",
        "depends_on": ("core",),
        "extras": (),
        "system_tools": ("libass",),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": False,
    },
    "transcription": {
        "label": "Local Speech-to-Text & word timing",
        "depends_on": ("core",),
        "extras": ("stt",),
        "system_tools": (),
        "optional_models": ("stt",),
        "requires_gpu": False,
        "requires_browser": False,
    },
    "audio_enhancement": {
        "label": "Speech cleanup (GTCRN / spectral)",
        "depends_on": ("core",),
        "extras": ("audio-ai",),
        "system_tools": (),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": False,
    },
    "semantic_search": {
        "label": "Semantic transcript & footage search",
        "depends_on": ("core",),
        "extras": ("text-ai", "vision"),
        "system_tools": (),
        "optional_models": ("text", "clip"),
        "requires_gpu": False,
        "requires_browser": False,
    },
    "detection": {
        "label": "Object / subject detection (YOLO opt-in)",
        "depends_on": ("core",),
        "extras": (),
        "system_tools": (),
        "optional_models": ("detect",),
        "requires_gpu": False,
        "requires_browser": False,
    },
    "tts": {
        "label": "Local speech synthesis",
        "depends_on": ("core",),
        "extras": (),
        "system_tools": (),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": False,
    },
    "browser_rendering": {
        "label": "Managed Chromium HTML rendering",
        "depends_on": ("core",),
        "extras": ("codevideo-render",),
        "system_tools": ("chromium",),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": True,
    },
    "codevideo": {
        "label": "Code Video TSX/Tailwind modules",
        "depends_on": ("core", "browser_rendering"),
        "extras": ("codevideo-render",),
        "system_tools": ("node", "esbuild", "chromium"),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": True,
    },
    "thumbnail": {
        "label": "Browser HTML/TSX thumbnails",
        "depends_on": ("core", "browser_rendering"),
        "extras": ("codevideo-render",),
        "system_tools": ("chromium",),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": True,
    },
    "3d": {
        "label": "Browser/GLB 3D scene rendering",
        "depends_on": ("core", "browser_rendering"),
        "extras": ("codevideo-render",),
        "system_tools": ("chromium",),
        "optional_models": (),
        "requires_gpu": False,
        "requires_browser": True,
    },
}

PROFILE_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "basic": ("core", "captions"),
    "creator": ("core", "captions", "transcription", "audio_enhancement", "semantic_search"),
    "studio": (
        "core",
        "captions",
        "transcription",
        "audio_enhancement",
        "semantic_search",
        "browser_rendering",
        "codevideo",
        "thumbnail",
        "3d",
    ),
}


def resolve_capabilities(
    profile: str,
    custom_capabilities: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Resolve profile or custom capability list into a dependency-closed ordered list."""
    p = profile.strip().lower()
    if p not in PROFILES:
        raise ValueError(f"Unsupported profile `{profile}`; choose from {', '.join(PROFILES)}")
    if p != "custom":
        seeds = list(PROFILE_CAPABILITIES[p])
    else:
        raw = [str(c).strip().lower() for c in (custom_capabilities or ()) if str(c).strip()]
        if not raw:
            seeds = ["core", "captions"]
        else:
            invalid = [c for c in raw if c not in CUSTOM_CAPABILITY_SPECS]
            if invalid:
                raise ValueError(
                    f"Unknown custom capabilities: {', '.join(invalid)}. "
                    f"Valid: {', '.join(CUSTOM_CAPABILITY_SPECS)}"
                )
            seeds = raw

    resolved: list[str] = []
    seen: set[str] = set()

    def _visit(cap: str) -> None:
        if cap in seen:
            return
        seen.add(cap)
        for dep in CUSTOM_CAPABILITY_SPECS[cap]["depends_on"]:
            _visit(dep)
        resolved.append(cap)

    _visit("core")
    for cap in seeds:
        _visit(cap)
    return resolved


def recommend_ai_setup(
    env: dict[str, Any],
    *,
    stt_override: str = "",
) -> dict[str, Any]:
    """Recommend Whisper/embedding settings strictly from verified runtime & hardware state."""
    hw = env.get("hardware") or {}
    ai = env.get("ai") or {}
    models = env.get("ai_models") or {}
    extras = env.get("extras") or {}

    ram_gb = hw.get("available_ram_gb") or hw.get("total_ram_gb")
    gpu = hw.get("gpu") or {}
    vram_mb = gpu.get("vram_total_mb")
    stt_cuda = ai.get("stt_cuda", "unknown")
    clip_cuda = ai.get("clip_cuda", "unknown")
    stt_cached = list(models.get("stt_cached") or [])

    if stt_override:
        chosen_stt = stt_override.strip()
        stt_device = "cuda" if stt_cuda == "yes" else "cpu"
        stt_reason = f"Manual override requested (`{chosen_stt}`); verified runtime device `{stt_device}`."
    elif stt_cuda == "yes" and isinstance(vram_mb, int) and vram_mb >= 6000:
        chosen_stt = "small"
        stt_device = "cuda"
        stt_reason = f"Verified CUDA 12 STT runtime with ~{vram_mb} MiB VRAM; `small` balances Vietnamese accuracy and speed (upgradeable to `large-v3-turbo`)."
    elif stt_cuda == "yes" and isinstance(vram_mb, int) and vram_mb >= 3000:
        chosen_stt = "base"
        stt_device = "cuda"
        stt_reason = f"Verified CUDA 12 STT runtime with ~{vram_mb} MiB VRAM; `base` fits comfortably."
    elif isinstance(ram_gb, (int, float)) and ram_gb >= 12.0:
        chosen_stt = "base"
        stt_device = "cpu"
        stt_reason = (
            f"CPU int8 path (`stt_cuda={stt_cuda}`); ~{ram_gb} GB RAM available, "
            "so `base` runs cleanly offline (or `tiny` for faster iteration)."
        )
    else:
        chosen_stt = "tiny"
        stt_device = "cpu"
        ram_note = f"~{ram_gb} GB RAM available" if ram_gb is not None else "RAM unmeasured"
        stt_reason = f"CPU int8 path ({ram_note}); `tiny` keeps memory usage low and setup fast."

    return {
        "whisper_model": chosen_stt,
        "stt_device": stt_device,
        "stt_reason": stt_reason,
        "stt_manual_override": bool(stt_override),
        "stt_cuda_verified": stt_cuda == "yes",
        "clip_cuda_verified": clip_cuda == "yes",
        "cpu_fallback_available": True,
        "stt_runtime_installed": bool(extras.get("stt", {}).get("installed") or ai.get("whisper_cpp")),
        "stt_models_cached": stt_cached,
        "recommended_fetch_commands": [
            f"uv run vidcraft models fetch --stt {chosen_stt}",
            "uv run vidcraft models fetch --text",
        ],
    }


def _evaluate_capabilities(
    selected: list[str],
    env: dict[str, Any],
    *,
    profile: str,
) -> dict[str, Any]:
    comps = env.get("components") or {}
    extras = env.get("extras") or {}
    ai = env.get("ai") or {}
    models = env.get("ai_models") or {}
    cv = env.get("codevideo") or {}
    ff = env.get("ffmpeg") or {}

    stt_cached = models.get("stt_cached") or []
    clip_cached = models.get("clip_cached") or []
    detect_cached = models.get("detect_cached") or []
    text_models = models.get("text_models") or []
    text_cached = bool(text_models and text_models[0].get("cached"))

    already_installed_extras: list[str] = [
        info["extra"]
        for info in extras.values()
        if isinstance(info, dict) and info.get("installed") and info.get("extra")
    ]
    needed_extras: list[str] = []
    missing_extras: list[str] = []
    required_components: list[str] = []
    optional_components: list[str] = []
    unavailable_components: list[str] = []
    capability_states: dict[str, dict[str, Any]] = {}

    for cap in selected:
        spec = CUSTOM_CAPABILITY_SPECS[cap]
        for ex in spec["extras"]:
            if ex not in needed_extras:
                needed_extras.append(ex)
        for st in spec["system_tools"]:
            bucket = required_components if cap == "core" else optional_components
            if st not in bucket:
                bucket.append(st)

        # Compute honest readiness per capability
        runtime_installed = True
        model_available = True
        model_verified = True
        usable = True
        reason = "Ready"

        if cap == "core":
            ff_ok = comps.get("ffmpeg", {}).get("status") == diagnostics.STATUS_READY
            fp_ok = comps.get("ffprobe", {}).get("status") == diagnostics.STATUS_READY
            ws_ok = comps.get("workspace", {}).get("status") == diagnostics.STATUS_READY
            usable = ff_ok and fp_ok and ws_ok
            runtime_installed = ff_ok and fp_ok
            if not usable:
                reason = "Requires FFmpeg, FFprobe, and a writable workspace."
        elif cap == "captions":
            libass_ok = bool(ff.get("libass"))
            runtime_installed = libass_ok
            usable = libass_ok
            if not usable:
                reason = "FFmpeg build lacks libass; SRT sidecar export remains available."
        elif cap == "transcription":
            runtime_installed = bool(extras.get("stt", {}).get("installed") or ai.get("whisper_cpp"))
            model_available = len(stt_cached) > 0
            model_verified = runtime_installed and model_available
            usable = model_verified
            if not runtime_installed:
                reason = "Install `stt` extra (`uv sync --frozen --extra stt`) or `whisper.cpp`."
            elif not model_available:
                reason = "Runtime installed; fetch a local model explicitly (`vidcraft models fetch --stt tiny`)."
        elif cap == "audio_enhancement":
            runtime_installed = bool(extras.get("audio_ai", {}).get("installed"))
            usable = runtime_installed
            if not usable:
                reason = "Install `audio-ai` extra for GTCRN neural speech denoising (basic filters always work)."
        elif cap == "semantic_search":
            text_rt = bool(extras.get("text_ai", {}).get("installed"))
            vis_rt = bool(extras.get("vision", {}).get("installed"))
            runtime_installed = text_rt or vis_rt
            model_available = text_cached or bool(clip_cached)
            model_verified = (text_rt and text_cached) or (vis_rt and bool(clip_cached))
            usable = model_verified
            if not runtime_installed:
                reason = "Install `text-ai` and/or `vision` extras for semantic search."
            elif not model_available:
                reason = "Runtime present; fetch MiniLM (`--text`) or CLIP (`--clip`) weights explicitly."
        elif cap == "detection":
            runtime_installed = bool(comps.get("python", {}).get("status") == diagnostics.STATUS_READY)
            model_available = len(detect_cached) > 0
            model_verified = model_available
            usable = model_verified
            if not usable:
                reason = "Optional ultralytics package + `vidcraft models fetch --detect yolov8n` needed."
        elif cap == "tts":
            from vidcraft import ai as _ai

            tts_backends = _ai.describe("tts")
            runtime_installed = any(b.get("available") for b in tts_backends)
            usable = runtime_installed
            if not usable:
                reason = "Install an optional local TTS backend (e.g. `espeak-ng` or VieNeu worker)."
        elif cap == "browser_rendering":
            rt = cv.get("render", {})
            runtime_installed = bool(rt.get("configured"))
            usable = runtime_installed
            if not usable:
                reason = str(rt.get("reason") or "Install `--extra codevideo-render` and `playwright install chromium`.")
        elif cap in ("codevideo", "thumbnail", "3d"):
            rt = cv.get("render", {})
            bld = cv.get("build", {})
            runtime_installed = bool(rt.get("configured"))
            usable = bool(rt.get("configured") and (cap != "codevideo" or bld.get("configured")))
            if not usable:
                parts = [p for p in (bld.get("reason") if cap == "codevideo" and not bld.get("configured") else "", rt.get("reason") if not rt.get("configured") else "") if p]
                reason = "; ".join(parts) or "Requires managed Chromium and/or Node.js + esbuild."

        if not usable:
            unavailable_components.append(cap)

        capability_states[cap] = {
            "label": spec["label"],
            "runtime_installed": runtime_installed,
            "model_available": model_available,
            "model_verified": model_verified,
            "feature_usable": usable,
            "feature_status": diagnostics.STATUS_READY if usable else diagnostics.STATUS_OPTIONAL_MISSING,
            "reason": reason,
        }

    for ex in needed_extras:
        ex_key = ex.replace("-", "_")
        if not extras.get(ex_key, {}).get("installed"):
            missing_extras.append(ex)

    # Preserve already-installed extras alongside newly requested ones so `uv sync` does not prune them!
    combined_extras = sorted(set(already_installed_extras) | set(needed_extras))
    extra_flags = " ".join(f"--extra {e}" for e in combined_extras)
    sync_command = f"uv sync --frozen {extra_flags}".strip() if combined_extras else "uv sync --frozen"

    return {
        "profile": profile,
        "selected_capabilities": selected,
        "required_components": required_components,
        "optional_components": optional_components,
        "unavailable_components": unavailable_components,
        "already_installed_extras": sorted(already_installed_extras),
        "needed_extras": needed_extras,
        "missing_extras": missing_extras,
        "recommended_sync_command": sync_command if missing_extras else None,
        "estimated_download_size": "unknown (not downloaded during offline setup planning)",
        "capabilities": capability_states,
    }


def resolve_workspace_plan(
    workspace_arg: str | Path | None,
    settings: Settings,
    *,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Determine target workspace cleanly while honoring VIDCRAFT precedence rules."""
    raw = str(workspace_arg).strip() if workspace_arg is not None else ""
    explicit = bool(raw)
    if explicit:
        if "\x00" in raw:
            return {
                "path": raw,
                "source": "cli_invalid",
                "valid": False,
                "exists": False,
                "is_dir": False,
                "writable": False,
                "would_create": False,
                "error": "Workspace path contains null byte",
                "free_gb": -1.0,
                "existing_projects_count": 0,
                "has_unicode": any(ord(c) > 127 for c in raw),
                "has_spaces": " " in raw,
                "env_override_warning": "",
            }
        target = Path(raw).expanduser().resolve()
        source = "cli"
    else:
        target = settings.data_dir
        if os.environ.get("VIDCRAFT_WORKSPACE", "").strip():
            source = "env:VIDCRAFT_WORKSPACE"
        elif os.environ.get("VIDCRAFT_DATA", "").strip():
            source = "env:VIDCRAFT_DATA"
        elif manager.effective_workspace(manager.load(config_dir)):
            source = "config.toml"
        else:
            source = "default"

    probe_settings = Settings(
        data_dir=target,
        ffmpeg_bin=settings.ffmpeg_bin,
        ffprobe_bin=settings.ffprobe_bin,
        whisper_model=settings.whisper_model,
        caption_fonts=settings.caption_fonts,
        allowed_roots=settings.allowed_roots,
    )
    ws = diagnostics.workspace_caps(probe_settings, check_write=False)

    env_ws = (os.environ.get("VIDCRAFT_WORKSPACE") or os.environ.get("VIDCRAFT_DATA") or "").strip()
    env_override_warning = ""
    if explicit and env_ws:
        resolved_env = str(Path(env_ws).expanduser().resolve())
        if resolved_env != str(target):
            env_override_warning = (
                f"VIDCRAFT_WORKSPACE/VIDCRAFT_DATA is currently set to `{env_ws}` and overrides `config.toml` "
                "until unset or updated."
            )

    return {
        "path": ws["path"],
        "source": source,
        "valid": ws["status"] == diagnostics.STATUS_READY,
        "exists": ws["exists"],
        "is_dir": ws["is_dir"],
        "writable": ws["writable"],
        "would_create": not ws["exists"] and ws["writable"],
        "error": ws["error"],
        "free_gb": ws["free_gb"],
        "existing_projects_count": ws["project_count"] or 0,
        "has_unicode": ws["has_unicode"],
        "has_spaces": ws["has_spaces"],
        "env_override_warning": env_override_warning,
    }


def plan_setup(
    settings: Settings | None = None,
    *,
    profile: str = "basic",
    custom_capabilities: list[str] | tuple[str, ...] | None = None,
    workspace: str | Path | None = None,
    client: str = "generic",
    client_config_path: Path | None = None,
    client_scope: str = "user",
    stt_model: str = "",
    config_dir: Path | None = None,
    home_override: Path | None = None,
    platform_override: str | None = None,
    allowed_roots: list[Path] | None = None,
    mcp_mode: str | None = None,
) -> dict[str, Any]:
    """Build a complete read-only setup plan without modifying any file or directory."""
    from vidcraft.mcp.mode import resolve_mcp_mode

    resolved_explicit_mode: str | None = None
    if mcp_mode is not None and str(mcp_mode).strip() != "":
        resolved_explicit_mode = resolve_mcp_mode(mcp_mode, {})

    active_settings = settings or SETTINGS
    selected = resolve_capabilities(profile, custom_capabilities)
    ws_plan = resolve_workspace_plan(workspace, active_settings, config_dir=config_dir)

    inspect_settings = active_settings
    if workspace and ws_plan["valid"]:
        inspect_settings = Settings(
            data_dir=Path(ws_plan["path"]),
            ffmpeg_bin=active_settings.ffmpeg_bin,
            ffprobe_bin=active_settings.ffprobe_bin,
            whisper_model=active_settings.whisper_model,
            caption_fonts=active_settings.caption_fonts,
            allowed_roots=active_settings.allowed_roots,
        )

    need_codevideo = any(c in ("browser_rendering", "codevideo", "thumbnail", "3d") for c in selected) or profile == "studio"
    env = diagnostics.inspect_environment(
        inspect_settings,
        create_workspace_probe=False,
        platform_override=platform_override,
        include_codevideo=need_codevideo,
    )

    cap_eval = _evaluate_capabilities(selected, env, profile=profile)
    ai_rec = recommend_ai_setup(env, stt_override=stt_model)

    secrets_store = SecretsStore(config_dir)
    secret_values = [
        val
        for pid in secrets_store.status_all()
        if (val := secrets_store.get(pid))
    ]
    ws_path_for_mcp = Path(ws_plan["path"]) if ws_plan["valid"] else active_settings.data_dir
    server_spec = mcp_clients.resolve_server_command(
        workspace=ws_path_for_mcp,
        allowed_roots=allowed_roots,
        secrets_to_scrub=secret_values,
        mcp_mode=resolved_explicit_mode,
    )

    mcp_plan = mcp_clients.plan_mcp_config(
        client,
        server_spec,
        config_path=client_config_path,
        scope=client_scope,
        platform_override=platform_override,
        home_override=home_override,
        mcp_mode=resolved_explicit_mode,
    )

    current_cfg = manager.load(config_dir)
    cfg_changes: list[str] = []
    if workspace and manager.effective_workspace(current_cfg) != str(ws_path_for_mcp):
        cfg_changes.append(f"storage.workspace -> {ws_path_for_mcp}")
    if current_cfg.ai.whisper_model != ai_rec["whisper_model"]:
        cfg_changes.append(f"ai.whisper_model -> {ai_rec['whisper_model']}")

    ok_core = bool(env["ok"] and ws_plan["valid"])
    result = scrub({
        "schema_version": SCHEMA_VERSION,
        "ok": ok_core,
        "profile": profile,
        "mcp_mode": mcp_plan.get("mcp_mode", "full"),
        "selected_capabilities": selected,
        "environment": env,
        "workspace_plan": ws_plan,
        "dependency_plan": cap_eval,
        "model_recommendations": ai_rec,
        "config_plan": {
            "path": str(manager.config_path(config_dir)),
            "changes": cfg_changes,
            "unchanged": not cfg_changes,
        },
        "mcp_plan": mcp_plan,
        "next_actions": _next_actions_for_plan(ok_core, profile, mcp_plan, cap_eval),
    }, secret_values)
    del secret_values
    return result


def _next_actions_for_plan(
    ok_core: bool,
    profile: str,
    mcp_plan: dict[str, Any],
    cap_eval: dict[str, Any],
) -> list[str]:
    actions: list[str] = []
    if not ok_core:
        actions.append("Resolve required environment or workspace issues shown above, then re-run `vidcraft doctor`.")
    if cap_eval.get("recommended_sync_command"):
        actions.append(f"Install optional Python dependencies for `{profile}`: `{cap_eval['recommended_sync_command']}`")
    if mcp_plan.get("action") == "snippet_only":
        actions.append("Paste the generated MCP snippet into your client, or re-run with `--client opencode|codex|claude-code|cursor|vscode`.")
    actions.append("Run `uv run vidcraft demo` to generate an editable 18-second offline video.")
    return actions


def apply_setup(
    plan: dict[str, Any],
    *,
    dry_run: bool = False,
    apply_workspace: bool = True,
    apply_config: bool = True,
    apply_client_config: bool = False,
    client_config_path: Path | None = None,
    client_scope: str = "user",
    config_dir: Path | None = None,
    home_override: Path | None = None,
) -> dict[str, Any]:
    """Execute planned setup actions atomically. Zero filesystem mutation when dry_run=True."""
    if dry_run:
        return {
            "schema_version": SCHEMA_VERSION,
            "dry_run": True,
            "applied": False,
            "workspace_created": False,
            "workspace_writable": plan["workspace_plan"]["writable"],
            "config_status": "dry_run",
            "config_path": plan["config_plan"]["path"],
            "mcp_result": {**plan["mcp_plan"], "applied": False, "backup_path": None},
            "error": "",
        }

    ws_plan = plan["workspace_plan"]
    if not ws_plan["valid"]:
        return {
            "schema_version": SCHEMA_VERSION,
            "dry_run": False,
            "applied": False,
            "workspace_created": False,
            "workspace_writable": False,
            "config_status": "skipped",
            "config_path": plan["config_plan"]["path"],
            "mcp_result": {**plan["mcp_plan"], "applied": False, "backup_path": None},
            "error": ws_plan.get("error") or "Workspace is not writable or invalid",
        }

    ws_path = Path(ws_plan["path"])
    ws_existed = ws_path.exists()
    workspace_created = False
    if apply_workspace:
        ws_path.mkdir(parents=True, exist_ok=True)
        workspace_created = not ws_existed
        probe_settings = Settings(data_dir=ws_path)
        ws_after = diagnostics.workspace_caps(probe_settings, check_write=True)
        if not ws_after["writable"]:
            return {
                "schema_version": SCHEMA_VERSION,
                "dry_run": False,
                "applied": False,
                "workspace_created": workspace_created,
                "workspace_writable": False,
                "config_status": "skipped",
                "config_path": plan["config_plan"]["path"],
                "mcp_result": {**plan["mcp_plan"], "applied": False, "backup_path": None},
                "error": ws_after.get("error") or f"Workspace write verification failed: {ws_path}",
            }

    config_status = "unchanged"
    cfg_path = manager.config_path(config_dir)
    if apply_config and not plan["config_plan"]["unchanged"]:
        cfg = manager.load(config_dir)
        changed = False
        if ws_plan["source"] == "cli" and manager.effective_workspace(cfg) != str(ws_path):
            cfg.storage.workspace = str(ws_path)
            changed = True
        rec_model = plan["model_recommendations"]["whisper_model"]
        if cfg.ai.whisper_model != rec_model and (
            plan["profile"] in ("creator", "studio", "custom")
            or plan["model_recommendations"].get("stt_manual_override")
        ):
            cfg.ai.whisper_model = rec_model
            changed = True
        if changed:
            cfg_existed = cfg_path.is_file()
            if cfg_existed:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                write_text(cfg_path.with_name(f"{cfg_path.name}.vidcraft.{stamp}.bak"), cfg_path.read_text(encoding="utf-8"))
            manager.save(cfg, config_dir)
            config_status = "updated" if cfg_existed else "created"

    mcp_plan = plan["mcp_plan"]
    if apply_client_config:
        server_spec = mcp_plan.get("server_spec") or {
            "command": mcp_plan["entry"]["command"],
            "args": mcp_plan["entry"]["args"],
            "env": mcp_plan["entry"].get("env", {}),
        }
        mcp_res = mcp_clients.apply_mcp_config(
            mcp_plan["client"],
            server_spec,
            config_path=client_config_path,
            scope=client_scope,
            home_override=home_override,
            dry_run=False,
        )
    else:
        mcp_res = {**mcp_plan, "applied": False, "backup_path": None}

    return {
        "schema_version": SCHEMA_VERSION,
        "dry_run": False,
        "applied": True,
        "workspace_created": workspace_created,
        "workspace_writable": True,
        "config_status": config_status,
        "config_path": str(cfg_path),
        "mcp_result": mcp_res,
        "error": mcp_res.get("parse_error", "") if mcp_res.get("action") == "error" else "",
    }


def repair_setup(
    settings: Settings | None = None,
    *,
    apply: bool = False,
    config_dir: Path | None = None,
    home_override: Path | None = None,
    client: str = "generic",
    client_config_path: Path | None = None,
    client_scope: str = "user",
) -> dict[str, Any]:
    """Inspect common configuration/workspace/client breaks cleanly; only repair safe targets when apply=True."""
    active = settings or SETTINGS
    env = diagnostics.inspect_environment(active, create_workspace_probe=False, include_codevideo=True)
    cfg_path = manager.config_path(config_dir)
    findings: list[dict[str, Any]] = []
    actions_taken: list[str] = []

    for iss in env["issues"]:
        findings.append(iss)

    config_corrupt = False
    if cfg_path.exists():
        try:
            tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            config_corrupt = True
            findings.append({
                "code": "CONFIG_TOML_INVALID",
                "severity": "error",
                "status": diagnostics.STATUS_MISCONFIGURED,
                "component": "config",
                "message": f"User config `{cfg_path}` has invalid TOML syntax: {exc}",
                "affected_features": ["Persistent setup preferences"],
                "available_alternative": "Defaults remain active cleanly in memory.",
                "recommended_action": f"Inspect `{cfg_path}` or restore a `.bak` backup file alongside it.",
                "verification_method": "uv run vidcraft setup --repair",
            })

    # Inspect client config if a file target is configured
    plan = plan_setup(
        active,
        client=client,
        client_config_path=client_config_path,
        client_scope=client_scope,
        config_dir=config_dir,
        home_override=home_override,
    )
    mcp_plan = plan["mcp_plan"]
    if mcp_plan.get("action") == "error":
        findings.append({
            "code": "MCP_CLIENT_CONFIG_INVALID",
            "severity": "warning",
            "status": diagnostics.STATUS_MISCONFIGURED,
            "component": f"mcp:{mcp_plan['client']}",
            "message": mcp_plan.get("parse_error") or mcp_plan.get("diff_summary"),
            "affected_features": [f"{mcp_plan['client']} auto-registration"],
            "available_alternative": "Use the standalone snippet printed by `vidcraft setup --client ...`.",
            "recommended_action": f"Fix syntax in `{mcp_plan['target_path']}` or restore a `.bak` backup.",
            "verification_method": f"uv run vidcraft setup --client {mcp_plan['client']} --dry-run",
        })

    if apply:
        ws = env["workspace"]
        ws_path = Path(ws["path"])
        if not ws["exists"] and ws["writable"] and "\x00" not in ws["path"]:
            ws_path.mkdir(parents=True, exist_ok=True)
            actions_taken.append(f"Created missing workspace directory `{ws_path}` (existing files untouched).")
        if config_corrupt:
            baks = sorted(cfg_path.parent.glob(f"{cfg_path.name}*.bak*"))
            if baks:
                latest = baks[-1]
                try:
                    raw_bak = latest.read_text(encoding="utf-8")
                    tomllib.loads(raw_bak)
                    write_text(cfg_path, raw_bak)
                    config_corrupt = False
                    actions_taken.append(f"Restored valid config.toml from backup `{latest.name}`.")
                except Exception:  # noqa: BLE001
                    pass
        if actions_taken:
            env = diagnostics.inspect_environment(active, create_workspace_probe=False, include_codevideo=True)

    return {
        "schema_version": SCHEMA_VERSION,
        "ok": env["ok"] and not config_corrupt,
        "apply": apply,
        "findings": findings,
        "actions_taken": actions_taken,
        "workspace_path": env["workspace"]["path"],
        "config_path": str(cfg_path),
    }


def run_first_demo(settings: Settings) -> dict[str, Any]:
    """Run P01's offline flagship demo as the post-setup first-run check."""
    from vidcraft.app.demo import run_flagship_demo

    return run_flagship_demo(settings)
