"""Wave-2 VCM audit (H): deterministic build, hash trust, sandbox, blocked surfaces.

Characterization tests: they pin the *current, verified* honest behavior so
future changes must update these files deliberately. No browser, no network,
no ffmpeg — trust/build/contract checks are pure Python.

Covered here (fast, hermetic):
* deterministic packaging — rebuild twice, identical sha + lock;
* hash verification — a changed package hash is automatically untrusted;
* trust boundary — ``trust_request`` never grants; approval is CLI-only and
  the MCP ``codevideo`` action set has no approve path;
* preview/render trust gate — untrusted packages are refused *before* any
  browser starts and write nothing;
* sandbox flags — probes report build/render/sandbox status read-only;
* blocked surfaces — TS without toolchain (NEEDS_EXTRA, writes nothing),
  effect/transition roles + frame inputs + premultiplied/non-sRGB
  (UNSUPPORTED), no TTS/3D backend (honest NEEDS_EXTRA/UNSUPPORTED).

Heavier paths (real Chromium render, real slot compositing, fixed esbuild
argv, lifecycle-script refusal) are covered by the existing suites cited in
each test's docstring and are not duplicated here.
"""

from __future__ import annotations

import ast
import inspect
import json
import typing
from pathlib import Path
from types import SimpleNamespace

import pytest

from vidcraft.codevideo.build import build_module, requires_toolchain
from vidcraft.codevideo.package import inspect_package
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.mcp.contracts import CodeVideoIn
from vidcraft.settings import Settings

SRC = Path(__file__).resolve().parents[1] / "src" / "vidcraft"


def _manifest_data(module_id: str = "org.vidcraft.tests.wave2") -> dict:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "0.1.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {
            "width": 1280, "height": 720,
            "fps": {"num": 30, "den": 1}, "duration_frames": 60,
        },
        "entrypoints": [
            {
                "id": "main", "role": "overlay", "entry": "src/index.html",
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output"],
        "license": "Apache-2.0",
    }


def _write_plain(root: Path) -> Path:
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(_manifest_data()), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    return root


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))


# ---------------------------------------------------------------------------
# deterministic packaging + hash verification
# ---------------------------------------------------------------------------

def test_rebuild_twice_is_bit_identical(tmp_path: Path) -> None:
    """Same tree + same toolchain ⇒ same bytes: sha, source_tree_hash and
    the regenerated lockfile are identical across rebuilds.
    (Full determinism incl. zip entry order: tests/test_codevideo_build.py
    ::test_plain_package_builds_deterministically.)"""
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")
    first = build_module(s, source, out_path=tmp_path / "a.vcm")
    second = build_module(s, source, out_path=tmp_path / "b.vcm", force=True)
    assert second["sha256"] == first["sha256"]
    assert second["source_tree_hash"] == first["source_tree_hash"]
    assert second["lock"] == first["lock"]
    assert inspect_package(tmp_path / "b.vcm")["sha256"] == first["sha256"]


def test_changed_package_hash_is_automatically_untrusted(tmp_path: Path) -> None:
    """Trust is per-hash: approving build N never trusts build N+1, and a
    one-byte content change yields a different (untrusted) sha."""
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "mod")
    first = build_module(s, source, out_path=tmp_path / "a.vcm")
    store = TrustStore(tmp_path / "trust.json")
    store.approve(first["sha256"], package_id="org.vidcraft.tests.wave2")
    assert store.is_trusted(first["sha256"])

    (source / "src" / "index.html").write_text(
        "<!doctype html><div id=stage2></div>", encoding="utf-8")
    second = build_module(s, source, out_path=tmp_path / "b.vcm")
    assert second["sha256"] != first["sha256"]
    assert not store.is_trusted(second["sha256"])
    assert store.is_trusted(first["sha256"])  # the old approval still holds


# ---------------------------------------------------------------------------
# trust boundary: no MCP auto-approve
# ---------------------------------------------------------------------------

def test_trust_request_never_grants_and_revoke_removes(tmp_path: Path) -> None:
    """``request()`` only queues ``pending``; only the human ``approve()``
    path grants trust; ``revoke()`` removes it. (Service-level: no MCP
    approve exists — see the action-set test below.)"""
    store = TrustStore(tmp_path / "trust.json")
    sha = "sha256:" + "c" * 64
    assert not store.is_trusted(sha)
    store.request("org.example.mod", sha)
    assert not store.is_trusted(sha)
    assert store.status()["pending"] != []
    store.approve(sha, package_id="org.example.mod")
    assert store.is_trusted(sha)
    assert store.revoke(sha) is True
    assert not store.is_trusted(sha)


def test_mcp_codevideo_action_set_has_no_approve_path() -> None:
    """The MCP contract literally cannot express approval: the action enum
    is validate/describe/library/build/trust_request/trust_status/preview/model_scene,
    the tool handler serves exactly those, and neither the tool nor the
    server ever calls ``TrustStore.approve`` (CLI/GUI-only)."""
    action_ann = CodeVideoIn.model_fields["action"].annotation
    assert set(typing.get_args(action_ann)) == {
        "validate", "describe", "library", "build", "scaffold",
        "trust_request", "trust_status", "preview", "model_scene",
        "remotion_status", "remotion_build", "remotion_preview",
        "remotion_player", "remotion_render",
    }
    tool_src = (SRC / "mcp" / "tools" / "codevideo.py").read_text(encoding="utf-8")
    handled = set(__import__("re").findall(r'inp\.action\s*==\s*"([^"]+)"', tool_src))
    assert handled == set(typing.get_args(action_ann))
    for path in (SRC / "mcp" / "tools" / "codevideo.py", SRC / "mcp" / "server.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        approves = [n for n in ast.walk(tree)
                    if isinstance(n, ast.Attribute) and n.attr == "approve"]
        assert approves == [], f"{path.name} can approve trust — boundary hole"


def test_preview_refuses_untrusted_package_before_browser(tmp_path: Path) -> None:
    """Pending trust is not enough and preview never self-approves: the
    refusal happens before any browser starts and writes no artifact.
    (Decodable-PNG and entrypoint paths: tests/test_codevideo_preview.py.)"""
    from vidcraft.app.codevideo import preview_codevideo

    s = _settings(tmp_path)
    package = tmp_path / "mod.vcm"
    build_module(s, _write_plain(tmp_path / "mod"), out_path=package)
    info = inspect_package(package)
    store = TrustStore(tmp_path / "trust.json")
    store.request("org.vidcraft.tests.wave2", info["sha256"])  # pending ≠ approved
    with pytest.raises(DomainError) as exc:
        preview_codevideo(s, package, trust_store=store)
    assert exc.value.payload.get("code") == "VCM_UNTRUSTED"
    assert list((tmp_path / "ws").rglob("*.png")) == []


# ---------------------------------------------------------------------------
# sandbox flags (report-only probes; Chromium sandbox active; OS helper separate)
# ---------------------------------------------------------------------------

def test_sandbox_status_is_reported_not_silent(tmp_path: Path) -> None:
    """Build/render probes report ``configured`` + ``reason`` read-only; the
    OS helper mapping is deterministic per platform; the executor takes an
    explicit sandbox profile (default run = Chromium's own sandbox, OS
    wrapping opt-in). (Full runs: tests/test_sandbox.py.)"""
    from vidcraft.codevideo import runtime
    from vidcraft.render.browser_executor import BrowserExecutor

    build = runtime.probe_build()
    assert set(build) >= {"configured", "reason"}
    assert isinstance(build["configured"], bool)
    render = runtime.probe_render(platform="win32")  # deterministic override
    assert set(render) >= {"configured", "sandbox", "reason"}
    assert render["sandbox"] is None  # no Windows helper is shipped yet
    assert isinstance(render["reason"], str) and render["reason"]
    assert "sandbox" in inspect.signature(BrowserExecutor.__init__).parameters
    _ = tmp_path  # probes take no workspace paths; nothing secret leaks


# ---------------------------------------------------------------------------
# blocked surfaces stay honest
# ---------------------------------------------------------------------------

def test_typescript_without_toolchain_is_needs_extra_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A TS source with no toolchain available ⇒ NEEDS_EXTRA naming the real
    cause (``src/app.ts``), and nothing is written. (Argv pinning, worker
    determinism, config/lifecycle refusal:
    tests/test_vcm_build.py + tests/test_codevideo_build.py.)"""
    from vidcraft.codevideo import runtime as _runtime
    from vidcraft.codevideo.worker import toolchain as _toolchain
    from vidcraft.domain.errors import err as _err

    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "tsmod")
    (source / "src" / "app.ts").write_text("export const x: number = 1;\n", encoding="utf-8")
    reasons = requires_toolchain(source)
    assert any("src/app.ts" in r for r in reasons)
    # This host ships a toolchain, so force the missing-toolchain path the
    # same way the unit suite does: both the gate probe and the worker probe.
    monkeypatch.setattr(_runtime, "probe_build",
                        lambda: {"configured": False, "reason": "no node on PATH"})
    monkeypatch.setattr(_toolchain, "probe_toolchain",
                        lambda: (_ for _ in ()).throw(
                            _err("NEEDS_EXTRA", "esbuild host binary is not on PATH")))
    out = tmp_path / "tsmod.vcm"
    with pytest.raises(DomainError) as exc:
        build_module(s, source, out_path=out)
    assert exc.value.payload.get("code") == "NEEDS_EXTRA"
    assert not out.exists()


def test_package_json_build_script_is_needs_extra(tmp_path: Path) -> None:
    """``package.json`` build scripts imply an arbitrary runner the worker
    will never execute: NEEDS_EXTRA even when a toolchain exists."""
    s = _settings(tmp_path)
    source = _write_plain(tmp_path / "npmod")
    (source / "package.json").write_text(
        json.dumps({"name": "m", "scripts": {"build": "vite build"}}), encoding="utf-8")
    assert any("package.json" in r for r in requires_toolchain(source))
    with pytest.raises(DomainError) as exc:
        build_module(s, source, out_path=tmp_path / "npmod.vcm")
    assert exc.value.payload.get("code") == "NEEDS_EXTRA"
    assert not (tmp_path / "npmod.vcm").exists()


def _overlay_entrypoint(role: str, **kwargs) -> SimpleNamespace:
    ports = kwargs.pop("input_ports", [])
    outputs = kwargs.pop("output_ports",
                         [SimpleNamespace(name="rgba", type="video_frame")])
    return SimpleNamespace(id="main", role=role, entry="src/index.html",
                           input_ports=ports, output_ports=outputs, **kwargs)


def _overlay_manifest(**kwargs) -> SimpleNamespace:
    canvas = kwargs.pop("canvas", SimpleNamespace(alpha_mode="straight",
                                                  color_space="srgb"))
    return SimpleNamespace(canvas=canvas, **kwargs)


def test_effect_and_transition_roles_use_frame_fx() -> None:
    """Pixel-input roles render through the H3 frame-input pipeline: they
    are advertised with the frame-fx executor, and the contract accepts
    exact port counts while rejecting wrong ones as UNSUPPORTED."""
    from vidcraft.render.codevideo_render import (
        role_capability,
        supported_roles,
        validate_entrypoint_contract,
    )

    assert "effect" in supported_roles() and "transition" in supported_roles()
    for role in ("effect", "transition"):
        capability = role_capability(role)
        assert capability["advertised"] is True
        assert capability["executor"] == "frame-fx"
    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(
            _overlay_manifest(), _overlay_entrypoint("effect"), clip_id="c1")
    assert exc.value.payload.get("code") == "UNSUPPORTED"


def test_frame_inputs_premultiplied_and_non_srgb_are_unsupported() -> None:
    """H1/H2 execute straight-alpha sRGB overlays only. Required frame
    inputs, premultiplied alpha and non-sRGB canvases are UNSUPPORTED with a
    named reason — never composited wrong."""
    from vidcraft.render.codevideo_render import validate_entrypoint_contract

    frame_port = SimpleNamespace(name="footage", type="video_frame", required=True)
    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(
            _overlay_manifest(), _overlay_entrypoint("overlay", input_ports=[frame_port]),
            clip_id="c1")
    assert exc.value.payload.get("code") == "UNSUPPORTED"

    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(
            _overlay_manifest(canvas=SimpleNamespace(alpha_mode="premultiplied",
                                                    color_space="srgb")),
            _overlay_entrypoint("overlay"), clip_id="c1")
    assert exc.value.payload.get("code") == "UNSUPPORTED"

    with pytest.raises(DomainError) as exc:
        validate_entrypoint_contract(
            _overlay_manifest(canvas=SimpleNamespace(alpha_mode="straight",
                                                    color_space="rec709")),
            _overlay_entrypoint("overlay"), clip_id="c1")
    assert exc.value.payload.get("code") == "UNSUPPORTED"


def test_vcm_roles_and_optional_tts_advertise_only_backed_capabilities(monkeypatch) -> None:
    """Browser roles use actual executors. The optional TTS adapter reports
    its comparison tier and requires an installed engine."""
    from vidcraft.ai.registry import Registry
    from vidcraft.ai.tts_espeak import EspeakNgTts
    from vidcraft.render.codevideo_render import ROLE_EXECUTORS, supported_roles

    assert ROLE_EXECUTORS["effect"] == "frame-fx"
    assert ROLE_EXECUTORS["transition"] == "frame-fx"
    assert set(supported_roles()) <= {
        "scene", "video_source", "overlay", "title", "generator",
        "composition", "audio_visualizer", "effect", "transition",
    }
    monkeypatch.setattr(EspeakNgTts, "available", lambda _engine: False)
    registry = Registry()
    comparison = registry.get("tts", "espeak-ng")
    assert comparison is not None
    assert comparison.handler.capabilities.quality == "comparison"
    with pytest.raises(DomainError) as exc:
        registry.resolve("tts", "espeak-ng")
    assert exc.value.payload.get("code") == "NEEDS_EXTRA"
    with pytest.raises(DomainError) as exc:
        registry.resolve("3d")
    assert exc.value.payload.get("code") in {"NEEDS_EXTRA", "UNSUPPORTED"}


def test_h2_media_slots_are_typed_and_execute_host_decoded() -> None:
    """H2 video slots execute (host-decoded frames as data URIs), gated by
    the typed binding check: unknown ports and kind mismatches are
    PORT_MISMATCH, missing required ports are MISSING_BINDING.
    (End-to-end slot compositing: tests/test_vcm_media_slots.py.)"""
    from vidcraft.render.videoslot import bind_slots

    declared = [SimpleNamespace(name="product_video", type="video_slot", required=True)]
    bound = bind_slots(declared, {"product_video": "asset_vid"},
                       {"asset_vid": "video"}, clip_id="c1")
    assert [(b.name, b.asset_id) for b in bound] == [("product_video", "asset_vid")]

    with pytest.raises(DomainError) as exc:
        bind_slots(declared, {"nope": "asset_vid"}, {"asset_vid": "video"}, clip_id="c1")
    assert exc.value.payload.get("code") == "PORT_MISMATCH"

    with pytest.raises(DomainError) as exc:
        bind_slots(declared, {"product_video": "asset_img"}, {"asset_img": "image"},
                   clip_id="c1")
    assert exc.value.payload.get("code") == "PORT_MISMATCH"

    with pytest.raises(DomainError) as exc:
        bind_slots(declared, {}, {}, clip_id="c1")
    assert exc.value.payload.get("code") == "MISSING_BINDING"
