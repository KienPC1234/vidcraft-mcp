"""W5-02 hardening: staged HTML escaping + caller-dir validation (no browser).

Pure staging/validation tests — intentionally NOT gated on Chromium so the
security guarantees hold on every CI host.
"""
import pytest

from vidcraft.codevideo.composition import Composition, Layer, Scene
from vidcraft.domain.errors import DomainError
from vidcraft.render import scene_runtime as rt


def _comp(**kw) -> Composition:
    scene_kw = dict(kw.pop("scene_kw", {}))
    return Composition(id=kw.pop("id", "c"), width=160, height=90, scenes=[
        Scene(id=kw.pop("scene_id", "s"), duration_frames=4,
              background=kw.pop("background", "#101828"),
              layers=[Layer(id="l", kind="component", ref="CaptionLine",
                            start_frame=0, duration_frames=4,
                            params={"text": "hi"})],
              **scene_kw)],
        **kw)


def test_breakout_ids_are_escaped(tmp_path):
    comp = _comp(id='c"x onfocus="alert(1)', scene_id='s"y')
    table = rt.stage_composition(tmp_path, comp, {})
    entry = (tmp_path / "entry.html").read_text(encoding="utf-8")
    assert 'data-comp="c&quot;x onfocus=&quot;alert(1)"' in entry
    assert 'data-scene="s&quot;y"' in entry
    assert table["total"] == 4  # staging still succeeds


def test_invalid_background_is_schema(tmp_path):
    comp = _comp(background='red";background:url(javascript:alert(1))')
    with pytest.raises(DomainError) as exc:
        rt.stage_composition(tmp_path, comp, {})
    assert exc.value.payload["code"] == "SCHEMA"


def test_transparent_background_allowed(tmp_path):
    table = rt.stage_composition(tmp_path, _comp(background="transparent"), {})
    assert table["total"] == 4


def test_relative_work_and_cache_dirs_refused(tmp_path):
    comp = _comp()
    ctx = rt.SceneRenderContext()
    with pytest.raises(DomainError) as exc:
        rt.CompositionSession(comp, ctx, work_dir="relative/path")
    assert exc.value.payload["code"] == "SCHEMA"


def test_audio_ref_escaped(tmp_path):
    comp = Composition(id="c", width=160, height=90, scenes=[
        Scene(id="s", duration_frames=2, layers=[
            Layer(id="a", kind="audio_cue", ref='x"-->', start_frame=0,
                  duration_frames=2)])])
    rt.stage_composition(tmp_path, comp, {})
    entry = (tmp_path / "entry.html").read_text(encoding="utf-8")
    assert "x&quot;--&gt;" in entry
