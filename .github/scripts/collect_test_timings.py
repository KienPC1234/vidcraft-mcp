"""Collect per-module pytest durations from JUnit XML or JSON into a timing manifest."""
from __future__ import annotations

import argparse
import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = REPO_ROOT / ".github" / "test-timings.json"
DEFAULT_SECONDS = 3.0


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def _is_valid_seconds(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and value > 0
    )


def current_platform() -> str:
    if sys.platform == "win32" or sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "linux"


def discover_modules(repo_root: Path | str | None = None) -> set[str]:
    root = Path(REPO_ROOT if repo_root is None else repo_root).resolve()
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        return set()
    found = set(tests_dir.rglob("test_*.py")) | set(tests_dir.rglob("*_test.py"))
    return {path.relative_to(root).as_posix() for path in found if path.is_file()}


def _round_timing(seconds: float) -> float:
    return max(0.1, round(float(seconds), 1))


def _normalize_path_candidate(
    raw: str, repo_root: Path, known_modules: set[str]
) -> str | None:
    text = raw.strip().replace("\\", "/")
    if not text:
        return None
    while text.startswith("./"):
        text = text[2:]
    if text in known_modules:
        return text
    root_prefix = repo_root.as_posix().rstrip("/") + "/"
    if text.startswith(root_prefix):
        candidate = text[len(root_prefix):]
        if candidate in known_modules:
            return candidate
    marker = "/tests/"
    marker_index = text.find(marker)
    if marker_index >= 0:
        candidate = text[marker_index + 1:]
        if candidate in known_modules:
            return candidate
    if "/" not in text:
        candidate = f"tests/{text}"
        if candidate in known_modules:
            return candidate
    return None


def _module_for_testcase(
    classname: str | None,
    file_attr: str | None,
    repo_root: Path,
    known_modules: set[str],
) -> str | None:
    if file_attr:
        candidate = _normalize_path_candidate(file_attr, repo_root, known_modules)
        if candidate is not None:
            return candidate
    if not classname:
        return None
    normalized = classname.strip().replace("\\", ".").replace("/", ".")
    parts = [part for part in normalized.split(".") if part]
    for length in range(len(parts), 0, -1):
        prefix = parts[:length]
        candidate = "/".join(prefix) + ".py"
        if candidate in known_modules:
            return candidate
        if prefix[0] != "tests":
            prefixed = f"tests/{candidate}"
            if prefixed in known_modules:
                return prefixed
    return None


def collect_junit_xml(
    input_path: Path | str,
    known_modules: set[str] | None = None,
    repo_root: Path | str | None = None,
) -> dict[str, float]:
    """Sum testcase times per module from pytest JUnit XML output."""
    root = Path(REPO_ROOT if repo_root is None else repo_root).resolve()
    known = discover_modules(root) if known_modules is None else set(known_modules)
    tree = ET.parse(Path(input_path))
    totals: dict[str, float] = {}
    for element in tree.getroot().iter():
        tag = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
        if tag != "testcase":
            continue
        module = _module_for_testcase(
            element.get("classname"), element.get("file"), root, known
        )
        if module is None:
            continue
        time_text = element.get("time")
        if time_text is None:
            continue
        try:
            seconds = float(time_text)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(seconds) or seconds < 0:
            continue
        totals[module] = totals.get(module, 0.0) + seconds
    return {
        module: _round_timing(seconds)
        for module, seconds in sorted(totals.items())
    }


def collect_json(
    input_path: Path | str,
    known_modules: set[str] | None = None,
    repo_root: Path | str | None = None,
) -> dict[str, float]:
    """Read a simple JSON recording mapping module paths to total seconds."""
    root = Path(REPO_ROOT if repo_root is None else repo_root).resolve()
    known = discover_modules(root) if known_modules is None else set(known_modules)
    raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        for key in ("modules", "timings"):
            nested = raw.get(key)
            if isinstance(nested, dict):
                raw = nested
                break
    if not isinstance(raw, dict):
        raise ValueError("timing JSON must be an object mapping module paths to seconds")
    totals: dict[str, float] = {}
    for raw_path, value in raw.items():
        if not isinstance(raw_path, str) or not _is_valid_seconds(value):
            continue
        module = _normalize_path_candidate(raw_path, root, known)
        if module is None:
            continue
        totals[module] = totals.get(module, 0.0) + float(value)
    return {
        module: _round_timing(seconds)
        for module, seconds in sorted(totals.items())
    }


def collect_input(
    input_path: Path | str,
    known_modules: set[str] | None = None,
    repo_root: Path | str | None = None,
) -> dict[str, float]:
    path = Path(input_path)
    if path.suffix.lower() == ".json":
        return collect_json(path, known_modules, repo_root)
    return collect_junit_xml(path, known_modules, repo_root)


def _load_existing_manifest(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        _warn(f"could not read existing timings {path}: {exc}; starting fresh")
        return {}
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        _warn(f"invalid existing timings JSON {path}: {exc}; starting fresh")
        return {}
    if not isinstance(raw, dict):
        _warn(f"existing timings root must be an object in {path}; starting fresh")
        return {}
    schema = raw.get("schema")
    if isinstance(schema, bool) or schema != 1:
        _warn(f"unsupported existing timings schema {schema!r} in {path}; starting fresh")
        return {}
    return raw


def update_manifest(
    input_path: Path | str,
    output_path: Path | str,
    *,
    platform: str = "linux",
    default_seconds: float = DEFAULT_SECONDS,
    repo_root: Path | str | None = None,
) -> dict[str, Any]:
    """Merge measured module timings for one platform into the timing manifest."""
    if not _is_valid_seconds(default_seconds):
        raise ValueError("default_seconds must be a positive finite number")
    if platform not in ("linux", "windows"):
        raise ValueError("platform must be 'linux' or 'windows'")
    root = Path(REPO_ROOT if repo_root is None else repo_root).resolve()
    known = discover_modules(root)
    measured = collect_input(input_path, known, root)
    existing = _load_existing_manifest(Path(output_path))

    platforms: dict[str, dict[str, Any]] = {"linux": {}, "windows": {}}
    raw_platforms = existing.get("platforms", {})
    if isinstance(raw_platforms, dict):
        for name, entries in raw_platforms.items():
            if not isinstance(name, str) or not isinstance(entries, dict):
                _warn(f"invalid existing platform entry {name!r}; ignoring it")
                continue
            platforms.setdefault(name, {}).update(entries)
    elif raw_platforms is not None:
        _warn("existing timings platforms must be an object; ignoring it")

    current = platforms.setdefault(platform, {})
    current.update(measured)

    cleaned: dict[str, dict[str, float]] = {}
    for name in sorted(platforms):
        clean_entries: dict[str, float] = {}
        for module, value in platforms[name].items():
            if module in known and _is_valid_seconds(value):
                clean_entries[module] = _round_timing(float(value))
        cleaned[name] = clean_entries

    manifest: dict[str, Any] = {
        "schema": 1,
        "default_seconds": float(default_seconds),
        "platforms": cleaned,
    }
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platform",
        choices=("linux", "windows"),
        default=None,
        help="platform key to update (defaults to the current platform)",
    )
    parser.add_argument(
        "--input",
        required=True,
        type=Path,
        help="pytest --junitxml file or simple JSON timing recording",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="timing manifest to write or update",
    )
    parser.add_argument(
        "--default-seconds",
        type=float,
        default=None,
        help="default weight for modules without a timing "
             "(defaults to existing manifest value, else 3.0)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    default_seconds = args.default_seconds
    if default_seconds is None:
        existing = _load_existing_manifest(args.output)
        existing_default = existing.get("default_seconds") if isinstance(existing, dict) else None
        default_seconds = (
            float(existing_default)
            if _is_valid_seconds(existing_default)
            else DEFAULT_SECONDS
        )
    if not _is_valid_seconds(default_seconds):
        parser.error("--default-seconds must be a positive finite number")
    platform = args.platform or current_platform()
    try:
        manifest = update_manifest(
            args.input,
            args.output,
            platform=platform,
            default_seconds=default_seconds,
        )
    except (ET.ParseError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: could not collect timings: {exc}", file=sys.stderr)
        return 1
    count = len(manifest["platforms"].get(platform, {}))
    print(f"wrote {args.output} ({platform}: {count} module timings)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
