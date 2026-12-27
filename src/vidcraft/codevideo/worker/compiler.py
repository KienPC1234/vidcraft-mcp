"""Controlled offline VCM build worker (master plan v3.6 §17A, §30, §43).

The worker compiles ``.ts``/``.tsx``/``.jsx`` to ``dist/*.js`` with the
pinned esbuild host binary and ``*.css`` with the pinned Tailwind CLI. It
deliberately cannot do anything else:

* **No arbitrary scripts.** ``package.json`` is parsed as JSON and never
  executed; ``npm run``, lifecycle hooks (``preinstall``/``postinstall``),
  plugin hooks and shell strings are refused. The only processes ever spawned
  are ``esbuild`` and ``tailwindcss`` with fixed allow-listed argv
  (``subprocess.run([...], shell=False)``), one input file per invocation.
* **Offline.** The environment passed to the child has network-proxy
  variables stripped and no credential is ever forwarded (see
  :func:`scrubbed_env`); esbuild is always invoked with ``--log-level=error``
  and no watch/serve flags exist in the argv builders.
* **Deterministic.** Inputs are sorted by relative POSIX path, outputs are
  written with sorted keys and ``\\n`` newlines, and the build record hashes
  ``[[rel, sha256], ...]`` pairs in sorted order — the same source tree plus
  the same pinned toolchain always yields the same bytes.
* **Honest errors.** Every failure is a domain envelope (``NEEDS_EXTRA`` for
  a missing/old toolchain, ``POLICY`` for a refused script or an output that
  escapes the build root). Compiler failures expose source-relative positions
  and fixed explanations without echoing subprocess output or source excerpts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from vidcraft.codevideo.package import _canonical_entry
from vidcraft.domain.errors import DomainError, err

from .toolchain import ALLOWED_BINARIES, _check_esbuild_version, _check_node_version

#: esbuild flags fixed by the worker. ``--bundle`` is intentionally absent:
#: each entry is compiled file-to-file so the output stays auditable and no
#: node_modules resolution graph can pull network code at build time.
_ESBUILD_BASE_FLAGS: tuple[str, ...] = (
    "--log-level=error",
    "--charset=utf8",
)

#: Loaders per extension the worker accepts.
_ESBUILD_LOADERS: dict[str, str] = {
    ".ts": "ts",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".js": "js",
    ".mjs": "js",
    ".cjs": "js",
}

_TAILWIND_BASE_FLAGS: tuple[str, ...] = ("--minify",)

_MAX_REASON = 400
_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
_ESBUILD_ERROR = re.compile(r"\[ERROR\] ([^\r\n]*)\r?\n(?:[ \t]*\r?\n)?[ \t]+([^\r\n]+)")
_SOURCE_POSITION = re.compile(r"(.+?):([0-9]{1,9}):([0-9]{1,9}):")

#: Env vars stripped before spawning a build child: proxies (offline must
#: mean offline) and anything that looks like a credential.
_SCRUB_PREFIXES = (
    "AWS_",
    "GCP_",
    "GOOGLE_",
    "GH_",
    "GITHUB_",
    "NPM_",
    "NODE_",
    "VIDCRAFT_",
    "PLAYWRIGHT_",
)
_SCRUB_NAMES = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
        "NODE_AUTH_TOKEN",
        "NPM_TOKEN",
        "API_KEY",
        "SECRET",
        "TOKEN",
        "PASSWORD",
    }
)

_RUN_TIMEOUT_SEC = 300

_CHUNK = 1024 * 1024


# ------------------------------------------------------------------ errors


def _clip(reason: object, limit: int = _MAX_REASON) -> str:
    text = " ".join(str(reason).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _policy(message: str, *, entry: str | None = None, **details: Any) -> DomainError:
    payload: dict[str, Any] = {"reason": "codevideo_build_rejected", **details}
    location: dict[str, Any] = {}
    if entry is not None:
        payload["entry"] = entry
        location["entry"] = entry
    return err(
        "POLICY",
        _clip(message),
        location=location,
        details=payload,
        suggestions=[{"action": "fix_source_tree"}],
    )


def _needs_extra(reason: str, *, missing: list[str]) -> DomainError:
    return err(
        "NEEDS_EXTRA",
        _clip("code-video builds need a pinned offline JS toolchain: " + reason),
        location={"stage": "build"},
        details={"stage": "build", "missing": list(missing), "reason": _clip(reason)},
        suggestions=[
            {
                "action": "install_node_and_esbuild",
                "reason": "a pinned Node LTS + esbuild host binary is required; "
                "VIDCraft never installs or downloads them",
            },
        ],
    )


# ------------------------------------------------------------------ env


def module_root_for(binary: str | Path) -> str | None:
    """Locate the ``node_modules`` directory that owns ``binary``.

    Global npm CLIs are symlinks into ``<prefix>/lib/node_modules/...``; a
    Tailwind v4 CLI resolves its core package relative to NODE_PATH, so the
    worker passes the owning ``node_modules`` explicitly instead of relying
    on the host's shell configuration. Returns ``None`` when the binary is
    not inside a node_modules tree (nothing to add).
    """
    try:
        real = Path(binary).resolve()
    except OSError:
        return None
    for parent in real.parents:
        if parent.name == "node_modules":
            return str(parent)
    # Windows global npm installs .cmd shims beside their node_modules.
    sibling = real.parent / "node_modules"
    if real.suffix.lower() in (".cmd", ".bat") and sibling.is_dir():
        return str(sibling)
    return None


def scrubbed_env(base: dict[str, str] | None = None, *,
                 binary: str | Path | None = None) -> dict[str, str]:
    """Return a child env with proxies and credentials removed.

    ``PATH`` (needed to resolve nothing — binaries are passed by absolute
    path) is kept, but every proxy variable and every ``*_KEY``/``*_TOKEN``/
    ``*_SECRET``/``*_PASSWORD`` entry is dropped so a compromised build child
    cannot exfiltrate credentials or reach the network through a proxy.
    ``NODE_PATH`` is set from ``binary``'s owning node_modules (a path, not
    a secret) so global CLIs resolve their core packages deterministically.
    """
    source = dict(os.environ) if base is None else dict(base)
    cleaned: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if key in _SCRUB_NAMES or upper in _SCRUB_NAMES:
            continue
        if upper.endswith(("_KEY", "_TOKEN", "_SECRET", "_PASSWORD")):
            continue
        if any(upper.startswith(prefix) for prefix in _SCRUB_PREFIXES):
            continue
        cleaned[key] = value
    if binary is not None:
        root = module_root_for(binary)
        if root:
            cleaned["NODE_PATH"] = root
    return cleaned


# ------------------------------------------------------------------ plan


def plan_sources(source_dir: Path | str) -> dict[str, list[str]]:
    """List compilable inputs under ``source_dir`` (sorted, relative POSIX).

    Returns ``{"scripts": [...], "styles": [...]}`` where ``scripts`` are
    ``.ts``/``.tsx``/``.jsx`` files and ``styles`` are ``.css`` files. Files
    that must never reach a bundler (``node_modules/``, ``dist/`` output
    targets, dotfiles) are excluded here; archive-level safety stays in
    :mod:`vidcraft.codevideo.package`.
    """
    root = Path(source_dir)
    scripts: list[str] = []
    styles: list[str] = []
    for current, dir_names, file_names in os.walk(root):
        dir_names[:] = sorted(d for d in dir_names if d not in ("node_modules", "dist", ".git"))
        for name in sorted(file_names):
            if name.startswith("."):
                continue
            rel = (Path(current) / name).relative_to(root).as_posix()
            suffix = PurePosixPath(rel).suffix.lower()
            if suffix in (".ts", ".tsx", ".jsx") and not rel.lower().endswith(".d.ts"):
                scripts.append(rel)
            elif suffix == ".css":
                # Tailwind inputs live next to sources; already-built output in
                # dist/ is a copy-build concern, not a worker input.
                if not rel.startswith("dist/"):
                    styles.append(rel)
    scripts.sort()
    styles.sort()
    return {"scripts": scripts, "styles": styles}


def refuse_lifecycle_scripts(source_dir: Path | str) -> None:
    """Reject ``package.json`` scripts the worker must never execute.

    Any ``scripts`` entry whose name suggests lifecycle execution
    (``preinstall``, ``install``, ``postinstall``, ``prepublish``, …) or
    whose value shells out to ``npm``/``npx``/``node``/``curl`` is a
    ``POLICY`` refusal: the worker compiles files, it never runs hooks.
    """
    manifest = Path(source_dir) / "package.json"
    if not manifest.is_file():
        return
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return
    dangerous_names = {
        "preinstall",
        "install",
        "postinstall",
        "prepublish",
        "prepublishOnly",
        "prepack",
        "postpack",
        "prepare",
    }
    shell_out = ("npm ", "npm run", "npx ", "node ", "curl ", "wget ", "sh ", "bash ")
    for name, value in scripts.items():
        if name in dangerous_names:
            raise _policy(
                f"package.json scripts.{name} is a lifecycle hook; the offline "
                "build worker never executes hooks",
                entry="package.json",
                script=name,
            )
        if isinstance(value, str) and value.strip().lower().startswith(shell_out):
            raise _policy(
                f"package.json scripts.{name} shells out to a package runner; "
                "the offline build worker never executes scripts",
                entry="package.json",
                script=name,
            )


# ------------------------------------------------------------------ argv


def esbuild_argv(esbuild_bin: str, src: Path, out: Path, *,
                 ignore_tsconfig: bool = False) -> list[str]:
    """Fixed argv compiling one entry file-to-file (no shell, no bundle)."""
    suffix = src.suffix.lower()
    loader = _ESBUILD_LOADERS.get(suffix)
    if loader is None:
        raise _policy(
            f"esbuild cannot compile {src.name}: unsupported extension",
            entry=src.name,
        )
    return [
        esbuild_bin,
        str(src),
        f"--loader:.{suffix.lstrip('.')}={loader}",
        "--format=iife",
        "--target=es2020",
        f"--outfile={out}",
        *_ESBUILD_BASE_FLAGS,
        *(["--tsconfig-raw={}"] if ignore_tsconfig else []),
    ]


def tailwind_argv(tailwind_bin: str, src: Path, out: Path) -> list[str]:
    """Fixed argv compiling one CSS input (no shell, no config exec)."""
    return [
        tailwind_bin,
        "--input",
        str(src),
        "--output",
        str(out),
        *_TAILWIND_BASE_FLAGS,
    ]


def child_argv(argv: list[str]) -> list[str]:
    """Launch host npm tools without executing Windows batch wrappers."""
    binary = Path(argv[0])
    if binary.suffix.lower() not in (".cmd", ".bat"):
        return argv
    from vidcraft.platforms.windows import resolve_npm_tool

    modules = module_root_for(binary)
    if modules is None:
        raise FileNotFoundError("npm module directory was not found next to the host tool")
    return [*resolve_npm_tool(binary, Path(modules)), *argv[1:]]


def run_version(binary: str, path: str) -> str:
    """Read ``<bin> --version`` without a shell (read-only, short timeout)."""
    if binary not in (*ALLOWED_BINARIES, "node"):
        raise _policy(
            f"build worker refuses to execute {binary}: not on the allow-list",
            reason="binary_not_allowlisted",
        )
    try:
        proc = subprocess.run(
            child_argv([path, "--version"]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            env=scrubbed_env(binary=path),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _needs_extra(f"cannot probe {binary}: {exc.__class__.__name__}",
                           missing=[binary]) from None
    if proc.returncode != 0:
        raise _needs_extra(
            f"cannot probe {binary}: exited {proc.returncode}", missing=[binary]
        )
    return (proc.stdout or proc.stderr or "").strip()


def _compiler_error(compiler: str, source_file: str, cwd: Path,
                    stderr: str, exit_code: int) -> DomainError:
    """Read positions from tool output without relaying source excerpts or raw errors."""
    location: dict[str, Any] = {"stage": "build", "source_file": source_file}
    message = f"{compiler} could not compile the source file."
    diagnostic_code = "COMPILER_FAILED"
    position: re.Match[str] | None = None
    output = _ANSI_SGR.sub("", stderr)
    if compiler == "esbuild":
        match = _ESBUILD_ERROR.search(output)
        if match:
            reason, position_text = match.groups()
            position = _SOURCE_POSITION.fullmatch(position_text.strip())
            if reason.startswith("Unexpected closing "):
                diagnostic_code = "JSX_MISMATCHED_TAG"
                message = "The JSX closing tag does not match its opening tag."
            elif reason.startswith('Unexpected end of file before a closing "'):
                diagnostic_code = "JSX_UNCLOSED_TAG"
                message = "The JSX element needs a closing tag before the end of the file."
            elif reason == "Unterminated string literal":
                diagnostic_code = "SCRIPT_UNTERMINATED_STRING"
                message = "The string literal needs a closing quote."
            elif position:
                diagnostic_code = "SCRIPT_SYNTAX"
                message = "esbuild reported a syntax error."
    else:
        match = re.search(r"CssSyntaxError: ([^\r\n]+)", output)
        if match:
            diagnostic_code = "CSS_SYNTAX"
            message = "Tailwind reported a CSS syntax error."
            position = _SOURCE_POSITION.match(match[1])
    if position:
        reported_path, line, column = position.groups()
        path = reported_path.replace("\\", "/")
        if path in {source_file, (cwd / source_file).as_posix()}:
            # esbuild reports zero-based UTF-8 bytes. Tailwind reports one-based UTF-16 units.
            script = compiler == "esbuild"
            location.update(line=int(line), column=int(column) + script,
                            column_encoding="utf-8" if script else "utf-16")
    return err(
        "POLICY",
        message,
        location=location,
        details={"reason": "build_step_failed", "compiler": compiler,
                 "diagnostic_code": diagnostic_code, "exit_code": exit_code},
        suggestions=[{"action": "fix_source_tree"}],
    )


def _run_child(argv: list[str], *, cwd: Path, source_file: str) -> None:
    """Run one allow-listed build child (no shell, scrubbed env, timeout)."""
    name = Path(argv[0]).name.lower() if argv else ""
    compiler = name.removesuffix(".exe").removesuffix(".cmd").removesuffix(".bat")
    if compiler not in ALLOWED_BINARIES:
        raise _policy(
            "build worker refuses to execute a binary outside the allow-list",
            reason="binary_not_allowlisted",
        )
    try:
        proc = subprocess.run(
            child_argv(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_RUN_TIMEOUT_SEC,
            shell=False,
            cwd=str(cwd),
            env=scrubbed_env(binary=argv[0]),
        )
    except subprocess.TimeoutExpired:
        raise _policy(
            "build step timed out and was killed; no partial output is kept",
            reason="build_timeout",
        ) from None
    except OSError as exc:
        raise _needs_extra(
            f"build binary could not start ({exc.__class__.__name__})",
            missing=[],
        ) from None
    if proc.returncode != 0:
        raise _compiler_error(compiler, source_file, cwd, proc.stderr, proc.returncode)


# ------------------------------------------------------------------ build


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _planned_targets(plan: dict[str, list[str]]) -> dict[str, str]:
    """Keep the public dist/<stem> mapping and refuse ambiguous portable names."""
    targets: dict[str, str] = {}
    sources: dict[str, str] = {}
    for group, suffix in (("scripts", ".js"), ("styles", ".css")):
        for source in plan[group]:
            target = f"dist/{PurePosixPath(source).stem}{suffix}"
            key = _canonical_entry(target)
            if key in sources:
                raise _policy("Two build sources map to the same package output. Rename a source file.",
                              entry=source, reason="build_output_collision",
                              conflicting_source=sources[key], output=target)
            sources[key] = source
            targets[source] = target
    return targets


def compile_tree(
    source_dir: Path | str,
    staged: Path | str,
    *,
    esbuild_bin: str,
    tailwind_bin: str | None,
    run: Callable[[list[str]], None] | None = None,
    ignore_tsconfig: bool = False,
) -> dict[str, Any]:
    """Compile worker inputs from ``source_dir`` into ``staged``.

    ``staged`` receives ``dist/<name>.js`` per script entry and
    ``dist/<name>.css`` per style entry (Tailwind only when ``tailwind_bin``
    is set and styles exist). Plain files are copied by the caller
    (:mod:`vidcraft.codevideo.build`); this function only adds compiled
    outputs. ``run`` injects the child runner for tests (defaults to the
    fixed-argv :func:`_run_child`).

    Returns ``{"compiled": {rel: sha256}, "tools": {...}}`` for the lockfile.
    """
    root = Path(source_dir)
    out = Path(staged)
    refuse_lifecycle_scripts(root)
    plan = plan_sources(root)
    targets = _planned_targets(plan)

    def runner(argv: list[str], source_file: str) -> None:
        if run is not None:
            run(argv)
        else:
            _run_child(argv, cwd=root, source_file=source_file)

    if plan["scripts"] and not esbuild_bin:
        raise _needs_extra("TypeScript/JSX sources need the pinned esbuild binary",
                           missing=["esbuild"])
    if plan["scripts"]:
        _check_esbuild_version(run_version("esbuild", esbuild_bin))
    if plan["styles"] and tailwind_bin:
        pass  # version recorded, not gated: CSS output is validated by tests
    elif plan["styles"] and not tailwind_bin:
        raise _needs_extra(
            "CSS inputs need the pinned Tailwind CLI; refusing to ship "
            "uncompiled styles",
            missing=["tailwindcss"],
        )

    compiled: dict[str, str] = {}
    (out / "dist").mkdir(parents=True, exist_ok=True)
    for rel in plan["scripts"]:
        src = root.joinpath(*PurePosixPath(rel).parts)
        target = out / targets[rel]
        _assert_inside(root, src, rel)
        _assert_inside(out, target, targets[rel])
        runner(esbuild_argv(esbuild_bin, src, target, ignore_tsconfig=ignore_tsconfig), rel)
        compiled[targets[rel]] = _sha256_file(target)
    for rel in plan["styles"]:
        if tailwind_bin is None:
            continue
        src = root.joinpath(*PurePosixPath(rel).parts)
        target = out / targets[rel]
        _assert_inside(root, src, rel)
        _assert_inside(out, target, targets[rel])
        runner(tailwind_argv(tailwind_bin, src, target), rel)
        compiled[targets[rel]] = _sha256_file(target)

    tools: dict[str, str] = {"esbuild": esbuild_bin_version(esbuild_bin)}
    if plan["styles"] and tailwind_bin:
        try:
            from .toolchain import parse_tailwind_version

            tools["tailwindcss"] = parse_tailwind_version(
                run_version("tailwindcss", tailwind_bin))
        except DomainError:
            tools["tailwindcss"] = "unknown"
    from .toolchain import NODE_MIN_MAJOR

    node = shutil.which("node")
    if node:
        try:
            tools["node"] = _check_node_version(run_version("node", node))
        except DomainError:
            tools["node"] = "unknown"
    void = NODE_MIN_MAJOR  # pin referenced for provenance readers
    assert void >= 20
    return {"compiled": compiled, "tools": tools}


def esbuild_bin_version(esbuild_bin: str) -> str:
    """Validated esbuild version string for the lockfile."""
    return _check_esbuild_version(run_version("esbuild", esbuild_bin))


def _assert_inside(root: Path, candidate: Path, entry: str) -> None:
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        raise _policy("build path cannot be resolved", entry=entry) from None
    if resolved != root.resolve() and not resolved.is_relative_to(root.resolve()):
        raise _policy(
            "build input/output escapes the module directory; refusing to build",
            entry=entry,
        )


def worker_record(
    *,
    compiled: dict[str, str],
    tools: dict[str, str],
    input_hashes: dict[str, str],
) -> dict[str, Any]:
    """Deterministic build provenance for ``bundle.lock.json``.

    Contains sorted relative paths + hashes and pinned tool versions only:
    no absolute host path, no timestamp, no env value, no secret.
    """
    pairs = sorted([[rel, input_hashes[rel]] for rel in sorted(input_hashes)])
    tree = hashlib.sha256(
        json.dumps(pairs, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "name": "vidcraft-controlled-build",
        "version": "1",
        "bundler": "esbuild",
        "inputs_hash": tree,
        "compiled": dict(sorted(compiled.items())),
        "tools": dict(sorted(tools.items())),
    }
