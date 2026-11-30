"""frei0r adapter, capability-gated (Batch D).

The wrapper contract is verified against ffmpeg's vf_frei0r.c: options are
`filter_name` + `filter_params`, where filter_params is a POSITIONAL,
`|`-separated scalar list (bool y/n, double, color r/g/b-or-name,
position x/y, string) matched to the plugin's own parameter order.

Rules: only allow-listed single-double plugins are mapped; every entry
ships experimental until a golden test passes on a linked build, so the
catalog never advertises what this platform cannot render (AGENTS.md §8).
On builds without frei0r every path returns unavailable-with-reason —
never a fake success, never a silent skip.

Deliberately NOT per-project: frei0r loads native .so/.dll plugins
(FREI0R_PATH). Letting a project bundle executables would be arbitrary code
execution through the render queue, banned by AGENTS.md §0 rule 1.
Executable effects stay system-level; per-project customization lives in
LUT assets, caption fonts, and effect params — data, never code.
"""
from __future__ import annotations

import subprocess

from vidcraft.settings import Settings

# Plugin -> ordered [(param_name, lo, hi)]. Single-double plugins only, so
# positional order is unambiguous. Verified names from the frei0r collection;
# each entry still needs a golden render on a linked build to go tested.
ALLOWLIST: dict[str, dict] = {
    "brightness": {"plugin": "brightness", "params": [("Brightness", 0.0, 1.0)],
                   "effect_id": "frei0r.brightness"},
    "contrast": {"plugin": "contrast0r", "params": [("Contrast", 0.0, 2.0)],
                 "effect_id": "frei0r.contrast"},
    "saturation": {"plugin": "saturat0r", "params": [("Saturation", 0.0, 2.0)],
                   "effect_id": "frei0r.saturation"},
}

EFFECT_IDS = tuple(v["effect_id"] for v in ALLOWLIST.values())


def is_available(s: Settings) -> bool:
    """True when this ffmpeg binary links the frei0r wrapper.

    NOTE: `-h filter=X` exits 0 even for unknown filters ("Unknown filter"),
    so availability requires the wrapper's option block (filter_name), not
    a name match on the output.
    """
    try:
        r = subprocess.run([s.ffmpeg_bin, "-hide_banner", "-h", "filter=frei0r"],
                           capture_output=True, text=True, timeout=15, shell=False)
    except Exception:  # noqa: BLE001
        return False
    return r.returncode == 0 and "filter_name" in (r.stdout or "")


def build_args(entry_key: str, values: dict) -> dict:
    """Pure: allow-list entry + typed values -> ffmpeg filter kwargs.

    Raises DomainError for unknown entries, missing params, or out-of-range
    values. Verified against vf_frei0r.c set_params (positional `|` list).
    """
    from vidcraft.domain.errors import err as _err

    entry = ALLOWLIST.get(entry_key)
    if entry is None:
        raise _err("SCHEMA", f"Unknown frei0r entry '{entry_key}'",
                   location={"effect": entry_key},
                   suggestions=[{"entries": sorted(ALLOWLIST)}])
    parts = []
    for name, lo, hi in entry["params"]:
        if name not in values:
            raise _err("SCHEMA", f"frei0r.{entry_key} needs param '{name}'",
                       location={"effect": entry["effect_id"]})
        try:
            v = float(values[name])
        except (TypeError, ValueError):
            raise _err("SCHEMA", f"frei0r param '{name}' must be a number",
                       location={"effect": entry["effect_id"]})
        if not lo <= v <= hi:
            raise _err("SCHEMA", f"frei0r param '{name}'={v} out of range [{lo},{hi}]",
                       location={"effect": entry["effect_id"]})
        parts.append(f"{v:.4f}")
    return {"filter_name": entry["plugin"], "filter_params": "|".join(parts)}
