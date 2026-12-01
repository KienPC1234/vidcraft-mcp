"""End-to-end glue for the three v3.6 foundations: .vcm package, timeline clip,
and RenderIR v2. No browser, no ffmpeg, no network."""
from __future__ import annotations

import json

import pytest

from vidcraft.codevideo.package import build_package, extract_package, inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Project, Track
from vidcraft.render import qa as QA
from vidcraft.render.ir_v2 import (
    IRNodeV2,
    RenderPlanV2,
    toposort,
    validate_plan,
)
from vidcraft.timeline.transaction import apply_ops


def _manifest() -> dict:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": "org.example.integration",
        "version": "1.0.0",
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
        },
        "entrypoints": [{
            "id": "card",
            "role": "overlay",
            "entry": "src/index.html",
            "input_ports": [{"name": "title", "type": "text", "required": True}],
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [{
            "name": "product_video",
            "type": "video_slot",
            "required": False,
            "source": "project_asset_id",
            "render_mode": "host_composite",
        }],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }


def _source(tmp_path):
    src = tmp_path / "pkg_src"
    (src / "src").mkdir(parents=True)
    (src / "assets").mkdir()
    (src / "manifest.json").write_text(
        json.dumps(_manifest(), ensure_ascii=False), encoding="utf-8")
    (src / "src" / "index.html").write_text("<div id=stage></div>", encoding="utf-8")
    (src / "src" / "scene.js").write_text(
        "window.VidCraft={seek:(f)=>{document.body.dataset.f=String(f)}};",
        encoding="utf-8")
    (src / "assets" / "logo.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    return src


def test_package_timeline_plan_roundtrip(tmp_path):
    src = _source(tmp_path)
    archive = tmp_path / "card.vcm"
    build_package(src, archive)
    info = inspect_package(archive)
    manifest = info["manifest"]
    assert manifest.id == "org.example.integration"
    assert manifest.canvas.fps.num == 30000
    assert info["sha256"] and len(info["sha256"]) == 64
    assert "manifest.json" in info["files"]

    extracted = extract_package(archive, tmp_path / "extracted")
    assert (extracted / "src" / "scene.js").is_file()
    assert (extracted / "assets" / "logo.svg").is_file()

    project = Project(project_id="prj_integration", tracks=[
        Track(id="V1", type="video"),
        Track(id="V2", type="overlay"),
        Track(id="A1", type="audio"),
    ])
    project, impact = apply_ops(project, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": "asset_raw",
         "duration_frames": 300},
        {"op": "add_vcm_clip", "track_id": "V2",
         "module_id": manifest.id, "module_hash": f"sha256:{info['sha256']}",
         "entrypoint": "card", "at_frame": 30, "duration_frames": 120,
         "props": {"title": "Laptop 14 inch"},
         "bindings": {"product_video": "asset_raw"}},
    ])
    vcm_clip = project.track("V2").clips[0]
    assert vcm_clip.vcm is not None
    assert vcm_clip.vcm.module_hash == f"sha256:{info['sha256']}"
    assert vcm_clip.id in impact["touched"]

    reloaded = Project.model_validate_json(project.model_dump_json())
    again = reloaded.track("V2").clips[0]
    assert again.vcm is not None and again.vcm.props == {"title": "Laptop 14 inch"}
    assert again.vcm.bindings == {"product_video": "asset_raw"}

    report = QA.preflight(reloaded, {"asset_raw": "raw.mp4"},
                          trust_store=TrustStore(tmp_path / "trust.json"))
    assert report["ok"] is False
    assert any(block.startswith("VCM_UNTRUSTED") for block in report["blocks"])

    plan = RenderPlanV2(
        project_revision=reloaded.revision,
        width=1920,
        height=1080,
        timebase=reloaded.timebase,
        nodes=[
            IRNodeV2(id="raw", kind="media_decode",
                     params={"asset_id": "asset_raw"}),
            IRNodeV2(id="overlay", kind="code_overlay",
                     params={"module_id": manifest.id, "entrypoint": "card"}),
            IRNodeV2(id="blend", kind="blend",
                     inputs={"base": "raw", "over": "overlay"}),
            IRNodeV2(id="enc", kind="encode", inputs={"frame": "blend"}),
            IRNodeV2(id="voice", kind="audio_decode",
                     params={"asset_id": "narration"}),
            IRNodeV2(id="mix", kind="audio_mix", inputs={"a": "voice"}),
            IRNodeV2(id="mux", kind="mux",
                     inputs={"video": "enc", "audio": "mix"}),
        ],
        outputs=["mux"],
    )
    validate_plan(plan)
    order = toposort(plan)
    assert order.index("overlay") < order.index("blend") < order.index("enc")
    assert order.index("voice") < order.index("mix") < order.index("mux")


def test_manifest_traversal_never_reaches_package_reader(tmp_path):
    payload = _manifest()
    payload["runtime"]["entry"] = "../escape.html"
    src = _source(tmp_path)
    (src / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        build_package(src, tmp_path / "bad.vcm")
    assert exc.value.payload["code"] == "VCM_SCHEMA_INVALID"
    assert "runtime.entry" in exc.value.payload["message"]
