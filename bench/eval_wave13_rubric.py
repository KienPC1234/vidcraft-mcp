"""Objective technical verifier + external-agent creative review rubric (W13-04).

Explicitly separates deterministic technical facts (ffprobe stream validation,
qa_inspect, render_diff pixel metrics, ZIP reopen & VCM source retention, and
MCP trace counts) from external-agent or human creative review opinions.
Records ``human_listening_completed: false`` unless explicitly provided.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Literal

import numpy as np
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from vidcraft.codevideo.trust import TrustStore
from vidcraft.mcp.contracts import QAInspectIn
from vidcraft.mcp.tools.project import project_open_impl
from vidcraft.mcp.tools.render import qa_inspect_impl
from vidcraft.settings import Settings

_DIFF_CHANNEL_THRESHOLD = 8


class CreativeDimensionScore(BaseModel):
    """One creative rubric dimension scored only by an external reviewer."""

    model_config = ConfigDict(extra="forbid")

    score: int | None = Field(default=None, ge=1, le=5)
    rationale: str = Field(default="", max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=16)


class CreativeDimensions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visual_composition: CreativeDimensionScore = Field(default_factory=CreativeDimensionScore)
    pacing_and_timing: CreativeDimensionScore = Field(default_factory=CreativeDimensionScore)
    typography_and_legibility: CreativeDimensionScore = Field(default_factory=CreativeDimensionScore)
    audio_mix_and_sync: CreativeDimensionScore = Field(default_factory=CreativeDimensionScore)
    prompt_and_brief_adherence: CreativeDimensionScore = Field(default_factory=CreativeDimensionScore)


class CreativeReviewRubric(BaseModel):
    """Structured creative review rubric (no fabricated scores or human listening claims)."""

    model_config = ConfigDict(extra="forbid")

    reviewer_id: str = Field(default="pending", min_length=1, max_length=128)
    reviewer_type: Literal["external_agent", "human", "pending"] = "pending"
    human_listening_completed: bool = False
    overall_verdict: Literal["pending", "approved", "revise", "reject"] = "pending"
    dimensions: CreativeDimensions = Field(default_factory=CreativeDimensions)
    defects_observed: list[dict[str, Any]] = Field(default_factory=list, max_length=64)
    notes: str = Field(default="", max_length=4000)


class TechnicalVerificationFacts(BaseModel):
    """Deterministic objective facts only; never contains subjective opinions."""

    ffprobe: dict[str, Any] = Field(default_factory=dict)
    qa_inspect: dict[str, Any] = Field(default_factory=dict)
    render_diff: dict[str, Any] | None = None
    zip_reopen: dict[str, Any] = Field(default_factory=dict)
    mcp_trace: dict[str, Any] | None = None
    technical_ok: bool = False


class Wave13EvalReport(BaseModel):
    """Top-level evaluation report separating technical facts from creative opinions."""

    schema_version: str = "wave13-eval-v1"
    project_id: str
    technical_facts: TechnicalVerificationFacts
    creative_review: CreativeReviewRubric


def ffprobe_json(settings: Settings, media_path: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        [
            settings.ffprobe_bin,
            "-v",
            "error",
            "-count_frames",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(media_path),
        ],
        timeout=60,
        shell=False,
    )
    return json.loads(raw)


def verify_export_ffprobe(
    settings: Settings,
    export_path: Path,
    *,
    expected_frames: int | None = None,
    expected_width: int | None = None,
    expected_height: int | None = None,
    expect_audio: bool | None = None,
) -> dict[str, Any]:
    if not export_path.is_file():
        return {"ok": False, "error": f"Export not found: {export_path}", "export_path": str(export_path)}

    probe = ffprobe_json(settings, export_path)
    streams = list(probe.get("streams") or [])
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    v_frames = int(vstream.get("nb_read_frames") or vstream.get("nb_frames") or 0) if vstream else 0
    width = int(vstream.get("width", 0)) if vstream else 0
    height = int(vstream.get("height", 0)) if vstream else 0
    duration_s = round(float((probe.get("format") or {}).get("duration", 0.0) or 0.0), 4)

    checks: dict[str, bool] = {"has_video_stream": vstream is not None}
    if expect_audio is not None:
        checks["audio_stream_match"] = (astream is not None) if expect_audio else (astream is None)
    if expected_frames is not None:
        checks["frame_count_match"] = v_frames == int(expected_frames)
    if expected_width is not None:
        checks["width_match"] = width == int(expected_width)
    if expected_height is not None:
        checks["height_match"] = height == int(expected_height)

    return {
        "ok": all(checks.values()),
        "checks": checks,
        "export_path": str(export_path),
        "stream_count": len(streams),
        "video_frames": v_frames,
        "expected_frames": expected_frames,
        "duration_s": duration_s,
        "video_codec": str(vstream.get("codec_name", "")) if vstream else "",
        "audio_codec": str(astream.get("codec_name", "")) if astream else None,
        "audio_sample_rate": int(astream.get("sample_rate", 0)) if astream and astream.get("sample_rate") else None,
        "audio_channels": int(astream.get("channels", 0)) if astream and astream.get("channels") else None,
        "width": width,
        "height": height,
        "fps": str(vstream.get("r_frame_rate", "")) if vstream else "",
    }


def compute_image_pixel_diff(before_path: Path, after_path: Path) -> dict[str, Any]:
    with Image.open(before_path) as b_img, Image.open(after_path) as a_img:
        b_rgb = b_img.convert("RGB")
        a_rgb = a_img.convert("RGB")
        size_mismatch = b_rgb.size != a_rgb.size
        if size_mismatch:
            b_rgb = b_rgb.resize(a_rgb.size, Image.Resampling.BILINEAR)
        b_arr = np.asarray(b_rgb, dtype=np.int16)
        a_arr = np.asarray(a_rgb, dtype=np.int16)

    diff = np.abs(a_arr - b_arr)
    mae_rgb = round(float(diff.mean()), 4)
    mse = float(np.mean((a_arr.astype(np.float64) - b_arr.astype(np.float64)) ** 2))
    psnr_db = round(20.0 * math.log10(255.0 / math.sqrt(mse)), 2) if mse > 0.0 else None
    max_ch = diff.max(axis=2)
    changed_mask = max_ch > _DIFF_CHANNEL_THRESHOLD
    changed_pixels = int(np.count_nonzero(changed_mask))
    changed_ratio = round(changed_pixels / float(changed_mask.size), 6) if changed_mask.size else 0.0
    changed_bbox: list[int] | None = None
    if changed_pixels > 0:
        ys, xs = np.where(changed_mask)
        x0, y0 = int(xs.min()), int(ys.min())
        x1, y1 = int(xs.max()), int(ys.max())
        changed_bbox = [x0, y0, x1 - x0 + 1, y1 - y0 + 1]
    return {
        "mae_rgb": mae_rgb,
        "psnr_db": psnr_db,
        "changed_ratio": changed_ratio,
        "changed_bbox": changed_bbox,
        "size_mismatch": size_mismatch,
    }


def compare_video_frames_diff(
    settings: Settings,
    before_video: Path,
    after_video: Path,
    *,
    sample_times_sec: list[float] | None = None,
) -> dict[str, Any]:
    times = sample_times_sec if sample_times_sec else [0.1, 0.5]
    samples: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="vc_eval_diff_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, t_sec in enumerate(times):
            b_png = tmp_root / f"before_{idx}.png"
            a_png = tmp_root / f"after_{idx}.png"
            for src, dst in ((before_video, b_png), (after_video, a_png)):
                cmd = [
                    settings.ffmpeg_bin,
                    "-hide_banner",
                    "-v",
                    "error",
                    "-y",
                    "-ss",
                    f"{max(0.0, float(t_sec)):.3f}",
                    "-i",
                    str(src),
                    "-frames:v",
                    "1",
                    str(dst),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
                if proc.returncode != 0 or not dst.is_file():
                    return {
                        "ok": False,
                        "error": f"Failed extracting frame at {t_sec}s from {src}: {(proc.stderr or '')[:200]}",
                    }
            metrics = compute_image_pixel_diff(b_png, a_png)
            samples.append({"time_sec": round(float(t_sec), 3), **metrics})
    return {
        "ok": True,
        "sample_count": len(samples),
        "exact_match_frames": sum(1 for s in samples if s["mae_rgb"] == 0.0),
        "changed_frames": sum(1 for s in samples if s["mae_rgb"] > 0.0),
        "samples": samples,
    }


def verify_zip_package(
    zip_path: Path,
    *,
    expected_revision: int | None = None,
    expected_vcm_shas: list[str] | None = None,
    expected_source_substrings: list[str] | None = None,
    require_creative_reviews: bool = False,
) -> dict[str, Any]:
    if not zip_path.is_file():
        return {
            "ok": False,
            "zip_path": str(zip_path),
            "crc_ok": False,
            "reopen_ok": False,
            "source_retained": False,
        }

    with zipfile.ZipFile(zip_path) as zf:
        crc_ok = zf.testzip() is None
        names = set(zf.namelist())
        handoff = json.loads(zf.read("vidcraft-handoff.json")) if "vidcraft-handoff.json" in names else {}
        pid = str(handoff.get("root_project_id", ""))
        proj_info = (handoff.get("projects") or {}).get(pid) or {}
        has_reviews = "meta/creative_reviews.json" in names

        all_vcm_shas: list[str] = []
        vcm_shas_by_arc: dict[str, str] = {}
        all_retained_entries: list[str] = []
        for arc in sorted(n for n in names if n.endswith(".vcm")):
            raw = zf.read(arc)
            actual_sha = hashlib.sha256(raw).hexdigest()
            vcm_shas_by_arc[arc] = actual_sha
            if actual_sha not in all_vcm_shas:
                all_vcm_shas.append(actual_sha)
            with zipfile.ZipFile(io.BytesIO(raw)) as mod_zf:
                for mod_name in sorted(mod_zf.namelist()):
                    if mod_name.startswith("vidcraft-authoring-v1/") and mod_name != "vidcraft-authoring-v1/format.json":
                        if not mod_name.endswith("/"):
                            all_retained_entries.append(f"{arc}:{mod_name}")

        vcm_shas_verified: list[str] = []
        if expected_vcm_shas:
            for sha in expected_vcm_shas:
                arc = next((n for n in vcm_shas_by_arc if n.endswith(f"/{sha}.vcm") or n == f"{sha}.vcm"), None)
                if arc is None:
                    arc = next((n for n in vcm_shas_by_arc if sha[:16] in n), None)
                if arc is not None and vcm_shas_by_arc[arc] == sha:
                    vcm_shas_verified.append(sha)
                elif sha in all_vcm_shas:
                    vcm_shas_verified.append(sha)
        else:
            vcm_shas_verified = list(all_vcm_shas)

        if expected_source_substrings:
            retained_entries = [
                entry
                for entry in all_retained_entries
                if any(sub in entry.split(":", 1)[1] for sub in expected_source_substrings)
            ]
        else:
            retained_entries = list(all_retained_entries)

        reopen_ok = False
        reopen_rev = 0
        reopen_missing: list[str] = []
        if pid:
            with tempfile.TemporaryDirectory(prefix="vc_reopen_") as restore_tmp:
                restore_ws = Path(restore_tmp)
                extract_root = restore_ws / pid if handoff.get("layout", "project") == "project" else restore_ws
                extract_root.mkdir(parents=True, exist_ok=True)
                zf.extractall(extract_root)
                reopen_settings = Settings(
                    data_dir=restore_ws.resolve(),
                    allowed_roots=(restore_ws.resolve(),),
                )
                res = project_open_impl(reopen_settings, pid)
                if res.get("ok"):
                    data = res["data"]
                    reopen_rev = int(data.get("revision", 0))
                    reopen_missing = list(data.get("missing") or [])
                    rev_match = expected_revision is None or reopen_rev == expected_revision
                    reopen_ok = rev_match and not reopen_missing

    if expected_vcm_shas:
        source_retained = len(vcm_shas_verified) == len(expected_vcm_shas)
        if expected_source_substrings:
            source_retained = source_retained and len(retained_entries) >= len(expected_source_substrings)
    else:
        source_retained = bool(proj_info.get("assets")) or bool(all_retained_entries) or bool(names)

    overall_ok = (
        crc_ok
        and reopen_ok
        and source_retained
        and (not require_creative_reviews or has_reviews)
    )
    return {
        "ok": overall_ok,
        "zip_path": str(zip_path),
        "crc_ok": crc_ok,
        "reopen_ok": reopen_ok,
        "reopen_revision": reopen_rev,
        "reopen_missing": reopen_missing,
        "source_retained": source_retained,
        "has_creative_reviews": has_reviews,
        "vcm_shas_found": all_vcm_shas,
        "vcm_shas_verified": vcm_shas_verified,
        "retained_source_entries": retained_entries,
        "asset_count": len(proj_info.get("assets") or {}),
    }


def verify_qa_inspect(
    settings: Settings,
    trust_store: TrustStore | None,
    *,
    project_id: str,
    export_path: Path | None = None,
    revision: int | None = None,
    strict: bool = True,
    commercial: bool | None = None,
) -> dict[str, Any]:
    res = qa_inspect_impl(
        settings,
        trust_store,
        QAInspectIn(
            project_id=project_id,
            artifact=str(export_path) if export_path is not None else "",
            revision=revision,
            strict=strict,
            commercial=commercial,
            scopes=export_path is not None,
        ),
    )
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error")}
    data = res["data"]
    preflight = data.get("preflight") or {}
    post_export = data.get("post_export") or {}
    post_blocks = list(post_export.get("blocks") or [])
    qa_ok = bool(preflight.get("ok")) and (not post_blocks if export_path is not None else True)
    return {
        "ok": qa_ok,
        "revision": res.get("revision"),
        "preflight": preflight,
        "post_export": post_export if export_path is not None else None,
        "scopes": data.get("scopes"),
    }


def _load_trace_facts(trace_path: Path | None, summary_path: Path | None) -> dict[str, Any] | None:
    if summary_path is not None and summary_path.is_file():
        return json.loads(summary_path.read_text(encoding="utf-8"))
    if trace_path is not None and trace_path.is_file():
        try:
            from bench.mcp_trace_proxy import summarize_trace
        except ImportError:
            import sys

            repo_root = str(Path(__file__).resolve().parents[1])
            if repo_root not in sys.path:
                sys.path.insert(0, repo_root)
            from bench.mcp_trace_proxy import summarize_trace

        return summarize_trace(trace_path)
    return None


def build_evaluation_report(
    settings: Settings,
    *,
    project_id: str,
    export_path: Path | None = None,
    zip_path: Path | None = None,
    baseline_export_path: Path | None = None,
    revision: int | None = None,
    expected_frames: int | None = None,
    expect_audio: bool | None = None,
    expected_vcm_shas: list[str] | None = None,
    expected_source_substrings: list[str] | None = None,
    require_creative_reviews: bool = False,
    trace_path: Path | None = None,
    summary_path: Path | None = None,
    creative_review_raw: dict[str, Any] | None = None,
    trust_store: TrustStore | None = None,
) -> Wave13EvalReport:
    ffprobe_res = (
        verify_export_ffprobe(
            settings,
            export_path,
            expected_frames=expected_frames,
            expect_audio=expect_audio,
        )
        if export_path is not None
        else {"ok": False, "skipped": True}
    )
    qa_res = verify_qa_inspect(
        settings,
        trust_store,
        project_id=project_id,
        export_path=export_path,
        revision=revision,
        strict=True,
    )
    diff_res = (
        compare_video_frames_diff(settings, baseline_export_path, export_path)
        if (baseline_export_path is not None and export_path is not None)
        else None
    )
    zip_res = (
        verify_zip_package(
            zip_path,
            expected_revision=revision,
            expected_vcm_shas=expected_vcm_shas,
            expected_source_substrings=expected_source_substrings,
            require_creative_reviews=require_creative_reviews,
        )
        if zip_path is not None
        else {"ok": False, "skipped": True}
    )
    trace_res = _load_trace_facts(trace_path, summary_path)

    tech_ok = bool(qa_res.get("ok"))
    if export_path is not None:
        tech_ok = tech_ok and bool(ffprobe_res.get("ok"))
    if zip_path is not None:
        tech_ok = tech_ok and bool(zip_res.get("ok"))
    if diff_res is not None:
        tech_ok = tech_ok and bool(diff_res.get("ok"))

    facts = TechnicalVerificationFacts(
        ffprobe=ffprobe_res,
        qa_inspect=qa_res,
        render_diff=diff_res,
        zip_reopen=zip_res,
        mcp_trace=trace_res,
        technical_ok=tech_ok,
    )

    if creative_review_raw is not None:
        rubric = CreativeReviewRubric.model_validate(creative_review_raw)
    else:
        rubric = CreativeReviewRubric(human_listening_completed=False)

    return Wave13EvalReport(
        project_id=project_id,
        technical_facts=facts,
        creative_review=rubric,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--trust-file", type=Path, default=None)
    parser.add_argument("--export", type=Path, default=None)
    parser.add_argument("--baseline-export", type=Path, default=None)
    parser.add_argument("--zip", type=Path, default=None)
    parser.add_argument("--revision", type=int, default=None)
    parser.add_argument("--expected-frames", type=int, default=None)
    parser.add_argument("--expect-audio", choices=["yes", "no"], default=None)
    parser.add_argument("--trace", type=Path, default=None)
    parser.add_argument("--summary", type=Path, default=None)
    parser.add_argument("--creative-review", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    ws = args.workspace.resolve()
    roots = [ws]
    for p in (args.export, args.baseline_export, args.zip):
        if p is not None:
            roots.append(p.resolve().parent)
    settings = Settings(data_dir=ws, allowed_roots=tuple(dict.fromkeys(roots)))
    trust = TrustStore(args.trust_file.resolve()) if args.trust_file is not None else TrustStore()
    creative_raw = (
        json.loads(args.creative_review.read_text(encoding="utf-8"))
        if args.creative_review is not None
        else None
    )
    expect_audio = None if args.expect_audio is None else (args.expect_audio == "yes")
    report = build_evaluation_report(
        settings,
        project_id=args.project_id,
        export_path=args.export.resolve() if args.export is not None else None,
        zip_path=args.zip.resolve() if args.zip is not None else None,
        baseline_export_path=args.baseline_export.resolve() if args.baseline_export is not None else None,
        revision=args.revision,
        expected_frames=args.expected_frames,
        expect_audio=expect_audio,
        trace_path=args.trace.resolve() if args.trace is not None else None,
        summary_path=args.summary.resolve() if args.summary is not None else None,
        creative_review_raw=creative_raw,
        trust_store=trust,
    )
    payload = report.model_dump_json(indent=2)
    if args.out is not None:
        out = args.out.resolve()
        if out.is_relative_to(Path(__file__).resolve().parents[1]):
            parser.error("--out must be outside the repository")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)


if __name__ == "__main__":
    main()
