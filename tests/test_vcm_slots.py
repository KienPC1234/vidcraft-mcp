"""Typed VCM ports, bindings and roles: only executor-backed roles advertised.

Pure unit tests (no browser, no ffmpeg, no network): overlay roles use the
H1 path; `effect`/`transition` roles use the H3 frame-fx pipeline (one/two
bound video_frame inputs). Wrong port counts stay UNSUPPORTED.
"""
from __future__ import annotations

import pytest

from vidcraft.codevideo.manifest import (
    CompositionManifest,
    Entrypoint,
    Port,
    Role,
)
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    AudioChain,
    ColorGrade,
    MaskRegion,
    MediaBinding,
    MotionCurve,
    Transform2D,
)
from vidcraft.render import codevideo_render
from vidcraft.render.codevideo_render import (
    check_required_props,
    role_capability,
    supported_roles,
    validate_entrypoint_contract,
)
from vidcraft.render.videoslot import (
    SlotBinding,
    VideoSlot,
    bind_slots,
    crop_rect,
)


def _manifest(**overrides):
    canvas = {
        "width": 320,
        "height": 240,
        "fps": {"num": 30, "den": 1},
        "duration_frames": 30,
        "alpha_mode": "straight",
        "color_space": "srgb",
        "background": "transparent",
    }
    canvas.update(overrides.pop("canvas", {}))
    payload = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": "org.vidcraft.tests.typed",
        "version": "0.1.0",
        "runtime": {"type": "browser-html", "entry": "index.html"},
        "canvas": canvas,
        "entrypoints": [{
            "id": "overlay",
            "role": "overlay",
            "entry": "index.html",
            "input_ports": [],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": [],
        "license": "Apache-2.0",
    }
    payload.update(overrides)
    return CompositionManifest.model_validate(payload)


def _entrypoint(role: str, *, inputs=None, outputs=None) -> Entrypoint:
    return Entrypoint.model_validate({
        "id": "ep",
        "role": role,
        "entry": "index.html",
        "input_ports": inputs or [],
        "output_ports": outputs or [{"name": "rgba", "type": "video_frame"}],
    })


# --- role advertisement ------------------------------------------------------


def test_only_executor_backed_roles_are_advertised():
    assert "effect" in supported_roles()
    assert "transition" in supported_roles()
    assert set(supported_roles()) == {
        "audio_visualizer", "composition", "effect", "generator", "overlay",
        "scene", "title", "transition", "video_source",
    }


def test_role_capability_marks_pixel_input_roles_available():
    assert role_capability("overlay") == {
        "role": "overlay", "advertised": True, "executor": "browser",
        "reason": "role 'overlay' renders through the browser overlay path",
    }
    effect = role_capability(Role.EFFECT)
    assert effect["advertised"] is True and effect["executor"] == "frame-fx"
    assert "video_frame" in effect["reason"]
    transition = role_capability(Role.TRANSITION)
    assert transition["advertised"] is True
    assert transition["executor"] == "frame-fx"
    unknown = role_capability("hologram")
    assert unknown["advertised"] is False and unknown["executor"] is None


# --- entrypoint contract -----------------------------------------------------


def test_good_overlay_passes_contract():
    manifest = _manifest()
    validate_entrypoint_contract(manifest, manifest.entrypoints[0], clip_id="c1")


def test_effect_and_transition_require_exact_frame_ports():
    manifest = _manifest()
    # effect: exactly one required video_frame input passes the contract.
    good_fx = _entrypoint("effect", inputs=[
        {"name": "src", "type": "video_frame", "required": True}])
    validate_entrypoint_contract(manifest, good_fx, clip_id="c1")
    # transition: exactly two required video_frame inputs pass.
    good_tx = _entrypoint("transition", inputs=[
        {"name": "a_frame", "type": "video_frame", "required": True},
        {"name": "b_frame", "type": "video_frame", "required": True}])
    validate_entrypoint_contract(manifest, good_tx, clip_id="c1")
    # Wrong counts stay UNSUPPORTED (never rendered wrong).
    for role, inputs in (
            ("effect", []),
            ("effect", [{"name": f"p{i}", "type": "video_frame",
                         "required": True} for i in range(2)]),
            ("transition", [{"name": "only", "type": "video_frame",
                             "required": True}])
    ):
        with pytest.raises(DomainError) as exc:
            validate_entrypoint_contract(
                manifest, _entrypoint(role, inputs=inputs), clip_id="c1")
        assert exc.value.payload["code"] == "UNSUPPORTED"
        assert role in exc.value.payload["message"]


def test_missing_video_frame_output_is_unsupported():
    manifest = _manifest()
    entrypoint = _entrypoint(
        "overlay", outputs=[{"name": "level", "type": "scalar"}])
    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(manifest, entrypoint, clip_id="c1")
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "video_frame" in exc.value.payload["message"]


def test_required_frame_inputs_are_unsupported():
    manifest = _manifest()
    entrypoint = _entrypoint("generator", inputs=[
        {"name": "A", "type": "video_frame", "required": True}])
    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(manifest, entrypoint, clip_id="c1")
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "A" in exc.value.payload["message"]


def test_premultiplied_and_non_srgb_are_unsupported():
    entrypoint = _entrypoint("overlay")
    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(
            _manifest(canvas={"alpha_mode": "premultiplied"}),
            entrypoint, clip_id="c1")
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "premultiplied" in exc.value.payload["message"]

    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(
            _manifest(canvas={"color_space": "rec709"}),
            entrypoint, clip_id="c1")
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "rec709" in exc.value.payload["message"]


def test_missing_required_props_are_port_mismatch():
    entrypoint = _entrypoint("title", inputs=[
        {"name": "title", "type": "text", "required": True},
        {"name": "price", "type": "scalar", "required": False}])
    with pytest.raises(DomainError) as exc:
        check_required_props(entrypoint, {}, clip_id="c1")
    assert exc.value.payload["code"] == "PORT_MISMATCH"
    assert "title" in exc.value.payload["message"]
    check_required_props(entrypoint, {"title": "Hi"}, clip_id="c1")


def test_frame_ports_are_never_satisfied_by_props():
    entrypoint = _entrypoint("generator", inputs=[
        {"name": "A", "type": "video_frame", "required": True},
        {"name": "title", "type": "text", "required": True}])
    with pytest.raises(DomainError) as exc:
        check_required_props(entrypoint, {"A": "asset"}, clip_id="c1")
    # Only the text port is reported; frame ports belong to bindings.
    assert exc.value.payload["code"] == "PORT_MISMATCH"
    assert exc.value.payload["details"]["missing"] == ["title"]


# --- typed media bindings -----------------------------------------------------


def _bindings_manifest():
    return _manifest(media_bindings=[
        {"name": "product_video", "type": "video_slot", "required": True},
        {"name": "logo", "type": "image_slot", "required": False},
    ])


def test_bind_slots_resolves_and_sorts():
    manifest = _bindings_manifest()
    resolved = bind_slots(manifest.media_bindings,
                          {"product_video": "vid1", "logo": "img1"},
                          {"vid1": "video", "img1": "image"}, clip_id="c1")
    assert [(b.name, b.asset_id, b.fit) for b in resolved] == [
        ("logo", "img1", "cover"), ("product_video", "vid1", "cover")]
    assert all(isinstance(b, SlotBinding) for b in resolved)


def test_bind_slots_rejects_unknown_port():
    manifest = _bindings_manifest()
    with pytest.raises(DomainError) as exc:
        bind_slots(manifest.media_bindings, {"nope": "vid1"},
                   {"vid1": "video"}, clip_id="c1")
    assert exc.value.payload["code"] == "PORT_MISMATCH"
    assert "nope" in exc.value.payload["message"]


def test_bind_slots_rejects_kind_mismatch():
    manifest = _bindings_manifest()
    with pytest.raises(DomainError) as exc:
        bind_slots(manifest.media_bindings, {"product_video": "img1"},
                   {"img1": "image"}, clip_id="c1")
    assert exc.value.payload["code"] == "PORT_MISMATCH"
    assert "video" in exc.value.payload["message"]


def test_bind_slots_requires_required_ports():
    manifest = _bindings_manifest()
    with pytest.raises(DomainError) as exc:
        bind_slots(manifest.media_bindings, {"logo": "img1"},
                   {"img1": "image"}, clip_id="c1")
    assert exc.value.payload["code"] == "MISSING_BINDING"
    assert "product_video" in exc.value.payload["message"]
    # Optional ports may stay unbound; "" unbinds explicitly.
    assert bind_slots(manifest.media_bindings,
                      {"product_video": "vid1", "logo": ""},
                      {"vid1": "video"}, clip_id="c1")[0].name == "product_video"


def test_slot_binding_forbids_unknown_fields():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        SlotBinding(name="slot", asset_id="a", fit="stretch")  # type: ignore[arg-type]
    assert SlotBinding(name="slot", asset_id="a").fit == "cover"


def test_bound_slot_fit_drives_geometry():
    cover = VideoSlot(name="s", x=0, y=0, width=160, height=90, fit="cover")
    contain = VideoSlot(name="s", x=0, y=0, width=160, height=90, fit="contain")
    # Cover returns a source-space crop with the slot aspect ratio...
    sx, sy, sw, sh = crop_rect(320, 240, cover)
    assert (sx, sy) == (0, 30) and (sw, sh) == (320, 180)
    # ...while contain returns slot-space placement with no cropping.
    x, y, w, h = crop_rect(320, 240, contain)
    assert (x, y, w, h) == (20, 0, 120, 90)


# --- P1-05 typed styling models -----------------------------------------------


def test_transform_defaults_and_forbid():
    assert Transform2D().opacity == 1.0
    assert Transform2D(fit="contain").fit == "contain"


def test_motion_curve_needs_keyframes_in_order():
    from pydantic import ValidationError

    curve = MotionCurve(prop="x", keyframes=[{"frame": 0, "value": 0},
                                             {"frame": 10, "value": 5.0}])
    assert curve.keyframes[1].interp == "linear"
    with pytest.raises(ValidationError):
        MotionCurve(prop="x", keyframes=[])  # type: ignore[arg-type]


def test_mask_color_audio_media_models():
    from pydantic import ValidationError

    mask = MaskRegion(id="m1", shape="rect", coords=[0, 0, 10, 10])
    assert mask.enabled is True
    grade = ColorGrade(brightness=0.1, saturation=1.2)
    assert grade.contrast == 1.0
    chain = AudioChain(gain_db=-3.0, layout="mono")
    assert chain.eq_low_db == 0.0
    binding = MediaBinding(port="product_video", asset_id="vid1")
    assert binding.fit == "cover"
    with pytest.raises(ValidationError):
        Transform2D(x=1, bogus=2)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        MediaBinding(port="p", asset_id="a", unknown=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        ColorGrade(brightness=0.0, bogus=1.0)  # type: ignore[call-arg]


def test_port_models_are_typed():
    port = Port.model_validate({"name": "title", "type": "text", "required": True})
    assert port.name == "title" and port.required is True
    assert codevideo_render._DATA_PORT_TYPES >= {"text", "scalar"}
