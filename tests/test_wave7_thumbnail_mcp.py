"""Wave 7 Batch 3 (W7-17/W7-18): HTML thumbnail as a first-class MCP workflow.

Every test drives the real ``vidcraft.mcp.server.thumbnail`` tool
(monkeypatched SETTINGS, tmp workspaces, real lavfi fixtures, real
renders) — never the internal render modules directly. The browser path
runs the real managed Chromium; the NEEDS_EXTRA recovery path is pinned
by monkeypatching the toolchain probe.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from vidcraft.mcp import server as mcp_server
from vidcraft.settings import Settings

requires_browser = pytest.mark.skipif(
    not __import__("vidcraft.render.browser_executor", fromlist=[
        "BrowserExecutor"]).BrowserExecutor.probe()["configured"],
    reason="Playwright's managed Chromium is not configured",
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws",
                    allowed_roots=(tmp_path.resolve(),))


def _lavfi(s: Settings, dest: Path, duration: int = 3) -> Path:
    cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
           "-i", f"testsrc2=size=640x360:rate=30:duration={duration}",
           "-pix_fmt", "yuv420p", "-c:v", "libx264",
           "-preset", "ultrafast", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return dest


def _project_with_footage(s: Settings, tmp_path: Path) -> tuple[str, str]:
    created = mcp_server.project_create(
        mcp_server.ProjectCreateIn(name="thumb_mcp", profile="youtube_landscape"))
    assert created["ok"], created
    pid = created["data"]["project_id"]
    footage = _lavfi(s, tmp_path / "src.mp4")
    ingested = mcp_server.asset_ingest(mcp_server.AssetIngestIn(
        project_id=pid, path=str(footage)))
    assert ingested["ok"], ingested
    return pid, ingested["data"]["asset"]["asset_id"]


def _pillow_spec(headline: str = "Sale") -> dict:
    return {
        "canvas": {"width": 1280, "height": 720},
        "background": {"kind": "footage", "frame_id": "footage",
                       "fit": "cover", "brightness": -0.1, "contrast": 1.1},
        "layers": [
            {"kind": "rect", "color": {"hex": "#00000099"},
             "box": [0.05, 0.62, 0.9, 0.3], "radius_px": 24},
            {"kind": "text", "text": headline,
             "style": {"font_family": "DejaVu Sans", "font_size": 96,
                       "weight": "bold",
                       "color": {"hex": "#FFFFFFFF"}},
             "center_x": 0.5, "center_y": 0.77, "box_width": 0.86},
        ],
        "output_format": "PNG",
    }


def test_pillow_render_honors_tool_canvas(tmp_path, monkeypatch) -> None:
    # width/height are authoritative for both engines (review finding #9):
    # a 1920x1080 request must not silently return the spec's 1280x720.
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)

    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="render", composition_id="big",
        spec=_pillow_spec("Hi"), footage_asset_id=aid,
        footage_time_sec=1.0, width=1920, height=1080,
        output_format="JPEG"))
    assert res["ok"], res
    assert (res["data"]["width"], res["data"]["height"]) == (1920, 1080)
    with Image.open(res["data"]["file"]) as img:
        assert img.size == (1920, 1080)


def test_pillow_rejects_host_font_paths(tmp_path, monkeypatch) -> None:
    # ThumbnailSpec.font_stack must not accept host file paths from agents.
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)
    spec = _pillow_spec("Hi")
    spec["layers"][1]["style"]["font_family"] = "DejaVu Sans"
    spec["layers"][1]["style"]["font_stack"] = ["/etc/passwd.ttf"]

    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="compile", spec=spec,
        footage_asset_id=aid))
    assert res["ok"] is False
    assert res["error"]["code"] == "POLICY"


def test_compile_validates_without_rendering(tmp_path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)

    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="compile", composition_id="cover",
        spec=_pillow_spec("Hello"), footage_asset_id=aid,
        footage_time_sec=1.0))
    assert res["ok"], res
    data = res["data"]
    assert data["rendered"] is False
    assert data["engine"] == "pillow"
    assert data["width"] == 1280 and data["height"] == 720
    assert isinstance(data["warnings"], list)
    # No files are written by a dry-run compile.
    assert not (s.project_dir(pid) / "thumbnails").exists()

    bad = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="compile", spec={"canvas": {"width": -5}}))
    assert bad["ok"] is False
    assert bad["error"]["code"] == "SCHEMA"


def test_render_pillow_with_footage_and_vietnamese_headline(
        tmp_path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)

    headline = "SALE SỐC - Giảm 50% Hôm Nay đ ơ ư"
    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="render", composition_id="sale",
        spec=_pillow_spec("placeholder"), footage_asset_id=aid,
        footage_time_sec=1.0, headline=headline))
    assert res["ok"], res
    out = Path(res["data"]["file"])
    assert out.is_file() and out.stat().st_size > 0
    with Image.open(out) as img:
        assert img.size == (1280, 720)
    spec_path = Path(res["data"]["spec"])
    assert spec_path.is_file()
    saved = json.loads(spec_path.read_text(encoding="utf-8"))
    texts = [layer["text"] for layer in saved["layers"]
             if layer.get("kind") == "text"]
    assert headline in texts
    # DejaVu Sans covers Vietnamese: no font fallback on the headline.
    assert not [w for w in res["data"]["warnings"]
                if w.get("code") == "FONT_FALLBACK"]


def test_package_pillow_variants(tmp_path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)

    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="package", composition_id="sale-pack",
        spec=_pillow_spec("base"), footage_asset_id=aid,
        footage_time_sec=0.5, output_format="JPEG",
        variants=[{"name": "v1", "headline": "Giảm 30%"},
                  {"name": "v2", "headline": "Giảm 50%"},
                  {"name": "v3", "headline": "Mua 1 Tặng 1"}]))
    assert res["ok"], res
    assert len(res["data"]["variants"]) == 3
    for var in res["data"]["variants"]:
        assert Path(var["file"]).is_file()
        with Image.open(var["file"]) as img:
            assert img.size == (1280, 720)
    manifest = Path(res["data"]["manifest"])
    assert manifest.is_file()
    record = json.loads(manifest.read_text(encoding="utf-8"))
    assert record["engine"] == "pillow"
    assert [v["name"] for v in record["variants"]] == ["v1", "v2", "v3"]
    assert record["source_sha256"]


@requires_browser
def test_preview_browser_html_with_footage(tmp_path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)

    html = """<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;width:1280px;height:720px;position:relative;
font-family:sans-serif;background:linear-gradient(135deg,#1a0533,#4c1d95);">
<img data-vc-slot="footage" style="position:absolute;inset:0;
width:100%;height:100%;object-fit:cover;opacity:0.55">
<svg style="position:absolute;top:40px;right:40px" width="120" height="120">
<circle cx="60" cy="60" r="54" fill="none" stroke="#fbbf24" stroke-width="10"/>
<text x="60" y="72" text-anchor="middle" font-size="36" fill="#fbbf24">-50%</text>
</svg>
<h1 id="hl" style="position:absolute;left:80px;bottom:90px;color:#fff;
font-size:110px;margin:0;text-shadow:0 6px 30px #000">Sale</h1>
<script>
window.VidCraftThumbnail = { onFrame: function (f, p) {
  document.getElementById('hl').textContent = (p && p.headline) || 'Sale'; } };
</script></body></html>"""
    css = ("h1 { letter-spacing: 2px; }\n"
           "@import \"tailwindcss\";\n")

    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="preview", composition_id="hero",
        source_kind="html", document=html, css=css, use_tailwind=True,
        footage_asset_id=aid, footage_time_sec=1.5,
        width=1280, height=720, output_format="PNG",
        props={"headline": "GIẢM 50% HÔM NAY đ ơ ư"}))
    assert res["ok"], res
    out = Path(res["data"]["file"])
    assert out.is_file() and out.stat().st_size > 0
    with Image.open(out) as img:
        assert img.size == (1280, 720)
    assert Path(res["data"]["staged_entry"]).is_file()
    assert res["data"]["footage_sha256"]
    assert res["data"]["renderer_version"].startswith(
        "vidcraft-browser-thumbnail/")


@requires_browser
def test_package_browser_variants(tmp_path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)

    html = """<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;width:1280px;height:720px;background:#7c2d12;
position:relative;font-family:sans-serif;">
<img data-vc-slot="footage" style="position:absolute;inset:0;
width:100%;height:100%;object-fit:cover">
<h1 id="hl" style="position:absolute;left:80px;bottom:80px;color:#fff;
font-size:120px;margin:0">A</h1>
<script>
window.VidCraftThumbnail = { onFrame: function (f, p) {
  document.getElementById('hl').textContent = (p && p.headline) || 'A'; } };
</script></body></html>"""
    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="package", composition_id="hero-pack",
        source_kind="html", document=html, footage_asset_id=aid,
        footage_time_sec=0.5, width=1280, height=720,
        output_format="JPEG",
        variants=[{"name": "a", "props": {"headline": "Ưu đãi A"}},
                  {"name": "b", "props": {"headline": "Ưu đãi B"}},
                  {"name": "c", "props": {"headline": "Ưu đãi C"}}]))
    assert res["ok"], res
    assert len(res["data"]["variants"]) == 3
    for var in res["data"]["variants"]:
        assert Path(var["file"]).is_file()
    manifest = json.loads(
        Path(res["data"]["manifest"]).read_text(encoding="utf-8"))
    assert manifest["engine"] == "browser"
    assert {v["name"] for v in manifest["variants"]} == {"a", "b", "c"}


def test_error_paths_are_typed(tmp_path, monkeypatch) -> None:
    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    pid, aid = _project_with_footage(s, tmp_path)

    bad_id = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="compile", composition_id="../evil",
        spec=_pillow_spec()))
    assert bad_id["ok"] is False
    assert bad_id["error"]["code"] == "SCHEMA"

    missing = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="render", spec=_pillow_spec(),
        footage_asset_id="nope"))
    assert missing["ok"] is False
    assert missing["error"]["code"] == "NOT_FOUND"

    no_footage = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="render", spec=_pillow_spec()))
    assert no_footage["ok"] is False
    assert no_footage["error"]["code"] == "SCHEMA"

    dup = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="package", spec=_pillow_spec("x"),
        variants=[{"name": "v"}, {"name": "v"}]))
    assert dup["ok"] is False
    assert dup["error"]["code"] == "SCHEMA"


def test_preview_needs_extra_is_recovery_not_crash(
        tmp_path, monkeypatch) -> None:
    from vidcraft.codevideo import runtime as _runtime

    s = _settings(tmp_path)
    monkeypatch.setattr(mcp_server, "SETTINGS", s)
    monkeypatch.setattr(_runtime, "probe_render",
                        lambda: {"configured": False,
                                 "reason": "no chromium in test"})
    pid, _aid = _project_with_footage(s, tmp_path)

    res = mcp_server.thumbnail(mcp_server.ThumbnailIn(
        project_id=pid, action="preview", composition_id="noextra",
        source_kind="html", document="<html><body>hi</body></html>"))
    assert res["ok"] is False
    assert res["error"]["code"] == "NEEDS_EXTRA"
