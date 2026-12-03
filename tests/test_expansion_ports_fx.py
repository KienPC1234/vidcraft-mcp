"""EXP-08/12/13/14/15: parity slice — ports, compositing, code fx, executor."""
import pytest
from PIL import Image

from vidcraft.domain.models import Timebase
from vidcraft.render import code_effects as fx
from vidcraft.render import compositing as comp
from vidcraft.render import executor_v2 as ex
from vidcraft.render import frame_ports as fp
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


def _spec(**kw):
    base = dict(width=320, height=180, frame_index=0, duration_frames=10)
    base.update(kw)
    return fp.VideoFrameSpec(**base)


# ------------------------------------------------------------- frame ports


def test_frame_spec_rejects_alpha_mismatch():
    with pytest.raises(Exception):
        _spec(alpha="straight", pix_fmt="rgb8")
    with pytest.raises(Exception):
        _spec(alpha="opaque", pix_fmt="rgba8")
    assert _spec(alpha="straight", pix_fmt="rgba8").pix_fmt == "rgba8"


def test_transition_window_rejects_mismatch():
    a = _spec()
    b = _spec(width=640)
    with pytest.raises(Exception):
        fp.TransitionWindow(a=a, b=b, duration_frames=5, progress=0.5)
    ok = fp.TransitionWindow(a=a, b=_spec(), duration_frames=5, progress=0.5)
    assert ok.progress == 0.5
    with pytest.raises(Exception):
        fp.TransitionWindow(a=a, b=_spec(), duration_frames=99, progress=0.5)


def test_check_frame_against_refuses_silent_retime():
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError):
        fp.check_frame_against((640, 360), _spec(width=320, height=180))
    fp.check_frame_against((320, 180), _spec())


# ------------------------------------------------------------ compositing


def test_blend_modes_pixel_math():
    base = Image.new("RGBA", (4, 4), (200, 100, 50, 255))
    over = Image.new("RGBA", (4, 4), (100, 200, 250, 255))
    px = comp.blend(base, over, "normal").convert("RGB").getpixel((0, 0))
    assert px == (100, 200, 250)
    m = comp.blend(base, over, "multiply").convert("RGB").getpixel((0, 0))
    assert m == (int(200 * 100 / 255), int(100 * 200 / 255),
                int(50 * 250 / 255))
    s = comp.blend(base, over, "screen").convert("RGB").getpixel((0, 0))
    assert s[0] == 255 - int((255 - 200) * (255 - 100) / 255)
    with pytest.raises(ValueError):
        comp.blend(base, over, "difference")  # type: ignore[arg-type]


def test_premultiplied_roundtrip():
    img = Image.new("RGBA", (4, 4), (200, 100, 50, 128))
    back = comp.from_premultiplied(comp.to_premultiplied(img))
    px = back.convert("RGB").getpixel((0, 0))
    assert abs(px[0] - 200) <= 2 and abs(px[2] - 50) <= 2


def test_matte_application():
    img = Image.new("RGBA", (8, 4), (255, 255, 255, 255))
    matte = Image.new("L", (8, 4), 0)
    matte.paste(Image.new("L", (4, 4), 255), (0, 0))
    out = comp.apply_matte(img, matte)
    assert out.getchannel("A").getpixel((1, 1)) == 255
    assert out.getchannel("A").getpixel((6, 1)) == 0


# ------------------------------------------------------------ code effects


def test_effect_registry_pixel_behavior():
    red = Image.new("RGBA", (64, 64), (255, 0, 0, 255))
    pix = fx.apply_effect("fx.pixelate", red, {"block_px": 32})
    assert pix.size == (64, 64)
    # Half-red / half-black: R offset moves the edge (offset wraps per axis,
    # so the edge column is the observable signal, not a solid field).
    halves = Image.new("RGBA", (64, 64), (0, 0, 0, 255))
    halves.paste(Image.new("RGBA", (32, 64), (255, 0, 0, 255)), (0, 0))
    shifted = fx.apply_effect("fx.rgb_shift", halves, {"dx_px": 4})
    # Cyclic offset: R bled 4px into the black half, left edge wrapped black.
    assert shifted.getpixel((33, 32))[0] == 255
    assert shifted.getpixel((0, 32))[0] == 0
    assert shifted.getpixel((0, 32))[2] == 0  # no B anywhere (was black)
    poster = fx.apply_effect("fx.posterize", red, {"bits": 1})
    assert poster.size == (64, 64)


def test_unknown_effect_is_unsupported():
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError) as exc:
        fx.apply_effect("fx.hollywood", Image.new("RGBA", (8, 8)))
    assert exc.value.payload["code"] == "UNSUPPORTED"
    with pytest.raises(DomainError) as exc:
        fx.apply_effect("fx.pixelate", Image.new("RGBA", (8, 8)),
                        {"block_px": 9999})
    assert exc.value.payload["code"] == "SCHEMA"


def test_transition_endpoints_and_midpoint():
    a = Image.new("RGBA", (32, 16), (255, 0, 0, 255))
    b = Image.new("RGBA", (32, 16), (0, 0, 255, 255))
    assert fx.apply_transition("tx.crossfade", a, b, 0.0).getpixel((5, 5))[:3] \
        == (255, 0, 0)
    assert fx.apply_transition("tx.crossfade", a, b, 1.0).getpixel((5, 5))[:3] \
        == (0, 0, 255)
    mid = fx.apply_transition("tx.crossfade", a, b, 0.5).getpixel((5, 5))
    assert abs(mid[0] - 127) <= 2 and abs(mid[2] - 127) <= 2
    wipe0 = fx.apply_transition("tx.wipe", a, b, 0.0, {"direction": "left"})
    assert wipe0.getpixel((2, 2))[:3] == (255, 0, 0)
    assert wipe0.getpixel((30, 14))[:3] == (255, 0, 0)  # all A at 0
    wipe1 = fx.apply_transition("tx.wipe", a, b, 1.0, {"direction": "left"})
    assert wipe1.getpixel((2, 2))[:3] == (0, 0, 255)
    assert wipe1.getpixel((30, 14))[:3] == (0, 0, 255)  # all B at 1
    dip = fx.apply_transition("tx.dip_black", a, b, 0.5)
    assert sum(dip.getpixel((5, 5))[:3]) < 200


def test_transition_rejects_bad_progress_and_size():
    from vidcraft.domain.errors import DomainError
    a = Image.new("RGBA", (32, 16), (255, 0, 0, 255))
    with pytest.raises(DomainError):
        fx.apply_transition("tx.crossfade", a, a, 1.5)
    with pytest.raises(DomainError):
        fx.apply_transition("tx.crossfade", a,
                            Image.new("RGBA", (8, 8)), 0.5)


# ------------------------------------------------- executor parity slice


def test_executor_color_correct_and_adjustment():
    plan = _plan([
        {"id": "c", "kind": "color_source", "params": {"color": "#808080"}},
        {"id": "g", "kind": "color_correct", "inputs": {"frame": "c"},
         "params": {"brightness": 0.5}},
        {"id": "a", "kind": "adjustment", "inputs": {"frame": "g"},
         "params": {"effects": [{"op": "contrast",
                                 "params": {"value": 1.2}}]}},
    ], ["a"])
    out = ex.execute_still(plan).image.convert("RGB").getpixel((10, 10))
    assert out[0] > 128


def test_executor_effect_and_transition_nodes():
    plan = _plan([
        {"id": "r", "kind": "color_source", "params": {"color": "#FF0000"}},
        {"id": "e", "kind": "effect", "inputs": {"frame": "r"},
         "params": {"effect_id": "fx.posterize", "bits": 2}},
        {"id": "b", "kind": "color_source", "params": {"color": "#0000FF"}},
        {"id": "t", "kind": "transition", "inputs": {"a": "e", "b": "b"},
         "params": {"transition_id": "transition.crossfade",
                    "progress": 0.25}},
    ], ["t"])
    px = ex.execute_still(plan).image.convert("RGB").getpixel((10, 10))
    assert px[0] > px[2]


def test_executor_effect_without_fxid_is_unsupported():
    from vidcraft.domain.errors import DomainError
    plan = _plan([
        {"id": "c", "kind": "color_source"},
        {"id": "e", "kind": "effect", "inputs": {"frame": "c"},
         "params": {"effects": [{"id": "look.cinematic"}]}},
    ], ["e"])
    with pytest.raises(DomainError) as exc:
        ex.execute_still(plan)
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_executor_screen_blend_mode():
    plan = _plan([
        {"id": "a", "kind": "color_source", "params": {"color": "#C86432"}},
        {"id": "b", "kind": "color_source", "params": {"color": "#6496FA"}},
        {"id": "m", "kind": "blend", "inputs": {"base": "a", "over": "b"},
         "params": {"mode": "screen"}},
    ], ["m"])
    assert ex.execute_still(plan).image.convert("RGB").getpixel((4, 4))[0] \
        == 255 - int((255 - 200) * (255 - 100) / 255)
