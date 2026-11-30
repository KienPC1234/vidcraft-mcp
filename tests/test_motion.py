"""Motion expression builder + ASS tags: pure, deterministic, no ffmpeg."""
from vidcraft.render import motion as M
from vidcraft.render.subtitle_ass import _motion_tags


def test_build_expr_linear_hold_smooth():
    assert M.build_expr([{"t": 1.0, "value": 5.0, "interp": "linear"}]) == "(5.0)"
    e = M.build_expr([{"t": 0.0, "value": 0.0, "interp": "linear"},
                      {"t": 2.0, "value": 10.0, "interp": "linear"}], var="t")
    assert "if(lt(t,2.0)" in e and e.startswith("if(lt(t,0.0)")
    e2 = M.build_expr([{"t": 0.0, "value": 0.0, "interp": "smooth"},
                       {"t": 1.0, "value": 1.0, "interp": "smooth"}], var="t")
    assert "3-2*" in e2  # smoothstep factor
    e3 = M.build_expr([{"t": 0.0, "value": 3.0, "interp": "hold"},
                       {"t": 1.0, "value": 9.0, "interp": "hold"}], var="t")
    assert "(3.0)" in e3 and "(9.0)" in e3


def test_normalize_and_zoompan_params():
    from vidcraft.render.motion import normalize_keys, zoompan_params

    ks = normalize_keys([{"frame": 60, "value": 1.5, "interp": "linear"},
                         {"frame": 0, "value": 1.0, "interp": "linear"}], fps=30.0,
                        start_frame=30)
    assert [k["t"] for k in ks] == [1.0, 3.0]
    assert zoompan_params(ks, 60) == (1.0, 1.5)


def test_fade_hint_from_opacity():
    keys = [{"t": 0.0, "value": 0.0}, {"t": 1.0, "value": 1.0},
            {"t": 3.0, "value": 1.0}, {"t": 4.0, "value": 0.0}]
    assert M.fade_hint(keys) == (1.0, 3.0)
    assert M.fade_hint([{"t": 0.0, "value": 1.0}]) == (None, None)


def test_ass_move_and_fad():
    motion = {"x": [{"frame": 0, "value": 100.0}, {"frame": 60, "value": 500.0}],
              "y": [{"frame": 0, "value": 900.0}, {"frame": 60, "value": 900.0}],
              "opacity": [{"frame": 0, "value": 0.0}, {"frame": 15, "value": 1.0},
                          {"frame": 45, "value": 1.0}, {"frame": 60, "value": 0.0}]}
    tags = _motion_tags(motion, 60, 30.0)
    assert "\\move(100,900,500,900,0,2000)" in tags
    assert "\\fad(500,500)" in tags
    assert _motion_tags({}, 60, 30.0) == ""


def test_ass_scale_ramp():
    # Batch K: scale on text renders as a \t size ramp (was a silent no-op).
    motion = {"scale": [{"frame": 0, "value": 1.0}, {"frame": 60, "value": 1.5}]}
    tags = _motion_tags(motion, 60, 30.0)
    assert "\\t(0,2000,\\fs108)" in tags  # 72 * 1.5
    assert _motion_tags(motion, 60, 30.0, 52).endswith("\\fs78)}")
    flat = {"scale": [{"frame": 0, "value": 1.0}, {"frame": 60, "value": 1.0}]}
    assert _motion_tags(flat, 60, 30.0) == ""  # no change, no tag
