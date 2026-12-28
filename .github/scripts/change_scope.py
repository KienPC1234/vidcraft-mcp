"""Conservative change-aware CI routing (docs/skills-only vs full verification).

The classifier fails open: missing refs, empty diffs, git errors, workflow or
dependency edits, and any unrecognized path all request full verification.
Documentation/skills-only changes skip the expensive integration matrix while
still running lightweight documentation checks in the core job.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

_ROOT_DOCS = frozenset({
    "README.md", "CONTRIBUTING.md", "AGENTS.md", "CLAUDE.md", "LICENSE",
    "CLA.md", "COMMERCIAL.md", "CHANGELOG.md", "SECURITY.md",
})
_DOC_PATTERNS = (
    re.compile(r"^docs/.*\.md$"),
    re.compile(r"^skills/[^/]+/(SKILL\.md|agents/[^/]+\.ya?ml|references/.*\.md)$"),
    re.compile(r"^[^/]+\.md$"),
)
_PROVIDER_RE = re.compile(r"^(src/vidcraft/providers/|tests/.*provider)")
_RENDER_RE = re.compile(r"^src/vidcraft/render/")
_BROWSER_RE = re.compile(r"(browser|codevideo|remotion|studio/)", re.IGNORECASE)
_FFMPEG_RE = re.compile(r"(ffmpeg|executor_v2|preflight|incremental)", re.IGNORECASE)
_DEPS = frozenset({
    "pyproject.toml", "uv.lock", "integrations/remotion/package.json",
    "integrations/remotion/package-lock.json",
})
_WORKFLOW_PREFIXES = (".github/",)


def _norm(path: str) -> str:
    text = str(path or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


def is_doc_or_skill_path(path: str) -> bool:
    p = _norm(path)
    if not p:
        return False
    if p in _ROOT_DOCS:
        return True
    if p.startswith("skills/"):
        # Skill packages are documentation/agent metadata.  A skill with
        # executable source still requires docs-style rules only; anything
        # under .github or src is never matched here.
        return any(pattern.match(p) for pattern in _DOC_PATTERNS)
    return any(pattern.match(p) for pattern in _DOC_PATTERNS)


def classify_path(path: str) -> str:
    p = _norm(path)
    if not p:
        return "unknown"
    if p.startswith(_WORKFLOW_PREFIXES) or p in _DEPS:
        return "workflow_or_dependency"
    if p.startswith("skills/"):
        return "skills"
    if is_doc_or_skill_path(p):
        return "docs"
    if p.startswith("tests/"):
        if "provider" in p.lower():
            return "provider_tests"
        return "tests"
    if p.startswith("integrations/remotion/"):
        return "browser_runtime"
    if p.startswith("src/vidcraft/mcp/") or p.startswith("src/vidcraft/app/"):
        return "application_mcp"
    if _PROVIDER_RE.match(p):
        return "providers"
    if _BROWSER_RE.search(p):
        return "browser_runtime"
    if _FFMPEG_RE.search(p):
        return "ffmpeg_render"
    if _RENDER_RE.match(p) or p.startswith("src/vidcraft/media/"):
        return "render_media"
    if p.startswith("src/"):
        return "python_domain"
    if p.startswith("bench/"):
        return "benchmark"
    return "unknown"


def classify_paths(paths: list[str]) -> dict[str, Any]:
    normalized = [p for p in (_norm(x) for x in paths) if p]
    if not normalized:
        return {
            "scope": "full",
            "heavy": True,
            "docs_only": False,
            "categories": ["unknown"],
            "changed_files": 0,
            "reason": "empty_diff",
            "changes": [],
        }
    docs_only = all(is_doc_or_skill_path(p) for p in normalized)
    categories = sorted({classify_path(p) for p in normalized})
    return {
        "scope": "docs_only" if docs_only else "full",
        "heavy": not docs_only,
        "docs_only": docs_only,
        "categories": categories,
        "changed_files": len(normalized),
        "reason": "docs_or_skills_only" if docs_only else "code_or_unknown_change",
        "changes": normalized[:200],
    }


def _git_changed_files(base: str, head: str) -> list[str]:
    proc = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", base, head],
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "git diff failed")[:300])
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def classify_git(base: str, head: str, *, force_heavy: bool = False) -> dict[str, Any]:
    if force_heavy:
        return {
            "scope": "full",
            "heavy": True,
            "docs_only": False,
            "categories": ["manual_dispatch"],
            "changed_files": 0,
            "reason": "workflow_dispatch_forces_full",
            "changes": [],
        }
    b = str(base or "").strip()
    h = str(head or "").strip()
    if not b or not h or set(b) == {"0"}:
        return {
            "scope": "full",
            "heavy": True,
            "docs_only": False,
            "categories": ["unknown"],
            "changed_files": 0,
            "reason": "missing_base_or_head",
            "changes": [],
        }
    try:
        files = _git_changed_files(b, h)
    except Exception as exc:  # noqa: BLE001 — conservative fallback
        return {
            "scope": "full",
            "heavy": True,
            "docs_only": False,
            "categories": ["unknown"],
            "changed_files": 0,
            "reason": f"diff_error: {type(exc).__name__}",
            "changes": [],
        }
    result = classify_paths(files)
    if not files:
        result["reason"] = "empty_diff"
    return result


def _write_github_output(result: dict[str, Any]) -> None:
    target = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not target:
        return
    lines = [
        f"scope={result['scope']}",
        f"heavy={str(bool(result['heavy'])).lower()}",
        f"docs_only={str(bool(result['docs_only'])).lower()}",
        f"categories={','.join(result.get('categories') or [])}",
        f"changed_files={int(result.get('changed_files') or 0)}",
        f"reason={result.get('reason', '')}",
    ]
    with Path(target).open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    parser.add_argument("--force-heavy", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    result = classify_git(args.base, args.head, force_heavy=args.force_heavy)
    _write_github_output(result)
    if args.as_json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"CI scope={result['scope']} heavy={result['heavy']} "
              f"categories={','.join(result['categories'])} "
              f"files={result['changed_files']} reason={result['reason']}")
        if result["heavy"] and result.get("changes"):
            for path in result["changes"][:20]:
                print(f"  {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
