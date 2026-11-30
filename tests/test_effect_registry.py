"""Registry honesty: tested effects listed, experimental blocked (master §35)."""
from vidcraft.effects.registry import catalog_list, inspect_effect, require_tested
import pytest


def test_core_catalog_only_lists_rendered_effects():
    """Catalog advertises exactly what the backend renders (AGENTS.md honesty rule)."""
    ids = {d.id for d in catalog_list()}
    for eid in ("transition.cut", "transition.crossfade", "transition.dip_to_black",
                "transition.wipe_left", "transition.wipe_right",
                "transition.wipe_up", "transition.wipe_down",
                "transition.slide_left", "transition.slide_right",
                "transform.fill", "transform.fit",
                "look.brightness_contrast", "look.saturation",
                "look.lut", "look.monochrome",
                "time.freeze", "time.reverse", "key.chroma"):
        assert eid in ids, eid
    # experimental / unimplemented stays hidden
    assert "transform.ken_burns" not in ids
    assert "time.constant_speed" not in ids


def test_experimental_blocked():
    with pytest.raises(Exception):
        require_tested("transform.ken_burns")  # zoompan not implemented
    with pytest.raises(Exception):
        require_tested("time.constant_speed")  # atempo graph not wired yet


def test_newly_tested_effects():
    require_tested("transition.crossfade")
    require_tested("transition.wipe_left")
    require_tested("time.freeze")
    require_tested("time.reverse")
    require_tested("key.chroma")
    require_tested("look.lut")  # user .cube file, validated
    require_tested("look.monochrome")


def test_unknown_effect():
    with pytest.raises(Exception):
        inspect_effect("nope.fake")
