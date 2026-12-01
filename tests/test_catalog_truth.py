"""Catalog truth: status:tested must map to a real render path.

AGENTS.md §0.8 (effect honesty): effect_catalog advertises only effects the
backend actually renders. This guard pins the registry to the renderer so an
entry cannot drift into a silent no-op again. Each effect family has its own
render path, so each is checked against the code that applies it:

- transitions -> NATIVE_XFADE (or the filterless transition.cut)
- clip effects -> _apply_clip_effect appends at least one filter
- segment effects -> render_project consults the id (freeze/reverse)
- transform modes -> _picture renders mode=fit/fill
"""
from __future__ import annotations

import inspect
from typing import Any

from vidcraft.effects.registry import catalog_list
from vidcraft.render import ffmpeg_backend
from vidcraft.render.transitions import NATIVE_XFADE, natives


class _RecordingStream:
    """Minimal ffmpeg-python stream: records filter names and returns itself."""

    def __init__(self) -> None:
        self.filters: list[str] = []

    def filter(self, name: str, *args: Any, **kwargs: Any) -> "_RecordingStream":
        self.filters.append(name)
        return self


def _tested_ids() -> list[str]:
    return sorted(d.id for d in catalog_list(tested_only=True))


# Segment-level ids are consulted by render_project, not _apply_clip_effect.
_SEGMENT_EFFECTS: dict[str, tuple[str, str]] = {
    "time.freeze": ('if "time.freeze" in eids', "loop"),
    "time.reverse": ('if "time.reverse" in eids', "reverse"),
}

# Framing semantics come from transform.mode (set_transform), rendered by
# _picture; the effect id suffix is the mode value.
_TRANSFORM_MODE_EFFECTS = {"transform.fit": "fit", "transform.fill": "fill"}


def test_transition_effects_have_a_native_path_or_are_cut():
    assert "transition.cut" in natives()
    for eid in _tested_ids():
        if not eid.startswith("transition."):
            continue
        if eid == "transition.cut":
            continue  # cut = no filter, the backend keeps the hard cut
        assert eid in NATIVE_XFADE, f"{eid} is tested but has no xfade handler"


def test_clip_effects_emit_a_filter():
    exempt = (set(NATIVE_XFADE) | {"transition.cut"}
              | set(_SEGMENT_EFFECTS) | set(_TRANSFORM_MODE_EFFECTS))
    for eid in _tested_ids():
        if eid in exempt:
            continue
        stream = _RecordingStream()
        ffmpeg_backend._apply_clip_effect(stream, {"id": eid, "params": {}})
        assert stream.filters, (
            f"{eid} is status:tested but _apply_clip_effect is a silent no-op")


def test_segment_effects_are_consulted_by_render_project():
    src = inspect.getsource(ffmpeg_backend.render_project)
    for eid, (marker, filter_name) in _SEGMENT_EFFECTS.items():
        assert eid in _tested_ids(), eid
        assert marker in src, f"{eid} is tested but render_project never checks it"
        assert f'filter("{filter_name}"' in src, (
            f"{eid} handler lost its {filter_name} filter")


def test_transform_mode_effects_render_their_mode():
    expected = {"transform.fit": "pad", "transform.fill": "crop"}
    for eid, mode in _TRANSFORM_MODE_EFFECTS.items():
        assert eid in _tested_ids(), eid
        stream = _RecordingStream()
        ffmpeg_backend._picture(stream, 1080, 1920, "30/1", [],
                                {"mode": mode}, [], 1920, 1080, seg_fps=30.0)
        assert expected[eid] in stream.filters, (
            f"{eid} is tested but _picture does not render mode={mode}")
