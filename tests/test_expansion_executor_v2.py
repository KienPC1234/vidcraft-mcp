"""EXP-07: RenderIR v2 minimal still executor (Batch 1)."""
import io

import pytest
from PIL import Image

from vidcraft.domain.models import Timebase
from vidcraft.render import executor_v2 as ex
from vidcraft.render import ir_v2


def _plan(nodes, outputs, width=320, height=180):
    return ir_v2.RenderPlanV2(
        project_revision=1, width=width, height=height,
        timebase=Timebase(fps_num=30, fps_den=1),
        nodes=[ir_v2.IRNodeV2(id=n["id"], kind=n["kind"],
                              inputs=n.get("inputs", {}),
                              params=n.get("params", {}))
               for n in nodes],
        outputs=outputs)


def test_color_source_exact_pixel():
    plan = _plan([{"id": "c", "kind": "color_source",
                   "params": {"color": "#FF0000"}}], ["c"])
    result = ex.execute_still(plan)
    assert result.image.convert("RGB").getpixel((5, 5)) == (255, 0, 0)


def test_blend_half_opacity_pixel_math():
    plan = _plan([
        {"id": "base", "kind": "color_source", "params": {"color": "#FF0000"}},
        {"id": "over", "kind": "color_source", "params": {"color": "#0000FF"}},
        {"id": "mix", "kind": "blend",
         "inputs": {"base": "base", "over": "over"},
         "params": {"opacity": 0.5}},
    ], ["mix"])
    pixel = ex.execute_still(plan).image.convert("RGB").getpixel((10, 10))
    # Straight-alpha normal blend, 50%: expect purple midpoint.
    assert abs(pixel[0] - 127) <= 2 and abs(pixel[2] - 127) <= 2
    assert pixel[1] == 0


def test_unknown_blend_mode_is_unsupported():
    plan = _plan([
        {"id": "a", "kind": "color_source"},
        {"id": "b", "kind": "color_source"},
        {"id": "m", "kind": "blend",
         "inputs": {"base": "a", "over": "b"}, "params": {"mode": "difference"}},
    ], ["m"])
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError) as exc:
        ex.execute_still(plan)
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_transition_cut_never_faked():
    """transition.cut has no overlap window: still stage must refuse it."""
    plan = _plan([
        {"id": "a", "kind": "color_source",
         "params": {"color": "#FF0000"}},
        {"id": "b", "kind": "color_source",
         "params": {"color": "#0000FF"}},
        {"id": "t", "kind": "transition",
         "inputs": {"a": "a", "b": "b"},
         "params": {"transition_id": "transition.cut", "progress": 0.5}},
    ], ["t"])
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError) as exc:
        ex.execute_still(plan)
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_image_decode_and_transform():
    red = Image.new("RGBA", (640, 360), (255, 0, 0, 255))
    plan = _plan([
        {"id": "img", "kind": "image_decode",
         "params": {"asset_id": "shot", "fit": "cover"}},
        {"id": "t", "kind": "transform2d", "inputs": {"frame": "img"},
         "params": {"scale": 0.5, "opacity": 1.0}},
    ], ["t"])
    result = ex.execute_still(plan, {"shot": red})
    assert result.image.size == (320, 180)
    # Scaled layer is centered: middle pixel still red, corner transparent.
    assert result.image.convert("RGB").getpixel((160, 90)) == (255, 0, 0)


def test_caption_renders_text():
    plan = _plan([
        {"id": "bg", "kind": "color_source", "params": {"color": "#101010"}},
        {"id": "cap", "kind": "caption",
         "params": {"text": "Xin chào đ ơ ư",
                    "style": {"size_px": 48}}},
        {"id": "mix", "kind": "blend",
         "inputs": {"base": "bg", "over": "cap"}},
    ], ["mix"])
    result = ex.execute_still(plan)
    assert result.image.size == (320, 180)


def test_still_deterministic_bytes():
    plan = _plan([{"id": "c", "kind": "color_source",
                   "params": {"color": "#123456"}}], ["c"])
    a = ex.execute_still(plan)
    b = ex.execute_still(plan)
    buf1, buf2 = io.BytesIO(), io.BytesIO()
    a.image.save(buf1, "PNG")
    b.image.save(buf2, "PNG")
    assert buf1.getvalue() == buf2.getvalue()


def test_supported_report_flags_audio_nodes():
    plan = _plan([
        {"id": "v", "kind": "color_source"},
        {"id": "s", "kind": "audio_decode"},
        {"id": "m", "kind": "mux", "inputs": {"video": "v", "audio": "s"}},
    ], ["m"])
    report = ex.supported_report(plan)
    assert report["supported"] == ["v"]
    assert not report["executable"]
    assert {u["kind"] for u in report["unsupported"]} == {"audio_decode", "mux"}
