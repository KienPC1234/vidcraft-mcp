"""EXP-16: advanced image verbs — white_balance / hsl / levels."""
import pytest
from PIL import Image

from vidcraft.domain import image_edits as IE
from vidcraft.render import image_dsp as dsp


def test_validation_ranges():
    stack = IE.validate_image_ops([
        {"op": "white_balance", "params": {"temp": 0.5, "tint": -0.2}},
        {"op": "hsl", "params": {"hue_deg": 30, "saturation": 1.2,
                                 "lightness": 0.1}},
        {"op": "levels", "params": {"black": 0.05, "white": 0.95,
                                    "gamma": 1.2}},
    ])
    assert [s["op"] for s in stack] == ["white_balance", "hsl", "levels"]
    with pytest.raises(Exception):
        IE.validate_image_ops(
            [{"op": "hsl", "params": {"hue_deg": 200, "saturation": 1,
                                      "lightness": 0}}])
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError):
        IE.validate_image_ops(
            [{"op": "levels", "params": {"black": 0.9, "white": 0.1,
                                         "gamma": 1.0}}])
    with pytest.raises(DomainError) as exc:
        IE.validate_image_ops([{"op": "nope", "params": {}}])
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_white_balance_warms_red():
    gray = Image.new("RGB", (8, 8), (128, 128, 128))
    out = dsp.apply_stack(gray, [{"op": "white_balance",
                                  "params": {"temp": 1.0, "tint": 0.0}}])
    r, g, b = out.getpixel((0, 0))
    assert r > 128 > b and g == 128


def test_hsl_desaturate_and_lightness():
    red = Image.new("RGB", (8, 8), (255, 0, 0))
    out = dsp.apply_stack(red, [{"op": "hsl",
                                 "params": {"hue_deg": 0, "saturation": 0.0,
                                            "lightness": 0.0}}])
    r, g, b = out.getpixel((0, 0))
    assert abs(r - g) < 30 and abs(g - b) < 30  # near-gray
    lifted = dsp.apply_stack(Image.new("RGB", (8, 8), (0, 0, 0)),
                             [{"op": "hsl",
                               "params": {"hue_deg": 0, "saturation": 1.0,
                                          "lightness": 0.5}}])
    assert sum(lifted.getpixel((0, 0))) > 200


def test_levels_black_white_gamma():
    mid = Image.new("RGB", (8, 8), (128, 128, 128))
    out = dsp.apply_stack(mid, [{"op": "levels",
                                 "params": {"black": 0.5, "white": 1.0,
                                            "gamma": 1.0}}])
    assert out.getpixel((0, 0))[0] < 10  # 128 maps near black


def test_ffmpeg_graph_carries_new_filters():
    import ffmpeg
    from vidcraft.render import ffmpeg_backend as FB
    src = ffmpeg.input("dummy.mp4")
    v = FB._apply_stack_tone(src, [
        {"op": "white_balance", "params": {"temp": 0.5, "tint": 0.1}},
        {"op": "hsl", "params": {"hue_deg": 15, "saturation": 1.1,
                                 "lightness": 0.0}},
        {"op": "levels", "params": {"black": 0.0, "white": 1.0,
                                    "gamma": 1.0}},
    ], 1280, 720)
    cmd = " ".join(ffmpeg.compile(ffmpeg.output(v, "/tmp/x.mp4")))
    assert "colorbalance" in cmd and "hue" in cmd and "levels" in cmd


def test_executor_adjustment_accepts_new_verbs():
    from vidcraft.domain.models import Timebase
    from vidcraft.render import executor_v2 as ex
    from vidcraft.render import ir_v2
    plan = ir_v2.RenderPlanV2(
        project_revision=1, width=64, height=64,
        timebase=Timebase(fps_num=30, fps_den=1),
        nodes=[ir_v2.IRNodeV2(id="c", kind="color_source",
                              params={"color": "#808080"}),
               ir_v2.IRNodeV2(id="a", kind="adjustment",
                              inputs={"frame": "c"},
                              params={"effects": [
                                  {"op": "white_balance",
                                   "params": {"temp": 0.5, "tint": 0.0}}]})],
        outputs=["a"])
    out = ex.execute_still(plan).image.convert("RGB").getpixel((4, 4))
    assert out[0] > out[2]
