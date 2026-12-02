"""EXP-09/10/11: VCM composition system + motion component library."""
import pytest

from vidcraft.codevideo import components as C
from vidcraft.codevideo import composition as K


def _scene(sid, dur, layers=()):
    return K.Scene(id=sid, duration_frames=dur, layers=list(layers))


def _layer(lid, kind, ref, start=0, dur=10, params=None):
    return K.Layer(id=lid, kind=kind, ref=ref, start_frame=start,
                   duration_frames=dur, params=params or {})


def test_total_and_windows_two_scenes():
    comp = K.Composition(id="edu01", scenes=[
        _scene("intro", 90, [_layer("t", "component", "TitleCard", dur=90)]),
        _scene("main", 180, [_layer("v", "media", "asset:1", dur=180)]),
    ])
    assert comp.total_frames() == 270
    wins = comp.scene_windows()
    assert [(w.scene_id, w.start_frame, w.duration_frames) for w in wins] \
        == [("intro", 0, 90), ("main", 90, 180)]


def test_flatten_layer_windows_sorted():
    comp = K.Composition(id="c", scenes=[
        _scene("s", 100, [_layer("b", "media", "a2", start=10, dur=50),
                          _layer("a", "component", "TitleCard", dur=100)]),
    ])
    flat = K.flatten(comp)
    assert [(w.layer_id, w.start_frame) for w in flat] \
        == [("a", 0), ("b", 10)]


def test_nested_precomp_time_mapped():
    inner = K.Composition(id="inner", scenes=[
        _scene("i1", 30, [_layer("x", "media", "a9", dur=30)])])
    outer = K.Composition(id="outer", scenes=[
        _scene("s", 60, [_layer("p", "precomp", "inner", start=10, dur=30),
                         _layer("t", "component", "TitleCard", dur=60)])])
    flat = K.flatten(outer, {"inner": inner})
    nested = [w for w in flat if w.layer_id.startswith("p/")]
    assert len(nested) == 1
    assert nested[0].start_frame == 10  # scene cursor 0 + layer 10 + local 0
    assert nested[0].duration_frames == 30


def test_precomp_duration_mismatch_rejected():
    inner = K.Composition(id="inner", scenes=[_scene("i", 30)])
    outer = K.Composition(id="outer", scenes=[
        _scene("s", 100, [_layer("p", "precomp", "inner", dur=40)])])
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError):
        K.flatten(outer, {"inner": inner})


def test_cycle_rejected():
    a = K.Composition(id="a", scenes=[
        _scene("s", 10, [_layer("p", "precomp", "b", dur=10)])])
    b = K.Composition(id="b", scenes=[
        _scene("s", 10, [_layer("p", "precomp", "a", dur=10)])])
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError) as exc:
        K.flatten(a, {"a": a, "b": b})
    assert exc.value.payload["code"] == "SCHEMA"


def test_stateful_rejected_as_unsupported():
    comp = K.Composition(id="s", scenes=[_scene("x", 10)], stateful=True)
    from vidcraft.domain.errors import DomainError
    with pytest.raises(DomainError) as exc:
        K.flatten(comp)
    assert exc.value.payload["code"] == "UNSUPPORTED"


def test_layer_must_fit_scene():
    with pytest.raises(Exception):
        _scene("s", 10, [_layer("l", "media", "a", start=5, dur=10)])


# ------------------------------------------------------------ components


def test_components_deterministic_and_escaped():
    first = C.render_component("TitleCard", {"headline": "Xin chào <b>đây</b>"})
    second = C.render_component("TitleCard", {"headline": "Xin chào <b>đây</b>"})
    assert first == second
    assert "<b>" not in first and "&lt;b&gt;" in first
    assert "</script" not in C.render_component(
        "LowerThird", {"name": "A</script><script>", "role": "Host"})


def test_all_components_render():
    cases = {
        "TitleCard": {"headline": "Hi", "subline": "Sub"},
        "LowerThird": {"name": "An", "role": "Host"},
        "StatCard": {"value": "98%", "label": "Retention"},
        "ProgressBar": {"progress": 0.42},
        "ShapeBackground": {"shape": "bands"},
        "CaptionLine": {"text": "Xin chào đ ơ ư"},
    }
    for name, params in cases.items():
        tsx = C.render_component(name, params)
        assert "style=" in tsx and len(tsx) > 40
    with pytest.raises(ValueError):
        C.render_component("Nope", {})
    with pytest.raises(Exception):
        C.render_component("ProgressBar", {"progress": 9.9})
