"""Run one duration-aware partition of the pytest suite, keeping modules together."""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TIMINGS_PATH = REPO_ROOT / ".github" / "test-timings.json"
DEFAULT_SECONDS = 3.0
CORE_PREFIX = "tests/core/"


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def _is_valid_seconds(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and value > 0
    )


def discover_modules(
    repo_root: Path | str | None = None, *, include_core: bool = False
) -> list[str]:
    """Return sorted POSIX repo-relative test module paths."""
    root = Path(REPO_ROOT if repo_root is None else repo_root).resolve()
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        return []
    found = set(tests_dir.rglob("test_*.py")) | set(tests_dir.rglob("*_test.py"))
    modules: list[str] = []
    for path in found:
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if not include_core and relative.startswith(CORE_PREFIX):
            continue
        modules.append(relative)
    return sorted(modules)


def current_platform() -> str:
    if sys.platform == "win32" or sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "linux"


def load_timings(path: Path | str | None = None) -> dict[str, Any]:
    """Load and sanitize a timing manifest, falling back to defaults on errors."""
    timings_path = Path(DEFAULT_TIMINGS_PATH if path is None else path)
    fallback: dict[str, Any] = {
        "schema": 1,
        "default_seconds": DEFAULT_SECONDS,
        "platforms": {"linux": {}, "windows": {}},
    }
    try:
        text = timings_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _warn(f"timings file not found: {timings_path}; using default weights")
        return fallback
    except OSError as exc:
        _warn(f"could not read timings file {timings_path}: {exc}; using default weights")
        return fallback
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        _warn(f"invalid JSON in timings file {timings_path}: {exc}; using default weights")
        return fallback
    if not isinstance(raw, dict):
        _warn(f"timings root must be an object in {timings_path}; using default weights")
        return fallback
    schema = raw.get("schema")
    if isinstance(schema, bool) or schema != 1:
        _warn(f"unsupported timings schema {schema!r} in {timings_path}; using default weights")
        return fallback

    default_seconds = raw.get("default_seconds", DEFAULT_SECONDS)
    if not _is_valid_seconds(default_seconds):
        _warn(
            f"invalid default_seconds {default_seconds!r} in {timings_path}; "
            f"using {DEFAULT_SECONDS}"
        )
        default_seconds = DEFAULT_SECONDS
    else:
        default_seconds = float(default_seconds)

    raw_platforms = raw.get("platforms", {})
    if not isinstance(raw_platforms, dict):
        _warn(f"platforms must be an object in {timings_path}; ignoring platform timings")
        raw_platforms = {}

    platforms: dict[str, dict[str, float]] = {"linux": {}, "windows": {}}
    for name, entries in raw_platforms.items():
        if not isinstance(name, str) or not isinstance(entries, dict):
            _warn(f"invalid platform entry {name!r} in {timings_path}; ignoring it")
            continue
        target = platforms.setdefault(name, {})
        for module, value in entries.items():
            if not isinstance(module, str) or not module:
                _warn(f"invalid module key {module!r} on platform {name!r}; ignoring it")
                continue
            if not _is_valid_seconds(value):
                _warn(
                    f"invalid timing {value!r} for {module!r} on platform {name!r}; "
                    "ignoring it"
                )
                continue
            target[module] = float(value)

    return {
        "schema": 1,
        "default_seconds": default_seconds,
        "platforms": platforms,
    }


def resolve_weight_seconds(
    module: str, timings: Mapping[str, Any], platform: str | None = None
) -> float:
    """Look up a module weight: own platform, other known platform, then default."""
    plat = current_platform() if platform is None else platform
    platforms = timings.get("platforms") if isinstance(timings, Mapping) else None
    if isinstance(platforms, Mapping):
        own = platforms.get(plat)
        if isinstance(own, Mapping):
            value = own.get(module)
            if _is_valid_seconds(value):
                return float(value)
        if plat == "linux":
            others = ("windows",)
        elif plat == "windows":
            others = ("linux",)
        else:
            others = ()
        for other in others:
            entries = platforms.get(other)
            if not isinstance(entries, Mapping):
                continue
            value = entries.get(module)
            if _is_valid_seconds(value):
                return float(value)
    default = timings.get("default_seconds") if isinstance(timings, Mapping) else None
    if _is_valid_seconds(default):
        return float(default)
    return DEFAULT_SECONDS


def module_weights(
    files: Iterable[str], timings: Mapping[str, Any], platform: str | None = None
) -> dict[str, float]:
    return {path: resolve_weight_seconds(path, timings, platform) for path in files}


def weight_units(seconds: float) -> int:
    """Convert seconds to integer centiseconds, with a positive minimum."""
    return max(1, round(float(seconds) * 100))


def assign_shards(
    files: Iterable[str], weights: Mapping[str, float], count: int
) -> list[list[str]]:
    """Assign modules deterministically with longest-processing-time greedy binning."""
    if count < 1:
        raise ValueError("count must be at least 1")
    shards: list[list[str]] = [[] for _ in range(count)]
    loads = [0] * count
    counts = [0] * count
    ordered = sorted(
        set(files),
        key=lambda path: (-weight_units(weights.get(path, DEFAULT_SECONDS)), path),
    )
    for path in ordered:
        target = min(range(count), key=lambda index: (loads[index], counts[index], index))
        shards[target].append(path)
        loads[target] += weight_units(weights.get(path, DEFAULT_SECONDS))
        counts[target] += 1
    return shards


def shard_loads(
    shards: Sequence[Sequence[str]], weights: Mapping[str, float]
) -> list[int]:
    """Return per-shard total weight in centiseconds."""
    return [
        sum(weight_units(weights.get(path, DEFAULT_SECONDS)) for path in shard)
        for shard in shards
    ]


def format_assignment(
    shard_index: int,
    count: int,
    shards: Sequence[Sequence[str]],
    weights: Mapping[str, float],
    loads: Sequence[int] | None = None,
) -> str:
    computed_loads = list(loads) if loads is not None else shard_loads(shards, weights)
    shard = shards[shard_index]
    lines = [
        f"shard {shard_index}/{count}: {len(shard)} modules, "
        f"load {computed_loads[shard_index] / 100:.2f}s"
    ]
    for path in shard:
        seconds = weights.get(path, DEFAULT_SECONDS)
        lines.append(f"{shard_index}: {path} ({float(seconds):.1f}s)")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=int)
    parser.add_argument("count", type=int)
    parser.add_argument(
        "--include-core",
        action="store_true",
        help="include tests/core in discovery (excluded by default)",
    )
    parser.add_argument(
        "--dry-run",
        "--list",
        dest="dry_run",
        action="store_true",
        help="print the deterministic shard assignment without running pytest",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.count < 1:
        parser.error("count must be at least 1")
    if not 0 <= args.index < args.count:
        parser.error("index must be between 0 and count - 1")

    files = discover_modules(include_core=args.include_core)
    timings = load_timings(DEFAULT_TIMINGS_PATH)
    weights = module_weights(files, timings)
    shards = assign_shards(files, weights, args.count)
    shard = shards[args.index]

    if args.dry_run:
        print(format_assignment(args.index, args.count, shards, weights))
        return 0
    if not shard:
        print(f"shard {args.index}/{args.count} has no test modules; skipping pytest")
        return 0

    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=",
            "-q",
            "-ra",
            "--durations=10",
            *shard,
        ],
        shell=False,
        cwd=str(REPO_ROOT),
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
