"""Wave 9 Demo A: keyless stock discovery -> acquisition -> editable video.

Real Wikimedia Commons search + acquisition (no key), real MCP timeline patch,
preview frames, strict QA and a real export.  No synthetic media is used for
the two shots (only the caption is text).  If the network is unavailable, the
script fails loudly instead of inventing assets.

    uv run python bench/demo_wave9_asset_to_video.py
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from vidcraft import director_assets
from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.projects import create_project
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.edit_plan import compile_brief, validate_brief
from vidcraft.mcp.contracts import PatchIn, PreviewIn, QAInspectIn
from vidcraft.mcp.tools import preview as _preview
from vidcraft.mcp.tools import render as _render
from vidcraft.mcp.tools import timeline as _timeline
from vidcraft.media.probe import probe
from vidcraft.providers import service
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project

OUT = Path("/tmp/vidcraft-wave9-demo-a")
W, H, FPS = 640, 360, 30


def _acquire_requirement(s: Settings, project_id: str, requirement_id: str,
                         query: str, used: set[str]) -> dict:
    requirement_brief = {
        "goal": "Demo A keyless asset workflow",
        "aspect": "16:9",
        "target_duration_frames": 90,
        "footage": [{"requirement_id": requirement_id, "query": query,
                     "media_type": "image"}],
    }
    planned = director_assets.plan_assets(
        s, requirement_brief, provider="wikimedia", limit=30)
    if not planned.get("requirements"):
        raise RuntimeError(f"Director returned no requirement for {query!r}")
    for candidate in planned["requirements"][0].get("candidates", []):
        if candidate.get("license_status") != "ALLOWED":
            continue
        if not candidate.get("acquisition_eligible"):
            continue
        aid = str(candidate.get("provider_asset_id") or "")
        if not aid or aid in used:
            continue
        try:
            full = service.resolve(s, candidate["provider"], aid)
        except Exception as exc:  # noqa: BLE001
            print(f"resolve {candidate['provider']} {aid} failed: "
                  f"{type(exc).__name__}")
            continue
        options = full.get("download_options") or []
        if not options:
            continue
        option = options[0]
        size = int(option.get("size_bytes") or 0)
        mime = str(option.get("mime") or "")
        if not mime.startswith("image/") or "svg" in mime:
            continue
        if not (1000 <= size <= 10_000_000):
            continue
        acquired = director_assets.acquire_assets(
            s, project_id, requirement_brief,
            [{"requirement_id": requirement_id,
              "provider": candidate["provider"],
              "provider_asset_id": aid}],
            max_bytes=10_000_000)
        if not acquired.get("acquired"):
            print(f"acquire {candidate['provider']} {aid} refused: "
                  f"{acquired.get('warnings')}")
            continue
        record = acquired["acquired"][0]
        used.add(aid)
        return {
            "provider": record["provider"],
            "provider_asset_id": record["provider_asset_id"],
            "asset_id": record["asset_id"],
            "bytes": record["bytes"],
            "license_status": record["license_status"],
            "license_url": record["license_url"],
            "title": candidate.get("title", ""),
            "page_url": candidate.get("page_url", ""),
            "creator": candidate.get("creator", ""),
        }
    raise RuntimeError(f"could not acquire an ALLOWED raster image for {query!r}")


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    s = Settings(data_dir=OUT / "ws", allowed_roots=(OUT.resolve(),))
    p = create_project(s, "wave9_demo_a")
    p.canvas.width, p.canvas.height = W, H
    p.timebase.fps_num, p.timebase.fps_den = FPS, 1
    from vidcraft.storage.store import save_revision
    save_revision(s, p)
    trust = TrustStore(OUT / "trust.json")
    timings: dict = {}

    t0 = time.perf_counter()
    used: set[str] = set()
    asset1 = _acquire_requirement(s, p.project_id, "req_0",
                                  "public domain map", used)
    asset2 = _acquire_requirement(s, p.project_id, "req_1",
                                  "public domain photograph", used)
    timings["discover_acquire_sec"] = round(time.perf_counter() - t0, 3)

    brief = {
        "goal": "Two-shot proof from real keyless provider assets",
        "lang": "en", "target_duration_frames": 90, "aspect": "16:9",
        "footage": [
            {"asset_id": asset1["asset_id"], "label": "stock shot 1"},
            {"asset_id": asset2["asset_id"], "label": "stock shot 2"},
        ],
        "captions": [{"text": "WAVE 9 — KEYLESS ASSET TO VIDEO",
                      "start_frame": 0, "duration_frames": 90, "lang": "en"}],
        "markers": [{"frame": 0, "label": "demo a", "lang": "en"}],
        "transition_effect_id": "transition.crossfade",
        "transition_frames": 12,
    }
    manifest = get_assets_manifest(s, p.project_id)
    check = validate_brief(brief, asset_ids=set(manifest))
    if not check.get("ok"):
        raise RuntimeError(f"brief invalid: {check}")
    plan, edl = compile_brief(brief, asset_ids=set(manifest))
    layout_ops = edl.to_ops()

    p = load_project(s, p.project_id)
    dry = _timeline.timeline_patch_impl(s, trust, PatchIn(
        project_id=p.project_id, base_revision=p.revision, ops=layout_ops,
        dry_run=True, request_id="wave9-demo-a-layout"))
    if not dry.get("ok"):
        raise RuntimeError(f"layout dry-run failed: {dry}")
    got = _timeline.timeline_patch_impl(s, trust, PatchIn(
        project_id=p.project_id, base_revision=p.revision, ops=layout_ops,
        dry_run=False, request_id="wave9-demo-a-layout"))
    if not got.get("ok"):
        raise RuntimeError(f"layout commit failed: {got}")

    summary = _timeline.timeline_get_impl(s, p.project_id, summary=True)
    v1 = next(t for t in summary["data"]["tracks"] if t["id"] == "V1")
    v1_ids = [c["id"] for c in sorted(v1["clip_list"], key=lambda c: c["start"])]
    x_ops = edl.transition_ops(v1_ids)
    p = load_project(s, p.project_id)
    dry2 = _timeline.timeline_patch_impl(s, trust, PatchIn(
        project_id=p.project_id, base_revision=p.revision, ops=x_ops,
        dry_run=True, request_id="wave9-demo-a-xfade"))
    if not dry2.get("ok"):
        raise RuntimeError(f"transition dry-run failed: {dry2}")
    got2 = _timeline.timeline_patch_impl(s, trust, PatchIn(
        project_id=p.project_id, base_revision=p.revision, ops=x_ops,
        dry_run=False, request_id="wave9-demo-a-xfade"))
    if not got2.get("ok"):
        raise RuntimeError(f"transition commit failed: {got2}")

    p = load_project(s, p.project_id)
    previews: list[dict] = []
    for frame in (0, 20, 39, 50, 70):
        res = _preview.preview_impl(s, trust, PreviewIn(
            project_id=p.project_id, revision=p.revision, frame=frame,
            quality="standard", inline=False))
        if not res.get("ok"):
            raise RuntimeError(f"preview frame {frame} failed: {res}")
        src = Path(res["data"]["path"])
        dst = OUT / "frames" / f"f{frame:03d}.png"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        previews.append({"frame": frame, "backend": res["data"]["render_backend"],
                         "cache_hit": res["data"]["cache_hit"],
                         "path": str(dst),
                         "limitations": res["data"].get("limitations", [])})

    qa = _render.qa_inspect_impl(s, trust, QAInspectIn(
        project_id=p.project_id, strict=True))
    if not qa.get("ok") or not qa["data"]["preflight"]["ok"]:
        raise RuntimeError(f"strict QA failed: {qa}")

    t0 = time.perf_counter()
    export = _render.render_export_impl(s, trust, p.project_id, strict=True)
    if not export.get("ok"):
        raise RuntimeError(f"export submit failed: {export}")
    job_id = export["data"]["job_id"]
    deadline = time.time() + 180
    rec = None
    while time.time() < deadline:
        rec = _timeline.job_get_impl(s, p.project_id, job_id)
        status = rec["data"]["job"]["status"]
        if status in ("completed", "failed", "cancelled", "interrupted"):
            break
        time.sleep(0.2)
    timings["export_sec"] = round(time.perf_counter() - t0, 3)
    if not rec or rec["data"]["job"]["status"] != "completed":
        raise RuntimeError(f"export did not complete: {rec}")
    out = Path(rec["data"]["job"]["artifacts"]["export"])
    info = probe(s, out)
    report = {
        "project_id": p.project_id,
        "revision": p.revision,
        "assets": [asset1, asset2],
        "brief": brief,
        "plan_total_frames": plan.total_frames,
        "edl_ops": [op["op"] for op in layout_ops],
        "previews": previews,
        "qa_strict": qa["data"]["preflight"],
        "export": {"path": str(out), "bytes": out.stat().st_size,
                   "width": info.get("width"), "height": info.get("height"),
                   "duration": info.get("duration"),
                   "vcodec": info.get("vcodec")},
        "timings": timings,
        "known_limitations": [
            "provider media may change/disappear; no provider key used",
            "Openverse acquisition is limited to Wikimedia/Flickr hosts",
            "no VCM animation in this demo",
        ],
    }
    (OUT / "report.json").write_text(json.dumps(report, indent=2,
                                                ensure_ascii=False),
                                     encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
