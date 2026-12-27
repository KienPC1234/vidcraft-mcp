"""MCP client configuration generation, safe atomic merge, backup, and real stdio verification.

Supports:
- generic: Standard `mcpServers` stdio JSON snippet (default dry/snippet or explicit target path)
- opencode: OpenCode CLI JSON/JSONC (`~/.config/opencode/opencode.json` or `./opencode.json` -> `mcp.servers.vidcraft`) + CLI helper
- codex: OpenAI Codex TOML (`config.toml` -> `[mcp_servers.vidcraft]`) + CLI registration helper
- claude-code: Claude Code JSON (`~/.claude.json` or project `.mcp.json` -> `mcpServers.vidcraft`)
- cursor: Cursor JSON (`~/.cursor/mcp.json` or project `.cursor/mcp.json` -> `mcpServers.vidcraft`)
- vscode: VS Code MCP JSONC (`.vscode/mcp.json` or user `mcp.json` -> `servers.vidcraft`)
- claude-desktop: Claude Desktop JSON (`claude_desktop_config.json` -> `mcpServers.vidcraft`)

Never modifies user config files unless explicitly requested (`apply=True` and `dry_run=False`).
Never embeds API keys or secrets. Always validates and writes atomically with timestamped backups.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import tomllib

from vidcraft.config.secrets import scrub
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.mode import SIMPLE_TOOL_NAMES, resolve_mcp_mode
from vidcraft.platforms import detached_process_options, kill_process_tree, user_config_dir
from vidcraft.storage.atomic import write_text

SUPPORTED_CLIENTS: tuple[str, ...] = (
    "generic",
    "opencode",
    "codex",
    "claude-code",
    "cursor",
    "vscode",
    "claude-desktop",
)

CORE_VERIFY_TOOLS: tuple[str, ...] = (
    "project_create",
    "asset_ingest",
    "timeline_patch",
    "render_export",
    "qa_inspect",
    "settings_capabilities",
)

SIMPLE_VERIFY_TOOLS: tuple[str, ...] = SIMPLE_TOOL_NAMES


def detect_configured_mcp_mode(entry: dict[str, Any] | None) -> str:
    """Detect whether a client server entry targets simple or full MCP mode."""
    if not isinstance(entry, dict):
        return "full"
    for env_key in ("env", "environment"):
        env_map = entry.get(env_key)
        if isinstance(env_map, dict) and "VIDCRAFT_MCP_MODE" in env_map:
            raw = str(env_map.get("VIDCRAFT_MCP_MODE") or "").strip().lower()
            if raw == "simple":
                return "simple"
            if raw == "full":
                return "full"
    args_list: list[str] = []
    if isinstance(entry.get("command"), list):
        args_list.extend(str(x) for x in entry["command"])
    if isinstance(entry.get("args"), list):
        args_list.extend(str(x) for x in entry["args"])
    for idx, token in enumerate(args_list):
        if token == "--mode" and idx + 1 < len(args_list):
            val = args_list[idx + 1].strip().lower()
            if val in ("simple", "full"):
                return val
        if token.startswith("--mode="):
            val = token.split("=", 1)[1].strip().lower()
            if val in ("simple", "full"):
                return val
    return "full"


def _norm_platform(platform_override: str | None = None) -> str:
    val = (platform_override or sys.platform).lower()
    if val.startswith("win"):
        return "win32"
    if val.startswith("darwin") or "mac" in val:
        return "darwin"
    return "linux"


def default_client_config_path(
    client: str,
    *,
    scope: str = "user",
    project_root: Path | None = None,
    platform_override: str | None = None,
    home_override: Path | None = None,
) -> Path | None:
    """Return the conventional config path for a supported MCP client, or None for generic."""
    c = client.strip().lower()
    plat = _norm_platform(platform_override)
    home = home_override or Path.home()
    root = project_root or Path.cwd()

    if c == "generic":
        return None
    if c == "opencode":
        if scope == "project":
            return root / "opencode.json"
        oc_cfg = os.environ.get("OPENCODE_CONFIG", "").strip()
        if oc_cfg and home_override is None:
            return Path(oc_cfg).expanduser()
        return (user_config_dir().parent if home_override is None else home / ".config") / "opencode" / "opencode.json"
    if c == "codex":
        codex_home = os.environ.get("CODEX_HOME", "").strip()
        if codex_home and home_override is None:
            return Path(codex_home).expanduser() / "config.toml"
        return home / ".codex" / "config.toml"
    if c == "claude-code":
        if scope == "project":
            return root / ".mcp.json"
        return home / ".claude.json"
    if c == "cursor":
        if scope == "project":
            return root / ".cursor" / "mcp.json"
        return home / ".cursor" / "mcp.json"
    if c == "vscode":
        if scope == "project":
            return root / ".vscode" / "mcp.json"
        if plat == "win32":
            appdata = os.environ.get("APPDATA", "").strip()
            base = Path(appdata) if appdata and home_override is None else home / "AppData" / "Roaming"
            return base / "Code" / "User" / "mcp.json"
        if plat == "darwin":
            return home / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
        return (user_config_dir().parent if home_override is None else home / ".config") / "Code" / "User" / "mcp.json"
    if c == "claude-desktop":
        if plat == "win32":
            appdata = os.environ.get("APPDATA", "").strip()
            base = Path(appdata) if appdata and home_override is None else home / "AppData" / "Roaming"
            return base / "Claude" / "claude_desktop_config.json"
        if plat == "darwin":
            return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        return (user_config_dir().parent if home_override is None else home / ".config") / "Claude" / "claude_desktop_config.json"
    raise ValueError(f"Unsupported MCP client: {client!r}")


def client_metadata(client: str, *, platform_override: str | None = None) -> dict[str, Any]:
    c = client.strip().lower()
    plat = _norm_platform(platform_override)
    specs: dict[str, dict[str, Any]] = {
        "generic": {
            "client": "generic",
            "format": "json",
            "root_key": "mcpServers",
            "root_path": ("mcpServers",),
            "scope_options": ["snippet"],
            "verification_status": "format_verified",
            "notes": "Standard MCP stdio JSON snippet compatible with MCP clients using `mcpServers`.",
        },
        "opencode": {
            "client": "opencode",
            "format": "jsonc",
            "root_key": "mcp",
            "root_path": ("mcp", "servers"),
            "scope_options": ["user", "project"],
            "verification_status": "cli_and_format_verified",
            "notes": "OpenCode CLI `opencode.json` (`mcp.servers.vidcraft` with `type: local`, array `command`, and `environment`).",
        },
        "codex": {
            "client": "codex",
            "format": "toml",
            "root_key": "mcp_servers",
            "root_path": ("mcp_servers",),
            "scope_options": ["user"],
            "verification_status": "cli_and_format_verified",
            "notes": "OpenAI Codex `config.toml` `[mcp_servers.vidcraft]` table (also supports `codex mcp add`).",
        },
        "claude-code": {
            "client": "claude-code",
            "format": "json",
            "root_key": "mcpServers",
            "root_path": ("mcpServers",),
            "scope_options": ["user", "project"],
            "verification_status": "format_adapter",
            "notes": "Claude Code `.mcp.json` (project) or `~/.claude.json` (user) `mcpServers` JSON format.",
        },
        "cursor": {
            "client": "cursor",
            "format": "json",
            "root_key": "mcpServers",
            "root_path": ("mcpServers",),
            "scope_options": ["user", "project"],
            "verification_status": "format_adapter",
            "notes": "Cursor `~/.cursor/mcp.json` or project `.cursor/mcp.json` `mcpServers` JSON format.",
        },
        "vscode": {
            "client": "vscode",
            "format": "jsonc",
            "root_key": "servers",
            "root_path": ("servers",),
            "scope_options": ["project", "user"],
            "verification_status": "format_adapter",
            "notes": "VS Code `.vscode/mcp.json` or user `mcp.json` (`servers.vidcraft` with `type: stdio`).",
        },
        "claude-desktop": {
            "client": "claude-desktop",
            "format": "json",
            "root_key": "mcpServers",
            "root_path": ("mcpServers",),
            "scope_options": ["user"],
            "verification_status": "format_adapter" if plat in ("win32", "darwin") else "experimental_template",
            "notes": (
                "Claude Desktop `claude_desktop_config.json`."
                if plat in ("win32", "darwin")
                else "Claude Desktop format template (note: Linux desktop app is not officially shipped)."
            ),
        },
    }
    if c not in specs:
        raise ValueError(f"Unsupported MCP client: {client!r}")
    return dict(specs[c])


def _repo_root_from_package() -> Path | None:
    try:
        import vidcraft

        candidate = Path(vidcraft.__file__).resolve().parents[2]
        if (candidate / "pyproject.toml").is_file() and (candidate / "src" / "vidcraft").is_dir():
            return candidate
    except Exception:  # noqa: BLE001
        return None
    return None


def resolve_server_command(
    *,
    repo_root: Path | None = None,
    workspace: Path | None = None,
    allowed_roots: list[Path] | None = None,
    prefer_uv: bool = True,
    secrets_to_scrub: list[str] | None = None,
    mcp_mode: str | None = None,
) -> dict[str, Any]:
    """Build deterministic stdio command, args, and clean env without CWD assumptions or secrets."""
    checkout = repo_root or _repo_root_from_package()
    uv_bin = shutil.which("uv") if prefer_uv else None
    if checkout is not None and (checkout / "pyproject.toml").is_file() and uv_bin:
        command = str(Path(uv_bin))
        args = [
            "--directory",
            str(checkout.resolve()),
            "run",
            "--no-sync",
            "python",
            "-m",
            "vidcraft.mcp.server",
        ]
        launch_mode = "uv_source_checkout"
    else:
        command = str(Path(sys.executable))
        args = ["-m", "vidcraft.mcp.server"]
        launch_mode = "python_module"

    env: dict[str, str] = {}
    if mcp_mode is not None and str(mcp_mode).strip() != "":
        resolved_mode = resolve_mcp_mode(mcp_mode, {})
        env["VIDCRAFT_MCP_MODE"] = resolved_mode
    if workspace is not None:
        env["VIDCRAFT_WORKSPACE"] = str(workspace)
    if allowed_roots:
        cleaned = [str(r) for r in allowed_roots if str(r).strip()]
        if cleaned:
            env["VIDCRAFT_ALLOWED_ROOTS"] = os.pathsep.join(cleaned)

    if secrets_to_scrub:
        env = scrub(env, secrets_to_scrub)

    return {
        "command": command,
        "args": args,
        "env": env,
        "launch_mode": launch_mode,
    }


def _strip_jsonc_comments_and_trailing_commas(text: str) -> str:
    """Strip `//` and `/* */` comments and trailing commas from JSONC safely outside strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    escaped = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1

    no_comments = "".join(out)
    # Remove trailing commas before `}` or `]` outside strings.
    cleaned: list[str] = []
    in_str = False
    escaped = False
    length = len(no_comments)
    i = 0
    while i < length:
        ch = no_comments[i]
        if in_str:
            cleaned.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            cleaned.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < length and no_comments[j] in " \t\r\n":
                j += 1
            if j < length and no_comments[j] in ("}", "]"):
                i += 1
                continue
        cleaned.append(ch)
        i += 1
    return "".join(cleaned)


def _parse_client_doc(text: str, fmt: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    if fmt == "toml":
        obj = tomllib.loads(text)
    elif fmt == "jsonc":
        obj = json.loads(_strip_jsonc_comments_and_trailing_commas(text))
    else:
        obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError(f"Expected top-level mapping/object in {fmt.upper()} configuration")
    return obj


def build_server_entry(
    client: str,
    server_spec: dict[str, Any],
) -> dict[str, Any]:
    """Construct the client-specific server object for VidCraft."""
    c = client.strip().lower()
    if c == "opencode":
        entry: dict[str, Any] = {
            "type": "local",
            "command": [server_spec["command"], *server_spec["args"]],
        }
        if server_spec.get("env"):
            entry["environment"] = dict(server_spec["env"])
        return entry
    entry = {
        "command": server_spec["command"],
        "args": list(server_spec["args"]),
    }
    if c in ("vscode", "claude-code"):
        entry = {"type": "stdio", **entry}
    if server_spec.get("env"):
        entry["env"] = dict(server_spec["env"])
    return entry


def _wrap_server_doc(root_path: tuple[str, ...], server_name: str, entry: dict[str, Any]) -> dict[str, Any]:
    nested: dict[str, Any] = {server_name: entry}
    for key in reversed(root_path):
        nested = {key: nested}
    return nested


def _read_servers_at_path(doc: dict[str, Any], root_path: tuple[str, ...]) -> tuple[dict[str, Any] | None, str | None]:
    """Traverse `root_path` returning (servers_dict_or_empty, type_error_if_invalid)."""
    cur: Any = doc
    walked: list[str] = []
    for key in root_path:
        walked.append(key)
        if not isinstance(cur, dict):
            return None, f"`{'.'.join(walked[:-1])}` has type {type(cur).__name__}"
        cur = cur.get(key)
        if cur is None:
            return {}, None
    if not isinstance(cur, dict):
        return None, f"`{'.'.join(walked)}` has type {type(cur).__name__}"
    return cur, None


def _write_servers_at_path(doc: dict[str, Any], root_path: tuple[str, ...], server_name: str, entry: dict[str, Any]) -> dict[str, Any]:
    cur: dict[str, Any] = doc
    for key in root_path[:-1]:
        existing = cur.get(key)
        next_dict = dict(existing) if isinstance(existing, dict) else {}
        cur[key] = next_dict
        cur = next_dict
    leaf_key = root_path[-1]
    servers = dict(cur.get(leaf_key) or {})
    servers[server_name] = entry
    cur[leaf_key] = servers
    return doc


def render_client_snippet(
    client: str,
    server_spec: dict[str, Any],
    *,
    server_name: str = "vidcraft",
) -> str:
    """Render standalone client configuration snippet for display or fallback."""
    meta = client_metadata(client)
    fmt = meta["format"]
    root_path: tuple[str, ...] = tuple(meta["root_path"])
    entry = build_server_entry(client, server_spec)
    wrapped = _wrap_server_doc(root_path, server_name, entry)
    if fmt == "toml":
        import tomli_w

        return tomli_w.dumps(wrapped)
    return json.dumps(wrapped, indent=2, ensure_ascii=False) + "\n"


def _extract_leading_jsonc_comments(text: str) -> str:
    """Preserve contiguous leading `//` comment lines in JSONC files when present."""
    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith("//") or (not stripped and lines):
            lines.append(line)
        else:
            break
    header = "".join(lines)
    if header and not header.endswith("\n"):
        header += "\n"
    return header


_TOML_HEADER_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")


def _replace_toml_server_tables(
    existing_text: str,
    *,
    root_key: str,
    server_name: str,
    entry: dict[str, Any],
) -> str:
    """Update or append `[mcp_servers.vidcraft]` while preserving all other TOML sections and comments."""
    import tomli_w

    prefix = f"{root_key}.{server_name}"
    kept_lines: list[str] = []
    skipping = False
    for line in existing_text.splitlines(keepends=True):
        m = _TOML_HEADER_RE.match(line)
        if m:
            section = m.group(1).strip()
            if section == prefix or section.startswith(prefix + "."):
                skipping = True
                continue
            skipping = False
        if not skipping:
            kept_lines.append(line)

    base = "".join(kept_lines).rstrip()
    section_text = tomli_w.dumps({root_key: {server_name: entry}}).strip()
    if not base:
        return section_text + "\n"
    return base + "\n\n" + section_text + "\n"


def plan_mcp_config(
    client: str,
    server_spec: dict[str, Any],
    *,
    config_path: Path | None = None,
    scope: str = "user",
    project_root: Path | None = None,
    platform_override: str | None = None,
    home_override: Path | None = None,
    server_name: str = "vidcraft",
    mcp_mode: str | None = None,
) -> dict[str, Any]:
    """Read-only merge plan + snippet preview. Never writes to disk."""
    explicit_mode = resolve_mcp_mode(mcp_mode, {}) if (mcp_mode is not None and str(mcp_mode).strip() != "") else None
    meta = client_metadata(client, platform_override=platform_override)
    fmt = meta["format"]
    root_path: tuple[str, ...] = tuple(meta["root_path"])
    root_label = ".".join(root_path)
    target = config_path or default_client_config_path(
        client,
        scope=scope,
        project_root=project_root,
        platform_override=platform_override,
        home_override=home_override,
    )
    normalized_spec = {
        "command": server_spec["command"],
        "args": list(server_spec["args"]),
        "env": dict(server_spec.get("env", {})),
    }
    if explicit_mode is not None:
        normalized_spec["env"]["VIDCRAFT_MCP_MODE"] = explicit_mode

    existing_entry: dict[str, Any] | None = None
    existing_mcp_mode: str | None = None
    doc_loaded = False
    doc_error: str | None = None
    raw_text = ""
    servers_map: dict[str, Any] | None = None
    if target is not None and target.exists() and not target.is_dir():
        try:
            raw_text = target.read_text(encoding="utf-8")
            doc = _parse_client_doc(raw_text, fmt)
            servers_map, type_err = _read_servers_at_path(doc, root_path)
            if type_err is not None or servers_map is None:
                doc_error = type_err or f"`{root_label}` is invalid"
            else:
                doc_loaded = True
                cand = servers_map.get(server_name)
                if isinstance(cand, dict):
                    existing_entry = cand
                    existing_mcp_mode = detect_configured_mcp_mode(cand)
        except Exception as exc:  # noqa: BLE001
            doc_error = str(exc)[:300]

    if explicit_mode is None and existing_mcp_mode == "simple" and "VIDCRAFT_MCP_MODE" not in normalized_spec["env"]:
        normalized_spec["env"]["VIDCRAFT_MCP_MODE"] = "simple"

    entry = build_server_entry(client, normalized_spec)
    resolved_mode = detect_configured_mcp_mode(entry)
    snippet = render_client_snippet(client, normalized_spec, server_name=server_name)

    cli_command: list[str] | None = None
    if meta["client"] == "codex":
        env_flags: list[str] = []
        for k, v in normalized_spec["env"].items():
            env_flags.extend(["--env", f"{k}={v}"])
        cli_command = ["codex", "mcp", "add", server_name, *env_flags, "--", normalized_spec["command"], *normalized_spec["args"]]
    elif meta["client"] == "opencode":
        env_flags = []
        for k, v in normalized_spec["env"].items():
            env_flags.extend(["--env", f"{k}={v}"])
        scope_flags = ["--global"] if scope == "user" else []
        cli_command = ["opencode", "mcp", "add", *scope_flags, server_name, *env_flags, "--", normalized_spec["command"], *normalized_spec["args"]]
    codex_cli_command = cli_command if meta["client"] == "codex" else None

    if target is None:
        return {
            **meta,
            "target_path": None,
            "action": "snippet_only",
            "valid_existing": True,
            "comments_preserved": True,
            "mcp_mode": resolved_mode,
            "existing_mcp_mode": existing_mcp_mode,
            "entry": entry,
            "server_spec": normalized_spec,
            "snippet": snippet,
            "diff_summary": f"Generated standalone {client} stdio snippet (no default target file).",
            "parse_error": "",
            "cli_command": None,
            "codex_cli_command": None,
        }

    if not target.exists():
        return {
            **meta,
            "target_path": str(target),
            "action": "create",
            "valid_existing": True,
            "comments_preserved": True,
            "mcp_mode": resolved_mode,
            "existing_mcp_mode": existing_mcp_mode,
            "entry": entry,
            "server_spec": normalized_spec,
            "snippet": snippet,
            "diff_summary": f"Create {target} with `{root_label}.{server_name}`.",
            "parse_error": "",
            "cli_command": cli_command,
            "codex_cli_command": codex_cli_command,
        }

    if target.is_dir():
        return {
            **meta,
            "target_path": str(target),
            "action": "error",
            "valid_existing": False,
            "comments_preserved": False,
            "mcp_mode": resolved_mode,
            "existing_mcp_mode": existing_mcp_mode,
            "entry": entry,
            "server_spec": normalized_spec,
            "snippet": snippet,
            "diff_summary": f"Target path is a directory, cannot write file: {target}",
            "parse_error": f"Path is a directory: {target}",
            "cli_command": cli_command,
            "codex_cli_command": codex_cli_command,
        }

    if not doc_loaded:
        return {
            **meta,
            "target_path": str(target),
            "action": "error",
            "valid_existing": False,
            "comments_preserved": False,
            "mcp_mode": resolved_mode,
            "existing_mcp_mode": existing_mcp_mode,
            "entry": entry,
            "server_spec": normalized_spec,
            "snippet": snippet,
            "diff_summary": f"Existing {target} is malformed; leaving untouched and returning standalone snippet.",
            "parse_error": doc_error or "Failed to parse configuration file",
            "cli_command": cli_command,
            "codex_cli_command": codex_cli_command,
        }

    assert servers_map is not None
    if existing_entry == entry:
        return {
            **meta,
            "target_path": str(target),
            "action": "unchanged",
            "valid_existing": True,
            "comments_preserved": True,
            "mcp_mode": resolved_mode,
            "existing_mcp_mode": existing_mcp_mode,
            "entry": entry,
            "server_spec": normalized_spec,
            "snippet": snippet,
            "diff_summary": f"`{root_label}.{server_name}` already matches recommended configuration.",
            "parse_error": "",
            "cli_command": cli_command,
            "codex_cli_command": codex_cli_command,
        }

    changed_keys: list[str] = []
    if isinstance(existing_entry, dict):
        for k in ("type", "command", "args", "env", "environment"):
            if existing_entry.get(k) != entry.get(k):
                changed_keys.append(k)
        diff = f"Update `{root_label}.{server_name}` ({', '.join(changed_keys) or 'fields'}) in {target}."
        action = "update"
    else:
        other_count = len(servers_map)
        diff = f"Add `{root_label}.{server_name}` to {target} (preserving {other_count} existing server(s))."
        action = "update"

    comments_preserved = fmt == "toml" or (fmt == "jsonc" and "//" not in raw_text and "/*" not in raw_text)
    return {
        **meta,
        "target_path": str(target),
        "action": action,
        "valid_existing": True,
        "comments_preserved": comments_preserved,
        "mcp_mode": resolved_mode,
        "existing_mcp_mode": existing_mcp_mode,
        "entry": entry,
        "server_spec": normalized_spec,
        "snippet": snippet,
        "diff_summary": diff,
        "parse_error": "",
        "cli_command": cli_command,
        "codex_cli_command": codex_cli_command,
    }


def _make_backup_path(target: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = target.with_name(f"{target.name}.vidcraft.{stamp}.bak")
    idx = 1
    while candidate.exists():
        candidate = target.with_name(f"{target.name}.vidcraft.{stamp}.{idx}.bak")
        idx += 1
    return candidate


def restore_mcp_backup(backup_path: Path, target_path: Path) -> bool:
    """Restore a configuration file atomically from a backup file."""
    if not backup_path.is_file():
        return False
    write_text(target_path, backup_path.read_text(encoding="utf-8"))
    return True


def apply_mcp_config(
    client: str,
    server_spec: dict[str, Any],
    *,
    config_path: Path | None = None,
    scope: str = "user",
    project_root: Path | None = None,
    home_override: Path | None = None,
    server_name: str = "vidcraft",
    dry_run: bool = False,
    mcp_mode: str | None = None,
) -> dict[str, Any]:
    """Safely apply MCP config change with atomic write, `.bak` backup, validation, and rollback."""
    plan = plan_mcp_config(
        client,
        server_spec,
        config_path=config_path,
        scope=scope,
        project_root=project_root,
        home_override=home_override,
        server_name=server_name,
        mcp_mode=mcp_mode,
    )
    if dry_run or plan["action"] in ("snippet_only", "unchanged", "error"):
        return {
            **plan,
            "applied": False,
            "backup_path": None,
        }

    target = Path(plan["target_path"])
    fmt = plan["format"]
    root_key = plan["root_key"]
    root_path: tuple[str, ...] = tuple(plan["root_path"])
    entry = plan["entry"]

    old_text: str | None = None
    backup_path: Path | None = None
    if target.exists():
        old_text = target.read_text(encoding="utf-8")
        backup_path = _make_backup_path(target)
        write_text(backup_path, old_text)

    try:
        if fmt == "toml":
            new_text = _replace_toml_server_tables(
                old_text or "",
                root_key=root_key,
                server_name=server_name,
                entry=entry,
            )
        else:
            doc = _parse_client_doc(old_text, fmt) if old_text is not None else {}
            _write_servers_at_path(doc, root_path, server_name, entry)
            header = _extract_leading_jsonc_comments(old_text) if (fmt == "jsonc" and old_text) else ""
            new_text = header + json.dumps(doc, indent=2, ensure_ascii=False) + "\n"

        # Pre-write validation + atomic write + post-write validation
        reparsed = _parse_client_doc(new_text, fmt)
        re_servers, re_err = _read_servers_at_path(reparsed, root_path)
        if re_err or not re_servers or re_servers.get(server_name) != entry:
            raise ValueError("Serialized config did not round-trip expected server entry")
        write_text(target, new_text)
        post = _parse_client_doc(target.read_text(encoding="utf-8"), fmt)
        post_servers, post_err = _read_servers_at_path(post, root_path)
        if post_err or not post_servers or post_servers.get(server_name) != entry:
            raise ValueError("Written config failed post-write verification")
    except Exception as exc:  # noqa: BLE001
        if backup_path is not None and backup_path.exists():
            restore_mcp_backup(backup_path, target)
        return {
            **plan,
            "action": "error",
            "applied": False,
            "backup_path": str(backup_path) if backup_path else None,
            "parse_error": str(exc)[:300],
            "diff_summary": f"Apply failed ({exc}); original config preserved.",
        }

    return {
        **plan,
        "applied": True,
        "backup_path": str(backup_path) if backup_path else None,
    }


def verify_mcp_stdio(
    command: str,
    args: list[str],
    env_overrides: dict[str, str] | None = None,
    *,
    timeout_sec: float = 15.0,
    expected_mode: str | None = None,
) -> dict[str, Any]:
    """Start the real VidCraft MCP server over stdio, perform initialize -> list_tools -> capabilities check, and clean up."""
    t0 = time.monotonic()
    try:
        target_mode = resolve_mcp_mode(expected_mode, env_overrides or {})
    except DomainError as exc:
        return {
            "ok": False,
            "handshake_passed": False,
            "error_code": exc.payload.get("code", "SCHEMA"),
            "error": exc.payload.get("message", "Invalid MCP mode"),
            "mcp_mode": str(expected_mode or ""),
            "detected_mode": None,
            "server_name": None,
            "protocol_version": None,
            "tool_count": 0,
            "core_tools_present": False,
            "missing_core_tools": [],
            "capabilities_ok": False,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    required_tools = SIMPLE_VERIFY_TOOLS if target_mode == "simple" else CORE_VERIFY_TOOLS
    exe_path = Path(command).expanduser()
    resolved = str(exe_path) if exe_path.is_file() else shutil.which(command)
    if not resolved:
        return {
            "ok": False,
            "handshake_passed": False,
            "error_code": "INVALID_EXECUTABLE",
            "error": f"Executable `{command}` was not found.",
            "mcp_mode": target_mode,
            "detected_mode": None,
            "server_name": None,
            "protocol_version": None,
            "tool_count": 0,
            "core_tools_present": False,
            "missing_core_tools": list(required_tools),
            "capabilities_ok": False,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    proc_env = dict(os.environ)
    if env_overrides:
        proc_env.update({str(k): str(v) for k, v in env_overrides.items()})

    try:
        proc = subprocess.Popen(
            [resolved, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=proc_env,
            shell=False,
            **detached_process_options(),
        )
    except OSError as exc:
        return {
            "ok": False,
            "handshake_passed": False,
            "error_code": "SPAWN_FAILED",
            "error": str(exc)[:300],
            "server_name": None,
            "protocol_version": None,
            "tool_count": 0,
            "core_tools_present": False,
            "missing_core_tools": list(CORE_VERIFY_TOOLS),
            "capabilities_ok": False,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    deadline = time.monotonic() + max(0.5, float(timeout_sec))

    def _readline_with_deadline() -> str | None:
        holder: list[bytes] = []

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                holder.append(proc.stdout.readline())
            except Exception:  # noqa: BLE001
                holder.append(b"")

        th = threading.Thread(target=_reader, daemon=True)
        th.start()
        rem = max(0.05, deadline - time.monotonic())
        th.join(timeout=rem)
        if th.is_alive():
            raise TimeoutError(f"MCP server timed out after {timeout_sec}s")
        raw = holder[0] if holder else b""
        return raw.decode("utf-8", errors="replace") if raw else None

    def _rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        proc.stdin.flush()
        if "id" not in msg:
            return None
        while True:
            line = _readline_with_deadline()
            if line is None:
                raise EOFError("MCP server closed stdout before responding")
            stripped = line.strip()
            if not stripped:
                continue
            parsed = json.loads(stripped)
            if isinstance(parsed, dict) and parsed.get("id") == msg["id"]:
                return parsed

    server_name: str | None = None
    protocol_version: str | None = None
    tool_count = 0
    missing_core: list[str] = list(required_tools)
    capabilities_ok = False
    handshake_passed = False
    detected_mode: str | None = None

    try:
        init_resp = _rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "vidcraft-setup-verify", "version": "1.0"},
            },
        })
        if not init_resp or "result" not in init_resp:
            raise ValueError(f"Invalid initialize response: {init_resp}")
        handshake_passed = True
        init_res = init_resp["result"]
        server_info = init_res.get("serverInfo") or {}
        server_name = server_info.get("name")
        protocol_version = init_res.get("protocolVersion")

        _rpc({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        list_resp = _rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = (list_resp or {}).get("result", {}).get("tools", [])
        tool_count = len(tools)
        tool_names = {t.get("name") for t in tools if isinstance(t, dict)}
        if "video_edit" in tool_names and "timeline_patch" not in tool_names:
            detected_mode = "simple"
        elif "timeline_patch" in tool_names:
            detected_mode = "full"
        missing_core = [t for t in required_tools if t not in tool_names]

        cap_tool = "video_status" if target_mode == "simple" else "settings_capabilities"
        cap_args = {"include_capabilities": True} if target_mode == "simple" else {}
        caps_resp = _rpc({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": cap_tool, "arguments": cap_args},
        })
        caps_res = (caps_resp or {}).get("result", {})
        payload = caps_res.get("structuredContent")
        if payload is None:
            content = caps_res.get("content") or []
            if content and isinstance(content[0], dict) and content[0].get("text"):
                payload = json.loads(content[0]["text"])
        if isinstance(payload, dict) and payload.get("ok") is True:
            data = payload.get("data") or {}
            capabilities_ok = all(k in data for k in ("ffmpeg", "hardware", "storage"))

        mode_matches = detected_mode == target_mode
        ok_all = bool(handshake_passed and not missing_core and capabilities_ok and mode_matches)
        return {
            "ok": ok_all,
            "handshake_passed": handshake_passed,
            "error_code": None if ok_all else ("MODE_MISMATCH" if not mode_matches else "CAPABILITY_CHECK_FAILED"),
            "error": "" if ok_all else f"Missing tools={missing_core}, capabilities_ok={capabilities_ok}, expected_mode={target_mode}, detected_mode={detected_mode}",
            "mcp_mode": target_mode,
            "detected_mode": detected_mode,
            "server_name": server_name,
            "protocol_version": protocol_version,
            "tool_count": tool_count,
            "core_tools_present": not missing_core,
            "missing_core_tools": missing_core,
            "capabilities_ok": capabilities_ok,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }
    except TimeoutError as exc:
        kill_process_tree(proc)
        return {
            "ok": False,
            "handshake_passed": handshake_passed,
            "error_code": "TIMEOUT",
            "error": str(exc)[:300],
            "server_name": server_name,
            "protocol_version": protocol_version,
            "tool_count": tool_count,
            "core_tools_present": False,
            "missing_core_tools": missing_core,
            "capabilities_ok": False,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }
    except Exception as exc:  # noqa: BLE001
        stderr_tail = ""
        try:
            if proc.poll() is not None:
                stderr_tail = proc.stderr.read().decode("utf-8", errors="replace")[-300:]
        except Exception:  # noqa: BLE001
            pass
        detail = f"{exc}" + (f" | stderr: {stderr_tail}" if stderr_tail else "")
        return {
            "ok": False,
            "handshake_passed": handshake_passed,
            "error_code": "HANDSHAKE_FAILED",
            "error": detail[:400],
            "server_name": server_name,
            "protocol_version": protocol_version,
            "tool_count": tool_count,
            "core_tools_present": not missing_core,
            "missing_core_tools": missing_core,
            "capabilities_ok": capabilities_ok,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }
    finally:
        try:
            proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if proc.poll() is None:
                proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            kill_process_tree(proc)
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except Exception:  # noqa: BLE001
                pass
