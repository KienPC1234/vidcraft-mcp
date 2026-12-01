"""Packaged default resources (formats + effects).

These YAML files are bundled inside the wheel so an installed copy works
from any CWD. User override packs live in the config directory and are
layered on top by callers — this package only exposes the built-in defaults.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path


def packaged_yaml(name: str) -> Path | None:
    """Return the packaged ``resources/<name>`` path when available."""
    try:
        ref = resources.files(__package__).joinpath(name)
        if ref.is_file():
            # Unpacked installs (pip wheels, editable): materialise to a
            # real path. The context manager is only a temp copy for
            # zip-backed imports; for regular installs it yields the file
            # itself, which stays valid after the block exits.
            with resources.as_file(ref) as p:
                candidate = Path(p)
                if candidate.exists():
                    return candidate
    except Exception:  # noqa: BLE001
        pass
    # Fallback: source-tree layout (editable installs / repo checkout).
    here = Path(__file__).resolve()
    for parent in (here.parent, *here.parents):
        cand = parent / "presets" / name if parent.name != "resources" else None
        if cand is not None and cand.exists():
            return cand
    repo_root = here.parents[3] if len(here.parents) >= 4 else here.parent
    cand = repo_root / "presets" / name
    if cand.exists():
        return cand
    cwd = Path.cwd() / "presets" / name
    return cwd if cwd.exists() else None
