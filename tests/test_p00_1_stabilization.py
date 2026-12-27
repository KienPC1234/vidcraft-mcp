"""Phase P00.1 baseline stabilization tests: ingest validation, MCP descriptions, presets."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import yaml
from fastmcp import Client
from PIL import Image

from vidcraft import resources as _res
from vidcraft.app.assets import get_assets_manifest, ingest_local
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import AssetIngestIn
from vidcraft.mcp.server import mcp
from vidcraft.mcp.tools import project as t_project
from vidcraft.mcp.tools import render as t_render
from vidcraft.media import probe as _probe
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision
from vidcraft.timeline.transaction import apply_ops

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.fixtures.creator_fixtures import generate_creator_fixture_pack  # noqa: E402


def test_p00_1_ingest_rejects_invalid_and_preserves_valid(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    fix_dir = tmp_path / "fixtures"
    s = Settings(data_dir=ws, allowed_roots=(ws.resolve(), fix_dir.resolve()))
    pack = generate_creator_fixture_pack(s, fix_dir)
    proj = create_project(s, "Ingest Validation", profile="youtube_landscape", media_mode="copy")
    pid = proj.project_id
    src_dir = s.project_dir(pid) / "source"

    # 1. Missing file -> NOT_FOUND, no copy, no manifest entry
    res_missing = t_project.asset_ingest_impl(
        s, AssetIngestIn(project_id=pid, path=str(fix_dir / "missing.mp4")),
    )
    assert res_missing["ok"] is False
    assert res_missing["error"]["code"] == "NOT_FOUND"
    assert list(src_dir.iterdir()) == []
    assert get_assets_manifest(s, pid) == {}

    # 2. Empty file (0 bytes) -> MEDIA, no copy, no manifest entry
    res_empty = t_project.asset_ingest_impl(
        s, AssetIngestIn(project_id=pid, path=str(pack.invalid_empty_mp4)),
    )
    assert res_empty["ok"] is False
    assert res_empty["error"]["code"] == "MEDIA"
    assert res_empty["error"]["recoverable"] is True
    assert list(src_dir.iterdir()) == []

    # 3. Unsupported extension (.txt) -> UNSUPPORTED, no copy
    txt_file = fix_dir / "notes.txt"
    txt_file.write_text("not a media asset", encoding="utf-8")
    res_txt = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(txt_file)))
    assert res_txt["ok"] is False
    assert res_txt["error"]["code"] == "UNSUPPORTED"
    assert list(src_dir.iterdir()) == []

    # 4. Corrupt MP4 -> MEDIA with probe_error_code, no copy
    res_corrupt = t_project.asset_ingest_impl(
        s, AssetIngestIn(project_id=pid, path=str(pack.invalid_corrupt_mp4)),
    )
    assert res_corrupt["ok"] is False
    assert res_corrupt["error"]["code"] == "MEDIA"
    assert res_corrupt["error"]["details"]["probe_error_code"] == "MEDIA_UNREADABLE"
    assert res_corrupt["error"]["suggestions"]
    assert list(src_dir.iterdir()) == []

    # 5. Corrupt image -> MEDIA, no copy
    bad_png = fix_dir / "bad.png"
    bad_png.write_bytes(b"not-a-png")
    res_bad_img = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(bad_png)))
    assert res_bad_img["ok"] is False
    assert res_bad_img["error"]["code"] == "MEDIA"
    assert list(src_dir.iterdir()) == []

    # 6. Unsupported codec / zero valid video stream -> MEDIA
    audio_only_mp4 = fix_dir / "audio_only.mp4"
    subprocess.run(
        [
            s.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.5",
            "-c:a", "aac", str(audio_only_mp4),
        ],
        check=True, shell=False,
    )
    res_no_vid = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(audio_only_mp4)))
    assert res_no_vid["ok"] is False
    assert res_no_vid["error"]["code"] == "MEDIA"
    assert res_no_vid["error"]["details"]["probe_error_code"] == "NO_MEDIA_STREAMS"
    assert list(src_dir.iterdir()) == []

    # 7. Missing ffprobe -> MEDIA with capability ffprobe_available=False
    bad_probe_settings = Settings(
        data_dir=ws,
        ffprobe_bin="/nonexistent/ffprobe-missing",
        allowed_roots=(ws.resolve(), fix_dir.resolve()),
    )
    res_no_probe = t_project.asset_ingest_impl(
        bad_probe_settings, AssetIngestIn(project_id=pid, path=str(pack.clip_a)),
    )
    assert res_no_probe["ok"] is False
    assert res_no_probe["error"]["code"] == "MEDIA"
    assert res_no_probe["error"]["details"]["probe_error_code"] == "FFPROBE_MISSING"
    assert res_no_probe["error"]["details"]["ffprobe_available"] is False

    # 8. Probe timeout -> MEDIA with PROBE_TIMEOUT
    def _raise_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["ffprobe"], timeout=30)

    monkeypatch.setattr(_probe.subprocess, "run", _raise_timeout)
    res_timeout = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(pack.clip_a)))
    assert res_timeout["ok"] is False
    assert res_timeout["error"]["code"] == "MEDIA"
    assert res_timeout["error"]["details"]["probe_error_code"] == "PROBE_TIMEOUT"
    monkeypatch.undo()

    # 9. Valid video, audio, image, LUT, and font all succeed with explicit readiness
    ok_vid = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(pack.clip_a)))
    assert ok_vid["ok"] is True
    assert ok_vid["data"]["asset"]["status"] == "ready"
    assert ok_vid["data"]["asset"]["ready"] is True

    ok_aud = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(pack.audio_tone)))
    assert ok_aud["ok"] is True
    assert ok_aud["data"]["asset"]["status"] == "ready"

    ok_img = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(pack.unicode_image)))
    assert ok_img["ok"] is True
    assert ok_img["data"]["asset"]["status"] == "ready"

    lut = fix_dir / "warm.cube"
    lut.write_text("LUT_3D_SIZE 2\n" + "0.0 0.0 0.0\n" * 8, encoding="utf-8")
    ok_lut = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(lut)))
    assert ok_lut["ok"] is True
    assert ok_lut["data"]["asset"]["status"] == "ready"

    font = fix_dir / "dummy.ttf"
    font.write_bytes(b"\x00\x01\x00\x00FONT")
    ok_font = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=pid, path=str(font)))
    assert ok_font["ok"] is True
    assert ok_font["data"]["asset"]["status"] == "registered"
    assert ok_font["data"]["asset"]["ready"] is True

    # 10. Link-mode legacy unverified asset stays clearly unverified and blocks QA render
    unver_meta = ingest_local(s, pid, pack.invalid_corrupt_mp4, mode="link")
    assert unver_meta["status"] == "unverified"
    assert unver_meta["ready"] is False
    loaded = load_project(s, pid)
    nxt, _ = apply_ops(
        loaded,
        [{"op": "insert_clip", "track_id": "V1", "asset_id": unver_meta["asset_id"], "duration_frames": 15}],
    )
    nxt.revision = loaded.revision + 1
    save_revision(s, nxt)
    blocked = t_render.render_export_impl(s, TrustStore(tmp_path / "trust.json"), pid, revision=nxt.revision)
    assert blocked["ok"] is False
    assert blocked["error"]["code"] == "PREFLIGHT"
    assert "UNVERIFIED_ASSET" in blocked["error"]["message"]


def test_p00_1_valid_image_with_minimal_metadata(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    s = Settings(data_dir=ws, allowed_roots=(ws.resolve(), src_dir.resolve()))
    proj = create_project(s, "Minimal Image", profile="square_social")
    img = src_dir / "minimal.jpg"
    Image.new("RGB", (128, 128), (10, 20, 30)).save(img, "JPEG")
    res = t_project.asset_ingest_impl(s, AssetIngestIn(project_id=proj.project_id, path=str(img)))
    assert res["ok"] is True
    assert res["data"]["asset"]["status"] == "ready"
    assert res["data"]["asset"]["width"] == 128


def test_p00_1_mcp_tool_descriptions_non_empty_and_consistent() -> None:
    async def _inspect() -> list[tuple[str, str, dict]]:
        async with Client(mcp) as client:
            tools = await client.list_tools()
            return [
                (
                    t.name,
                    (t.description or "").strip(),
                    (
                        getattr(t, "input_schema", None)
                        if getattr(t, "input_schema", None) is not None
                        else getattr(t, "inputSchema", None)
                    )
                    or {},
                )
                for t in tools
            ]

    rows = asyncio.run(_inspect())
    assert len(rows) == 42
    by_name = {}
    for name, desc, schema in rows:
        assert desc, f"Tool {name} has an empty description"
        assert len(desc) >= 20, f"Tool {name} description too terse: {desc!r}"
        by_name[name] = (desc, schema)

    # Verify director description documents all 7 schema actions
    dir_desc, dir_schema = by_name["director"]
    defs = dir_schema.get("$defs", {})
    dir_in = defs.get("DirectorIn", {})
    actions = ((dir_in.get("properties") or {}).get("action") or {}).get("enum") or []
    for action in actions:
        assert action in dir_desc, f"director action {action!r} missing from tool description"


def test_p00_1_presets_and_packaged_resources_consistent() -> None:
    for name in ("effects.yaml", "formats.yaml"):
        packaged = _res.packaged_yaml(name)
        preset = REPO_ROOT / "presets" / name
        resource = REPO_ROOT / "src" / "vidcraft" / "resources" / name
        assert packaged is not None and packaged.is_file()
        assert preset.is_file() and resource.is_file()
        assert preset.read_bytes() == resource.read_bytes(), f"{name} drifted between presets/ and resources/"
        assert packaged.resolve() == resource.resolve()
        docs_p = list(yaml.safe_load_all(preset.read_text(encoding="utf-8")))
        docs_r = list(yaml.safe_load_all(resource.read_text(encoding="utf-8")))
        assert json.dumps(docs_p, sort_keys=True) == json.dumps(docs_r, sort_keys=True)
