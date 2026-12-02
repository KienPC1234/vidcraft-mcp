"""EXP-17: set_layout op + CPU layout compositors."""
import pytest
from PIL import Image

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Project, Track
from vidcraft.render import layouts as L
from vidcraft.timeline.transaction import apply_ops


def _proj() -> Project:
    p = Project(project_id="prj_layout",
                tracks=[Track(id="V1", type="video"),
                        Track(id="O1", type="overlay")])
    nxt, _ = apply_ops(p, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": "v1",
         "duration_frames": 90},
        {"op": "insert_clip", "track_id": "O1", "asset_id": "o1",
         "duration_frames": 90},
    ])
    return nxt


def _overlay(p: Project):
    return p.tracks[1].clips[0]


def test_set_layout_pip_math_1080p():
    p = _proj()
    nxt, _ = apply_ops(p, [{"op": "set_layout",
                            "clip_id": _overlay(p).id,
                            "preset": "pip_bottom_right"}])
    # Default canvas is 1080x1920 (short_vertical profile).
    assert nxt.tracks[1].clips[0].transform["x"] == 1080 - 520
    assert nxt.tracks[1].clips[0].transform["scale"] == 1.0


def test_set_layout_split_and_center():
    p = _proj()
    ov = _overlay(p).id
    nxt, _ = apply_ops(p, [{"op": "set_layout", "clip_id": ov,
                            "preset": "split_left"}])
    assert nxt.tracks[1].clips[0].transform["x"] == 0
    nxt2, _ = apply_ops(p, [{"op": "set_layout", "clip_id": ov,
                             "preset": "split_right"}])
    assert nxt2.tracks[1].clips[0].transform["x"] == 540
    nxt3, _ = apply_ops(p, [{"op": "set_layout", "clip_id": ov,
                             "preset": "center"}])
    assert nxt3.tracks[1].clips[0].transform["x"] == 300.0


def test_set_layout_rejects_video_track_and_bad_preset():
    p = _proj()
    with pytest.raises(DomainError) as exc:
        apply_ops(p, [{"op": "set_layout",
                       "clip_id": p.tracks[0].clips[0].id,
                       "preset": "center"}])
    assert exc.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError):
        apply_ops(p, [{"op": "set_layout", "clip_id": _overlay(p).id,
                       "preset": "imax"}])


def test_failed_patch_leaves_project_unchanged():
    p = _proj()
    before = p.model_dump_json()
    with pytest.raises(DomainError):
        apply_ops(p, [
            {"op": "set_layout", "clip_id": _overlay(p).id,
             "preset": "pip_top_left"},
            {"op": "set_layout", "clip_id": _overlay(p).id,
             "preset": "nope"},
        ])
    assert p.model_dump_json() == before  # atomic: clone failed, source kept


def test_layout_values_flow_into_v1_overlay_math():
    from vidcraft.render import ffmpeg_backend as FB
    x, y = FB._overlay_xy({}, 0.0, 3.0, 30.0,
                          {"x": 560, "y": 1610, "scale": 1.0})
    assert (x, y) == ("560", "1610")
    w = FB._overlay_width({}, 0.0, 3.0, 30.0, base_scale=0.5)
    assert w == "480*0.500"


def test_cpu_grid_layouts_geometry():
    red = Image.new("RGBA", (640, 360), (255, 0, 0, 255))
    blue = Image.new("RGBA", (640, 360), (0, 0, 255, 255))
    grid = L.compose_layout(
        [red, blue],
        L.LayoutSpec(grid=L.GridSpec(kind="split_2h", width=1280, height=720)))
    assert grid.size == (1280, 720)
    assert grid.convert("RGB").getpixel((10, 360)) == (255, 0, 0)
    assert grid.convert("RGB").getpixel((1270, 360)) == (0, 0, 255)
    quad = L.compose_layout(
        [red, blue, red, blue],
        L.LayoutSpec(grid=L.GridSpec(kind="grid_2x2", width=640, height=360)))
    assert quad.convert("RGB").getpixel((10, 10)) == (255, 0, 0)
    assert quad.convert("RGB").getpixel((630, 350)) == (0, 0, 255)
    pip = L.pip_over(red, blue)
    assert pip.size == red.size
    # Inset 160x90 at (440, 230): inside is blue, margin stays red.
    assert pip.convert("RGB").getpixel((590, 310)) == (0, 0, 255)
    assert pip.convert("RGB").getpixel((630, 350)) == (255, 0, 0)


def test_layout_frame_count_mismatch_is_schema():
    from vidcraft.render import layouts as L2
    with pytest.raises(DomainError) as exc:
        L2.compose_layout([Image.new("RGBA", (8, 8))],
                          L2.LayoutSpec(grid=L2.GridSpec(kind="split_2h")))
    assert exc.value.payload["code"] == "SCHEMA"
