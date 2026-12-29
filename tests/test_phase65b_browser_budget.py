"""Phase 6.5B: sandbox CPU/wall budget scaling for long VCM frame loops.

These tests are deterministic and never launch Chromium. They pin the budget
formula/bounds, the two VCM render paths that apply it (H1/H2 alpha loop and
H3 frame-fx loop), and executor cleanup when a long loop fails mid-way.
"""
from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from pydantic import ValidationError

from vidcraft.domain.errors import DomainError, err
from vidcraft.render import codevideo_render
from vidcraft.render import vcm_frame_fx
from vidcraft.render.browser_executor import (
    Rational,
    SandboxProfile,
    scale_sandbox_for_frames,
)
from vidcraft.settings import Settings


def _png_bytes(width: int = 16, height: int = 16) -> bytes:
    image = Image.new("RGBA", (width, height), (10, 20, 30, 128))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_scale_sandbox_for_frames_grows_long_1080p_render():
    base = SandboxProfile()
    scaled = scale_sandbox_for_frames(
        base, frames=900, width=1920, height=1080)
    assert scaled is not None
    # 900 * 0.75 CPU-s/frame and 900 * 1.0 wall-s/frame at 1080p reference.
    assert scaled.cpu_sec == 675
    assert scaled.wall_seconds == 900
    assert scaled.helper == base.helper
    assert scaled.policy == base.policy
    assert scaled.user == base.user
    assert scaled.no_net is True
    assert scaled.memory_mb == base.memory_mb
    assert scaled.max_processes == base.max_processes
    assert scaled.max_file_mb == base.max_file_mb
    assert scaled.cpu_quota_pct == base.cpu_quota_pct


def test_scale_sandbox_for_frames_short_render_keeps_defaults():
    base = SandboxProfile(policy="ISOLATION_BEST_EFFORT")
    scaled = scale_sandbox_for_frames(
        base, frames=60, width=1920, height=1080)
    assert scaled == base


def test_scale_sandbox_for_frames_scales_area_and_never_shrinks_explicit():
    base = SandboxProfile()
    hd = scale_sandbox_for_frames(base, frames=900, width=1920, height=1080)
    uhd = scale_sandbox_for_frames(base, frames=900, width=3840, height=2160)
    assert hd is not None and uhd is not None
    assert uhd.cpu_sec == 2700  # 4x pixel area
    assert uhd.wall_seconds == 3600  # clamped to the hard ceiling
    explicit = SandboxProfile(
        helper="bwrap", cpu_sec=900, wall_seconds=1200, memory_mb=1024,
        max_processes=32, max_file_mb=256, cpu_quota_pct=150)
    kept = scale_sandbox_for_frames(
        explicit, frames=30, width=1920, height=1080)
    assert kept == explicit


def test_scale_sandbox_for_frames_hard_ceiling_and_none():
    base = SandboxProfile(policy="ISOLATION_REQUIRED")
    capped = scale_sandbox_for_frames(
        base, frames=100_000, width=3840, height=2160)
    assert capped is not None
    assert capped.cpu_sec == 3600
    assert capped.wall_seconds == 3600
    assert SandboxProfile().model_config["frozen"] is True
    with pytest.raises(ValidationError):
        SandboxProfile(cpu_sec=3601)
    with pytest.raises(ValidationError):
        SandboxProfile(wall_seconds=3601)
    assert scale_sandbox_for_frames(None, frames=900, width=1920, height=1080) is None
    assert scale_sandbox_for_frames(base, frames=0, width=1920, height=1080) is base


def test_render_alpha_overlay_scales_sandbox_and_closes_on_failure(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    s = Settings(data_dir=tmp_path / "workspace")
    seen: dict[str, object] = {}

    class _FakeExecutor:
        def __init__(self, composition, entry, **kwargs):
            seen["sandbox"] = kwargs["sandbox"]
            seen["closed"] = 0

        def start(self):
            seen["started"] = True

        def render(self, frame, props=None, media=None):
            seen["frames"] = int(seen.get("frames", 0)) + 1
            if frame == 0:
                return SimpleNamespace(png=_png_bytes())
            raise err("BROWSER_RENDER_FAILED", "boom", location={"frame": frame})

        def close(self):
            seen["closed"] = int(seen.get("closed", 0)) + 1

    profile = SandboxProfile(helper="bwrap", policy="ISOLATION_BEST_EFFORT")
    monkeypatch.setattr(
        codevideo_render, "_resolve_isolation",
        lambda settings, sandbox: (sandbox, {"enforced": True}),
    )
    monkeypatch.setattr(codevideo_render, "BrowserExecutor", _FakeExecutor)
    with pytest.raises(DomainError) as caught:
        codevideo_render._render_alpha_overlay(
            s,
            tmp_path / "composition",
            "index.html",
            width=1920,
            height=1080,
            project_fps=Rational(num=30, den=1),
            composition_fps=Rational(num=30, den=1),
            frames=list(range(900)),
            props={},
            out_dir=tmp_path / "out",
            sandbox=profile,
        )
    assert caught.value.payload["code"] == "BROWSER_RENDER_FAILED"
    assert seen["started"] is True
    assert seen["frames"] == 2  # failed on the second frame, not 900 loops
    assert seen["closed"] == 1
    passed = seen["sandbox"]
    assert isinstance(passed, SandboxProfile)
    assert passed.cpu_sec == 675
    assert passed.wall_seconds == 900
    assert passed.helper == profile.helper
    assert passed.no_net is True


def test_render_alpha_overlay_success_closes_executor(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    s = Settings(data_dir=tmp_path / "workspace")
    seen: dict[str, object] = {}

    class _FakeExecutor:
        def __init__(self, composition, entry, **kwargs):
            seen["sandbox"] = kwargs["sandbox"]
            seen["closed"] = 0

        def start(self):
            seen["started"] = True

        def render(self, frame, props=None, media=None):
            seen["frames"] = int(seen.get("frames", 0)) + 1
            return SimpleNamespace(png=_png_bytes())

        def close(self):
            seen["closed"] = int(seen.get("closed", 0)) + 1

    def fake_encode(settings, frame_dir, pattern, num, den, overlay, timeout=0):
        seen["encoded_frames"] = len(list(Path(frame_dir).glob("frame_*.png")))
        seen["encode_timeout"] = timeout
        Path(overlay).write_bytes(b"qtrle")
        return Path(overlay)

    monkeypatch.setattr(
        codevideo_render, "_resolve_isolation",
        lambda settings, sandbox: (sandbox, {"enforced": True}),
    )
    monkeypatch.setattr(codevideo_render, "BrowserExecutor", _FakeExecutor)
    monkeypatch.setattr(
        codevideo_render.ffmpeg_backend, "encode_alpha_png_sequence", fake_encode)
    profile = SandboxProfile(helper="bwrap", policy="ISOLATION_BEST_EFFORT")
    overlay = codevideo_render._render_alpha_overlay(
        s,
        tmp_path / "composition",
        "index.html",
        width=1920,
        height=1080,
        project_fps=Rational(num=30, den=1),
        composition_fps=Rational(num=30, den=1),
        frames=[0, 1],
        props={},
        out_dir=tmp_path / "out",
        sandbox=profile,
    )
    assert overlay.is_file()
    assert seen["started"] is True
    assert seen["frames"] == 2
    assert seen["closed"] == 1
    assert seen["encoded_frames"] == 2
    passed = seen["sandbox"]
    assert isinstance(passed, SandboxProfile)
    assert passed.cpu_sec == 120 and passed.wall_seconds == 300


def test_frame_fx_sequence_scales_opaque_budget(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}

    class _FakeExecutor:
        def __init__(self, *args, **kwargs):
            captured["sandbox"] = kwargs["sandbox"]

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            captured["closed"] = True
            return False

    monkeypatch.setattr(vcm_frame_fx, "BrowserExecutor", _FakeExecutor)
    profile = SandboxProfile(
        helper="none", policy="TRUSTED_LOCAL_ONLY", wall_seconds=300)
    author_js = "window.VidCraftFx = { render() {} };"
    with vcm_frame_fx.frame_fx_sequence(
        width=1920,
        height=1080,
        fps=Rational(num=30, den=1),
        author_js=author_js,
        slots=("a",),
        props={},
        sandbox=profile,
        duration_frames=900,
    ):
        pass
    assert captured["closed"] is True
    passed = captured["sandbox"]
    assert isinstance(passed, SandboxProfile)
    assert passed.cpu_sec == 675
    assert passed.wall_seconds == 900
    assert passed.helper == "none"
    assert passed.policy == "TRUSTED_LOCAL_ONLY"
    assert passed.no_net is True


def test_frame_fx_sequence_single_frame_keeps_profile(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}

    class _FakeExecutor:
        def __init__(self, *args, **kwargs):
            captured["sandbox"] = kwargs["sandbox"]

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            captured["closed"] = True
            return False

    monkeypatch.setattr(vcm_frame_fx, "BrowserExecutor", _FakeExecutor)
    profile = SandboxProfile(
        helper="none", policy="TRUSTED_LOCAL_ONLY", wall_seconds=300)
    with vcm_frame_fx.frame_fx_sequence(
        width=1920,
        height=1080,
        fps=Rational(num=30, den=1),
        author_js="window.VidCraftFx = { render() {} };",
        slots=("a",),
        props={},
        sandbox=profile,
    ):
        pass
    assert captured["closed"] is True
    passed = captured["sandbox"]
    assert isinstance(passed, SandboxProfile)
    assert passed.cpu_sec == profile.cpu_sec
    assert passed.wall_seconds == profile.wall_seconds


def test_frame_fx_sequence_trusted_local_only_materializes_no_sandbox(
        monkeypatch: pytest.MonkeyPatch):
    """An explicitly resolved unisolated policy must not re-enable bwrap."""
    from vidcraft.settings import Settings

    captured: dict[str, object] = {}

    class _FakeExecutor:
        def __init__(self, *args, **kwargs):
            captured["sandbox"] = kwargs["sandbox"]

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(vcm_frame_fx, "BrowserExecutor", _FakeExecutor)
    s = Settings(data_dir="/tmp/opencode/phase65b-trusted-ws",
                 browser_isolation="TRUSTED_LOCAL_ONLY")
    with vcm_frame_fx.frame_fx_sequence(
        width=64, height=64, fps=Rational(num=30, den=1),
        author_js="window.VidCraftFx = { render() {} };",
        slots=("a",), props={}, settings=s, duration_frames=4,
    ):
        pass
    passed = captured["sandbox"]
    assert isinstance(passed, SandboxProfile)
    assert passed.helper == "none"
    assert passed.policy == "TRUSTED_LOCAL_ONLY"


def test_frame_fx_prepare_forwards_settings(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """H3 preparation must forward Settings so TRUSTED_LOCAL_ONLY is honored.

    ``_resolve_isolation`` returns ``None`` for TRUSTED_LOCAL_ONLY; the
    sequence entrypoint materializes that policy (covered by the test above).
    Without ``settings`` being forwarded, it would re-resolve env defaults.
    """
    from types import SimpleNamespace

    from vidcraft.render import codevideo_fx

    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),),
                 browser_isolation="TRUSTED_LOCAL_ONLY")
    comp = tmp_path / "composition"
    comp.mkdir()
    (comp / "fx.html").write_text(
        "<!doctype html><script>window.VidCraftFx={render(){}};</script>",
        encoding="utf-8")
    asset = tmp_path / "frame.png"
    asset.write_bytes(_png_bytes())

    manifest = SimpleNamespace(media_bindings=[])
    entrypoint = SimpleNamespace(
        id="fx", entry="fx.html",
        input_ports=[SimpleNamespace(name="a", required=True,
                                     type="video_frame")],
    )
    ref = SimpleNamespace(bindings={"a": "blue"}, props={},
                          local_offset_frames=0)
    original = SimpleNamespace(id="fx1", duration_frames=2, src_in=0,
                               vcm=ref, enabled=True, track_id=None)
    fake_project = SimpleNamespace(transitions=[], tracks=[])

    seen: dict[str, object] = {}
    sentinel = RuntimeError("stop after sequence capture")

    class _FakeSequence:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            def _render(*_a, **_kw):
                raise sentinel
            return _render

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(codevideo_fx, "_composition_dir",
                        lambda *_a, **_kw: comp)
    monkeypatch.setattr(codevideo_fx, "_decode_fx_inputs",
                        lambda *_a, **_kw: iter([b""]))
    monkeypatch.setattr(codevideo_render, "frame_fx_sequence", _FakeSequence)

    with pytest.raises(RuntimeError, match="stop after sequence capture"):
        codevideo_fx._prepare_frame_fx(
            s,
            project=fake_project,
            original=original,
            ref=ref,
            manifest=manifest,
            entrypoint=entrypoint,
            role="effect",
            package=tmp_path / "pkg.vcm",
            package_sha="0" * 64,
            assets={"blue": asset},
            meta={"blue": {"kind": "image", "sha256": "a" * 64}},
            project_fps_frac=codevideo_render.Fraction(30, 1),
            width=64, height=64,
        )
    assert seen.get("settings") is s
    assert seen["sandbox"] is None


def test_render_alpha_overlay_materializes_resolved_no_sandbox(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """H1/H2 export under TRUSTED_LOCAL_ONLY must pass helper=none explicitly."""
    from vidcraft.render import codevideo_render
    from vidcraft.settings import Settings

    captured: dict[str, object] = {}
    comp = tmp_path / "composition"
    comp.mkdir()
    (comp / "index.html").write_text("<!doctype html>", encoding="utf-8")
    out_dir = tmp_path / "out"

    class _FakeExecutor:
        def __init__(self, *args, **kwargs):
            captured["sandbox"] = kwargs["sandbox"]

        def start(self):
            raise RuntimeError("stop after sandbox capture")

        def close(self):
            return None

    monkeypatch.setattr(codevideo_render, "BrowserExecutor", _FakeExecutor)
    monkeypatch.setattr(codevideo_render, "scale_sandbox_for_frames",
                        lambda sb, **kw: sb)
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),),
                 browser_isolation="TRUSTED_LOCAL_ONLY")
    with pytest.raises(RuntimeError, match="stop after sandbox capture"):
        codevideo_render._render_alpha_overlay(
            s, comp, "index.html", width=64, height=64,
            project_fps=codevideo_render.Rational(num=30, den=1),
            composition_fps=codevideo_render.Rational(num=30, den=1),
            frames=[0], props={}, out_dir=out_dir,
        )
    passed = captured["sandbox"]
    assert isinstance(passed, SandboxProfile)
    assert passed.helper == "none"
    assert passed.policy == "TRUSTED_LOCAL_ONLY"
