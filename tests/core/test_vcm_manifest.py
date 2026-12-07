"""`.vcm` manifest schema, migration and structured errors."""
from __future__ import annotations

import copy

import pytest

from vidcraft.codevideo.manifest import (
    dump_manifest,
    migrate_manifest,
    parse_manifest,
)
from vidcraft.domain.errors import DomainError


def _manifest(**overrides):
    data = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": "org.vidcraft.tests.product-card",
        "version": "0.2.0",
        "runtime": {
            "type": "browser-html",
            "entry": "src/index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": 1920,
            "height": 1080,
            "fps": {"num": 30000, "den": 1001},
            "duration_frames": 180,
            "alpha_mode": "straight",
            "background": "transparent",
            "color_space": "srgb",
        },
        "entrypoints": [
            {
                "id": "product_card",
                "role": "overlay",
                "entry": "src/index.html",
                "input_ports": [
                    {"name": "title", "type": "text", "required": True},
                    {"name": "price", "type": "text", "required": False},
                ],
                "output_ports": [
                    {"name": "rgba", "type": "video_frame", "alpha": "straight"}
                ],
            }
        ],
        "media_bindings": [
            {
                "name": "product_video",
                "type": "video_slot",
                "required": False,
                "source": "project_asset_id",
                "render_mode": "host_composite",
            }
        ],
        "design_tokens": "src/tokens.json",
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }
    data.update(overrides)
    return data


def test_valid_1_1_manifest_parses_and_round_trips():
    manifest = parse_manifest(_manifest())

    assert manifest.format == "vidcraft.composition"
    assert manifest.format_version == "1.1.0-draft"
    assert manifest.canvas.fps.num == 30000
    assert manifest.canvas.fps.den == 1001
    assert manifest.entrypoints[0].role.value == "overlay"
    assert manifest.entrypoints[0].input_ports[0].type.value == "text"
    assert manifest.entrypoints[0].output_ports[0].name == "rgba"
    assert manifest.media_bindings[0].render_mode == "host_composite"

    again = parse_manifest(dump_manifest(manifest))
    assert dump_manifest(again) == dump_manifest(manifest)


def test_unknown_extra_keys_and_capabilities_are_forward_compatible():
    manifest = parse_manifest(_manifest(capabilities=["rgba-output", "future-probe"], x_future=1))
    dumped = dump_manifest(manifest)
    assert dumped["x_future"] == 1
    assert "future-probe" in manifest.capabilities


def test_1_0_manifest_migrates_output_port_kind_and_defaults():
    old = _manifest(format_version="1.0.0-draft")
    old.pop("media_bindings")
    old["canvas"].pop("color_space")
    old["canvas"].pop("alpha_mode")
    entrypoint = old["entrypoints"][0]
    entrypoint["output_port"] = entrypoint.pop("output_ports")[0]
    entrypoint["input_ports"][0] = {"name": "title", "kind": "text", "required": True}
    original = copy.deepcopy(old)

    migrated = migrate_manifest(old)
    assert old == original  # pure function, no mutation
    assert migrated["format_version"] == "1.1.0-draft"
    assert migrated["media_bindings"] == []
    assert migrated["canvas"]["color_space"] == "srgb"
    assert migrated["canvas"]["alpha_mode"] == "straight"
    assert migrated["entrypoints"][0]["input_ports"][0]["type"] == "text"
    assert "kind" not in migrated["entrypoints"][0]["input_ports"][0]
    assert migrated["entrypoints"][0]["output_ports"][0]["name"] == "rgba"
    assert "output_port" not in migrated["entrypoints"][0]

    manifest = parse_manifest(old)
    assert manifest.format_version == "1.1.0-draft"
    assert manifest.entrypoints[0].input_ports[0].type.value == "text"
    assert manifest.entrypoints[0].output_ports[0].type.value == "video_frame"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.update(format="not-vidcraft"),
        lambda m: m.update(format_version="2.0.0"),
        lambda m: m["entrypoints"][0].update(role="hologram"),
        lambda m: m["entrypoints"][0]["output_ports"][0].update(type="hologram"),
    ],
)
def test_invalid_format_version_role_and_port_type_are_rejected(mutate):
    data = _manifest()
    mutate(data)
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"
    assert caught.value.payload["details"]["source_file"] == "manifest.json"


def test_duplicate_entrypoint_ids_are_rejected():
    data = _manifest()
    second = copy.deepcopy(data["entrypoints"][0])
    second["id"] = "product_card"
    second["entry"] = "src/other.html"
    data["entrypoints"].append(second)
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"
    assert "unique" in caught.value.payload["message"]


def test_duplicate_media_binding_names_are_rejected():
    data = _manifest()
    duplicate = copy.deepcopy(data["media_bindings"][0])
    duplicate["type"] = "image_slot"
    data["media_bindings"].append(duplicate)
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"
    assert "media binding" in caught.value.payload["message"]


def test_duplicate_and_clashing_port_names_are_rejected():
    data = _manifest()
    data["entrypoints"][0]["input_ports"].append({"name": "title", "type": "text"})
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"

    data = _manifest()
    data["entrypoints"][0]["input_ports"].append({"name": "rgba", "type": "text"})
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"


def test_missing_output_ports_is_rejected():
    data = _manifest()
    data["entrypoints"][0].pop("output_ports")
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"


@pytest.mark.parametrize(
    "entry",
    ["/etc/passwd", "../evil.html", "src/../../evil.html", "C:\\evil.html", "\\\\server\\share\\x.js"],
)
def test_manifest_referenced_paths_must_be_safe_relative_posix(entry):
    data = _manifest()
    data["entrypoints"][0]["entry"] = entry
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"


def test_runtime_and_design_token_paths_are_validated():
    data = _manifest()
    data["runtime"]["entry"] = "../runtime.html"
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"

    data = _manifest(design_tokens="/abs/tokens.json")
    with pytest.raises(DomainError) as caught:
        parse_manifest(data)
    assert caught.value.payload["code"] == "VCM_SCHEMA_INVALID"


def test_invalid_json_reports_line_column_and_source_file():
    bad = '{\n  "format": "vidcraft.composition",\n  "id": "x",\n  oops\n}'
    with pytest.raises(DomainError) as caught:
        parse_manifest(bad, source_file="manifest.json")
    payload = caught.value.payload
    assert payload["code"] == "VCM_SCHEMA_INVALID"
    assert payload["location"]["source_file"] == "manifest.json"
    assert payload["location"]["line"] == 4
    assert payload["location"]["column"] == 3
    assert payload["details"]["line"] == 4
    assert payload["details"]["column"] == 3
