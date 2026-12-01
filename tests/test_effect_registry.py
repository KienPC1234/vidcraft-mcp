"""Registry honesty: tested effects listed, phantom/experimental blocked (§35)."""
import pytest

from vidcraft.effects.registry import catalog_list, inspect_effect, load_catalog, require_tested

# Capability lives in a typed op, not in a set_effect id (AGENTS.md §0.8).
RETIRED_PHANTOMS = {
    "transform.ken_burns": "motion_add scale keyframes",
    "transform.crop_pan": "motion_add x/y keyframes",
    "time.constant_speed": "set_speed",
    "text.static_title": "add_text",
    "text.lower_third": "add_text",
}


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
                "time.freeze", "time.reverse", "key.chroma",
                "stabilize.deshake"):
        assert eid in ids, eid
    # experimental stays hidden
    assert "frei0r.brightness" not in ids


def test_phantom_ids_are_not_advertised():
    """Effect ids that render as silent no-ops never reach effect_catalog."""
    catalog = load_catalog()
    for eid, replacement in RETIRED_PHANTOMS.items():
        assert eid not in catalog, f"{eid} is a phantom; use {replacement}"


def test_experimental_blocked():
    with pytest.raises(Exception):
        require_tested("frei0r.brightness")  # needs an ffmpeg built with frei0r


def test_newly_tested_effects():
    require_tested("transition.crossfade")
    require_tested("transition.wipe_left")
    require_tested("time.freeze")
    require_tested("time.reverse")
    require_tested("key.chroma")
    require_tested("look.lut")  # user .cube file, validated
    require_tested("look.monochrome")
    require_tested("stabilize.deshake")


def test_unknown_effect():
    with pytest.raises(Exception):
        inspect_effect("nope.fake")
