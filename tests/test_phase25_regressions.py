"""Phase 2.5 Workstream A regressions: native font verification and FFmpeg cleanup."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from PIL import ImageFont

from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.render import design_tokens, ffmpeg_backend, qa


def _text_project(family: str = "") -> Project:
    track = Track(id="T1", type="text", clips=[Clip(
        id="cap_1", asset_id="", track_id="T1", start_frame=0,
        duration_frames=30, text="Xin chào", font_family=family)])
    video = Track(id="V1", type="video")
    return Project(
        project_id="phase25_fonts",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=320, height=180),
        tracks=[video, track],
    )


def _first_system_font() -> Path:
    for root in design_tokens.system_font_dirs():
        if root.is_dir():
            for suffix in ("*.ttf", "*.otf"):
                found = next(iter(sorted(root.rglob(suffix))), None)
                if found is not None:
                    return found
    pytest.skip("no system TTF/OTF available for font verification fixture")


def test_native_font_scan_verifies_without_fc_list(tmp_path, monkeypatch) -> None:
    source = _first_system_font()
    monkeypatch.setattr(design_tokens, "system_font_dirs", lambda: (tmp_path,))
    design_tokens._native_font_families.cache_clear()
    monkeypatch.setattr(shutil, "which", lambda name: None)
    try:
        # Empty font dir: no verifier can confirm fonts -> strict FONT_UNVERIFIED.
        findings = qa._check_fonts(_text_project(), None)
        assert findings and findings[0].startswith("FONT_UNVERIFIED")

        font_copy = tmp_path / source.name
        shutil.copyfile(source, font_copy)
        family = ImageFont.truetype(str(font_copy), 12).getname()[0]
        design_tokens._native_font_families.cache_clear()

        class _Settings:
            caption_fonts = (family,)

        assert qa._check_fonts(_text_project(), _Settings()) == []

        missing = _text_project("NoSuchFont_Phase25")
        findings = qa._check_fonts(missing, _Settings())
        assert findings == [
            "FONT_CLIP_UNRESOLVED: caption family 'NoSuchFont_Phase25' matches no "
            "project font and no system face; libass will substitute silently"
        ]
    finally:
        design_tokens._native_font_families.cache_clear()


def test_font_family_matching_is_exact(monkeypatch) -> None:
    monkeypatch.setattr(qa, "_system_font_families", lambda: {"arial"})

    class _Settings:
        caption_fonts = ("Arial",)

    findings = qa._check_fonts(_text_project("Arial Black"), _Settings())
    assert findings and findings[0].startswith("FONT_CLIP_UNRESOLVED")


def test_ffmpeg9_aac_coder_workaround() -> None:
    assert ffmpeg_backend._aac_coder_args(8) == []
    assert ffmpeg_backend._aac_coder_args(9) == ["-aac_coder", "twoloop"]
    assert ffmpeg_backend._aac_audio_opts({"acodec": "aac"}, 9)["aac_coder"] == "twoloop"
    assert ffmpeg_backend._aac_audio_opts({"acodec": "aac"}, 8) == {"acodec": "aac"}


def test_remotion_preflight_does_not_require_vcm_chromium(monkeypatch) -> None:
    from vidcraft.domain.models import VcmRef

    clip = Clip(
        id="r1", asset_id="", track_id="O1", start_frame=0,
        duration_frames=30,
        vcm=VcmRef(module_id="org.example.remotion", module_hash="a" * 64,
                   entrypoint="scene", backend="remotion"),
    )
    project = Project(
        project_id="phase25_remotion",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=320, height=180),
        tracks=[Track(id="O1", type="overlay", clips=[clip])],
    )

    class _Trust:
        def is_trusted(self, hash_: str) -> bool:
            return True

    monkeypatch.setattr(qa, "probe_render",
                        lambda: {"configured": False, "reason": "no vcm browser"})
    monkeypatch.setattr("vidcraft.remotion.probe.probe_remotion",
                        lambda **_: {"configured": True, "reason": "ready"})

    blocks: list[str] = []
    warns: list[str] = []
    qa._check_vcm(project, None, blocks, warns, settings=None,
                  trust_store=_Trust(), asset_paths={}, asset_meta={})
    assert blocks == []

    monkeypatch.setattr("vidcraft.remotion.probe.probe_remotion",
                        lambda **_: {"configured": False, "reason": "missing node"})
    qa._check_vcm(project, None, blocks, warns, settings=None,
                  trust_store=_Trust(), asset_paths={}, asset_meta={})
    assert blocks and blocks[0].startswith("NEEDS_EXTRA:") and "Remotion runtime" in blocks[0]
    assert "managed Chromium" not in blocks[0]


def test_qa_blocks_backend_runtime_mismatch(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from vidcraft.domain.models import VcmRef
    from vidcraft.settings import Settings

    clip = Clip(
        id="mismatch", asset_id="", track_id="O1", start_frame=0,
        duration_frames=30,
        vcm=VcmRef(module_id="org.example.browser", module_hash="b" * 64,
                   entrypoint="scene", backend="remotion"),
    )
    project = Project(
        project_id="phase25_mismatch",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=320, height=180),
        tracks=[Track(id="O1", type="overlay", clips=[clip])],
    )

    class _Trust:
        def is_trusted(self, hash_: str) -> bool:
            return True

    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path,))
    fake_manifest = SimpleNamespace(runtime=SimpleNamespace(type="browser-html"))
    monkeypatch.setattr(
        "vidcraft.codevideo.build.locate_module",
        lambda *args, **kwargs: (tmp_path / "fake.vcm", {"manifest": fake_manifest}, None),
    )
    blocks: list[str] = []
    warns: list[str] = []
    qa._check_vcm(project, None, blocks, warns, settings=settings,
                  trust_store=_Trust(), asset_paths={}, asset_meta={})
    assert blocks and blocks[0].startswith("SCHEMA:") and "backend" in blocks[0]


def test_qa_blocks_reverse_backend_runtime_mismatch_and_allows_missing_local(
    monkeypatch, tmp_path,
) -> None:
    from types import SimpleNamespace

    from vidcraft.domain.errors import err
    from vidcraft.domain.models import VcmRef
    from vidcraft.settings import Settings

    def _project(ref: VcmRef) -> Project:
        return Project(
            project_id="phase25_mismatch_reverse",
            timebase=Timebase(fps_num=30, fps_den=1),
            canvas=Canvas(width=320, height=180),
            tracks=[Track(id="O1", type="overlay", clips=[Clip(
                id="c1", asset_id="", track_id="O1", start_frame=0,
                duration_frames=30, vcm=ref)])],
        )

    class _Trust:
        def is_trusted(self, hash_: str) -> bool:
            return True

    settings = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path,))
    remotion_manifest = SimpleNamespace(runtime=SimpleNamespace(type="remotion"))

    # Reverse mismatch: backend="vcm" but the local package is Remotion.
    monkeypatch.setattr(
        "vidcraft.codevideo.build.locate_module",
        lambda *args, **kwargs: (tmp_path / "r.vcm", {"manifest": remotion_manifest}, None),
    )
    project = _project(VcmRef(
        module_id="org.example.remotion", module_hash="c" * 64,
        entrypoint="scene", backend="vcm",
    ))
    blocks: list[str] = []
    warns: list[str] = []
    qa._check_vcm(project, None, blocks, warns, settings=settings,
                  trust_store=_Trust(), asset_paths={}, asset_meta={})
    assert blocks and blocks[0].startswith("SCHEMA:") and "backend" in blocks[0]

    # Missing local package: trusted non-local workflow is not newly blocked.
    def missing(*args, **kwargs):
        raise err("VCM_MODULE_MISSING", "missing")

    monkeypatch.setattr("vidcraft.codevideo.build.locate_module", missing)
    monkeypatch.setattr(qa, "probe_render",
                        lambda: {"configured": True, "reason": "ready"})
    project = _project(VcmRef(
        module_id="org.example.remote", module_hash="d" * 64,
        entrypoint="scene", backend="vcm",
    ))
    blocks = []
    qa._check_vcm(project, None, blocks, warns, settings=settings,
                  trust_store=_Trust(), asset_paths={}, asset_meta={})
    assert blocks == []


def test_ffmpeg_timeout_kills_process_tree(monkeypatch) -> None:
    calls = []
    original = ffmpeg_backend.kill_process_tree

    def record(proc):
        calls.append(proc.pid)
        original(proc)

    monkeypatch.setattr(ffmpeg_backend, "kill_process_tree", record)
    with pytest.raises(RuntimeError, match="ffmpeg timed out"):
        ffmpeg_backend._run(
            [sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)
    assert calls
