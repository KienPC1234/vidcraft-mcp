"""Human CLI: doctor + demo. Cross-platform (pathlib, no shell=True)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Concatenate, Literal, ParamSpec, cast

import click

from vidcraft.settings import SETTINGS

if TYPE_CHECKING:
    from vidcraft.codevideo.drafts import DraftSession, Drafts

_draft_parameters = ParamSpec("_draft_parameters")


@click.group()
def main() -> None:
    """VIDCraft local tools."""


@main.command("doctor")
def doctor_cmd() -> None:
    """Check python/ffmpeg/env — exit non-zero on fail."""
    ok = True
    click.echo(f"python: {sys.version.split()[0]}")
    for name, b in (("ffmpeg", SETTINGS.ffmpeg_bin), ("ffprobe", SETTINGS.ffprobe_bin)):
        found = shutil.which(b) if not Path(b).exists() else b
        has_ass = None
        if found:
            try:
                r = subprocess.run([b, "-hide_banner", "-filters"],
                                   capture_output=True, text=True, timeout=15, shell=False)
                has_ass = "ass" in (r.stdout or "")
            except Exception:  # noqa: BLE001
                has_ass = False
        status = "OK" if found else "MISSING"
        click.echo(f"{name}: {b} [{status}] libass={has_ass}")
        if not found:
            ok = False
    d = SETTINGS.data_dir
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        click.echo(f"data_dir: {d} [writable]")
    except Exception as e:  # noqa: BLE001
        click.echo(f"data_dir: {d} [FAIL: {e}]")
        ok = False
    click.echo(f"workspace: {SETTINGS.data_dir} (VIDCRAFT_WORKSPACE or VIDCRAFT_DATA)")
    try:
        from vidcraft.storage import registry as _reg

        rows = _reg.list_all(SETTINGS)
        click.echo(f"registry: {SETTINGS.registry_path} [{len(rows)} projects]")
    except Exception as e:  # noqa: BLE001
        click.echo(f"registry: FAIL {e}")
    if not ok:
        raise SystemExit(1)
    # Optional capability lines: report honestly, never fail the doctor.
    try:
        from vidcraft.codevideo.runtime import probe_codevideo

        cv = probe_codevideo()
        click.echo("codevideo: validate={} build={} render={}".format(
            "yes" if cv["validate"]["configured"] else "no",
            "yes" if cv["build"]["configured"] else "no",
            "yes" if cv["render"]["configured"] else "no"))
        for stage in ("build", "render"):
            if not cv[stage]["configured"]:
                click.echo(f"  {stage}: {str(cv[stage].get('reason', ''))[:140]}")
    except Exception as e:  # noqa: BLE001
        click.echo(f"codevideo: probe failed ({type(e).__name__})")
    try:
        from vidcraft.codevideo.worker import toolchain

        tc = toolchain.probe_toolchain()
        versions = tc.get("versions", {})
        click.echo("build tools: " + " ".join(
            f"{k}={v}" for k, v in versions.items())
            + f" tailwind={'yes' if tc.get('tailwind_available') else 'no'}")
    except Exception as e:  # noqa: BLE001
        reason = getattr(e, "payload", {}).get("details", {}).get("missing")
        click.echo("build tools: missing "
                   + (",".join(reason) if reason else type(e).__name__))
    try:
        from vidcraft.render.browser_executor import (
            SandboxProfile,
            resolve_sandbox_uid,
            sandbox_status,
        )

        sb = sandbox_status(SandboxProfile())
        click.echo(f"os sandbox: available={'yes' if sb.get('available') else 'no'} "
                   f"helper={sb.get('helper')} uid={resolve_sandbox_uid()} "
                   f"limits={sb.get('limits')}")
    except Exception as e:  # noqa: BLE001
        click.echo(f"os sandbox: probe failed ({type(e).__name__})")
    try:
        import importlib.util as _ilu

        gui = _ilu.find_spec("dearpygui") is not None
        click.echo(f"settings gui: dearpygui={'yes' if gui else 'no'}"
                   + ("" if gui else " (optional: uv sync --extra gui)"))
    except Exception:  # noqa: BLE001
        click.echo("settings gui: dearpygui=unknown")
    click.echo(f"fonts: {len(SETTINGS.caption_fonts)} configured "
               f"({', '.join(SETTINGS.caption_fonts[:3])})")
    click.echo("doctor: GREEN")


@main.command("projects")
def list_cmd() -> None:
    """List workspace projects."""
    from vidcraft.app.service import list_projects

    for r in list_projects(SETTINGS):
        click.echo(f"{r['project_id']}  {r.get('name','')}  rev={r.get('revision')}  {r.get('path','')}")


@main.command("relink")
@click.argument("project_id")
@click.option("--root", "roots", multiple=True, help="Extra search folders")
def relink_cmd(project_id: str, roots: tuple) -> None:
    """Find moved footage by filename+size and update the manifest."""
    from vidcraft.app.service import relink_project

    click.echo(relink_project(SETTINGS, project_id, list(roots) or None))


@main.command("package")
@click.argument("project_id")
@click.option("--out", default="", help="Destination zip path")
def package_cmd(project_id: str, out: str) -> None:
    """Zip a portable project (excludes rebuildable caches)."""
    from vidcraft.app.service import package_project

    click.echo(package_project(SETTINGS, project_id, out))


@main.command("cleanup")
@click.argument("project_id")
def cleanup_cmd(project_id: str) -> None:
    """Delete rebuildable working files. Exports and sources are kept."""
    from vidcraft.app.service import cleanup_project

    click.echo(cleanup_project(SETTINGS, project_id))


@main.command("health")
@click.argument("project_id")
def health_cmd(project_id: str) -> None:
    """Read-only project checkup: offline assets, dangling refs, revisions."""
    import json

    from vidcraft.app.service import project_health

    click.echo(json.dumps(project_health(SETTINGS, project_id), indent=2, ensure_ascii=False))


@main.command("retarget")
@click.argument("project_id")
@click.argument("profile")
def retarget_cmd(project_id: str, profile: str) -> None:
    """Switch output canvas/profile (same fps only)."""
    import json

    from vidcraft.app.service import retarget_project

    click.echo(json.dumps(retarget_project(SETTINGS, project_id, profile),
                          indent=2, ensure_ascii=False))


@main.command("scan")
@click.argument("project_id")
@click.argument("asset_id")
@click.option("--kinds", default="silence", help="Comma list: silence,black,freeze,loudness,beats")
def scan_cmd(project_id: str, asset_id: str, kinds: str) -> None:
    """Signal-based findings (silence/black/freeze/loudness) as suggestions. Never auto-cuts."""
    import json

    from vidcraft.app.service import asset_paths
    from vidcraft.render import scan as _scan

    src = asset_paths(SETTINGS, project_id).get(asset_id)
    if src is None or not src.exists():
        raise SystemExit(f"asset {asset_id} missing (relink first)")
    click.echo(json.dumps(_scan.scan_media(SETTINGS, src, kinds.split(",")),
                          indent=2, ensure_ascii=False))


@main.command("collage")
@click.argument("project_id")
@click.option("--cols", default=2, type=int)
@click.option("--out", default="", help="Output filename in renders/")
def collage_cmd(project_id: str, cols: int, out: str) -> None:
    """Photo grid from ingested images (Pillow path, no video needed)."""
    import json

    from vidcraft.app.service import collage_grids, get_assets_manifest

    aids = [aid for aid, info in get_assets_manifest(SETTINGS, project_id).items()
            if info.get("kind") == "image"]
    click.echo(json.dumps(collage_grids(SETTINGS, project_id, aids, cols, out_name=out or ""),
                          indent=2, ensure_ascii=False))


@main.command("qa")
@click.argument("project_id")
@click.option("--artifact", default="", help="Rendered file for post-export checks")
def qa_cmd(project_id: str, artifact: str) -> None:
    """Static preflight plus optional post-export verification."""
    import json

    from vidcraft.app.service import asset_paths, get_assets_manifest
    from vidcraft.render import qa as _qa
    from vidcraft.storage.store import load_project

    p = load_project(SETTINGS, project_id)
    assets = asset_paths(SETTINGS, project_id)
    meta = get_assets_manifest(SETTINGS, project_id)
    report: dict = {"preflight": _qa.preflight(p, {k: str(v) for k, v in assets.items()}, meta, SETTINGS)}
    if artifact:
        from pathlib import Path as _P

        report["post_export"] = _qa.post_export(SETTINGS, _P(artifact).expanduser())
    click.echo(json.dumps(report, indent=2, ensure_ascii=False, default=str))


@main.command("transcript-attach")
@click.argument("project_id")
@click.argument("asset_id")
@click.option("--path", "fpath", default="", help=".srt/.txt file under approved roots")
@click.option("--text", default="", help="Inline transcript text")
@click.option("--lang", default="en")
def transcript_attach_cmd(project_id: str, asset_id: str, fpath: str, text: str, lang: str) -> None:
    """Attach a user-supplied transcript (never ML-guessed)."""
    import json

    from vidcraft.media import transcripts as _tr

    click.echo(json.dumps(_tr.attach_transcript(SETTINGS, project_id, asset_id,
                                                text=text, path=fpath, lang=lang),
                          indent=2, ensure_ascii=False))


@main.command("search")
@click.argument("project_id")
@click.argument("query")
@click.option("--limit", default=10, type=int)
def search_cmd(project_id: str, query: str, limit: int) -> None:
    """Keyword search transcripts/filenames/markers/captions (no models)."""
    import json

    from vidcraft.media import transcripts as _tr

    click.echo(json.dumps(_tr.search(SETTINGS, project_id, query, limit),
                          indent=2, ensure_ascii=False, default=str))


@main.command("track")
@click.argument("project_id")
@click.argument("asset_id")
@click.option("--mode", default="camera", type=click.Choice(["camera", "box"]))
@click.option("--start", "start_sec", default=0.0, type=float)
@click.option("--end", "end_sec", default=0.0, type=float)
@click.option("--n", default=24, type=int)
@click.option("--box", default="", help="box mode: x,y,w,h normalized (e.g. 0.2,0.3,0.2,0.2)")
@click.option("--clip", "clip_id", default="")
def track_cmd(project_id: str, asset_id: str, mode: str, start_sec: float,
              end_sec: float, n: int, box: str, clip_id: str) -> None:
    """Classical motion tracking (no models). Prints keyframes + quality."""
    import json

    from vidcraft.media import motion_track as _mt

    parsed = [float(v) for v in box.split(",")] if box else None
    click.echo(json.dumps(_mt.track(SETTINGS, project_id, asset_id, mode,
                                    start_sec, end_sec, n, 5, parsed, clip_id),
                          indent=2, ensure_ascii=False, default=str))


@main.command("transcribe")
@click.argument("project_id")
@click.argument("asset_id")
@click.option("--model", default="", help="Whisper model name or local path")
@click.option("--lang", default="", help="Language hint, empty = auto-detect")
@click.option("--max-sec", default=600.0, type=float)
@click.option("--engine", default="auto", help="auto|faster-whisper|whisper.cpp|<plugin>")
@click.option("--device", default="auto", type=click.Choice(["auto", "cpu", "cuda"]))
@click.option("--binary", default="", help="whisper.cpp binary override")
@click.option("--task", default="transcribe", type=click.Choice(["transcribe", "translate"]))
@click.option("--vad-threshold", default=0.0, type=float, help="VAD threshold (0 = default 0.5)")
@click.option("--min-silence-ms", default=0, type=int, help="VAD min silence ms (0 = default 2000)")
@click.option("--speech-pad-ms", default=0, type=int, help="VAD speech padding ms (0 = default 400)")
@click.option("--replace-existing", is_flag=True, help="Replace an attached transcript")
@click.option("--mixed-language", is_flag=True, help="Redetect language in successive speech windows")
@click.option("--hotword", "hotwords", multiple=True, help="Vocabulary hint. Repeat for multiple names.")
def transcribe_cmd(project_id: str, asset_id: str, model: str, lang: str,
                   max_sec: float, engine: str, device: str, binary: str,
                   task: str, vad_threshold: float, min_silence_ms: int,
                   speech_pad_ms: int, replace_existing: bool, mixed_language: bool,
                   hotwords: tuple[str, ...]) -> None:
    """Local STT (optional engines, never downloads weights) + attach."""
    import json

    from vidcraft.media import stt as _stt
    from vidcraft.media import transcripts as _tr

    rep = _stt.transcribe(SETTINGS, project_id, asset_id,
                          model or None, lang or None, max_sec,
                          device or None, engine or None, binary or None,
                          task=task or None,
                          vad_threshold=vad_threshold or None,
                          min_silence_ms=min_silence_ms or None,
                          speech_pad_ms=speech_pad_ms or None,
                          mixed_language=mixed_language or None,
                          hotwords=list(hotwords) if hotwords else None)
    result = _tr.apply_machine_transcript(SETTINGS, project_id, asset_id, rep,
                                          replace_existing=replace_existing)
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))



@main.group("speech")
def speech_grp() -> None:
    """Synthesize speech with an installed local backend."""


def _read_speech_input(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            data = handle.read(256 * 1024 + 1)
    except OSError as exc:
        raise click.ClickException("Speech input could not be read") from exc
    if len(data) > 256 * 1024:
        raise click.ClickException("Speech input exceeds 256 KiB")
    return data


@speech_grp.command("synthesize")
@click.argument("request_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("output", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--backend", default="auto", help="Use vidcraft models backends to list engines.")
@click.option("--profile", "profile_file", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Use a pinned voice profile JSON. The request then contains only language spans.")
def speech_synthesize_cmd(request_file: Path, output: Path, backend: str,
                          profile_file: Path | None) -> None:
    """Render an explicit language-span JSON request into a PCM WAV."""
    from pydantic import ValidationError

    from vidcraft.ai.tts import (
        TtsRequest,
        VoiceProfile,
        VoiceProfileScript,
        synthesize_speech,
        synthesize_with_profile,
    )
    from vidcraft.domain.errors import DomainError

    if output.suffix.lower() != ".wav":
        raise click.ClickException("Speech output must have a .wav extension")
    inputs = (request_file,) if profile_file is None else (request_file, profile_file)
    if any(path.resolve() == output.resolve() for path in inputs):
        raise click.ClickException("Speech output must differ from its inputs")
    data = _read_speech_input(request_file)
    try:
        if profile_file is None:
            request = TtsRequest.model_validate_json(data)
            result = synthesize_speech(request, output, backend=backend)
        else:
            profile = VoiceProfile.model_validate_json(_read_speech_input(profile_file))
            if backend not in ("auto", profile.backend):
                raise click.ClickException("Speech backend does not match the voice profile")
            script = VoiceProfileScript.model_validate_json(data)
            result = synthesize_with_profile(profile, script, output)
    except ValidationError as exc:
        raise click.ClickException(f"Invalid speech request ({exc.error_count()} validation errors)") from exc
    except DomainError as exc:
        raise click.ClickException(f"{exc.payload['code']}: {exc.payload['message']}") from exc
    click.echo(result.model_dump_json(exclude_none=True, exclude={"spans": {"__all__": {"text"}}}))


@main.command("font-attach")
@click.argument("project_id")
@click.argument("family")
@click.argument("asset_ids", nargs=-1)
def font_attach_cmd(project_id: str, family: str, asset_ids: tuple) -> None:
    """Declare the font family for ingested .ttf/.otf assets (fc-scan verified)."""
    import json

    from vidcraft.app import assets as _assets

    click.echo(json.dumps(_assets.register_font_family(SETTINGS, project_id,
                                                        list(asset_ids), family),
                          indent=2, ensure_ascii=False))


@main.command("settings")
@click.option("--tab", default="providers",
              type=click.Choice(["providers", "ai", "render", "storage", "diagnostics"]))
def settings_cmd(tab: str) -> None:
    """Open the VIDCraft Settings GUI (separate process)."""
    from vidcraft.gui.settings_app import HeadlessError, launch

    try:
        pid = launch(tab)
    except HeadlessError as e:
        click.echo(f"headless: {e}")
        raise SystemExit(2)
    click.echo(f"settings GUI launched (pid={pid}, tab={tab})")


@main.command("settings-status")
def settings_status_cmd() -> None:
    """Show configured/not-configured status. Secrets are never printed."""
    from vidcraft.config import manager
    from vidcraft.config.secrets import SecretsStore

    store = SecretsStore()
    cfg = manager.load()
    click.echo(f"secrets_backend: {store.backend}")
    for pid, info in store.status_all().items():
        state = "configured" if info["configured"] else "not configured"
        click.echo(f"  {pid}: {state}")
    click.echo(f"whisper_model: {cfg.ai.whisper_model}")
    click.echo(f"workspace_override: {manager.effective_workspace(cfg) or '(env/default)'}")


@main.group("codevideo")
def codevideo_grp() -> None:
    """Human approval for hash-only `.vcm` trust. Agents can only request."""


@codevideo_grp.command("trust")
@click.argument("sha256")
@click.option("--level", default="third_party",
              type=click.Choice(["bundled", "local", "third_party"]))
@click.option("--package-id", "package_id", default="", help="Module/package identity")
@click.option("--signer", default="", help="Label only; not signature verification")
def codevideo_trust_cmd(sha256: str, level: str, package_id: str, signer: str) -> None:
    """Approve one exact package hash (human action; no PKI claim)."""
    import json

    from vidcraft.codevideo.trust import TrustStore

    record = TrustStore().approve(sha256, level=level, signer=signer,
                                   package_id=package_id)
    click.echo(json.dumps(record, indent=2, ensure_ascii=False))


@codevideo_grp.command("untrust")
@click.argument("sha256")
def codevideo_untrust_cmd(sha256: str) -> None:
    """Remove an approved record and any pending request."""
    from vidcraft.codevideo.trust import TrustStore

    removed = TrustStore().revoke(sha256)
    if not removed:
        click.echo(f"not found: {sha256}")
        raise SystemExit(1)
    click.echo(f"removed: {sha256}")


@codevideo_grp.command("trust-status")
def codevideo_trust_status_cmd() -> None:
    """Show approved hashes, pending requests, and store warnings."""
    import json

    from vidcraft.codevideo.trust import TrustStore

    click.echo(json.dumps(TrustStore().status(), indent=2, ensure_ascii=False))


@codevideo_grp.command("restore-source")
@click.argument("package", type=click.Path(path_type=Path, exists=True, dir_okay=False))
@click.argument("destination", type=click.Path(path_type=Path))
def codevideo_restore_source_cmd(package: Path, destination: Path) -> None:
    """Restore editable VCM files into a new local directory."""
    from vidcraft.codevideo.authoring import restore_source
    from vidcraft.domain.errors import DomainError
    from vidcraft.settings import SETTINGS

    try:
        result = restore_source(SETTINGS, package, destination)
    except DomainError as exc:
        raise click.ClickException(exc.payload["message"]) from exc
    click.echo(str(result))


@codevideo_grp.group("draft")
def codevideo_draft_grp() -> None:
    """Create and revise project-local VCM source drafts."""


def _draft_command(
    fn: Callable[Concatenate[Drafts, _draft_parameters], DraftSession | dict],
) -> Callable[_draft_parameters, None]:
    """Render a JSON response for the local agent authoring commands."""
    @wraps(fn)
    def invoke(*args: _draft_parameters.args, **kwargs: _draft_parameters.kwargs) -> None:
        import json

        from vidcraft.codevideo.drafts import DraftSession, Drafts
        from vidcraft.domain.errors import DomainError, err

        try:
            result = fn(Drafts(SETTINGS), *args, **kwargs)
        except DomainError as exc:
            click.echo(json.dumps(exc.envelope(), ensure_ascii=False))
            raise click.exceptions.Exit(1) from None
        except OSError as exc:
            error = (err("CONFLICT", "Draft operation could not acquire its lock")
                     if isinstance(exc, TimeoutError) else err("POLICY", "Draft filesystem operation failed"))
            click.echo(json.dumps(error.envelope(), ensure_ascii=False))
            raise click.exceptions.Exit(1) from None
        if isinstance(result, DraftSession):
            payload = result.view()
            failed = click.get_current_context().command.name == "build" and (
                payload["validation_status"] == "invalid" or payload["build_status"] == "failed"
            )
        else:
            payload = result
            failed = False
        click.echo(json.dumps({"ok": not failed, "data": payload}, ensure_ascii=False))
        if failed:
            raise click.exceptions.Exit(1)
    return invoke


@codevideo_draft_grp.command("create")
@click.argument("project_id")
@click.argument("source", type=click.Path(path_type=Path, exists=True))
@click.option("--from-package", is_flag=True, help="Start with an approved package that retains its source")
@click.option("--base-revision", type=click.IntRange(min=1), help="Require this timeline revision")
@_draft_command
def codevideo_draft_create(drafts: Drafts, project_id: str, source: Path, from_package: bool,
                           base_revision: int | None) -> DraftSession:
    """Create a draft and snapshot the source directory or approved package."""
    return drafts.create(project_id, source, from_package=from_package, base_revision=base_revision)


@codevideo_draft_grp.command("status")
@click.argument("project_id")
@click.argument("session_id")
@_draft_command
def codevideo_draft_status(drafts: Drafts, project_id: str, session_id: str) -> DraftSession:
    """Show draft revisions, content hashes and build diagnostics."""
    return drafts.status(project_id, session_id)


@codevideo_draft_grp.command("update")
@click.argument("project_id")
@click.argument("session_id")
@click.argument("source", type=click.Path(path_type=Path, exists=True, file_okay=False))
@click.option("--base-draft-revision", required=True, type=click.IntRange(min=1))
@_draft_command
def codevideo_draft_update(drafts: Drafts, project_id: str, session_id: str, source: Path, base_draft_revision: int) -> DraftSession:
    """Take a new versioned snapshot of the edited source directory."""
    return drafts.update(project_id, session_id, base_draft_revision, source)


@codevideo_draft_grp.command("revert")
@click.argument("project_id")
@click.argument("session_id")
@click.argument("revision", type=click.IntRange(min=1))
@click.option("--base-draft-revision", required=True, type=click.IntRange(min=1))
@_draft_command
def codevideo_draft_revert(drafts: Drafts, project_id: str, session_id: str, revision: int, base_draft_revision: int) -> DraftSession:
    """Restore previous source as a new draft revision."""
    return drafts.revert(project_id, session_id, base_draft_revision, revision)


@codevideo_draft_grp.command("build")
@click.argument("project_id")
@click.argument("session_id")
@click.option("--base-draft-revision", required=True, type=click.IntRange(min=1))
@_draft_command
def codevideo_draft_build(drafts: Drafts, project_id: str, session_id: str, base_draft_revision: int) -> DraftSession:
    """Compile the current source and record its diagnostics and exact hash."""
    return drafts.build(project_id, session_id, base_draft_revision)


@codevideo_draft_grp.command("request-approval")
@click.argument("project_id")
@click.argument("session_id")
@click.option("--base-draft-revision", required=True, type=click.IntRange(min=1))
@_draft_command
def codevideo_draft_request_approval(drafts: Drafts, project_id: str, session_id: str, base_draft_revision: int) -> dict:
    """Request human approval for this exact compiled hash."""
    return drafts.request_approval(project_id, session_id, base_draft_revision)


@codevideo_draft_grp.command("publish")
@click.argument("project_id")
@click.argument("session_id")
@click.option("--base-draft-revision", required=True, type=click.IntRange(min=1))
@_draft_command
def codevideo_draft_publish(drafts: Drafts, project_id: str, session_id: str, base_draft_revision: int) -> dict:
    """Publish the approved package into the project module library."""
    return drafts.publish(project_id, session_id, base_draft_revision)


@codevideo_draft_grp.command("discard")
@click.argument("project_id")
@click.argument("session_id")
@click.option("--base-draft-revision", required=True, type=click.IntRange(min=1))
@click.option("--yes", is_flag=True, required=True, help="Confirm removal of the selected draft and its source history")
@_draft_command
def codevideo_draft_discard(drafts: Drafts, project_id: str, session_id: str, base_draft_revision: int,
                            yes: bool) -> dict:
    """Discard one draft. Published modules remain in the project library."""
    if not yes:
        raise click.UsageError("Specify --yes to discard the selected draft.")
    return drafts.discard(project_id, session_id, base_draft_revision)


@main.command("diagnostics")
def diagnostics_cmd() -> None:
    """Hardware, ffmpeg capabilities, storage, quick encode benchmark."""
    import json

    from vidcraft.config import diagnostics as diag

    click.echo(json.dumps(diag.collect(SETTINGS, bench=True), indent=2))


@main.group("models")
def models_grp() -> None:
    """Explicit model fetch (opt-in only; the editor never downloads by itself)."""


@models_grp.command("status")
def models_status_cmd() -> None:
    """Show which optional engines/models are on disk (no network)."""
    import json

    from vidcraft.media import fetch as _fetch

    click.echo(json.dumps(_fetch.status(), indent=2))


@models_grp.command("fetch")
@click.option("--stt", "stt_model", default="", help="faster-whisper model (see models status)")
@click.option("--clip", "clip_flag", is_flag=True, help="fetch default CLIP ViT-B-32 checkpoint")
@click.option("--detect", "detect_model", default="", help="fetch YOLO checkpoint, e.g. --detect yolov8n")
@click.option("--text", "text_flag", is_flag=True, help="fetch multilingual MiniLM for transcript search")
def models_fetch_cmd(stt_model: str, clip_flag: bool, detect_model: str, text_flag: bool) -> None:
    """Download weights with explicit consent (logs license terms)."""
    import json

    from vidcraft.media import fetch as _fetch

    if not stt_model and not clip_flag and not detect_model and not text_flag:
        raise SystemExit("nothing to fetch: use --stt tiny|--clip|--detect yolov8n|--text")
    out: dict = {}
    if stt_model:
        out["stt"] = _fetch.fetch_stt(stt_model)
    if clip_flag:
        out["clip"] = _fetch.fetch_clip()
    if detect_model:
        out["detect"] = _fetch.fetch_detect(detect_model)
    if text_flag:
        out["text"] = _fetch.fetch_text()
    click.echo(json.dumps(out, indent=2))


@models_grp.command("backends")
def models_backends_cmd() -> None:
    """List local AI backends (kind, availability, source: builtin/plugin)."""
    import json

    from vidcraft import ai as _ai

    click.echo(json.dumps(_ai.describe(), indent=2, default=str))


@models_grp.command("presets")
def models_presets_cmd() -> None:
    """List registered named model presets (local checkpoints only)."""
    import json

    from vidcraft.ai import models as _models

    click.echo(json.dumps({"file": str(_models.presets_path()),
                           "models": _models.overview()}, indent=2))


@models_grp.command("register")
@click.argument("name")
@click.argument("kind", type=click.Choice(["stt", "embedding", "detect"]))
@click.option("--backend", default="auto", help="backend name (default auto)")
@click.option("--path", default="", help="local checkpoint dir/file")
@click.option("--repo", default="", help="source repo id (record only, never fetched)")
@click.option("--arch", default="ViT-B-32", help="embedding arch (default ViT-B-32)")
@click.option("--pretrained", default="", help="embedding cached tag (else local path)")
@click.option("--device", default="auto", type=click.Choice(["auto", "cpu", "cuda"]))
@click.option("--language", default="", help="preferred BCP-47 hint")
@click.option("--license", "license_", default="", help="model terms the user accepted")
def models_register_cmd(name: str, kind: str, backend: str, path: str,
                        repo: str, arch: str, pretrained: str, device: str,
                        language: str, license_: str) -> None:
    """Register a named local checkpoint preset (records only, no download)."""
    import json

    from vidcraft.ai import models as _models

    item = _models.ModelPreset(name=name, kind=cast("Literal['stt', 'embedding', 'detect']", kind), backend=backend or "auto",
                               path=path, repo=repo, arch=arch,
                               pretrained=pretrained, device=device,
                               language=language, license=license_)
    saved = _models.save_preset(item)
    click.echo(json.dumps({"saved": str(saved),
                           **_models.status(item)}, indent=2))


@models_grp.command("remove")
@click.argument("name")
def models_remove_cmd(name: str) -> None:
    """Remove a named model preset (weights on disk are untouched)."""
    import json

    from vidcraft.ai import models as _models

    click.echo(json.dumps({"removed": _models.delete_preset(name)}))


@main.command("demo")
@click.option("--out", default="", help="Output mp4 path (default: demo project's renders directory)")
def demo(out: str) -> None:
    """Render three generated color images as a three-second vertical MP4."""
    from PIL import Image

    from vidcraft.app.service import asset_paths, create_project
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.render import ffmpeg_backend
    from vidcraft.timeline.transaction import apply_ops

    s = SETTINGS
    p = create_project(s, "demo", "short_vertical")
    work = s.project_dir(p.project_id) / "demo_src"
    work.mkdir(parents=True, exist_ok=True)
    colors = [(90, 169, 255), (255, 120, 120), (120, 220, 150)]
    srcs = []
    for i, c in enumerate(colors):
        f = work / f"frame_{i}.png"
        Image.new("RGB", (1080, 1920), c).save(f)
        srcs.append(f)
    # ingest by copy (reuse service)
    from vidcraft.app.service import ingest_local

    aids = [ingest_local(s, p.project_id, f)["asset_id"] for f in srcs]
    p = load_project(s, p.project_id)
    ops = [{"op": "insert_clip", "track_id": "V1", "asset_id": a,
            "duration_frames": 30} for a in aids]  # 1s each @30fps
    nxt, _ = apply_ops(p, ops)
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    dest = Path(out).expanduser() if out else s.project_dir(p.project_id) / "renders" / "demo.mp4"
    ffmpeg_backend.render_project(s, nxt, asset_paths(s, p.project_id), dest, crf=23, preset="veryfast")
    click.echo(f"project: {p.project_id}")
    click.echo(f"output: {dest}")


@main.command("preview-serve")
@click.option("--port", default=0, type=int,
              help="Loopback port (0 = ephemeral)")
def preview_serve(port: int) -> None:
    """Serve single project frames on 127.0.0.1 for an interactive client.

    Prints the URL and a per-start bearer token. The client sends the token in
    the ``X-VidCraft-Token`` header. Only /health, /stats and /frame exist;
    there is no file/URL browsing. Ctrl+C stops it.
    """
    import time as _time

    from vidcraft.app.assets import asset_paths, get_assets_manifest
    from vidcraft.app.sequences import build_render_context
    from vidcraft.preview.service import get_service
    from vidcraft.preview.transport import FrameQuery, PreviewTransport
    from vidcraft.storage.store import load_project

    service = get_service(SETTINGS)

    def _frame(q: FrameQuery):
        p = load_project(SETTINGS, q.project_id)
        if q.revision and int(q.revision) != int(p.revision):
            from vidcraft.domain.errors import err as _err

            raise _err("CONFLICT",
                       f"project is at revision {p.revision}, frame request "
                       f"asked for {q.revision}",
                       location={"requested_revision": q.revision,
                                 "current_revision": p.revision})
        assets = asset_paths(SETTINGS, q.project_id)
        meta = get_assets_manifest(SETTINGS, q.project_id)
        ctx = build_render_context(SETTINGS, p)
        if ctx:
            assets.update(ctx["assets"])
            meta.update(ctx["meta"])
        return service.frame(
            p, assets, meta, q.frame, quality=q.quality,
            context=q.context(),
            sequences=ctx["projects"] if ctx else None)

    transport = PreviewTransport(
        _frame, stats_provider=service.stats, port=int(port)).start()
    click.echo(f"preview url:   {transport.url}")
    click.echo(f"auth header:   X-VidCraft-Token: {transport.token}")
    click.echo("routes:        /health /stats /frame?project_id=&revision=&frame=&quality=")
    click.echo("Ctrl+C to stop.")
    try:
        while True:
            _time.sleep(1.0)
            service.sessions.close_expired()
    except KeyboardInterrupt:
        pass
    finally:
        transport.stop()
        service.close()


if __name__ == "__main__":
    main()
