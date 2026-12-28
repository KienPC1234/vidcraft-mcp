"""Phase P04 tests: versioned templates, brand kits, Vietnamese captions/safe zones."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from vidcraft.app.assets import asset_paths, get_assets_manifest, ingest_local
from vidcraft.app.brand_kit import load_brand_kit, normalize_brand_kit, set_brand_kit
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Clip, Project
from vidcraft.mcp.contracts import MaintainIn
from vidcraft.mcp.simple_tools import SimpleToolsService
from vidcraft.mcp.tools.project import project_maintain_impl
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.evaluator import render_project_frame
from vidcraft.render.design_tokens import (
    BrandKit,
    BrandOverlay,
    Color,
    canvas_spec_for_aspect,
    validate_vietnamese_font_chain,
)
from vidcraft.render.subtitle_ass import (
    caption_preset_base,
    fit_caption_to_safe_zone,
    write_ass,
)
from vidcraft.resources import load_yaml_resource, packaged_yaml
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, read_manifest, save_revision
from vidcraft.templates import (
    builtin_registry,
    check_compatibility,
    render_template_preview,
    resolve_overrides,
)
from vidcraft.templates.compiler import compile_template_for_project
from vidcraft.templates.service import apply_template, list_templates, preview_template

EXPECTED_NAMES = {
    "Talking Head Pro", "Viral Shorts", "Podcast Clips", "Vietnamese Karaoke",
    "Clean Tutorial", "Product Showcase", "Cinematic Travel",
    "Faceless Story", "News Explainer", "Corporate Minimal",
}
VI_TEXT = "Ngày 1 ở Đà Lạt — đ ơ ư ă â ê ô đẹp tuyệt vời, xin chào Việt Nam yêu dấu!"
ASPECT_DIMS = {"9:16": (180, 320), "16:9": (320, 180), "1:1": (180, 180)}
ASPECT_PROFILE = {"9:16": "short_vertical", "16:9": "youtube_landscape", "1:1": "square_social"}


def _settings(tmp_path: Path) -> Settings:
    ws = (tmp_path / "ws").resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))


def _png(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _small_project(s: Settings, name: str, aspect: str) -> tuple[Project, str]:
    p = create_project(s, name, ASPECT_PROFILE[aspect])
    w, h = ASPECT_DIMS[aspect]
    p.canvas.width, p.canvas.height = w, h
    p.revision += 1
    save_revision(s, p)
    return p, p.project_id


def _project_with_base(s: Settings, tmp_path: Path, *, aspect: str = "9:16") -> tuple[Project, dict, TrustStore]:
    _, pid = _small_project(s, f"P04 {aspect}", aspect)
    w, h = ASPECT_DIMS[aspect]
    base = ingest_local(s, pid, _png(tmp_path / "src" / "base.png", (w, h), (30, 90, 170)))
    logo = ingest_local(s, pid, _png(tmp_path / "src" / "logo.png", (48, 48), (255, 190, 20)))
    p = load_project(s, pid)
    p.tracks[0].clips.append(Clip(
        id="base_clip", asset_id=base["asset_id"], track_id="V1",
        start_frame=0, duration_frames=60, src_out=60,
    ))
    p.revision += 1
    save_revision(s, p)
    return load_project(s, pid), {"base": base, "logo": logo}, TrustStore(tmp_path / "trust.json")


# ---------------- schema, registry, metadata ----------------


def test_p04_registry_has_ten_production_templates_with_schema() -> None:
    reg = builtin_registry()
    specs = reg.list()
    assert len(specs) == 10
    assert {spec.name for spec in specs} == EXPECTED_NAMES
    assert len({spec.id for spec in specs}) == 10
    assert reg.validate_all() == sorted(spec.id for spec in specs)
    for spec in specs:
        assert spec.schema_version == "1.0"
        assert spec.version
        assert set(spec.supported_aspects) == {"9:16", "16:9", "1:1"}
        assert spec.required_capabilities
        assert spec.params and "caption_style" in spec.params
        assert spec.fallback.template_id in {s.id for s in specs}
        assert spec.example_inputs.get("title")
        assert spec.example_inputs.get("captions")
        for param in spec.params.values():
            if param.type in ("integer", "number"):
                assert param.min is not None and param.max is not None
                assert param.min <= param.default <= param.max
        roundtrip = type(spec).model_validate_json(spec.model_dump_json())
        assert roundtrip.id == spec.id and roundtrip.params.keys() == spec.params.keys()

    # Schema validation rejects malformed specs/params.
    with pytest.raises(ValidationError):
        type(specs[0]).model_validate({
            **specs[0].model_dump(mode="json"),
            "supported_aspects": ["4:3"],
        })
    with pytest.raises(ValidationError):
        type(specs[0]).model_validate({
            **specs[0].model_dump(mode="json"),
            "params": {"bad": {"type": "integer", "default": 100, "min": 0, "max": 10}},
        })
    with pytest.raises(ValidationError):
        type(specs[0]).model_validate({
            **specs[0].model_dump(mode="json"),
            "required_capabilities": ["unknown_capability"],
        })


def test_p04_overrides_validate_ranges_types_choices_and_unknown() -> None:
    spec = builtin_registry().get("talking_head_pro")
    spec = builtin_registry().get("viral_shorts")
    merged = resolve_overrides(spec, {
        "caption_size": 101, "show_title": False,
        "caption_style": "caption.clean", "accent_color": "#00FFAA",
    })
    assert merged["caption_size"] == 101
    assert merged["show_title"] is False
    assert merged["caption_style"] == "caption.clean"
    assert merged["accent_color"] == "#00FFAA"
    assert merged["title_text"] == spec.params["title_text"].default

    for bad in (
        {"nope": 1},
        {"caption_size": 9999},
        {"caption_size": "large"},
        {"caption_style": "caption.not_real"},
        {"show_title": "yes"},
        {"accent_color": "red"},
    ):
        with pytest.raises(DomainError) as exc:
            resolve_overrides(spec, bad)
        assert exc.value.payload["code"] == "SCHEMA"


def test_p04_compatibility_check_aspect_capability_fallback() -> None:
    aspect_only = check_compatibility("viral_shorts", aspect="21:9")
    assert aspect_only.fallback_used
    assert aspect_only.aspect_fallback_used
    assert aspect_only.effective_aspect == "16:9"
    assert any("ASPECT_FALLBACK" in w for w in aspect_only.warnings)

    fallback = check_compatibility(
        "viral_shorts", aspect="9:16",
        capabilities=["timeline", "text", "captions"],
    )
    assert fallback.template_fallback_used
    assert fallback.effective_template_id == "clean_tutorial"
    assert fallback.missing_capabilities
    assert fallback.compatible is False
    assert any("TEMPLATE_FALLBACK" in w for w in fallback.warnings)

    direct = check_compatibility("clean_tutorial", aspect="1:1")
    assert direct.compatible is True and not direct.fallback_used
    assert direct.effective_template_id == "clean_tutorial"

    # Missing even base capabilities cannot fallback recursively.
    with pytest.raises(DomainError) as exc:
        check_compatibility("clean_tutorial", capabilities=["timeline"])
    assert exc.value.payload["code"] == "UNSUPPORTED"


# ---------------- brand kit + manifest compatibility ----------------


def test_p04_brand_kit_persistence_legacy_string_and_manifest_additive(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    p = create_project(s, "Legacy Kit", "short_vertical", brand_kit="legacy-studio")
    manifest = read_manifest(s, p.project_id)
    assert manifest["brand_kit"] == "legacy-studio"
    assert "template_id" not in manifest
    loaded = load_brand_kit(s, p.project_id)
    assert loaded is not None and loaded.name == "legacy-studio"

    logo = ingest_local(s, p.project_id, _png(tmp_path / "logo.png", (64, 64), (10, 200, 80)))
    kit = {
        "name": "Acme Brand",
        "colors": {"accent": "#FF0055", "primary": "#00C2FF", "text": "#FFFFFF"},
        "fonts": ["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"],
        "logo": {"asset_id": logo["asset_id"], "position": "top_right",
                 "width_ratio": 0.12},
        "watermark": {"asset_id": logo["asset_id"], "position": "bottom_left",
                      "width_ratio": 0.08},
    }
    res = set_brand_kit(s, p.project_id, kit)
    assert res["revision"] == 2
    stored = load_brand_kit(s, p.project_id)
    assert stored is not None
    assert stored.name == "Acme Brand"
    assert stored.colors["accent"].rgb() == (255, 0, 85)
    assert stored.fonts == ["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"]
    assert stored.logo is not None and stored.logo.asset_id == logo["asset_id"]
    assert stored.watermark is not None and stored.watermark.position == "bottom_left"
    manifest = read_manifest(s, p.project_id)
    assert isinstance(manifest["brand_kit"], dict)
    assert manifest["brand_kit"]["name"] == "Acme Brand"
    # Timeline mirrors the tokens; legacy project still loads fine.
    proj = load_project(s, p.project_id)
    assert proj.brand_kit["name"] == "Acme Brand"
    legacy_timeline = {
        "schema_version": "3.0",
        "project_id": p.project_id,
        "revision": 1,
        "tracks": [{"id": "V1", "type": "video", "clips": []}],
    }
    parsed = Project.model_validate(legacy_timeline)
    assert parsed.template_id == "" and parsed.brand_kit == {}
    # Invalid colors/font chains are rejected with structured SCHEMA envelopes.
    with pytest.raises(DomainError) as exc:
        normalize_brand_kit({"name": "bad", "colors": {"accent": "not-a-color"}})
    assert exc.value.payload["code"] == "SCHEMA"


# ---------------- Vietnamese fonts, safe-zone wrap, ASS ----------------


def test_p04_vietnamese_font_fallback_chain_validation() -> None:
    ready = validate_vietnamese_font_chain(["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"])
    assert ready.vietnamese_known is True
    assert ready.effective_stack[:3] == ["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"]
    assert ready.status in ("ready", "fallback", "missing")
    assert ready.resolved_path or any("FONT_MISSING" in w for w in ready.warnings)
    custom = validate_vietnamese_font_chain(["Studio Display Font"])
    # Unknown family gets known Vietnamese fallbacks appended.
    assert "DejaVu Sans" in custom.effective_stack
    assert any("FONT_VI_FALLBACK" in w for w in custom.warnings)
    assert custom.vietnamese_known is False
    empty_chain = validate_vietnamese_font_chain("")
    assert empty_chain.effective_stack
    with pytest.raises(DomainError) as exc:
        validate_vietnamese_font_chain(["a" * 100])
    assert exc.value.payload["code"] == "SCHEMA"


def test_p04_safe_zone_caption_wrap_preserves_diacritics_all_aspects() -> None:
    for aspect in ("9:16", "16:9", "1:1"):
        canvas = canvas_spec_for_aspect(aspect)
        layout = fit_caption_to_safe_zone(
            VI_TEXT, canvas, size_px=76,
            font_stack=["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"],
            max_lines=3, position="bottom", align="center",
        )
        assert layout.fits is True, (aspect, layout.warnings)
        assert layout.lines
        assert " ".join(line.strip() for line in layout.lines) == VI_TEXT
        joined = "\n".join(layout.lines)
        for token in ("Ngày", "Đà Lạt", "Việt Nam"):
            assert token in joined
        for diacritic in ("đ", "ơ", "ư", "ă", "â", "ê", "ô", "ạ", "ệ"):
            assert diacritic in joined
        # Every character (including combining marks / diacritics) survives.
        assert joined.replace("\n", " ") == VI_TEXT
        left, top, right, bottom = layout.safe_box
        x0, y0, x1, y1 = layout.bbox
        assert left <= x0 <= x1 <= right
        assert top <= y0 <= y1 <= bottom
        assert layout.font_size >= 16
        # Explicit width wrapper also stays inside the requested pixel width.
        narrow = fit_caption_to_safe_zone(
            VI_TEXT, canvas, size_px=60, max_lines=4, margin_px=10,
            font_stack=["DejaVu Sans"],
        )
        assert narrow.bbox[0] >= left + 10 and narrow.bbox[2] <= right - 10


def test_p04_ass_uses_caption_presets_text_style_and_diacritics(tmp_path: Path) -> None:
    assert caption_preset_base("caption.karaoke") == "Karaoke"
    assert caption_preset_base("caption.lower_third") == "LowerThird"
    assert caption_preset_base("caption.clean") == "Clean"
    assert caption_preset_base("caption.punchy_vi") == "Punchy"
    p = Project(
        project_id="ass_tpl", revision=1,
        canvas={"width": 1080, "height": 1920},  # type: ignore[arg-type]
        timebase={"fps_num": 30, "fps_den": 1},  # type: ignore[arg-type]
        tracks=[
            {"id": "V1", "type": "video", "clips": []},
            {
                "id": "T1", "type": "text", "clips": [{
                    "id": "c1", "asset_id": "", "track_id": "T1",
                    "start_frame": 0, "duration_frames": 60,
                    "text": VI_TEXT, "style_id": "caption.karaoke",
                    "font_family": "DejaVu Sans",
                    "text_style": {
                        "fill": "#FF0055", "outline": "#000000",
                        "outline_px": 5, "position": "bottom",
                    },
                }],
            },
        ],
    )
    out = write_ass(p, tmp_path / "vi.ass")
    assert out is not None
    body = out.read_text(encoding="utf-8")
    assert "Karaoke_DejaVu_Sans" in body
    assert "\\N" in body  # long Vietnamese line wrapped inside safe box
    assert "\\c&H5500FF&" in body  # #FF0055 -> ASS BGR
    for token in ("Ngày 1 ở Đà Lạt", "Việt Nam", "đ ơ ư ă â ê ô"):
        assert token in body.replace("\\N", " ")


# ---------------- idempotent apply / layer replacement ----------------


def test_p04_apply_idempotent_reapply_and_switch_template(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    p, ids, trust = _project_with_base(s, tmp_path, aspect="9:16")
    pid = p.project_id
    kit = {
        "name": "Acme",
        "colors": {"accent": "#FF0055", "primary": "#00C2FF"},
        "fonts": ["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"],
        "logo": {"asset_id": ids["logo"]["asset_id"], "position": "top_right",
                 "width_ratio": 0.14},
        "watermark": {"asset_id": ids["logo"]["asset_id"], "position": "bottom_left",
                      "width_ratio": 0.08},
    }

    # Dry-run validates ops and leaves revision/timeline untouched.
    dry = apply_template(
        s, trust, pid, "talking_head_pro", overrides={"caption_size": 64},
        brand_kit=kit, dry_run=True,
        captions=[{"text": VI_TEXT, "start_frame": 0, "duration_frames": 60}],
    )
    assert dry["revision"] == p.revision and dry["dry_run"] is True
    assert load_project(s, pid).template_id == ""

    first = apply_template(
        s, trust, pid, "talking_head_pro", overrides={"caption_size": 64},
        aspect="9:16", brand_kit=kit,
        captions=[{"text": VI_TEXT, "start_frame": 0, "duration_frames": 60}],
        request_id="p04-apply-1",
    )
    assert first["template_id"] == "talking_head_pro"
    assert first["template_version"] == "1.0.0"
    assert first["effective_params"]["caption_size"] == 64
    proj1 = load_project(s, pid)
    tagged1 = [(t.id, [c.id for c in t.clips]) for t in proj1.tracks if t.template_instance_id]
    assert len(tagged1) == 3  # title, caption, logo tracks
    assert any(role == "logo" for role in
               (c.template_role for t in proj1.tracks for c in t.clips))
    # Brand palette reaches template styles (accent wins over primary alias).
    assert first["components"]["palette"]["accent"] == "#FF0055"
    title_clip = next(c for t in proj1.tracks if t.template_role == "title" for c in t.clips)
    cap = next(c for t in proj1.tracks if t.template_role == "caption" for c in t.clips)
    assert title_clip.text_style["fill"] == "#FF0055"
    assert cap.text_style["font_stack"][0] == "DejaVu Sans"
    manifest = read_manifest(s, pid)
    assert manifest["template_id"] == "talking_head_pro"
    assert manifest["template_version"] == "1.0.0"
    assert manifest["template_instance_id"] == "default"
    assert manifest["template"]["id"] == "talking_head_pro"
    assert manifest["template_params"]["caption_size"] == 64

    # Re-apply the same template: zero duplicate clips/tracks.
    second = apply_template(
        s, trust, pid, "talking_head_pro", overrides={"caption_size": 72},
        brand_kit=kit,
        captions=[{"text": "Xin chào Việt Nam", "start_frame": 0, "duration_frames": 60}],
        request_id="p04-apply-2",
    )
    assert second["revision"] > first["revision"]
    proj2 = load_project(s, pid)
    tagged2 = [(t.id, [c.id for c in t.clips]) for t in proj2.tracks if t.template_instance_id]
    assert tagged2 == tagged1
    assert sum(len(clips) for _, clips in tagged2) == sum(len(clips) for _, clips in tagged1)

    # Switching templates cleanly replaces old template-tagged layers.
    switched = apply_template(
        s, trust, pid, "viral_shorts", brand_kit=kit,
        captions=[{"text": "Xin chào Việt Nam", "start_frame": 0, "duration_frames": 60}],
        request_id="p04-apply-3",
    )
    assert switched["template_id"] == "viral_shorts"
    proj3 = load_project(s, pid)
    assert not any("TALKING" in t.id.upper() for t in proj3.tracks)
    template_tracks = [t for t in proj3.tracks if t.template_instance_id]
    assert len(template_tracks) == 3
    assert all("VIRAL_SHORTS" in t.id.upper() for t in template_tracks)
    track_ids = [t.id for t in proj3.tracks]
    assert len(track_ids) == len(set(track_ids))
    assert read_manifest(s, pid)["template_id"] == "viral_shorts"
    # Base clip untouched.
    assert proj3.track("V1").clips[0].id == "base_clip"


# ---------------- all 10 templates x 3 aspects ----------------


def test_p04_all_ten_templates_render_across_aspects_with_vi_and_logo(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    specs = builtin_registry().list()
    assert len(specs) == 10
    brand = BrandKit(
        name="P04 Brand",
        colors={"accent": Color(hex="#FF0055"), "text": Color(hex="#FFFFFF")},
        fonts=["DejaVu Sans", "Noto Sans", "Be Vietnam Pro"],
        logo=BrandOverlay(asset_id="logo_asset", position="top_right",
                          width_ratio=0.14),
        watermark=BrandOverlay(asset_id="logo_asset", position="bottom_left",
                               width_ratio=0.08),
    )
    for aspect in ("9:16", "16:9", "1:1"):
        # Aspect names contain ':' which is invalid in Windows paths.
        p, ids, trust = _project_with_base(
            s, tmp_path / aspect.replace(":", "x"), aspect=aspect)
        brand = brand.model_copy(update={
            "logo": brand.logo.model_copy(update={"asset_id": ids["logo"]["asset_id"]}) if brand.logo else None,
            "watermark": brand.watermark.model_copy(update={"asset_id": ids["logo"]["asset_id"]}) if brand.watermark else None,
        })
        cache = PreviewFrameCache(s, root=tmp_path / f"cache-{aspect.replace(':', '-')}")
        for spec in specs:
            res = apply_template(
                s, trust, p.project_id, spec.id,
                aspect=aspect, brand_kit=brand,
                captions=[{"text": VI_TEXT, "start_frame": 0, "duration_frames": 50,
                           "lang": "vi"}],
                request_id=f"p04-{aspect}-{spec.id}",
            )
            assert res["template_id"] == spec.id
            assert res["aspect"] == aspect
            assert res["op_count"] <= 200
            # Compilation tags every owned layer/op with template_instance_id.
            compiled = compile_template_for_project(
                load_project(s, p.project_id), spec.id,
                aspect=aspect, brand_kit=brand,
                captions=[{"text": VI_TEXT, "start_frame": 0,
                           "duration_frames": 50, "lang": "vi"}],
                available_assets=[ids["base"]["asset_id"], ids["logo"]["asset_id"]],
            )
            layer_ops = [op for op in compiled.ops if op["op"] in
                         ("add_text", "insert_clip", "add_track")]
            assert layer_ops and all(op["template_instance_id"] == "default"
                                     for op in layer_ops)
            assert compiled.preview["captions"]
            cap_layout = compiled.preview["captions"][0]
            safe = compiled.preview["safe_box"]
            bx0, by0, bx1, by1 = cap_layout["bbox"]
            assert safe[0] <= bx0 <= bx1 <= safe[2]
            assert safe[1] <= by0 <= by1 <= safe[3]
            # Deterministic standalone preview card (Pillow, offline).
            png = render_template_preview(
                spec.id, aspect=aspect, brand_kit=brand,
                captions=[{"text": VI_TEXT, "start_frame": 0,
                           "duration_frames": 50, "lang": "vi"}],
                long_edge=320,
            )
            assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 1000

            # Real project preview frame through the shared evaluator.
            proj = load_project(s, p.project_id)
            frame = render_project_frame(
                s, proj, asset_paths(s, p.project_id),
                get_assets_manifest(s, p.project_id), 12,
                quality="draft", cache=cache, trust_store=trust,
            )
            assert frame.png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
            assert frame.width == ASPECT_DIMS[aspect][0]
            assert frame.height == ASPECT_DIMS[aspect][1]


# ---------------- E2E: create -> apply -> override -> switch -> PNG -> MP4 ----------------


def test_p04_e2e_apply_override_switch_inspect_and_export(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    p, ids, trust = _project_with_base(s, tmp_path, aspect="9:16")
    pid = p.project_id
    kit = {
        "name": "E2E",
        "colors": {"accent": "#FFAA00"},
        "fonts": ["DejaVu Sans", "Noto Sans"],
        "logo": {"asset_id": ids["logo"]["asset_id"]},
    }
    r1 = apply_template(
        s, trust, pid, "talking_head_pro", overrides={"title_text": "Tiêu đề mới"},
        brand_kit=kit,
        captions=[{"text": "Ngày 1 ở Đà Lạt — đ ơ ư ă â ê ô", "start_frame": 0,
                   "duration_frames": 60}],
        request_id="p04-e2e-1",
    )
    assert r1["revision"] > p.revision
    png, meta = preview_template(
        "talking_head_pro", aspect="9:16", overrides={"title_text": "Tiêu đề mới"},
        brand_kit=kit, long_edge=240,
    )
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert meta["preview"]["title"]["lines"]

    r2 = apply_template(
        s, trust, pid, "vietnamese_karaoke", brand_kit=kit,
        captions=[{
            "text": "Xin chào Việt Nam", "start_frame": 0, "duration_frames": 60,
            "lang": "vi",
            "words": [
                {"text": "Xin", "start_ms": 0, "end_ms": 300},
                {"text": "chào", "start_ms": 300, "end_ms": 650},
                {"text": "Việt", "start_ms": 650, "end_ms": 1000},
                {"text": "Nam", "start_ms": 1000, "end_ms": 1400},
            ],
        }],
        request_id="p04-e2e-2",
    )
    assert r2["template_id"] == "vietnamese_karaoke"
    proj = load_project(s, pid)
    frame = render_project_frame(
        s, proj, asset_paths(s, pid), get_assets_manifest(s, pid), 5,
        quality="draft", cache=PreviewFrameCache(s, root=tmp_path / "e2e-cache"),
        trust_store=trust,
    )
    assert frame.png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    from vidcraft.mcp.tools.render import render_export_impl
    from vidcraft.storage.jobs import wait_job

    exp = render_export_impl(
        s, trust, pid, strict=False, commercial=None,
        allow_fallbacks=[], revision=proj.revision,
    )
    assert exp["ok"], exp
    data = exp.get("data") or {}
    job = data.get("job") or data
    if job.get("job_id") and job.get("status") in ("queued", "running"):
        job = wait_job(s, pid, job["job_id"], wait_ms=30_000)
    assert job.get("status") == "completed", job
    out = Path((job.get("artifacts") or {}).get("export") or "")
    assert out.is_file() and out.stat().st_size > 1000


# ---------------- resource dedup + MCP/Simple wiring ----------------


def test_p04_canonical_resource_loader_and_wiring(tmp_path: Path) -> None:
    fmt = load_yaml_resource("formats.yaml")
    assert isinstance(fmt, dict) and "short_vertical" in fmt
    effects = load_yaml_resource("effects.yaml", many=True)
    assert isinstance(effects, list) and len(effects) > 10
    assert packaged_yaml("formats.yaml") is not None
    repo = Path(__file__).resolve().parents[1]
    assert packaged_yaml("formats.yaml").resolve() == (
        repo / "src" / "vidcraft" / "resources" / "formats.yaml"
    ).resolve()

    s = _settings(tmp_path)
    p, _ids, trust = _project_with_base(s, tmp_path, aspect="16:9")
    svc = SimpleToolsService(get_settings=lambda: s, get_trust_store=lambda: trust)
    listed = svc.video_project(action="template_list")
    assert listed["ok"] and len(listed["data"]["templates"]) == 10

    opened = svc.video_project(action="open", project_id=p.project_id)
    sid = opened["session_id"]
    applied = svc.video_project(
        action="apply_template", session_id=sid, template_id="Clean Tutorial",
        template_params={"caption_size": 54}, aspect="16:9",
        captions=[{"text": "Xin chào Việt Nam", "start_sec": 0.0,
                   "end_sec": 1.5, "lang": "vi"}],
    )
    assert applied["ok"], applied
    assert applied["data"]["template_id"] == "clean_tutorial"
    assert applied["data"]["template_version"] == "1.0.0"
    saved_kit = svc.video_project(
        action="brand_kit_set", session_id=sid,
        brand_kit={"name": "Simple Kit", "colors": {"accent": "#00FFAA"}},
    )
    assert saved_kit["ok"] and saved_kit["data"]["brand_kit"]["name"] == "Simple Kit"
    fetched = svc.video_project(action="brand_kit_get", session_id=sid)
    assert fetched["ok"] and fetched["data"]["brand_kit"]["name"] == "Simple Kit"

    # Full Mode project_maintain actions also wired without adding a 43rd tool.
    listed_full = project_maintain_impl(
        s, MaintainIn(action="template_list", project_id=p.project_id),
    )
    assert listed_full["ok"]
    info = project_maintain_impl(
        s, MaintainIn(project_id=p.project_id, action="template_inspect",
                      template_id="viral_shorts", aspect="9:16"),
    )
    assert info["ok"] and info["data"]["id"] == "viral_shorts"
    manifest = read_manifest(s, p.project_id)
    assert manifest["template_id"] == "clean_tutorial"
    assert manifest["brand_kit"]["name"] == "Simple Kit"
    # list_templates service payload remains JSON-safe.
    assert json.dumps(list_templates(), ensure_ascii=False)
