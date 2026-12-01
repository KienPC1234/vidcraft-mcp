"""Schema 3.0 -> 3.1 migration: old timelines load, save as 3.1, no data loss."""
import copy

import pytest
from pydantic import ValidationError

from vidcraft.domain.models import SCHEMA_VERSION, Clip, Project, Track, VcmRef


def _v30() -> dict:
    return {
        "schema_version": "3.0",
        "project_id": "prj_legacy",
        "revision": 7,
        "profile_id": "short_vertical",
        "timebase": {"fps_num": 30000, "fps_den": 1001},
        "canvas": {"width": 1080, "height": 1920},
        "tracks": [
            {
                "id": "V1",
                "type": "video",
                "clips": [
                    {
                        "id": "c1",
                        "asset_id": "asset_a",
                        "track_id": "V1",
                        "src_in": 0,
                        "src_out": 150,
                        "start_frame": 0,
                        "duration_frames": 150,
                        "effects": [{"id": "look.warm_vlog", "params": {"strength": 0.4}}],
                        "transform": {"mode": "fill"},
                    },
                    {
                        "id": "c2",
                        "asset_id": "",
                        "sequence_id": "nested_project",
                        "track_id": "V1",
                        "src_in": 10,
                        "src_out": 70,
                        "start_frame": 150,
                        "duration_frames": 60,
                    },
                ],
            },
            {
                "id": "A1",
                "type": "audio",
                "clips": [
                    {
                        "id": "m1",
                        "asset_id": "asset_music",
                        "track_id": "A1",
                        "src_in": 0,
                        "src_out": 90,
                        "start_frame": 0,
                        "duration_frames": 90,
                        "gain_db": -6.0,
                    }
                ],
            },
            {
                "id": "T1",
                "type": "text",
                "clips": [
                    {
                        "id": "t1",
                        "asset_id": "",
                        "track_id": "T1",
                        "start_frame": 0,
                        "duration_frames": 60,
                        "text": "Xin chào",
                    }
                ],
            },
        ],
        "transitions": [],
        "markers": [{"frame": 42, "label": "hook", "color": "blue"}],
        "multicam_groups": [],
        "policy_id": "personal_noncommercial",
        "audio_duck": {},
        "audio_loudness": {},
    }


def test_v30_loads_and_migrates_version():
    p = Project.model_validate(_v30())
    assert p.project_id == "prj_legacy" and p.revision == 7
    # every legacy clip gets vcm=None (field default), nothing else changes
    assert all(c.vcm is None for t in p.tracks for c in t.clips)
    assert p.track("V1").clips[1].sequence_id == "nested_project"
    # model_dump is the 3.1 payload the store writes back
    assert p.model_dump()["schema_version"] == "3.1"
    assert SCHEMA_VERSION == "3.1"


def test_new_project_defaults_to_31():
    p = Project(project_id="fresh")
    assert p.schema_version == "3.1"
    assert p.model_dump()["schema_version"] == "3.1"


def _is_subset(old, new) -> bool:
    """Every value in `old` survives unchanged in `new` (new keys allowed)."""
    if isinstance(old, dict):
        return isinstance(new, dict) and all(
            k in new and _is_subset(v, new[k]) for k, v in old.items())
    if isinstance(old, list):
        return (isinstance(new, list) and len(old) == len(new)
                and all(_is_subset(a, b) for a, b in zip(old, new)))
    return old == new


def test_round_trip_has_no_data_loss():
    legacy = _v30()
    loaded = Project.model_validate(copy.deepcopy(legacy))
    dumped = loaded.model_dump()
    assert dumped["schema_version"] == "3.1"
    # stable across a second load/save
    reloaded = Project.model_validate(copy.deepcopy(dumped)).model_dump()
    assert reloaded == dumped
    # every 3.0 value survives the migration; the only added clip field is vcm
    legacy.pop("schema_version")
    dumped.pop("schema_version")
    for clip in [c for t in dumped["tracks"] for c in t["clips"]]:
        assert clip.pop("vcm") is None
    assert _is_subset(legacy, dumped)


def test_vcm_clip_survives_dump_and_load():
    p = Project(
        project_id="prj_vcm",
        tracks=[Track(id="V1", type="video", clips=[Clip(
            id="c1", asset_id="", track_id="V1", src_in=12, src_out=132,
            start_frame=30, duration_frames=120,
            vcm=VcmRef(
                module_id="org.vidcraft.templates.product-showcase",
                module_hash="sha256:" + "ab" * 32,
                entrypoint="product_card",
                props={"title": "Laptop 14 inch", "price": "22.900.000 VND"},
                bindings={"product_video": "asset_laptop_01"},
                local_offset_frames=12,
            ),
        )])],
    )
    raw = p.model_dump_json()
    again = Project.model_validate_json(raw)
    c = again.track("V1").clips[0]
    assert c.vcm is not None
    assert c.vcm.module_id == "org.vidcraft.templates.product-showcase"
    assert c.vcm.module_hash == "sha256:" + "ab" * 32
    assert c.vcm.entrypoint == "product_card"
    assert c.vcm.props == {"title": "Laptop 14 inch", "price": "22.900.000 VND"}
    assert c.vcm.bindings == {"product_video": "asset_laptop_01"}
    assert c.vcm.local_offset_frames == 12
    assert again.schema_version == "3.1"


def test_future_schema_version_is_not_relabelled():
    """Only 3.0/missing versions are stamped forward; a newer file keeps its
    version so a downgraded reader never claims compatibility it lacks."""
    future = {**_v30(), "schema_version": "3.2"}
    assert Project.model_validate(future).schema_version == "3.2"
    missing = {k: v for k, v in _v30().items() if k != "schema_version"}
    assert Project.model_validate(missing).schema_version == "3.1"


@pytest.mark.parametrize("bad", [
    {"module_id": "", "module_hash": "sha256:abc"},
    {"module_id": "org.x.y", "module_hash": ""},
    {"module_id": "org.x.y", "module_hash": "sha256:abc", "entrypoint": ""},
    {"module_id": "org.x.y", "module_hash": "sha256:abc",
     "local_offset_frames": -1},
])
def test_vcmref_rejects_invalid_fields(bad):
    with pytest.raises(ValidationError):
        VcmRef(**bad)
    # defaults stay valid
    ok = VcmRef(module_id="org.x.y", module_hash="sha256:abc")
    assert ok.entrypoint == "scene" and ok.local_offset_frames == 0


def _vcm() -> VcmRef:
    return VcmRef(module_id="org.x.y", module_hash="sha256:abc")


def test_clip_vcm_rejects_other_sources():
    with pytest.raises(ValidationError):
        Clip(id="c", asset_id="a", track_id="V1", vcm=_vcm())
    with pytest.raises(ValidationError):
        Clip(id="c", asset_id="", sequence_id="nested", track_id="V1", vcm=_vcm())

    # sourceless clips stay valid (text/audio); the general rule is not here
    assert Clip(id="t", asset_id="", track_id="T1").vcm is None
    assert Clip(id="a", asset_id="", track_id="A1").vcm is None
    # a module clip with no other source is valid
    vcm_clip = Clip(id="v", asset_id="", sequence_id="", track_id="V1", vcm=_vcm())
    assert vcm_clip.vcm is not None
