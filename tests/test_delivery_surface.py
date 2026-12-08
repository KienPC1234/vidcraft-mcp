"""Delivery surface drift guard: preview/export mirror DeliveryIn.

The two render tools keep flat MCP signatures (client compatibility), but
names, defaults, and construction must come from one model. If someone adds
a delivery knob to one tool and not the other, this fails.
"""
from __future__ import annotations

import inspect

import vidcraft.mcp.server as m


def _flat_params(fn) -> dict:
    sig = inspect.signature(fn)
    out = {}
    for name, p in sig.parameters.items():
        if name in {"project_id", "revision"}:
            continue
        assert p.default is not inspect.Parameter.empty, name
        out[name] = p.default
    return out


def test_shared_delivery_fields():
    fields = m.DeliveryIn.model_fields
    assert len(fields) == 11
    preview = _flat_params(m.render_preview)
    assert set(preview) == set(fields), (
        set(preview) ^ set(fields))
    for name, default in preview.items():
        assert default == fields[name].default, name
    export = _flat_params(m.render_export)
    assert set(export) == set(fields) | {
        "audio_only", "subtitles", "strict", "allow_fallbacks", "commercial", "review_token"}
    for name in fields:
        assert export[name] == fields[name].default, name


def test_construction_goes_through_the_model():
    from vidcraft.render import ffmpeg_backend as _fb

    req = m._delivery_request(m.DeliveryIn(codec="hevc", ten_bit=True,
                                            fps="24", resolution="320x180"))
    assert req.codec == "hevc" and req.ten_bit is True
    plan = _fb.resolve_delivery(req, canvas=(1080, 1080), timebase=(30, 1))
    assert (plan["fps_num"], plan["fps_den"]) == (24, 1)
    assert (plan["width"], plan["height"]) == (320, 180)
    assert plan["pix_fmt"] == "yuv420p10le"
