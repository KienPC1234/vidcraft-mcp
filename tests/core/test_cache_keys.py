"""Cache-key contract tests (master plan v3.6 §28, §41)."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from typing import Any

import pytest

from vidcraft.domain.models import Timebase
from vidcraft.render import cache_keys
from vidcraft.render.cache_keys import (
    CACHE_KEY_VERSION,
    canonical_json,
    composite_key,
    hash_key,
    key_payload,
    output_segment_key,
    plan_cache_report,
    plan_fingerprint,
    raw_frame_key,
    scene_frame_key,
    vcm_bundle_key,
)
from vidcraft.render.ir_v2 import IRNodeV2, RenderPlanV2

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

_KEY_CASES: list[tuple[str, Callable[..., str], dict[str, Any]]] = [
    (
        "vcm_bundle",
        vcm_bundle_key,
        {
            "source_tree_hash": "sha256:tree",
            "package_lock_hash": "sha256:lock",
            "compiler_version": "1.4.2",
            "target_runtime": "browser-html",
            "target_profile": "preview-720p",
        },
    ),
    (
        "scene_frame",
        scene_frame_key,
        {
            "bundle_key": "a" * 64,
            "entrypoint": "scenes/intro",
            "frame": 0,
            "props": {"title": "Hello", "subtitle": "đ ơ ư"},
            "asset_hashes": ["sha256:footage_a", "sha256:image_b"],
            "signals": {"beat": [0, 30, 60]},
            "font_hashes": {"Inter": "sha256:inter"},
            "renderer_version": "chromium-131",
        },
    ),
    (
        "raw_frame",
        raw_frame_key,
        {
            "asset_hash": "sha256:asset",
            "stream": "v:0",
            "source_pts": 0,
            "transform": {"fit": "cover", "crop": [0, 0, 1920, 1080]},
            "color_profile": "rec709",
            "proxy_quality": "preview",
            "decoder_version": "ffmpeg-7.1",
        },
    ),
    (
        "composite",
        composite_key,
        {
            "ordered_input_keys": ["a" * 64, "b" * 64],
            "blend_mask": {"mode": "alpha", "mask": "soft"},
            "output_frame": 42,
            "output_colorspace": "srgb",
            "alpha_mode": "straight",
        },
    ),
    (
        "output_segment",
        output_segment_key,
        {
            "composite_frames": ["a" * 64, "b" * 64],
            "audio_segment": {"asset": "voice", "start_sample": 0, "end_sample": 48000},
            "encoder_settings": {"codec": "h264", "crf": 18, "pix_fmt": "yuv420p"},
        },
    ),
]

_CASE_IDS = [case[0] for case in _KEY_CASES]


def _tb() -> Timebase:
    return Timebase(fps_num=30, fps_den=1)


def _plan(diagnostics: list[dict[str, Any]] | None = None) -> RenderPlanV2:
    """Same hybrid graph shape as test_render_ir_v2: raw/overlay -> blend -> mux."""
    return RenderPlanV2(
        project_revision=7,
        width=1920,
        height=1080,
        timebase=_tb(),
        nodes=[
            IRNodeV2(id="raw", kind="media_decode",
                     params={"asset_id": "footage_01", "stream": "v0"}),
            IRNodeV2(id="scale", kind="transform2d", inputs={"frame": "raw"},
                     params={"fit": "cover"}),
            IRNodeV2(id="ov", kind="code_overlay", alpha_mode="straight",
                     params={"module": "product-showcase", "entry": "product_card"}),
            IRNodeV2(id="mix", kind="blend", inputs={"base": "scale", "over": "ov"}),
            IRNodeV2(id="enc", kind="encode", inputs={"frame": "mix"},
                     params={"profile": "1080p_h264"}),
            IRNodeV2(id="voice", kind="audio_decode", params={"asset_id": "voice_01"}),
            IRNodeV2(id="amix", kind="audio_mix", inputs={"a": "voice"}),
            IRNodeV2(id="mux", kind="mux", inputs={"video": "enc", "audio": "amix"}),
        ],
        outputs=["mux"],
        diagnostics=diagnostics or [],
    )


def _varied(value: Any) -> Any:
    """Return a different value of the same broad shape for a key input."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, str):
        return value + "-changed"
    if isinstance(value, dict):
        return {**value, "__changed__": True}
    if isinstance(value, list):
        return [*value, "changed"]
    raise AssertionError(f"no variation defined for {type(value).__name__}")


# ---------------------------------------------------------------------------
# canonical_json
# ---------------------------------------------------------------------------


def test_canonical_json_is_dict_order_insensitive() -> None:
    first = {"b": 2, "a": {"y": [1, 2], "x": None}}
    second = {"a": {"x": None, "y": [1, 2]}, "b": 2}

    assert canonical_json(first) == canonical_json(second)
    assert canonical_json(first) == '{"a":{"x":null,"y":[1,2]},"b":2}'


def test_canonical_json_is_list_order_sensitive() -> None:
    assert canonical_json([1, 2]) != canonical_json([2, 1])
    assert canonical_json({"layers": ["base", "over"]}) != canonical_json(
        {"layers": ["over", "base"]}
    )


def test_canonical_json_distinguishes_null_from_absent() -> None:
    assert canonical_json({"a": None}) == '{"a":null}'
    assert canonical_json({}) == "{}"
    assert canonical_json({"a": None}) != canonical_json({})

    # The same rule holds inside a key: an explicit None is not a missing part.
    assert hash_key({"a": None}) != hash_key({})
    assert hash_key(None) != hash_key()


def test_canonical_json_preserves_unicode_without_escaping() -> None:
    text = "đ ơ ư ă â ê ô"
    assert canonical_json({"title": text}) == f'{{"title":"{text}"}}'
    assert hash_key(text) == hash_key(text)
    assert hash_key(text) != hash_key("d o u a a e o")


def test_canonical_json_adds_no_ambient_context() -> None:
    # Exact equality proves canonical_json adds no cwd, user, env, clock or
    # random value of its own.
    assert canonical_json({"asset": "footage/clip.mp4"}) == (
        '{"asset":"footage/clip.mp4"}'
    )

    # It is a serialiser, not a sanitiser: an absolute path passed by a caller
    # would appear in the payload.  Keys must be built from content hashes.
    absolute = "/host/private/clip.mp4"
    assert canonical_json({"asset": absolute}) == '{"asset":"/host/private/clip.mp4"}'


# ---------------------------------------------------------------------------
# hash_key / versioning
# ---------------------------------------------------------------------------


def test_hash_key_is_sha256_of_canonical_parts_list() -> None:
    parts = ("namespace", {"b": 2, "a": [1, 2]}, None)
    expected = hashlib.sha256(
        canonical_json(list(parts)).encode("utf-8")
    ).hexdigest()

    assert hash_key(*parts) == expected
    assert _HEX64.match(hash_key(*parts))


def test_hash_key_is_mapping_order_insensitive_and_list_order_sensitive() -> None:
    assert hash_key({"a": 1, "b": 2}) == hash_key({"b": 2, "a": 1})
    assert hash_key([1, 2]) != hash_key([2, 1])


def test_version_is_first_in_every_key_payload() -> None:
    payload = key_payload("probe", "part")

    assert payload == [CACHE_KEY_VERSION, "probe", "part"]
    assert canonical_json(payload).startswith(f'["{CACHE_KEY_VERSION}",')


def test_fake_version_changes_the_hash() -> None:
    real = hash_key(*key_payload("probe", {"a": 1}))
    fake = hash_key(*key_payload("probe", {"a": 1}, version="not-" + CACHE_KEY_VERSION))

    assert real != fake
    assert _HEX64.match(fake)


def test_monkeypatched_version_changes_generated_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle_inputs = dict(_KEY_CASES[0][2])
    scene_inputs = dict(_KEY_CASES[1][2])
    bundle_before = vcm_bundle_key(**bundle_inputs)
    scene_before = scene_frame_key(**scene_inputs)

    monkeypatch.setattr(cache_keys, "CACHE_KEY_VERSION", "2-test")

    assert key_payload("probe")[0] == "2-test"
    assert vcm_bundle_key(**bundle_inputs) != bundle_before
    assert scene_frame_key(**scene_inputs) != scene_before


# ---------------------------------------------------------------------------
# named key builders
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "build", "inputs"), _KEY_CASES, ids=_CASE_IDS)
def test_key_builder_is_deterministic_and_hex(
    name: str,
    build: Callable[..., str],
    inputs: dict[str, Any],
) -> None:
    first = build(**inputs)
    second = build(**inputs)

    assert _HEX64.match(first), name
    assert first == second, name


@pytest.mark.parametrize(("name", "build", "inputs"), _KEY_CASES, ids=_CASE_IDS)
def test_changing_any_documented_input_changes_the_key(
    name: str,
    build: Callable[..., str],
    inputs: dict[str, Any],
) -> None:
    baseline = build(**inputs)

    for field, value in inputs.items():
        changed = dict(inputs)
        changed[field] = _varied(value)
        assert build(**changed) != baseline, f"{name} ignored {field}"


def test_ordered_key_inputs_are_order_sensitive() -> None:
    assert composite_key(
        ["a", "b"], "mask", 0, "srgb", "straight"
    ) != composite_key(["b", "a"], "mask", 0, "srgb", "straight")

    assert scene_frame_key(
        "bundle", "entry", 0, {}, ["a", "b"], {}, {}, "renderer"
    ) != scene_frame_key(
        "bundle", "entry", 0, {}, ["b", "a"], {}, {}, "renderer"
    )

    assert output_segment_key(["a", "b"], {}, {}) != output_segment_key(
        ["b", "a"], {}, {}
    )


# ---------------------------------------------------------------------------
# RenderPlanV2 fingerprint
# ---------------------------------------------------------------------------


def test_plan_fingerprint_is_stable_and_hex() -> None:
    plan = _plan()
    first = plan_fingerprint(plan)

    assert _HEX64.match(first)
    assert first == plan_fingerprint(plan.model_copy(deep=True))


def test_plan_fingerprint_changes_with_node_params() -> None:
    plan = _plan()
    changed = plan.model_copy(deep=True)
    changed.nodes[0].params["asset_id"] = "footage_02"

    assert plan_fingerprint(changed) != plan_fingerprint(plan)


def test_plan_fingerprint_changes_with_node_inputs() -> None:
    plan = _plan()
    changed = plan.model_copy(deep=True)
    changed.nodes[3].inputs["over"] = "raw"  # mix.over was "ov"

    assert plan_fingerprint(changed) != plan_fingerprint(plan)


def test_plan_fingerprint_changes_with_node_time() -> None:
    plan = _plan()

    start = plan.model_copy(deep=True)
    start.nodes[0].start_frame = 15
    assert plan_fingerprint(start) != plan_fingerprint(plan)

    duration = plan.model_copy(deep=True)
    duration.nodes[0].duration_frames = 1
    assert plan_fingerprint(duration) != plan_fingerprint(plan)

    timebase = plan.model_copy(deep=True)
    timebase.nodes[0].timebase = Timebase(fps_num=24, fps_den=1)
    assert plan_fingerprint(timebase) != plan_fingerprint(plan)


def test_plan_fingerprint_ignores_diagnostics() -> None:
    clean = _plan()
    noisy = _plan(diagnostics=[
        {"code": "UNREACHABLE_NODE", "node_id": "orphan", "message": "not an input"},
        {"code": "OPTIONAL_INPUT_UNCONNECTED", "node_id": "amix", "port": "b"},
    ])

    assert plan_fingerprint(noisy) == plan_fingerprint(clean)


def test_plan_fingerprint_ignores_project_revision() -> None:
    plan = _plan()
    bumped = plan.model_copy(deep=True)
    bumped.project_revision = 999

    assert plan_fingerprint(bumped) == plan_fingerprint(plan)


def test_plan_fingerprint_tracks_top_level_plan_fields() -> None:
    baseline = plan_fingerprint(_plan())

    for field, value in (
        ("schema_version", "2.1"),
        ("width", 1280),
        ("height", 720),
        ("outputs", ["enc"]),
    ):
        changed = _plan()
        setattr(changed, field, value)
        assert plan_fingerprint(changed) != baseline, field

    timebase_changed = _plan()
    timebase_changed.timebase = Timebase(fps_num=24, fps_den=1)
    assert plan_fingerprint(timebase_changed) != baseline


def test_plan_fingerprint_tracks_node_delivery_fields() -> None:
    baseline = plan_fingerprint(_plan())

    for field, value in (
        ("kind", "code_scene"),
        ("alpha_mode", "premultiplied"),
        ("color_space", "rec709"),
        ("backend_hint", "browser"),
    ):
        changed = _plan()
        setattr(changed.nodes[2], field, value)
        assert plan_fingerprint(changed) != baseline, field


# ---------------------------------------------------------------------------
# cache report
# ---------------------------------------------------------------------------


def test_plan_cache_report_classifies_and_ignores_unknown_ids() -> None:
    report = plan_cache_report(_plan(), {"raw", "scale", "not-a-node"})

    assert report == {
        "reusable_nodes": 2,
        "invalidated_nodes": 6,
        "reusable": ["raw", "scale"],
        "invalidated": ["amix", "enc", "mix", "mux", "ov", "voice"],
    }


def test_plan_cache_report_accepts_any_iterable_and_deduplicates() -> None:
    report = plan_cache_report(
        _plan(),
        (node_id for node_id in ["raw", "raw", "ghost"]),
    )

    assert report["reusable"] == ["raw"]
    assert report["reusable_nodes"] == 1
    assert report["invalidated_nodes"] == 7
    assert "raw" not in report["invalidated"]


def test_plan_cache_report_with_no_hits_invalidates_every_node() -> None:
    plan = _plan()
    report = plan_cache_report(plan, [])

    assert report["reusable"] == []
    assert report["reusable_nodes"] == 0
    assert report["invalidated"] == sorted(node.id for node in plan.nodes)
    assert report["invalidated_nodes"] == len(plan.nodes)


def test_plan_cache_report_returns_sorted_lists() -> None:
    report = plan_cache_report(_plan(), ["mux", "raw", "amix"])

    assert report["reusable"] == ["amix", "mux", "raw"]
    assert report["invalidated"] == sorted(report["invalidated"])
