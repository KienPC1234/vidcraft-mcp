"""Human CLI: doctor + demo. Cross-platform (pathlib, no shell=True)."""
from __future__ import annotations

import os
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


def _active_settings():
    import vidcraft.settings as _vs

    return SETTINGS if SETTINGS is not _vs.SETTINGS else _vs.Settings()


@click.group()
def main() -> None:
    """VIDCraft local tools."""


@main.command("setup")
@click.option("--profile", default="basic", type=click.Choice(["basic", "creator", "studio", "custom"], case_sensitive=False),
              help="Setup profile (basic requires no Chromium, Node, GPU, or AI weights)")
@click.option("--capability", "capabilities", multiple=True,
              help="Custom capability (use with --profile custom; repeatable)")
@click.option("--interactive/--non-interactive", "interactive", default=None,
              help="Prompt interactively (auto-disabled when non-TTY, --dry-run, or --json)")
@click.option("--dry-run", is_flag=True, help="Plan setup without modifying workspace, config, or client files")
@click.option("--json", "as_json", is_flag=True, help="Output machine-readable JSON only to stdout")
@click.option("--workspace", default="", help="Workspace directory path for projects and renders")
@click.option("--client", default="generic",
              type=click.Choice(["generic", "opencode", "codex", "claude-code", "cursor", "vscode", "claude-desktop"], case_sensitive=False),
              help="MCP client target for configuration generation/merge")
@click.option("--client-config", default="", help="Override target MCP client config file path")
@click.option("--client-scope", default="user", type=click.Choice(["user", "project"], case_sensitive=False),
              help="Client config scope when applicable (user or project)")
@click.option("--mcp-mode", default="", help="MCP tool exposure mode: simple or full (preserves existing if omitted)")
@click.option("--apply-client", "apply_client", is_flag=True,
              help="Write the VidCraft entry into the target MCP client config (creates .bak backup)")
@click.option("--yes", "-y", is_flag=True, help="Confirm planned file changes without prompting")
@click.option("--stt-model", default="", help="Manual Whisper model preset override (e.g. tiny, base, small)")
@click.option("--verify", is_flag=True, help="Verify real MCP stdio handshake after planning/applying")
@click.option("--demo", is_flag=True, help="Render the offline P01 flagship demo after setup")
@click.option("--repair", is_flag=True, help="Diagnose broken config/workspace/client entries cleanly")
@click.option("--no-color", is_flag=True, help="Disable ANSI color sequences")
def setup_cmd(
    profile: str,
    capabilities: tuple[str, ...],
    interactive: bool | None,
    dry_run: bool,
    as_json: bool,
    workspace: str,
    client: str,
    client_config: str,
    client_scope: str,
    mcp_mode: str,
    apply_client: bool,
    yes: bool,
    stt_model: str,
    verify: bool,
    demo: bool,
    repair: bool,
    no_color: bool,
) -> None:
    """Inspect environment, initialize workspace, configure MCP client, and verify setup."""
    import json

    from vidcraft.config import mcp_clients, setup as _setup
    from vidcraft.domain.errors import DomainError
    from vidcraft.settings import Settings

    use_color = (
        not as_json
        and not no_color
        and "NO_COLOR" not in os.environ
        and bool(sys.stdout.isatty())
    )

    def _paint(text: str, *, fg: str | None = None, bold: bool = False) -> str:
        if not use_color:
            return text
        return click.style(text, fg=fg, bold=bold)

    active_settings = _active_settings()
    is_interactive = (
        False
        if (as_json or dry_run or interactive is False)
        else (bool(sys.stdin.isatty()) if interactive is None else True)
    )

    client_cfg_path = Path(client_config).expanduser() if client_config else None

    if repair:
        rep = _setup.repair_setup(
            active_settings,
            apply=bool(yes and not dry_run),
            client=client.lower(),
            client_config_path=client_cfg_path,
            client_scope=client_scope.lower(),
        )
        if as_json:
            click.echo(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            click.echo(_paint("VidCraft Repair Check", bold=True))
            click.echo(f"Status:    {'OK' if rep['ok'] else 'NEEDS_ATTENTION'}")
            click.echo(f"Workspace: {rep['workspace_path']}")
            click.echo(f"Config:    {rep['config_path']}")
            if rep["findings"]:
                click.echo("Findings:")
                for f in rep["findings"]:
                    click.echo(f"  [{f['severity'].upper()}] {f['code']}: {f['message']}")
                    click.echo(f"    Fix: {f['recommended_action']}")
            else:
                click.echo("Findings:  None (core workspace and config look healthy).")
            if rep["actions_taken"]:
                click.echo("Actions taken:")
                for act in rep["actions_taken"]:
                    click.echo(f"  - {act}")
            elif rep["findings"] and not yes:
                click.echo("Next:      Run `vidcraft setup --repair --yes` to apply safe workspace/backup fixes.")
        if not rep["ok"]:
            raise SystemExit(1)
        return

    chosen_profile = profile.lower()
    chosen_workspace = workspace
    chosen_client = client.lower()
    chosen_apply_client = bool(apply_client)
    chosen_demo = bool(demo)
    chosen_verify = bool(verify)

    if is_interactive:
        try:
            click.echo(_paint("VidCraft Guided Setup", bold=True))
            chosen_profile = click.prompt(
                "Profile (basic=core editing, creator=+AI recommendations, studio=+browser codevideo, custom)",
                type=click.Choice(["basic", "creator", "studio", "custom"], case_sensitive=False),
                default=chosen_profile,
            ).lower()
            default_ws = chosen_workspace or str(active_settings.data_dir)
            ws_in = click.prompt("Workspace directory (press Enter to keep default)", default=default_ws)
            chosen_workspace = "" if ws_in == str(active_settings.data_dir) and not workspace else ws_in
            chosen_client = click.prompt(
                "MCP client config target",
                type=click.Choice(["generic", "opencode", "codex", "claude-code", "cursor", "vscode", "claude-desktop"], case_sensitive=False),
                default=chosen_client,
            ).lower()
        except (click.Abort, EOFError, KeyboardInterrupt):
            click.echo("\nSetup cancelled. No files were modified.", err=True)
            raise SystemExit(130)

    try:
        plan = _setup.plan_setup(
            active_settings,
            profile=chosen_profile,
            custom_capabilities=list(capabilities),
            workspace=chosen_workspace or None,
            client=chosen_client,
            client_config_path=client_cfg_path,
            client_scope=client_scope.lower(),
            stt_model=stt_model,
            mcp_mode=mcp_mode or None,
        )
    except (ValueError, DomainError) as exc:
        if as_json:
            msg = exc.payload if isinstance(exc, DomainError) else str(exc)
            click.echo(json.dumps({"schema_version": _setup.SCHEMA_VERSION, "ok": False, "error": msg}))
        else:
            click.echo(f"Setup configuration error: {exc}", err=True)
        raise SystemExit(2)

    if is_interactive and not yes and chosen_client != "generic" and plan["mcp_plan"]["action"] in ("create", "update"):
        try:
            chosen_apply_client = click.confirm(
                f"Write `{chosen_client}` MCP config to `{plan['mcp_plan']['target_path']}` (a .bak backup will be created)?",
                default=False,
            )
            chosen_verify = click.confirm("Verify live MCP server handshake over stdio?", default=True)
            chosen_demo = chosen_demo or click.confirm("Run the 18s offline demo after setup?", default=False)
        except (click.Abort, EOFError, KeyboardInterrupt):
            click.echo("\nSetup cancelled before writing files.", err=True)
            raise SystemExit(130)

    apply_res = _setup.apply_setup(
        plan,
        dry_run=dry_run,
        apply_workspace=not dry_run,
        apply_config=not dry_run,
        apply_client_config=bool(chosen_apply_client and not dry_run and (yes or is_interactive or apply_client)),
        client_config_path=client_cfg_path,
        client_scope=client_scope.lower(),
    )

    verify_res: dict | None = None
    if chosen_verify:
        srv = plan["mcp_plan"].get("server_spec") or plan["mcp_plan"]["entry"]
        verify_res = mcp_clients.verify_mcp_stdio(
            srv["command"],
            srv["args"],
            srv.get("env"),
            expected_mode=plan.get("mcp_mode"),
        )

    demo_res: dict | None = None
    if chosen_demo and not dry_run and plan["ok"]:
        demo_settings = Settings(
            data_dir=Path(plan["workspace_plan"]["path"]),
            ffmpeg_bin=active_settings.ffmpeg_bin,
            ffprobe_bin=active_settings.ffprobe_bin,
            whisper_model=active_settings.whisper_model,
            caption_fonts=active_settings.caption_fonts,
            allowed_roots=active_settings.allowed_roots,
        )
        demo_res = _setup.run_first_demo(demo_settings)

    payload = {
        "schema_version": _setup.SCHEMA_VERSION,
        "ok": bool(plan["ok"] and (verify_res["ok"] if verify_res is not None else True) and not apply_res.get("error")),
        "dry_run": dry_run,
        "plan": plan,
        "apply": apply_res,
        "mcp_verify": verify_res,
        "demo": demo_res,
    }

    if as_json:
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        if not payload["ok"]:
            raise SystemExit(1)
        return

    env = plan["environment"]
    hw = env["hardware"]
    ws = plan["workspace_plan"]
    dep = plan["dependency_plan"]
    ai_rec = plan["model_recommendations"]
    mcp = apply_res["mcp_result"]

    click.echo(_paint("VidCraft Setup", bold=True) + f" (profile={plan['profile']}, mode={'dry-run' if dry_run else 'apply'})")
    click.echo(f"Environment: {hw['os']} ({hw['arch']}) | Python {hw['python']} | CPUs {hw['logical_cpus']} | RAM {hw['total_ram_gb'] or '?'} GB")
    ff_ok = env["components"]["ffmpeg"]["status"] == "READY"
    fp_ok = env["components"]["ffprobe"]["status"] == "READY"
    libass_ok = bool(env["ffmpeg"].get("libass"))
    click.echo(
        f"Media Core:  ffmpeg={'READY' if ff_ok else 'MISSING'} | ffprobe={'READY' if fp_ok else 'MISSING'} | libass={'yes' if libass_ok else 'no'}"
    )
    ws_note = f"{'created' if apply_res['workspace_created'] else 'existing' if ws['exists'] else 'would-create'}"
    click.echo(f"Workspace:   {ws['path']} ({ws_note}, free={ws['free_gb']} GB, projects={ws['existing_projects_count']})")
    if ws.get("env_override_warning"):
        click.echo(_paint(f"Notice:      {ws['env_override_warning']}", fg="yellow"))

    usable_caps = [k for k, v in dep["capabilities"].items() if v["feature_usable"]]
    missing_caps = dep["unavailable_components"]
    click.echo(f"Ready:       {', '.join(usable_caps) or 'none'}")
    if missing_caps:
        click.echo(f"Optional:    {', '.join(missing_caps)} (not required for core editing)")
    if dep.get("recommended_sync_command"):
        click.echo(f"Install cmd: {dep['recommended_sync_command']}")

    if plan["profile"] != "basic":
        click.echo(f"AI Model:    stt={ai_rec['whisper_model']} ({ai_rec['stt_device']}) — {ai_rec['stt_reason']}")

    click.echo(f"MCP Client:  {mcp['client']} ({mcp['action']}, mode={mcp.get('mcp_mode', plan.get('mcp_mode', 'full'))}, verification={mcp['verification_status']})")
    if mcp.get("target_path"):
        click.echo(f"Config Path: {mcp['target_path']}" + (f" (backup={mcp['backup_path']})" if mcp.get("backup_path") else ""))
    if mcp.get("cli_command"):
        click.echo("Client CLI:  " + " ".join(mcp["cli_command"]))
    if mcp["action"] in ("snippet_only", "create", "error") and not apply_res["mcp_result"].get("applied"):
        click.echo("MCP Snippet:")
        click.echo(mcp["snippet"].rstrip())

    if verify_res is not None:
        vlabel = _paint("PASS", fg="green") if verify_res["ok"] else _paint("FAIL", fg="red")
        click.echo(
            f"MCP Verify:  {vlabel} (mode={verify_res.get('mcp_mode')}, server={verify_res['server_name']}, tools={verify_res['tool_count']}, "
            f"capabilities_ok={verify_res['capabilities_ok']}, {verify_res['elapsed_ms']}ms)"
        )
        if not verify_res["ok"]:
            click.echo(f"  Error [{verify_res['error_code']}]: {verify_res['error']}")

    if demo_res is not None:
        click.echo(_paint("First Demo Complete:", bold=True))
        click.echo(f"  project_id:   {demo_res['project_id']}")
        click.echo(f"  project_dir:  {demo_res['project_dir']}")
        click.echo(f"  output:       {demo_res['output']}")
        click.echo(f"  resolution:   {demo_res['resolution']} | {demo_res['duration_sec']}s | render={demo_res['render_time_sec']}s")
        click.echo(f"  first_prompt: \"Open project {demo_res['project_id']}, change the opening title to My First Video, then render a preview.\"")

    if env["issues"]:
        click.echo("Diagnostics:")
        for iss in env["issues"]:
            click.echo(f"  [{iss['severity'].upper()}] {iss['code']}: {iss['message']}")
            if iss.get("available_alternative"):
                click.echo(f"    Alternative: {iss['available_alternative']}")
            click.echo(f"    Fix: {iss['recommended_action']}")

    click.echo("Next Actions:")
    for act in plan["next_actions"]:
        click.echo(f"  - {act}")

    if not payload["ok"]:
        raise SystemExit(1)


@main.command("doctor")
@click.option("--json", "as_json", is_flag=True, help="Output structured JSON diagnostics")
def doctor_cmd(as_json: bool = False) -> None:
    """Check python/ffmpeg/env — exit non-zero on fail."""
    import json

    from vidcraft.config import diagnostics as diag

    # Honor explicit read-only when --json is used? Wait: vidcraft doctor historically probes writable workspace;
    # keep write probe on human doctor, keep inspect read-only when workspace isn't created? Let's keep
    # create_workspace_probe=True unless dry-run (setup uses read-only inspect_environment(create_workspace_probe=False)).
    active_settings = _active_settings()
    report = diag.inspect_environment(active_settings, create_workspace_probe=not as_json, include_codevideo=True)
    if as_json:
        click.echo(json.dumps(report, indent=2, ensure_ascii=False))
        if not report["ok"]:
            raise SystemExit(1)
        return

    ff = report["ffmpeg"]
    fp = report["ffprobe"]
    ws = report["workspace"]
    hw = report["hardware"]
    fonts = report["fonts"]

    click.echo(f"python: {hw['python']} ({hw['os']} {hw['arch']})")
    click.echo(
        f"ffmpeg: {active_settings.ffmpeg_bin} "
        f"[{'OK' if ff['available'] else 'MISSING'}] libass={ff['libass']}"
    )
    click.echo(
        f"ffprobe: {active_settings.ffprobe_bin} "
        f"[{'OK' if fp['available'] else 'MISSING'}]"
    )
    if ws["writable"]:
        click.echo(f"data_dir: {ws['path']} [writable]")
    else:
        click.echo(f"data_dir: {ws['path']} [FAIL: {ws['error'] or 'not writable'}]")
    click.echo(f"workspace: {active_settings.data_dir} (VIDCRAFT_WORKSPACE or VIDCRAFT_DATA)")
    if ws["registry_error"]:
        click.echo(f"registry: FAIL {ws['registry_error']}")
    else:
        count = ws["project_count"] if ws["project_count"] is not None else 0
        click.echo(f"registry: {active_settings.registry_path} [{count} projects]")

    cv = report.get("codevideo") or {}
    if cv:
        click.echo("codevideo: validate={} build={} render={}".format(
            "yes" if cv.get("validate", {}).get("configured") else "no",
            "yes" if cv.get("build", {}).get("configured") else "no",
            "yes" if cv.get("render", {}).get("configured") else "no"))
        for stage in ("build", "render"):
            if cv.get(stage) and not cv[stage].get("configured"):
                click.echo(f"  {stage}: {str(cv[stage].get('reason', ''))[:140]}")
    else:
        click.echo("codevideo: unavailable")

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

    sb = report.get("os_sandbox") or {}
    click.echo(
        f"os sandbox: available={'yes' if sb.get('available') else 'no'} "
        f"helper={sb.get('helper')} uid={sb.get('uid')} limits={sb.get('limits')}"
    )
    gui = bool(report.get("extras", {}).get("gui", {}).get("installed"))
    click.echo(f"settings gui: dearpygui={'yes' if gui else 'no'}"
               + ("" if gui else " (optional: uv sync --extra gui)"))
    click.echo(
        f"fonts: {len(active_settings.caption_fonts)} configured "
        f"({', '.join(active_settings.caption_fonts[:3])}); "
        f"vietnamese_fonts={fonts['vietnamese_count']}"
    )

    if report["issues"]:
        click.echo("remediation:")
        for iss in report["issues"]:
            click.echo(f"  [{iss['severity'].upper()}] {iss['code']}: {iss['message']}")
            if iss.get("available_alternative"):
                click.echo(f"    alternative: {iss['available_alternative']}")
            click.echo(f"    fix: {iss['recommended_action']}")

    if not report["ok"]:
        click.echo("doctor: UNHEALTHY")
        raise SystemExit(1)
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


@main.command("validate-package")
@click.argument("package_path")
def validate_package_cmd(package_path: str) -> None:
    """Validate a portable handoff ZIP without extracting it."""
    import json

    from vidcraft.app.service import validate_package

    report = validate_package(package_path)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))
    if not report["valid"]:
        raise SystemExit(1)


@main.command("import-package")
@click.argument("package_path")
@click.option("--project-id", default="", help="Target project id for single-project packages")
def import_package_cmd(package_path: str, project_id: str) -> None:
    """Validate and import a handoff ZIP into a fresh workspace."""
    import json

    from vidcraft.app.service import import_package

    report = import_package(SETTINGS, package_path, project_id=project_id or None)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


@main.command("delivery")
@click.argument("project_id")
@click.option("--profile", default="", help="Delivery/safe-zone profile (defaults to project profile)")
def delivery_cmd(project_id: str, profile: str) -> None:
    """Structured delivery and platform safe-zone report."""
    import json

    from vidcraft.app.service import delivery_report

    click.echo(json.dumps(delivery_report(SETTINGS, project_id, profile),
                          indent=2, ensure_ascii=False))


@main.command("missing-media")
@click.argument("project_id")
def missing_media_cmd(project_id: str) -> None:
    """Structured report of missing/offline assets."""
    import json

    from vidcraft.app.service import missing_media_report

    click.echo(json.dumps(missing_media_report(SETTINGS, project_id),
                          indent=2, ensure_ascii=False))


@main.group("variants")
def variants_grp() -> None:
    """Non-destructive variants, snapshots, diffs, and selective caption sync."""


@variants_grp.command("list")
@click.argument("project_id")
def variants_list_cmd(project_id: str) -> None:
    """List variants and named snapshots."""
    import json

    from vidcraft.app.service import list_snapshots, list_variants

    click.echo(json.dumps({
        "variants": list_variants(SETTINGS, project_id),
        "snapshots": list_snapshots(SETTINGS, project_id),
    }, indent=2, ensure_ascii=False))


@variants_grp.command("create")
@click.argument("project_id")
@click.argument("name")
@click.option("--from-variant", default="", help="Base variant (default: main timeline)")
@click.option("--base-revision", default=0, type=int)
def variants_create_cmd(project_id: str, name: str, from_variant: str,
                        base_revision: int) -> None:
    """Create an independent variant from main or another variant."""
    import json

    from vidcraft.app.service import create_variant

    report = create_variant(SETTINGS, project_id, name,
                            from_variant=from_variant or None,
                            base_revision=base_revision or None)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


@variants_grp.command("patch")
@click.argument("project_id")
@click.argument("name")
@click.argument("ops_json")
@click.option("--base-revision", default=0, type=int)
@click.option("--dry-run", is_flag=True)
def variants_patch_cmd(project_id: str, name: str, ops_json: str,
                       base_revision: int, dry_run: bool) -> None:
    """Apply a JSON list of timeline ops to one variant."""
    import json

    from vidcraft.app.service import variant_patch

    ops = json.loads(ops_json)
    if not isinstance(ops, list):
        raise click.ClickException("ops_json must be a JSON list of ops")
    report = variant_patch(SETTINGS, project_id, name, ops,
                           base_revision=base_revision or None, dry_run=dry_run)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


@variants_grp.command("snapshot")
@click.argument("project_id")
@click.argument("name")
@click.option("--label", default="")
@click.option("--variant", default="", help="Snapshot this variant instead of main")
@click.option("--base-revision", default=0, type=int)
def variants_snapshot_cmd(project_id: str, name: str, label: str,
                          variant: str, base_revision: int) -> None:
    """Create an immutable named snapshot."""
    import json

    from vidcraft.app.service import create_snapshot

    report = create_snapshot(SETTINGS, project_id, name, label=label,
                             variant=variant or None,
                             base_revision=base_revision or None)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


@variants_grp.command("restore")
@click.argument("project_id")
@click.argument("name")
@click.option("--variant", default="", help="Restore into this variant instead of main")
@click.option("--base-revision", default=0, type=int)
def variants_restore_cmd(project_id: str, name: str, variant: str,
                         base_revision: int) -> None:
    """Restore a named snapshot as a new revision."""
    import json

    from vidcraft.app.service import restore_snapshot

    report = restore_snapshot(SETTINGS, project_id, name,
                              target_variant=variant or None,
                              base_revision=base_revision or None)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


@variants_grp.command("diff")
@click.argument("project_id")
@click.argument("source")
@click.argument("target")
def variants_diff_cmd(project_id: str, source: str, target: str) -> None:
    """Deterministic timeline diff (use 'main' or a variant name)."""
    import json

    from vidcraft.app.service import diff_variants

    click.echo(json.dumps(diff_variants(SETTINGS, project_id, source, target),
                          indent=2, ensure_ascii=False))


@variants_grp.command("sync")
@click.argument("project_id")
@click.argument("source_variant")
@click.argument("target_variant")
@click.option("--scope", default="captions",
              type=click.Choice(["captions", "markers", "audio", "all"]))
@click.option("--dry-run", is_flag=True)
def variants_sync_cmd(project_id: str, source_variant: str, target_variant: str,
                      scope: str, dry_run: bool) -> None:
    """Selectively sync one scope between variants (refuses conflicts)."""
    import json

    from vidcraft.app.service import selective_sync

    report = selective_sync(SETTINGS, project_id, source_variant, target_variant,
                            scope=scope, dry_run=dry_run)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


@variants_grp.command("revert")
@click.argument("project_id")
@click.argument("name")
@click.argument("revision", type=int)
@click.option("--base-revision", default=0, type=int)
def variants_revert_cmd(project_id: str, name: str, revision: int,
                        base_revision: int) -> None:
    """Revert a variant to a prior variant revision (monotonic)."""
    import json

    from vidcraft.app.service import revert_variant

    report = revert_variant(SETTINGS, project_id, name, revision,
                            base_revision=base_revision or None)
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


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


@main.command("transcript-view")
@click.argument("project_id")
@click.argument("asset_id")
@click.option("--revision", default=None, type=int, help="Editable view revision")
@click.option("--raw", is_flag=True, help="Show immutable raw transcript")
@click.option("--limit", default=200, type=int)
def transcript_view_cmd(project_id: str, asset_id: str, revision: int | None,
                        raw: bool, limit: int) -> None:
    """Inspect the editable transcript view or immutable raw transcript."""
    import json

    from vidcraft.media import transcripts as _tr

    try:
        data = (_tr.load_raw_transcript(SETTINGS, project_id, asset_id) if raw
                else _tr.load_editable_transcript(SETTINGS, project_id, asset_id,
                                                  revision=revision))
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        from vidcraft.domain.errors import DomainError

        if isinstance(exc, DomainError):
            raise click.ClickException(f"{exc.payload['code']}: {exc.payload['message']}") from exc
        raise
    cues = list(data.get("cues") or [])[:max(1, int(limit))]
    data = {**data, "cues": cues, "cues_shown": len(cues)}
    click.echo(json.dumps(data, indent=2, ensure_ascii=False))


@main.command("transcript-edit")
@click.argument("project_id")
@click.argument("asset_id")
@click.option("--cleanup", default="none",
              type=click.Choice(["none", "fillers", "repeats", "all"]))
@click.option("--start-ms", default=None, type=float, help="Range start ms")
@click.option("--end-ms", default=None, type=float, help="Range end ms")
@click.option("--cue-index", "cue_indices", multiple=True, type=int)
@click.option("--trim", is_flag=True, help="Keep only start-ms..end-ms")
@click.option("--min-confidence", default=0.75, type=float)
@click.option("--include-review", is_flag=True, help="Explicitly include low-confidence items")
@click.option("--dry-run", is_flag=True)
@click.option("--request-id", default="")
def transcript_edit_cmd(project_id: str, asset_id: str, cleanup: str,
                        start_ms: float | None, end_ms: float | None,
                        cue_indices: tuple[int, ...], trim: bool,
                        min_confidence: float, include_review: bool,
                        dry_run: bool, request_id: str) -> None:
    """Delete/trim/clean up video+audio+captions from transcript source ms."""
    import json

    from vidcraft.app import transcript_edit as _te

    if trim:
        if start_ms is None or end_ms is None:
            raise click.ClickException("--trim requires --start-ms and --end-ms")
        result = _te.trim_sentence(
            SETTINGS, project_id, start_ms, end_ms, asset_id=asset_id,
            dry_run=dry_run, request_id=request_id,
        )
    else:
        ranges = None
        if start_ms is not None or end_ms is not None:
            if start_ms is None or end_ms is None:
                raise click.ClickException("Pass both --start-ms and --end-ms")
            ranges = [{"start_ms": start_ms, "end_ms": end_ms}]
        result = _te.delete_by_transcript(
            SETTINGS, project_id, asset_id=asset_id,
            cue_indices=list(cue_indices) or None, ranges_ms=ranges,
            cleanup=cleanup, min_confidence=min_confidence,
            include_review=include_review, dry_run=dry_run,
            request_id=request_id,
        )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@main.command("transcript-translate")
@click.argument("project_id")
@click.argument("asset_id")
@click.argument("lang")
@click.option("--cues-file", required=True, type=click.Path(exists=True, dir_okay=False))
def transcript_translate_cmd(project_id: str, asset_id: str, lang: str,
                             cues_file: str) -> None:
    """Attach a translated transcript view preserving source timing."""
    import json
    from pathlib import Path as _P

    from vidcraft.app import transcript_edit as _te

    path = _P(cues_file)
    raw = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        loaded = json.loads(raw)
        cues = loaded.get("cues") if isinstance(loaded, dict) else loaded
    else:
        from vidcraft.render.captions import parse_srt, parse_vtt

        parsed, _skip = parse_vtt(raw) if path.suffix.lower() == ".vtt" else parse_srt(raw)
        cues = parsed
    if not isinstance(cues, list):
        raise click.ClickException("Cues file must contain a JSON list or cues object")
    result = _te.attach_translated_transcript(SETTINGS, project_id, asset_id, cues, lang)
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@main.command("shorts")
@click.argument("project_id")
@click.option("--asset-id", default="")
@click.option("--mode", default="plan",
              type=click.Choice(["plan", "create", "create_and_preview",
                                 "create_and_export", "batch_preview",
                                 "batch_export", "resume_batch", "status",
                                 "reframe"]))
@click.option("--max-candidates", default=5, type=int)
@click.option("--target-duration-ms", default=30000.0, type=float)
@click.option("--min-duration-ms", default=8000.0, type=float)
@click.option("--max-duration-ms", default=60000.0, type=float)
@click.option("--batch-id", default="")
@click.option("--clip-id", default="")
@click.option("--dry-run", is_flag=True)
@click.option("--request-id", default="")
def shorts_cmd(project_id: str, asset_id: str, mode: str, max_candidates: int,
               target_duration_ms: float, min_duration_ms: float,
               max_duration_ms: float, batch_id: str, clip_id: str,
               dry_run: bool, request_id: str) -> None:
    """Plan/build Podcast-to-Shorts vertical variants, reframe, and batch export."""
    import json

    from vidcraft.app.podcast_shorts import run_podcast_shorts
    from vidcraft.domain.errors import DomainError

    brief = {
        "mode": mode, "asset_id": asset_id, "max_candidates": max_candidates,
        "target_duration_ms": target_duration_ms,
        "min_duration_ms": min_duration_ms,
        "max_duration_ms": max_duration_ms,
        "batch_id": batch_id, "clip_id": clip_id, "dry_run": dry_run,
        "request_id": request_id,
    }
    try:
        result = run_podcast_shorts(SETTINGS, project_id, brief)
    except DomainError as exc:
        raise click.ClickException(f"{exc.payload['code']}: {exc.payload['message']}") from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False, default=str))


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
    from vidcraft.domain.errors import DomainError

    try:
        record = TrustStore().approve(sha256, level=level, signer=signer,
                                      package_id=package_id)
    except DomainError as exc:
        raise click.ClickException(
            f"{exc.payload['code']}: {exc.payload['message']}") from exc
    click.echo(json.dumps(record, indent=2, ensure_ascii=False))


@codevideo_grp.command("untrust")
@click.argument("sha256")
def codevideo_untrust_cmd(sha256: str) -> None:
    """Remove an approved record and any pending request."""
    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.domain.errors import DomainError

    try:
        removed = TrustStore().revoke(sha256)
    except DomainError as exc:
        raise click.ClickException(
            f"{exc.payload['code']}: {exc.payload['message']}") from exc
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


@main.group("remotion")
def remotion_grp() -> None:
    """Optional experimental Remotion adapter (operator-installed runtime).

    Remotion is source-available and not bundled with VidCraft. Install its
    pinned Node packages in integrations/remotion (or VIDCRAFT_REMOTION_RUNTIME),
    provide a local browser, and approve each exact package hash before render.
    """


def _remotion_props(raw: str) -> dict:
    import json as _json

    if not raw.strip():
        return {}
    try:
        value = _json.loads(raw)
    except ValueError as exc:
        raise click.ClickException(f"--props must be a JSON object: {exc}") from exc
    if not isinstance(value, dict):
        raise click.ClickException("--props must be a JSON object")
    return value


@remotion_grp.command("status")
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON only")
def remotion_status_cmd(as_json: bool) -> None:
    """Probe Node, pinned Remotion packages and local browser availability."""
    import json as _json

    from vidcraft.remotion.probe import probe_remotion

    report = probe_remotion()
    if as_json:
        click.echo(_json.dumps(report, ensure_ascii=False, sort_keys=True))
        return
    click.echo(f"remotion: configured={report['configured']} version={report['remotion_version']} node={report['node_version']}")
    click.echo(f"browser={report['browser']} sandbox={report['sandbox']['helper']} experimental=True")
    click.echo(report["reason"])


@remotion_grp.command("build")
@click.argument("project_id")
@click.argument("source", type=click.Path(path_type=Path, exists=True, file_okay=False))
@click.option("--module-id", default="", help="Optional reverse-domain module id")
def remotion_build_cmd(project_id: str, source: Path, module_id: str) -> None:
    """Package retained Remotion TSX source as an exact-hash .vcm extension."""
    import json as _json

    from vidcraft.domain.errors import DomainError
    from vidcraft.remotion.service import build_remotion_module

    try:
        result = build_remotion_module(_active_settings(), source, project_id, module_id=module_id)
    except DomainError as exc:
        raise click.ClickException(exc.payload["message"]) from exc
    click.echo(_json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    click.echo("next: vidcraft codevideo trust <sha256> (human approval required before preview/render)", err=True)


@remotion_grp.command("still")
@click.argument("project_id")
@click.argument("module_id")
@click.argument("module_hash")
@click.option("--frame", default=0, type=int, show_default=True)
@click.option("--props", default="", help="JSON object overriding composition props")
def remotion_still_cmd(project_id: str, module_id: str, module_hash: str, frame: int, props: str) -> None:
    """Render one trusted Remotion frame to the content-addressed PNG cache."""
    import json as _json

    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.domain.errors import DomainError
    from vidcraft.remotion.service import render_remotion_still

    try:
        result = render_remotion_still(
            _active_settings(), project_id, module_id, module_hash,
            props=_remotion_props(props) or None, frame=frame,
            trust_store=TrustStore(),
        )
    except DomainError as exc:
        raise click.ClickException(exc.payload["message"]) from exc
    click.echo(_json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


@remotion_grp.command("player")
@click.argument("project_id")
@click.argument("module_id")
@click.argument("module_hash")
@click.option("--props", default="", help="JSON object overriding composition props")
@click.option("--out", default="", help="Optional HTML path inside approved roots")
def remotion_player_cmd(project_id: str, module_id: str, module_hash: str, props: str, out: str) -> None:
    """Build a self-contained local Remotion Player preview HTML (no export)."""
    import json as _json

    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.domain.errors import DomainError
    from vidcraft.remotion.service import build_remotion_player

    try:
        result = build_remotion_player(
            _active_settings(), project_id, module_id, module_hash,
            props=_remotion_props(props) or None, trust_store=TrustStore(), out_path=out,
        )
    except DomainError as exc:
        raise click.ClickException(exc.payload["message"]) from exc
    click.echo(_json.dumps({k: v for k, v in result.items() if k != "worker"}, ensure_ascii=False, indent=2, sort_keys=True))


@remotion_grp.command("render")
@click.argument("project_id")
@click.argument("module_id")
@click.argument("module_hash")
@click.option("--out", default="", help="Output MP4 path inside approved roots")
@click.option("--props", default="", help="JSON object overriding composition props")
def remotion_render_cmd(project_id: str, module_id: str, module_hash: str, out: str, props: str) -> None:
    """Export a trusted Remotion composition to H.264 MP4."""
    import json as _json

    from vidcraft.codevideo.trust import TrustStore
    from vidcraft.domain.errors import DomainError
    from vidcraft.remotion.service import render_remotion_media

    try:
        result = render_remotion_media(
            _active_settings(), project_id, module_id, module_hash,
            props=_remotion_props(props) or None, out_path=out, trust_store=TrustStore(),
        )
    except DomainError as exc:
        raise click.ClickException(exc.payload["message"]) from exc
    click.echo(_json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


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
@click.option("--smoke", is_flag=True, help="Render the legacy 3-second three-color smoke demo")
def demo(out: str, smoke: bool) -> None:
    """Render an offline showcase project (or --smoke 3-color smoke check)."""
    from vidcraft.app.demo import run_flagship_demo, run_smoke_demo

    out_path = Path(out).expanduser() if out else None
    if smoke:
        res = run_smoke_demo(SETTINGS, out=out_path)
        click.echo(f"project: {res['project_id']}")
        click.echo(f"output: {res['output']}")
        return

    res = run_flagship_demo(SETTINGS, out=out_path)
    click.echo(f"project_id: {res['project_id']}")
    click.echo(f"project_dir: {res['project_dir']}")
    click.echo(f"output: {res['output']}")
    click.echo(f"contact_sheet: {res['contact_sheet']}")
    click.echo(f"duration: {res['duration_sec']}s ({res['resolution']} @ {res['fps']}fps)")
    click.echo(f"render_time: {res['render_time_sec']}s")
    click.echo("next_action: Inspect the video or contact sheet, then edit the project via MCP.")
    click.echo(f"example_prompt: \"{res['suggested_prompt']}\"")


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


@main.command("studio")
@click.option("--port", default=0, type=int,
              help="Loopback port (0 = ephemeral)")
@click.option("--project", default="", help="Optional project id to open in the UI")
@click.option("--no-open", is_flag=True, help="Do not open the default browser")
def studio_cmd(port: int, project: str, no_open: bool) -> None:
    """Launch the local VidCraft Studio review UI on 127.0.0.1.

    Opt-in browser UI for preview playback, timeline review, frame comments,
    approval, and export. Prints the URL and a per-start bearer token; the MCP
    server never imports or starts Studio automatically. Ctrl+C stops it.
    """
    import time as _time
    import webbrowser

    from vidcraft.studio.server import StudioServer

    server = StudioServer(SETTINGS, port=int(port)).start()
    target = f"{server.url}/?token={server.token}"
    if project:
        target += f"&project_id={project}"
    click.echo(f"studio url:    {target}")
    click.echo(f"auth header:   X-VidCraft-Token: {server.token}")
    click.echo("routes:        /api/projects /api/project /api/timeline /api/frame /api/media/stream /api/waveform /api/jobs /api/revisions /api/comments /api/approval /api/export/profiles")
    click.echo("Ctrl+C to stop.")
    if not no_open:
        try:
            webbrowser.open(target)
        except Exception:  # noqa: BLE001 — headless environments keep running
            pass
    try:
        while True:
            _time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


@main.command("mcp")
@click.option("--mode", default=None, help="MCP tool exposure mode: simple or full (overrides VIDCRAFT_MCP_MODE)")
def mcp_cmd(mode: str | None) -> None:
    """Start the VidCraft MCP stdio server in full or simple mode."""
    from vidcraft.mcp.server import main as _mcp_main

    _mcp_main(mode=mode)


if __name__ == "__main__":
    main()
