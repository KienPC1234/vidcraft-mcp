"""Registry honesty: tested effects listed, experimental blocked (master §35)."""
from vidcraft.effects.registry import catalog_list, inspect_effect, require_tested
import pytest


def test_core_catalog_only_lists_rendered_effects():
    """Catalog advertises exactly what the backend renders (AGENTS.md honesty rule)."""
    ids = {d.id for d in catalog_list()}
    assert "transition.cut" in ids
    assert "transform.fill" in ids
    assert "transform.fit" in ids
    assert "look.brightness_contrast" in ids
    assert "look.saturation" in ids
    # cut-fallback transitions and unimplemented filters stay hidden
    assert "transition.crossfade" not in ids
    assert "transform.ken_burns" not in ids


def test_experimental_blocked():
    with pytest.raises(Exception):
        require_tested("transform.ken_burns")  # zoompan not implemented yet
    with pytest.raises(Exception):
        require_tested("transition.crossfade")  # cut-fallback only, lands in M4


def test_newly_tested_effects():
    require_tested("look.lut")  # user .cube via lut3d, path validated
    require_tested("look.monochrome")


def test_unknown_effect():
    with pytest.raises(Exception):
        inspect_effect("nope.fake")
