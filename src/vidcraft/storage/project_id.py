"""Central ProjectId validation (P0-05).

A project id is a portable folder name, never a path. It must match a
strict pattern so ``Settings.project_dir`` cannot escape the workspace via
``..``, separators, UNC prefixes, or platform-special names.
"""

from __future__ import annotations

import re

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

_RESERVED = {
    ".", "..", "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def is_valid_project_id(pid: str) -> bool:
    if not isinstance(pid, str) or not pid:
        return False
    if not _PROJECT_ID_RE.match(pid):
        return False
    if pid.lower() in _RESERVED:
        return False
    if pid != pid.strip():
        return False
    return True


def validate_project_id(pid: str) -> str:
    """Return ``pid`` when valid, else raise a POLICY DomainError."""
    if is_valid_project_id(pid):
        return pid
    from vidcraft.domain.errors import err as _err

    raise _err(
        "POLICY",
        f"Invalid project_id {pid!r}: use 1-64 chars [A-Za-z0-9_-], "
        "starting alphanumerically (no paths, no '..', no separators)",
        location={"project_id": pid},
        suggestions=[{"hint": "project_create generates a safe id; pass it back unchanged"}],
    )
