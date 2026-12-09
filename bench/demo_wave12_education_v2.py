"""Demo B v2: 60s bilingual VI/EN educational video with VieNeu warm worker,
forced alignment, karaoke captions, narration-driven TSX/Canvas VCM cues,
targeted Scene 3 revision, post-edit QA, strict export, and editable ZIP handoff.

Usage:
    uv run python bench/demo_wave12_education_v2.py --out /tmp/vidcraft-wave12-evidence/demo_b
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image, ImageDraw

import vidcraft
from vidcraft.app.assets import get_assets_manifest, save_assets_manifest
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.models import Project
from vidcraft.media.align import align_script_to_audio
from vidcraft.providers.contracts import AcquisitionRecord, ProductionRole
from vidcraft.render import subtitle_ass
from vidcraft.render.scan import scan_loudness
from vidcraft.settings import Settings
from vidcraft.storage.locks import project_lock

FPS_NUM = 24
FPS_DEN = 1
SCENE_FRAMES = 360  # 15.0s per scene
TOTAL_FRAMES = SCENE_FRAMES * 4  # 1440 frames = 60.0s
OUT_WIDTH = 1280
OUT_HEIGHT = 720

DEFAULT_VIENEU_PY = Path("/tmp/vidcraft-wave11-vieneu-python/bin/python")
DEFAULT_WHISPER_PY = Path("/home/kien/miniconda3/envs/whisper/bin/python")
DEFAULT_HUB_CACHE = Path("/home/kien/.cache/huggingface/hub")
DEFAULT_FONT_PATH = Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf")

MODULE_ID = "org.vidcraft.demo.hydrograph_v2"
ENTRYPOINT = "overlay"

BRIEF = (
    "Demo B v2 — Từ hạt mưa đến dòng sông / Hydrograph Dynamics (60s @ 24fps, 1440 frames, 1280x720).\n"
    "4 scenes (15s each): (1) Rainfall & Rain Gauge, (2) Infiltration & Surface Runoff,\n"
    "(3) Hydrograph & Peak Discharge, (4) Digital Twin Flood Forecasting & Reservoir Control.\n"
    "Pipeline: VieNeu Turbo CPU warm worker -> Whisper forced alignment -> narration_plan\n"
    "(karaoke ASS captions + TSX/Canvas VCM narration_cues) -> targeted Scene 3 revision\n"
    "(term shift + approved lexicon reading) -> post_edit_qa -> strict MP4/SRT export -> editable.zip."
)


@dataclass(frozen=True)
class SceneSpec:
    index: int
    scene_id: str
    vcm_id: str
    audio_id: str
    caption_id: str
    title: str
    subtitle: str
    metric_label: str
    metric_value: str
    accent_color: str
    bg_top: tuple[int, int, int]
    bg_bottom: tuple[int, int, int]
    spans: tuple[tuple[str, str], ...]
    cues: tuple[dict[str, Any], ...]


def _build_scenes() -> list[SceneSpec]:
    return [
        SceneSpec(
            index=1,
            scene_id="scene_1",
            vcm_id="vcm_1",
            audio_id="voice_1",
            caption_id="sub_1",
            title="1. Mưa rào & Lưu vực / Rainfall & Catchment",
            subtitle="Đo cường độ mưa và thu nước bề mặt",
            metric_label="Rainfall Intensity",
            metric_value="48 mm/h",
            accent_color="#38bdf8",
            bg_top=(11, 24, 44),
            bg_bottom=(18, 46, 74),
            spans=(
                ("vi", "Khi cơn mưa trút xuống lưu vực, công cụ "),
                ("en", "rain gauge"),
                ("vi", " đo cường độ nước rơi, khởi đầu hành trình của "),
                ("en", "watershed"),
                ("vi", " và dòng chảy."),
            ),
            cues=(
                {
                    "cue_id": "cue_rain_gauge",
                    "trigger_kind": "term",
                    "match_text": "rain gauge",
                    "hold_frames": 72,
                    "payload": {
                        "stage": 1,
                        "badge": "Rain Gauge • 48 mm/h",
                        "highlight_node": "gauge",
                    },
                },
                {
                    "cue_id": "cue_watershed",
                    "trigger_kind": "term",
                    "match_text": "watershed",
                    "hold_frames": 96,
                    "payload": {
                        "stage": 2,
                        "badge": "Watershed Basin • 120 km²",
                        "highlight_node": "basin",
                    },
                },
            ),
        ),
        SceneSpec(
            index=2,
            scene_id="scene_2",
            vcm_id="vcm_2",
            audio_id="voice_2",
            caption_id="sub_2",
            title="2. Thấm đất & Dòng chảy mặt / Infiltration & Runoff",
            subtitle="Phân chia lượng nước thấm xuống tầng đất và chảy tràn",
            metric_label="Runoff Coefficient",
            metric_value="0.62",
            accent_color="#34d399",
            bg_top=(12, 35, 36),
            bg_bottom=(17, 62, 54),
            spans=(
                ("vi", "Một phần nước thấm qua lớp đất mặt nhờ "),
                ("en", "infiltration"),
                ("vi", ", phần còn lại tạo thành "),
                ("en", "surface runoff"),
                ("vi", " đổ nhanh về lòng suối."),
            ),
            cues=(
                {
                    "cue_id": "cue_infiltration",
                    "trigger_kind": "term",
                    "match_text": "infiltration",
                    "hold_frames": 72,
                    "payload": {
                        "stage": 1,
                        "badge": "Infiltration • 18 mm/h",
                        "highlight_node": "soil",
                    },
                },
                {
                    "cue_id": "cue_runoff",
                    "trigger_kind": "term",
                    "match_text": "surface runoff",
                    "hold_frames": 96,
                    "payload": {
                        "stage": 2,
                        "badge": "Surface Runoff • 30 mm/h",
                        "highlight_node": "stream",
                    },
                },
            ),
        ),
        SceneSpec(
            index=3,
            scene_id="scene_3",
            vcm_id="vcm_3",
            audio_id="voice_3",
            caption_id="sub_3",
            title="3. Đường quá trình lũ / Hydrograph & Peak Discharge",
            subtitle="Theo dõi lưu lượng Q(t) và thời gian trễ đỉnh lũ",
            metric_label="Peak Discharge Qmax",
            metric_value="340 m³/s",
            accent_color="#f59e0b",
            bg_top=(34, 24, 18),
            bg_bottom=(66, 40, 20),
            spans=(
                ("en", "Hydrograph"),
                ("vi", " ghi lại lưu lượng nước theo thời gian, giúp kỹ sư xác định "),
                ("en", "peak discharge"),
                ("vi", " và độ trễ dòng chảy."),
            ),
            cues=(
                {
                    "cue_id": "cue_hydrograph",
                    "trigger_kind": "term",
                    "match_text": "hydrograph",
                    "hold_frames": 36,
                    "payload": {
                        "stage": 1,
                        "badge": "Hydrograph Curve Q(t)",
                        "highlight_node": "curve",
                    },
                },
                {
                    "cue_id": "cue_peak_discharge",
                    "trigger_kind": "term",
                    "match_text": "peak discharge",
                    "hold_frames": 72,
                    "payload": {
                        "stage": 2,
                        "badge": "Peak Discharge • 340 m³/s",
                        "highlight_node": "peak",
                    },
                },
            ),
        ),
        SceneSpec(
            index=4,
            scene_id="scene_4",
            vcm_id="vcm_4",
            audio_id="voice_4",
            caption_id="sub_4",
            title="4. Dự báo & Điều tiết / Digital Twin & Flood Control",
            subtitle="Cảnh báo sớm và vận hành hồ chứa bảo vệ hạ lưu",
            metric_label="Lead Time",
            metric_value="4.5 hours",
            accent_color="#a78bfa",
            bg_top=(24, 20, 48),
            bg_bottom=(44, 30, 82),
            spans=(
                ("vi", "Nhờ dự báo chính xác bằng mô hình "),
                ("en", "digital twin"),
                ("vi", ", hồ chứa điều tiết sớm và bảo vệ vùng hạ lưu trước "),
                ("en", "flash flood"),
                ("vi", "."),
            ),
            cues=(
                {
                    "cue_id": "cue_digital_twin",
                    "trigger_kind": "term",
                    "match_text": "digital twin",
                    "hold_frames": 72,
                    "payload": {
                        "stage": 1,
                        "badge": "Digital Twin Telemetry",
                        "highlight_node": "twin",
                    },
                },
                {
                    "cue_id": "cue_flash_flood",
                    "trigger_kind": "term",
                    "match_text": "flash flood",
                    "hold_frames": 96,
                    "payload": {
                        "stage": 2,
                        "badge": "Flood Gate Mitigation",
                        "highlight_node": "dam",
                    },
                },
            ),
        ),
    ]


SCENE_3_REVISED_SPANS: tuple[tuple[str, str], ...] = (
    ("vi", "Kỹ sư đọc dữ liệu trạm đo qua "),
    ("en", "API"),
    ("vi", " để tính độ trễ dòng chảy, rồi vẽ đường "),
    ("en", "hydrograph"),
    ("vi", " tại đỉnh lũ."),
)

SCENE_3_REVISED_LEXICON: list[dict[str, Any]] = [
    {
        "id": "lex-api-en",
        "version": 1,
        "term": "API",
        "reading": "A P I",
        "lang": "en",
        "voice_id": "minh-quan",
        "approved": True,
    }
]

SCENE_3_REVISED_CUES: list[dict[str, Any]] = [
    {
        "cue_id": "cue_api_telemetry",
        "trigger_kind": "term",
        "match_text": "API",
        "hold_frames": 36,
        "payload": {
            "stage": 1,
            "badge": "Telemetry API Stream",
            "highlight_node": "api",
        },
    },
    {
        "cue_id": "cue_hydrograph",
        "trigger_kind": "term",
        "match_text": "hydrograph",
        "hold_frames": 48,
        "payload": {
            "stage": 2,
            "badge": "Hydrograph Curve Q(t) • Revised",
            "highlight_node": "curve",
        },
    },
]


def _script_and_spans(spans: tuple[tuple[str, str], ...]) -> tuple[str, list[dict[str, Any]]]:
    parts: list[str] = []
    char_spans: list[dict[str, Any]] = []
    cursor = 0
    for lang, text in spans:
        parts.append(text)
        end = cursor + len(text)
        char_spans.append({"start_char": cursor, "end_char": end, "lang": lang})
        cursor = end
    return "".join(parts), char_spans


def _wrap_caption_text(text: str, *, max_line_chars: int = 55, max_lines: int = 3) -> str:
    """Wrap script onto <= max_lines lines of <= max_line_chars by swapping spaces to '\\n'.

    Replacing single spaces with '\\n' preserves exact character offsets so
    language_spans stay aligned without altering spoken text or word timings.
    """
    if "\n" in text:
        raise ValueError("Expected single-line canonical script before wrapping")
    lines: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        if n - start <= max_line_chars:
            lines.append(text[start:])
            break
        split_at = text.rfind(" ", start, start + max_line_chars + 1)
        if split_at <= start:
            raise ValueError(f"Cannot wrap line within {max_line_chars} chars: {text[start:]!r}")
        lines.append(text[start:split_at])
        start = split_at + 1
    if len(lines) > max_lines:
        raise ValueError(f"Wrapped caption exceeded {max_lines} lines ({len(lines)}): {lines!r}")
    if any(len(line) > max_line_chars for line in lines):
        raise ValueError(f"Wrapped caption line exceeded {max_line_chars} chars: {lines!r}")
    wrapped = "\n".join(lines)
    if len(wrapped) != len(text):
        raise AssertionError("Wrapped caption length changed")
    return wrapped


def _record_local_provenance(
    ws_settings: Settings,
    project_id: str,
    asset: dict[str, Any],
    *,
    provider: str,
    provider_asset_id: str,
    creator: str,
    license_id: str,
    license_url: str,
    mime: str,
    asset_role: ProductionRole = "",
    page_url: str = "",
    source_metadata: dict[str, Any] | None = None,
) -> None:
    """Attach explicit local license provenance onto an ingested project manifest record."""
    now_iso = datetime.now(timezone.utc).isoformat()
    aid = str(asset["asset_id"])
    record = AcquisitionRecord(
        provider=provider,
        provider_asset_id=provider_asset_id,
        page_url=page_url,
        creator=creator,
        license_id=license_id,
        license_url=license_url,
        license_status="ALLOWED",
        attribution_required=False,
        attribution_text="",
        intended_use="personal_noncommercial",
        approved_by="demo_wave12_education_v2",
        approved_at=now_iso,
        downloaded_at=now_iso,
        sha256=str(asset["sha256"]),
        bytes=int(asset["size"]),
        mime=mime,
        asset_id=aid,
        asset_role=asset_role,
        source_metadata=dict(source_metadata or {}),
    )
    with project_lock(ws_settings, project_id):
        manifest = get_assets_manifest(ws_settings, project_id)
        entry = manifest.get(aid)
        if not isinstance(entry, dict):
            raise RuntimeError(f"Ingested asset {aid} missing from manifest")
        entry["provenance"] = record.model_dump(mode="json")
        save_assets_manifest(ws_settings, project_id, manifest)


def _write_vcm_source(vcm_dir: Path) -> None:
    (vcm_dir / "src").mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": MODULE_ID,
        "version": "2.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": OUT_WIDTH,
            "height": OUT_HEIGHT,
            "fps": {"num": FPS_NUM, "den": FPS_DEN},
            "duration_frames": SCENE_FRAMES,
            "alpha_mode": "straight",
            "background": "transparent",
        },
        "entrypoints": [
            {
                "id": ENTRYPOINT,
                "role": "overlay",
                "entry": "index.html",
                "input_ports": [
                    {"name": "sceneIndex", "type": "scalar", "required": False},
                    {"name": "sceneTitle", "type": "text", "required": False},
                    {"name": "sceneSubtitle", "type": "text", "required": False},
                ],
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }
    (vcm_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    index_html = """<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    background: transparent;
    overflow: hidden;
    font-family: "Noto Sans", "DejaVu Sans", sans-serif;
  }
  #root {
    position: relative;
    width: 100%;
    height: 100%;
  }
</style>
</head>
<body>
<div id="root"></div>
<script src="./dist/scene.js"></script>
</body>
</html>
"""
    (vcm_dir / "index.html").write_text(index_html, encoding="utf-8")

    scene_tsx = r"""/* @jsx h */
interface CuePayload {
  stage?: number;
  badge?: string;
  highlight_node?: string;
}

interface NarrationCue {
  cue_id: string;
  matched_text?: string;
  local_start_frame: number;
  local_end_frame: number;
  payload?: CuePayload;
}

interface VcmProps {
  sceneIndex?: number;
  sceneTitle?: string;
  sceneSubtitle?: string;
  metricLabel?: string;
  metricValue?: string;
  accentColor?: string;
  narration_cues?: NarrationCue[];
}

function h(tag: string, props: Record<string, any> | null, ...children: any[]): HTMLElement {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (k === "style" && typeof v === "object") {
        Object.assign(el.style, v);
      } else {
        el.setAttribute(k, String(v));
      }
    }
  }
  for (const child of children) {
    if (typeof child === "string" || typeof child === "number") {
      el.appendChild(document.createTextNode(String(child)));
    } else if (child) {
      el.appendChild(child);
    }
  }
  return el;
}

const W = 1280;
const H = 720;

const root = document.getElementById("root")!;
const stage = (
  <div
    style={{
      position: "absolute",
      left: "0px",
      top: "0px",
      width: "1280px",
      height: "720px",
      transformOrigin: "top left",
    }}
  />
);
const canvas = (
  <canvas
    width={W}
    height={H}
    style={{ position: "absolute", left: "0px", top: "0px", width: "1280px", height: "720px" }}
  />
) as HTMLCanvasElement;

const headerCard = (
  <div
    style={{
      position: "absolute",
      left: "48px",
      top: "32px",
      padding: "14px 22px",
      borderRadius: "14px",
      background: "rgba(10, 18, 34, 0.78)",
      border: "1px solid rgba(255,255,255,0.18)",
      color: "#f8fafc",
      maxWidth: "740px",
    }}
  />
);
const titleEl = <div style={{ fontSize: "27px", fontWeight: "700", lineHeight: "1.2" }} />;
const subtitleEl = <div style={{ fontSize: "16px", color: "#cbd5e1", marginTop: "6px" }} />;
headerCard.appendChild(titleEl);
headerCard.appendChild(subtitleEl);

const cuePill = (
  <div
    style={{
      position: "absolute",
      right: "48px",
      top: "36px",
      width: "340px",
      padding: "14px 18px",
      borderRadius: "14px",
      background: "rgba(15, 23, 42, 0.85)",
      border: "2px solid #38bdf8",
      color: "#f8fafc",
      textAlign: "left",
    }}
  />
);
const cueLabelEl = <div style={{ fontSize: "12px", fontWeight: "700", letterSpacing: "0.08em", color: "#94a3b8" }}>ACTIVE TERM CUE</div>;
const cueValueEl = <div style={{ fontSize: "21px", fontWeight: "700", marginTop: "4px" }}>Stage 0</div>;
cuePill.appendChild(cueLabelEl);
cuePill.appendChild(cueValueEl);

// Deterministic indicator square at fixed top-right corner for pixel verification
const cueBeacon = (
  <div
    id="cue-beacon"
    style={{
      position: "absolute",
      right: "54px",
      top: "44px",
      width: "28px",
      height: "28px",
      borderRadius: "6px",
      background: "#1e293b",
    }}
  />
);

const metricBox = (
  <div
    style={{
      position: "absolute",
      left: "48px",
      top: "146px",
      padding: "10px 18px",
      borderRadius: "10px",
      background: "rgba(15, 23, 42, 0.75)",
      border: "1px solid rgba(255,255,255,0.14)",
      color: "#e2e8f0",
    }}
  />
);
const metricLabelEl = <div style={{ fontSize: "12px", color: "#94a3b8" }} />;
const metricValEl = <div style={{ fontSize: "24px", fontWeight: "700" }} />;
metricBox.appendChild(metricLabelEl);
metricBox.appendChild(metricValEl);

stage.appendChild(canvas);
stage.appendChild(headerCard);
stage.appendChild(cuePill);
stage.appendChild(cueBeacon);
stage.appendChild(metricBox);
root.appendChild(stage);

function syncStageScale(): void {
  const sx = window.innerWidth / W;
  const sy = window.innerHeight / H;
  stage.style.transform = `scale(${sx}, ${sy})`;
}
syncStageScale();

function drawSceneDiagram(
  ctx: CanvasRenderingContext2D,
  sceneIndex: number,
  frame: number,
  stage: number,
  activeNode: string,
  accent: string
): void {
  ctx.clearRect(0, 0, W, H);

  // Subtle stage progress track along upper diagram frame
  const bx = 48;
  const by = 225;
  const bw = 1184;
  const bh = 315;

  ctx.save();
  ctx.fillStyle = "rgba(8, 15, 30, 0.52)";
  ctx.strokeStyle = "rgba(255, 255, 255, 0.16)";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.roundRect(bx, by, bw, bh, 18);
  ctx.fill();
  ctx.stroke();

  // Grid lines
  ctx.strokeStyle = "rgba(148, 163, 184, 0.12)";
  ctx.lineWidth = 1;
  for (let gx = bx + 80; gx < bx + bw; gx += 120) {
    ctx.beginPath();
    ctx.moveTo(gx, by + 20);
    ctx.lineTo(gx, by + bh - 20);
    ctx.stroke();
  }
  for (let gy = by + 60; gy < by + bh; gy += 65) {
    ctx.beginPath();
    ctx.moveTo(bx + 20, gy);
    ctx.lineTo(bx + bw - 20, gy);
    ctx.stroke();
  }

  const t = (frame % 360) / 360;

  if (sceneIndex === 1) {
    // Cloud + rain drops + Rain Gauge + Catchment Basin
    ctx.fillStyle = activeNode === "gauge" ? "#38bdf8" : "#cbd5e1";
    ctx.beginPath();
    ctx.arc(280, by + 76, 36, 0, Math.PI * 2);
    ctx.arc(325, by + 64, 44, 0, Math.PI * 2);
    ctx.arc(375, by + 78, 34, 0, Math.PI * 2);
    ctx.fill();

    // Animated deterministic rain streaks
    ctx.strokeStyle = "#7dd3fc";
    ctx.lineWidth = 3;
    for (let i = 0; i < 8; i++) {
      const rx = 250 + i * 24;
      const ry = by + 125 + ((frame * 9 + i * 23) % 85);
      ctx.beginPath();
      ctx.moveTo(rx, ry);
      ctx.lineTo(rx - 6, ry + 18);
      ctx.stroke();
    }

    // Rain Gauge cylinder
    const gaugeHighlight = activeNode === "gauge" || stage >= 1;
    ctx.strokeStyle = gaugeHighlight ? "#22d3ee" : "#94a3b8";
    ctx.lineWidth = gaugeHighlight ? 4 : 2;
    ctx.strokeRect(470, by + 130, 74, 130);
    const fillH = Math.min(115, 25 + Math.floor(t * 90));
    ctx.fillStyle = gaugeHighlight ? "rgba(34, 211, 238, 0.78)" : "rgba(56, 189, 248, 0.45)";
    ctx.fillRect(474, by + 258 - fillH, 66, fillH);

    // Watershed basin curve
    const basinHighlight = activeNode === "basin" || stage >= 2;
    ctx.strokeStyle = basinHighlight ? "#fbbf24" : "#64748b";
    ctx.lineWidth = basinHighlight ? 5 : 3;
    ctx.beginPath();
    ctx.moveTo(640, by + 115);
    ctx.quadraticCurveTo(840, by + 290, 1140, by + 235);
    ctx.stroke();
    if (basinHighlight) {
      ctx.fillStyle = "rgba(251, 191, 36, 0.22)";
      ctx.lineTo(1140, by + 280);
      ctx.lineTo(640, by + 280);
      ctx.closePath();
      ctx.fill();
    }
  } else if (sceneIndex === 2) {
    // Soil profile + infiltration arrows + surface runoff stream
    const soilActive = activeNode === "soil" || stage >= 1;
    const streamActive = activeNode === "stream" || stage >= 2;

    ctx.fillStyle = soilActive ? "rgba(52, 211, 153, 0.25)" : "rgba(100, 116, 139, 0.2)";
    ctx.fillRect(110, by + 155, 520, 115);
    ctx.strokeStyle = soilActive ? "#34d399" : "#64748b";
    ctx.lineWidth = soilActive ? 4 : 2;
    ctx.strokeRect(110, by + 155, 520, 115);

    // Infiltration downward arrows
    ctx.strokeStyle = soilActive ? "#6ee7b7" : "#94a3b8";
    ctx.lineWidth = 4;
    for (let i = 0; i < 4; i++) {
      const ax = 180 + i * 120;
      const ay = by + 75 + ((frame * 4 + i * 17) % 60);
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(ax, ay + 55);
      ctx.stroke();
    }

    // Surface runoff channel
    ctx.strokeStyle = streamActive ? "#38bdf8" : "#64748b";
    ctx.lineWidth = streamActive ? 8 : 4;
    ctx.beginPath();
    ctx.moveTo(680, by + 125);
    ctx.bezierCurveTo(820, by + 140, 960, by + 230, 1160, by + 245);
    ctx.stroke();
  } else if (sceneIndex === 3) {
    // Hydrograph curve Q(t) with rising limb, peak discharge, and lag time marker
    const ox = 140;
    const oy = by + 265;
    const gw = 1000;
    const gh = 200;

    // Axes
    ctx.strokeStyle = "#cbd5e1";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(ox, by + 40);
    ctx.lineTo(ox, oy);
    ctx.lineTo(ox + gw, oy);
    ctx.stroke();

    // Hydrograph bell/skewed curve
    const curveActive = activeNode === "curve" || activeNode === "api" || stage >= 1;
    const peakActive = activeNode === "peak" || stage >= 2;
    ctx.strokeStyle = curveActive ? "#f59e0b" : "#94a3b8";
    ctx.lineWidth = curveActive ? 6 : 3;
    ctx.beginPath();
    const steps = 80;
    const maxStep = stage >= 1 ? steps : Math.max(12, Math.floor(t * steps));
    let peakX = ox;
    let peakY = oy;
    for (let s = 0; s <= maxStep; s++) {
      const u = s / steps;
      const q = Math.pow(u / 0.38, 2.4) * Math.exp(2.4 * (1 - u / 0.38));
      const x = ox + u * gw;
      const y = oy - Math.min(1.0, q) * (gh - 20);
      if (s === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
      if (y < peakY) {
        peakY = y;
        peakX = x;
      }
    }
    ctx.stroke();

    // Peak marker
    ctx.fillStyle = peakActive ? "#ef4444" : accent;
    ctx.beginPath();
    ctx.arc(peakX, peakY, peakActive ? 12 : 7, 0, Math.PI * 2);
    ctx.fill();
    if (peakActive) {
      ctx.strokeStyle = "#fecaca";
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(peakX, peakY, 22, 0, Math.PI * 2);
      ctx.stroke();
    }
  } else {
    // Digital Twin telemetry nodes + Reservoir dam
    const twinActive = activeNode === "twin" || stage >= 1;
    const damActive = activeNode === "dam" || stage >= 2;

    // Telemetry ring
    ctx.strokeStyle = twinActive ? "#a78bfa" : "#64748b";
    ctx.lineWidth = twinActive ? 5 : 2;
    ctx.beginPath();
    ctx.arc(320, by + 160, 88, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = twinActive ? "rgba(167, 139, 250, 0.24)" : "rgba(100, 116, 139, 0.14)";
    ctx.fill();

    // Connecting telemetry link
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 4;
    ctx.setLineDash([12, 8]);
    ctx.beginPath();
    ctx.moveTo(420, by + 160);
    ctx.lineTo(740, by + 160);
    ctx.stroke();
    ctx.setLineDash([]);

    // Reservoir gate block
    ctx.fillStyle = damActive ? "#22c55e" : "#475569";
    ctx.fillRect(760, by + 95, 160, 145);
    ctx.fillStyle = "rgba(56, 189, 248, 0.55)";
    ctx.fillRect(920, by + 175, 220, 65);
  }

  // Stage timeline bar at bottom of diagram box
  for (let st = 0; st < 3; st++) {
    const sx = bx + 32 + st * 140;
    const sy = by + bh - 24;
    ctx.fillStyle = stage >= st ? accent : "rgba(148, 163, 184, 0.3)";
    ctx.fillRect(sx, sy, 120, 8);
  }

  ctx.restore();
}

(window as any).VidCraft = {
  seek: async (frame: number) => {
    syncStageScale();
    const props: VcmProps = (window as any).__VCM_PROPS__ || {};
    const sceneIndex = Number(props.sceneIndex || 1);
    const accent = String(props.accentColor || "#38bdf8");
    titleEl.textContent = String(props.sceneTitle || "Hydrograph Dynamics");
    subtitleEl.textContent = String(props.sceneSubtitle || "");
    metricLabelEl.textContent = String(props.metricLabel || "Metric");
    metricValEl.textContent = String(props.metricValue || "");

    const cues = Array.isArray(props.narration_cues) ? props.narration_cues : [];
    const activeCue = cues.find(
      (cue) =>
        cue &&
        frame >= Number(cue.local_start_frame) &&
        frame < Number(cue.local_end_frame)
    );
    let stage = 0;
    for (const cue of cues) {
      if (cue && frame >= Number(cue.local_start_frame)) {
        const st = Number(cue.payload?.stage ?? 1);
        if (st > stage) stage = st;
      }
    }

    if (activeCue) {
      cuePill.style.borderColor = "#10b981";
      cuePill.style.background = "rgba(6, 78, 59, 0.92)";
      cueValueEl.textContent = String(activeCue.payload?.badge || activeCue.matched_text || activeCue.cue_id);
      cueBeacon.style.background = activeCue.cue_id === "cue_hydrograph" ? "#00ff00" : "#10b981";
    } else {
      cuePill.style.borderColor = accent;
      cuePill.style.background = "rgba(15, 23, 42, 0.85)";
      cueValueEl.textContent = stage > 0 ? `Stage ${stage} Active` : "Listening...";
      cueBeacon.style.background = "#1e293b";
    }

    const ctx = canvas.getContext("2d");
    if (ctx) {
      drawSceneDiagram(
        ctx,
        sceneIndex,
        frame,
        stage,
        String(activeCue?.payload?.highlight_node || ""),
        accent
      );
    }
  },
};
"""
    (vcm_dir / "src" / "scene.tsx").write_text(scene_tsx, encoding="utf-8")


def _generate_bg_plate(path: Path, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> None:
    img = Image.new("RGB", (OUT_WIDTH, OUT_HEIGHT))
    draw = ImageDraw.Draw(img)
    for y in range(OUT_HEIGHT):
        alpha = y / float(max(1, OUT_HEIGHT - 1))
        r = int(round(top[0] * (1.0 - alpha) + bottom[0] * alpha))
        g = int(round(top[1] * (1.0 - alpha) + bottom[1] * alpha))
        b = int(round(top[2] * (1.0 - alpha) + bottom[2] * alpha))
        draw.line([(0, y), (OUT_WIDTH, y)], fill=(r, g, b))
    img.save(path, format="PNG")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _ffprobe_json(ffprobe_bin: str, media_path: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        [
            ffprobe_bin,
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


def _decode_audio_metrics(ffmpeg_bin: str, mp4_path: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-i",
            str(mp4_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        timeout=60,
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg audio decode failed: {proc.stderr.decode(errors='replace')}")
    pcm = np.frombuffer(proc.stdout, dtype="<f4")
    if pcm.size == 0 or not np.isfinite(pcm).all():
        raise RuntimeError("Decoded MP4 audio is empty or contains non-finite samples")
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    peak = float(np.max(np.abs(pcm)))
    rms_db = round(20.0 * math.log10(max(rms, 1e-9)), 2)
    peak_db = round(20.0 * math.log10(max(peak, 1e-9)), 2)
    return {
        "sample_rate": 48000,
        "samples": int(pcm.size),
        "duration_sec": round(pcm.size / 48000.0, 4),
        "rms_dbfs": rms_db,
        "peak_dbfs": peak_db,
        "clipped_samples": int(np.sum(np.abs(pcm) >= 0.999)),
    }


def _extract_mp4_frame_bgr(mp4_path: Path, frame_idx: int) -> np.ndarray:
    cap = cv2.VideoCapture(str(mp4_path))
    try:
        if not cap.isOpened():
            raise RuntimeError(f"Failed to open {mp4_path}")
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ok, frame = cap.read()
        if not ok:
            raise RuntimeError(f"Failed to decode frame {frame_idx} from {mp4_path}")
        return frame
    finally:
        cap.release()


def _beacon_is_bright_green(frame_bgr: np.ndarray) -> bool:
    # Beacon is at right: 54px..82px, top: 44px..72px on 1280x720
    # In 1280x720: x in [1202, 1222], y in [48, 68]
    patch = frame_bgr[48:68, 1202:1222]
    b, g, r = patch.mean(axis=(0, 1))
    return bool(g > 170 and r < 90 and b < 90)


def _load_project_json(workspace: Path, project_id: str) -> Project:
    path = workspace / project_id / ".vidcraft" / "timeline.json"
    return Project.model_validate(json.loads(path.read_text(encoding="utf-8")))


async def run_demo(out: Path) -> dict[str, Any]:
    wall_start = time.monotonic()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "brief.txt").write_text(BRIEF + "\n", encoding="utf-8")

    vieneu_py = Path(os.environ.get("VIDCRAFT_VIENEU_PYTHON", str(DEFAULT_VIENEU_PY)))
    whisper_py = Path(os.environ.get("VIDCRAFT_WHISPER_PYTHON", str(DEFAULT_WHISPER_PY)))
    hub_cache = Path(os.environ.get("VIDCRAFT_VIENEU_HUB_CACHE", str(DEFAULT_HUB_CACHE)))
    if not vieneu_py.is_file():
        raise RuntimeError(f"VieNeu Python missing: {vieneu_py}")
    if not whisper_py.is_file():
        raise RuntimeError(f"Whisper Python missing: {whisper_py}")
    if not hub_cache.is_dir():
        raise RuntimeError(f"HuggingFace hub cache missing: {hub_cache}")
    if not DEFAULT_FONT_PATH.is_file():
        raise RuntimeError(f"Noto Sans font missing: {DEFAULT_FONT_PATH}")

    workspace = out / "workspace"
    trust_file = out / "fixture-trust.json"
    vcm_src_dir = out / "vcm_sources"
    _write_vcm_source(vcm_src_dir)

    assets_stage = out / "staging_assets"
    assets_stage.mkdir(parents=True, exist_ok=True)
    scenes = _build_scenes()
    bg_paths: list[Path] = []
    for sc in scenes:
        bg_p = assets_stage / f"{sc.scene_id}_bg.png"
        _generate_bg_plate(bg_p, sc.bg_top, sc.bg_bottom)
        bg_paths.append(bg_p)
    staged_font = assets_stage / "NotoSans-Regular.ttf"
    shutil.copyfile(DEFAULT_FONT_PATH, staged_font)

    module_path = Path(vidcraft.__file__).resolve()
    server_env = {
        **os.environ,
        "VIDCRAFT_WORKSPACE": str(workspace),
        "VIDCRAFT_ALLOWED_ROOTS": f"{out}{os.pathsep}{workspace}",
        "VIDCRAFT_TRUST_FILE": str(trust_file),
        "VIDCRAFT_VIENEU_PYTHON": str(vieneu_py),
        "VIDCRAFT_VIENEU_HUB_CACHE": str(hub_cache),
        "VIDCRAFT_VIENEU_IDLE_SEC": "300",
        "VIDCRAFT_WHISPER_PYTHON": str(whisper_py),
        "VIDCRAFT_WHISPER_HUB_CACHE": str(hub_cache),
        "VIDCRAFT_FONTS": "Noto Sans,DejaVu Sans",
        "PYTHONPATH": str(module_path.parents[1]),
    }
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "vidcraft.mcp.server"],
        env=server_env,
    )

    mcp_calls = 0
    trace_path = out / "mcp-trace.jsonl"

    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(tool: str, **params: Any) -> dict[str, Any]:
            nonlocal mcp_calls
            t0 = time.monotonic()
            result = await session.call_tool(tool, params)
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            response = result.structured_content
            if response is None and result.content and result.content[0].type == "text":
                raw = result.content[0].text
                response = {"error": raw} if result.is_error else json.loads(raw)
            mcp_calls += 1
            with trace_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "call_index": mcp_calls,
                            "tool": tool,
                            "params": params,
                            "response": response,
                            "wall_ms": elapsed_ms,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
            if result.is_error or not isinstance(response, dict) or not response.get("ok"):
                raise RuntimeError(f"MCP {tool} failed: {response}")
            return response["data"]

        async def wait_job(project_id: str, job_id: str, *, timeout_s: float = 600.0) -> dict[str, Any]:
            deadline = time.monotonic() + timeout_s
            job_polls = 0
            while time.monotonic() < deadline:
                job_polls += 1
                res = await call("job_get", project_id=project_id, job_id=job_id, wait_ms=15000)
                job = res["job"]
                if job["status"] == "completed":
                    job["_poll_calls"] = job_polls
                    return job
                if job["status"] not in {"queued", "running"}:
                    raise RuntimeError(f"Job {job_id} failed: {job}")
            await call("job_cancel", project_id=project_id, job_id=job_id)
            raise TimeoutError(f"Job {job_id} timed out after {timeout_s}s")

        # 1. Create project + ingest font & scene plates
        ws_settings = Settings(data_dir=workspace, allowed_roots=(out, workspace))
        proj = await call(
            "project_create",
            inp={"name": "Từ hạt mưa đến dòng sông / Hydrograph Dynamics", "profile": "youtube_landscape_24"},
        )
        pid = proj["project_id"]
        rev = int(proj["revision"])

        font_asset = (await call("asset_ingest", inp={"project_id": pid, "path": str(staged_font), "mode": "copy"}))["asset"]
        _record_local_provenance(
            ws_settings,
            pid,
            font_asset,
            provider="local_system_font",
            provider_asset_id="NotoSans-Regular.ttf",
            creator="Google LLC (fonts-noto-core)",
            license_id="OFL-1.1",
            license_url="https://scripts.sil.org/OFL",
            mime="font/ttf",
            asset_role="font",
            source_metadata={"origin": "local_system_package", "package": "fonts-noto-core"},
        )
        await call(
            "project_maintain",
            inp={"project_id": pid, "action": "font_attach", "asset_ids": [font_asset["asset_id"]], "family": "Noto Sans"},
        )
        bg_assets: list[dict[str, Any]] = []
        for sc, bg_p in zip(scenes, bg_paths):
            ing = await call("asset_ingest", inp={"project_id": pid, "path": str(bg_p), "mode": "copy"})
            bg_asset = ing["asset"]
            _record_local_provenance(
                ws_settings,
                pid,
                bg_asset,
                provider="local_synthetic",
                provider_asset_id=f"{sc.scene_id}_bg",
                creator="VIDCraft Demo B v2 (self-authored PIL gradient)",
                license_id="CC0-1.0",
                license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                mime="image/png",
                source_metadata={
                    "origin": "local_synthetic_plate",
                    "scene_id": sc.scene_id,
                    "width": OUT_WIDTH,
                    "height": OUT_HEIGHT,
                },
            )
            bg_assets.append(bg_asset)

        # 2. Build editable TSX/Canvas VCM with retain_source=True & approve hash in TrustStore
        built = await call(
            "codevideo",
            inp={"action": "build", "project_id": pid, "path": str(vcm_src_dir), "retain_source": True},
        )
        if not built.get("source_retained"):
            raise RuntimeError("VCM build did not retain editable TSX source")
        TrustStore(trust_file).approve(
            built["sha256"],
            package_id=MODULE_ID,
            signer="Demo B v2 educational module",
        )

        # Standalone VCM preview check at frame 0
        vcm_pkg_path = workspace / pid / ".vidcraft" / "modules" / f"{built['sha256']}.vcm"
        vcm_preview = await call(
            "codevideo",
            inp={
                "action": "preview",
                "project_id": pid,
                "path": str(vcm_pkg_path),
                "frame": 45,
                "props": {
                    "sceneIndex": 3,
                    "sceneTitle": scenes[2].title,
                    "sceneSubtitle": scenes[2].subtitle,
                    "metricLabel": scenes[2].metric_label,
                    "metricValue": scenes[2].metric_value,
                    "accentColor": scenes[2].accent_color,
                    "narration_cues": [
                        {
                            "cue_id": "cue_hydrograph",
                            "local_start_frame": 10,
                            "local_end_frame": 80,
                            "payload": {"stage": 2, "badge": "Hydrograph Curve Q(t)"},
                        }
                    ],
                },
            },
        )
        shutil.copyfile(vcm_preview["path"], out / "preview_vcm_standalone.png")

        # 3. Assemble 4 scenes (60s = 1440 frames) on V1 and VCM overlays on O1
        setup_ops: list[dict[str, Any]] = [{"op": "add_track", "track_id": "O1", "type": "overlay"}]
        for idx, sc in enumerate(scenes):
            start_f = idx * SCENE_FRAMES
            setup_ops.append(
                {
                    "op": "insert_clip",
                    "track_id": "V1",
                    "clip_id": sc.scene_id,
                    "asset_id": bg_assets[idx]["asset_id"],
                    "at_frame": start_f,
                    "duration_frames": SCENE_FRAMES,
                }
            )
            setup_ops.append(
                {
                    "op": "add_vcm_clip",
                    "track_id": "O1",
                    "clip_id": sc.vcm_id,
                    "module_id": MODULE_ID,
                    "module_hash": f"sha256:{built['sha256']}",
                    "entrypoint": ENTRYPOINT,
                    "at_frame": start_f,
                    "duration_frames": SCENE_FRAMES,
                    "props": {
                        "sceneIndex": sc.index,
                        "sceneTitle": sc.title,
                        "sceneSubtitle": sc.subtitle,
                        "metricLabel": sc.metric_label,
                        "metricValue": sc.metric_value,
                        "accentColor": sc.accent_color,
                    },
                }
            )

        await call("timeline_patch", inp={"project_id": pid, "base_revision": rev, "request_id": "setup-scenes", "ops": setup_ops, "dry_run": True})
        rev = int((await call("timeline_patch", inp={"project_id": pid, "base_revision": rev, "request_id": "setup-scenes", "ops": setup_ops}))["new_revision"])

        # 4. Synthesize 4 bilingual segments via VieNeu Turbo CPU + Forced Alignment + narration_plan
        speech_telemetry: list[dict[str, Any]] = []
        alignment_telemetry: list[dict[str, Any]] = []
        scene3_audio_v1_asset_id = ""
        scene3_cue_before: dict[str, Any] = {}

        for idx, sc in enumerate(scenes):
            raw_script, char_spans = _script_and_spans(sc.spans)
            script_text = _wrap_caption_text(raw_script, max_line_chars=55, max_lines=3)
            tts_t0 = time.monotonic()
            speech_job_req = await call(
                "speech_synthesize",
                inp={
                    "project_id": pid,
                    "backend": "vieneu-turbo",
                    "request": {
                        "voice_id": "minh-quan",
                        "spans": [{"lang": lg, "text": txt} for lg, txt in sc.spans],
                        "rate": 1.0,
                    },
                },
            )
            speech_job = await wait_job(pid, speech_job_req["job_id"])
            tts_wall_s = round(time.monotonic() - tts_t0, 4)
            wav_path = Path(speech_job["artifacts"]["speech"])
            samples = int(speech_job["artifacts"]["samples"])
            sample_rate = int(speech_job["artifacts"]["sample_rate"])
            audio_sec = round(samples / float(sample_rate), 4)

            speech_telemetry.append(
                {
                    "segment": sc.scene_id,
                    "phase": "initial",
                    "warm_stage": "cold_start_with_model_load" if idx == 0 else "warm_worker_reuse",
                    "wall_sec": tts_wall_s,
                    "audio_sec": audio_sec,
                    "rtf": round(tts_wall_s / audio_sec, 4) if audio_sec > 0 else None,
                    "samples": samples,
                    "sample_rate": sample_rate,
                    "model_version": speech_job["artifacts"].get("model_version"),
                    "job_polls": speech_job["_poll_calls"],
                    "sha256": speech_job["artifacts"].get("sha256"),
                }
            )

            # Real forced alignment via Whisper small
            align_t0 = time.monotonic()
            align_res = align_script_to_audio(
                wav_path,
                script_text,
                lang="vi",
                language_spans=char_spans,
                model="small",
                whisper_python=whisper_py,
                hub_cache=hub_cache,
            )
            align_wall_s = round(time.monotonic() - align_t0, 4)
            alignment_telemetry.append(
                {
                    "segment": sc.scene_id,
                    "phase": "initial",
                    "backend": align_res.backend,
                    "model": align_res.model,
                    "duration_ms": align_res.duration_ms,
                    "matched_ratio": align_res.matched_ratio,
                    "word_count": len(align_res.words),
                    "wall_sec": align_wall_s,
                    "review_flags": align_res.review_flags,
                    "words": [w.model_dump(mode="json") for w in align_res.words],
                }
            )

            wav_asset = (await call("asset_ingest", inp={"project_id": pid, "path": str(wav_path), "mode": "copy"}))["asset"]
            _record_local_provenance(
                ws_settings,
                pid,
                wav_asset,
                provider="local_tts_vieneu",
                provider_asset_id=f"{sc.audio_id}_initial",
                page_url="https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo",
                creator="VieNeu-TTS-v3-Turbo (local CPU synthesis, voice=minh-quan)",
                license_id="CC0-1.0",
                license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                mime="audio/wav",
                source_metadata={
                    "origin": "local_tts_synthesis",
                    "tts_backend": "vieneu-turbo",
                    "model": "pnnbao-ump/VieNeu-TTS-v3-Turbo",
                    "model_license": "Apache-2.0",
                    "voice_id": "minh-quan",
                    "scene_id": sc.scene_id,
                    "phase": "initial",
                },
            )
            if sc.index == 3:
                scene3_audio_v1_asset_id = wav_asset["asset_id"]

            slot_start = idx * SCENE_FRAMES + 12
            slot_end = (idx + 1) * SCENE_FRAMES - 12
            plan_res = await call(
                "director",
                inp={
                    "action": "narration_plan",
                    "project_id": pid,
                    "base_revision": rev,
                    "request_id": f"narration-init-{sc.scene_id}",
                    "narration": {
                        "scene_clip_id": sc.scene_id,
                        "start_frame": slot_start,
                        "end_frame": slot_end,
                        "audio_track_id": "A1",
                        "caption_track_id": "T1",
                        "audio_clip_id": sc.audio_id,
                        "caption_clip_id": sc.caption_id,
                        "asset_id": wav_asset["asset_id"],
                        "asset_sha256": wav_asset["sha256"],
                        "script": script_text,
                        "lang": "vi",
                        "language_spans": char_spans,
                        "caption_style_id": "caption.lower_third",
                        "target_vcm_clip_id": sc.vcm_id,
                        "alignment_backend": align_res.backend,
                        "word_timings": [
                            {
                                "text": w.text,
                                "start_ms": w.start_ms,
                                "end_ms": w.end_ms,
                                "lang": w.lang,
                                "confidence": w.confidence,
                                "aligned": w.aligned,
                            }
                            for w in align_res.words
                        ],
                        "animation_cues": list(sc.cues),
                    },
                },
            )
            if sc.index == 3:
                scene3_cue_before = next(
                    c for c in plan_res["narration"]["timing"]["animation_cues"] if c["cue_id"] == "cue_hydrograph"
                )

            patch_res = await call("timeline_patch", inp=plan_res["proposed_patch"])
            rev = int(patch_res["new_revision"])

        # Apply -3.0 dB headroom gain to all narration voice clips
        gain_ops = [
            {"op": "set_gain", "clip_id": sc.audio_id, "gain_db": -3.0}
            for sc in scenes
        ]
        rev = int(
            (
                await call(
                    "timeline_patch",
                    inp={
                        "project_id": pid,
                        "base_revision": rev,
                        "request_id": "voice-gain-headroom",
                        "ops": gain_ops,
                    },
                )
            )["new_revision"]
        )

        rev_before_edit = rev

        # Save initial ASS subtitles snapshot before Scene 3 revision
        proj_before = _load_project_json(workspace, pid)
        ass_before_path = out / "subs_before_revision.ass"
        subtitle_ass.write_ass(proj_before, ass_before_path, fonts=["Noto Sans", "DejaVu Sans"])
        ass_before_text = ass_before_path.read_text(encoding="utf-8")

        # 5. Synthesize & align revised Scene 3 FIRST (read-only planning) so we know exact late cue frame
        rev3_raw_script, rev3_char_spans = _script_and_spans(SCENE_3_REVISED_SPANS)
        rev3_script = _wrap_caption_text(rev3_raw_script, max_line_chars=55, max_lines=3)
        tts_rev_t0 = time.monotonic()
        rev3_job_req = await call(
            "speech_synthesize",
            inp={
                "project_id": pid,
                "backend": "vieneu-turbo",
                "request": {
                    "voice_id": "minh-quan",
                    "spans": [{"lang": lg, "text": txt} for lg, txt in SCENE_3_REVISED_SPANS],
                    "rate": 1.0,
                    "lexicon": SCENE_3_REVISED_LEXICON,
                },
            },
        )
        rev3_job = await wait_job(pid, rev3_job_req["job_id"])
        tts_rev_wall_s = round(time.monotonic() - tts_rev_t0, 4)
        rev3_wav = Path(rev3_job["artifacts"]["speech"])
        rev3_samples = int(rev3_job["artifacts"]["samples"])
        rev3_rate = int(rev3_job["artifacts"]["sample_rate"])
        rev3_audio_sec = round(rev3_samples / float(rev3_rate), 4)
        applied_lexicon = rev3_job["artifacts"].get("pronunciation_overrides") or []
        if not applied_lexicon:
            raise RuntimeError("Approved lexicon override was not recorded in VieNeu synthesis output")

        speech_telemetry.append(
            {
                "segment": "scene_3",
                "phase": "targeted_revision",
                "warm_stage": "warm_worker_reuse",
                "wall_sec": tts_rev_wall_s,
                "audio_sec": rev3_audio_sec,
                "rtf": round(tts_rev_wall_s / rev3_audio_sec, 4) if rev3_audio_sec > 0 else None,
                "samples": rev3_samples,
                "sample_rate": rev3_rate,
                "model_version": rev3_job["artifacts"].get("model_version"),
                "job_polls": rev3_job["_poll_calls"],
                "sha256": rev3_job["artifacts"].get("sha256"),
                "pronunciation_overrides": applied_lexicon,
            }
        )

        align_rev_t0 = time.monotonic()
        rev3_align = align_script_to_audio(
            rev3_wav,
            rev3_script,
            lang="vi",
            language_spans=rev3_char_spans,
            model="small",
            whisper_python=whisper_py,
            hub_cache=hub_cache,
        )
        align_rev_wall_s = round(time.monotonic() - align_rev_t0, 4)
        alignment_telemetry.append(
            {
                "segment": "scene_3",
                "phase": "targeted_revision",
                "backend": rev3_align.backend,
                "model": rev3_align.model,
                "duration_ms": rev3_align.duration_ms,
                "matched_ratio": rev3_align.matched_ratio,
                "word_count": len(rev3_align.words),
                "wall_sec": align_rev_wall_s,
                "review_flags": rev3_align.review_flags,
                "words": [w.model_dump(mode="json") for w in rev3_align.words],
            }
        )

        rev3_wav_asset = (await call("asset_ingest", inp={"project_id": pid, "path": str(rev3_wav), "mode": "copy"}))["asset"]
        _record_local_provenance(
            ws_settings,
            pid,
            rev3_wav_asset,
            provider="local_tts_vieneu",
            provider_asset_id="voice_3_revised",
            page_url="https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo",
            creator="VieNeu-TTS-v3-Turbo (local CPU synthesis, voice=minh-quan)",
            license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            mime="audio/wav",
            source_metadata={
                "origin": "local_tts_synthesis",
                "tts_backend": "vieneu-turbo",
                "model": "pnnbao-ump/VieNeu-TTS-v3-Turbo",
                "model_license": "Apache-2.0",
                "voice_id": "minh-quan",
                "scene_id": "scene_3",
                "phase": "targeted_revision",
            },
        )
        rev3_plan = await call(
            "director",
            inp={
                "action": "narration_plan",
                "project_id": pid,
                "base_revision": rev_before_edit,
                "request_id": "narration-rev-scene_3",
                "narration": {
                    "scene_clip_id": "scene_3",
                    "start_frame": 2 * SCENE_FRAMES + 12,
                    "end_frame": 3 * SCENE_FRAMES - 12,
                    "audio_track_id": "A1",
                    "caption_track_id": "T1",
                    "audio_clip_id": "voice_3",
                    "caption_clip_id": "sub_3",
                    "asset_id": rev3_wav_asset["asset_id"],
                    "asset_sha256": rev3_wav_asset["sha256"],
                    "previous_audio_asset_id": scene3_audio_v1_asset_id,
                    "script": rev3_script,
                    "lang": "vi",
                    "language_spans": rev3_char_spans,
                    "caption_style_id": "caption.lower_third",
                    "target_vcm_clip_id": "vcm_3",
                    "alignment_backend": rev3_align.backend,
                    "word_timings": [
                        {
                            "text": w.text,
                            "start_ms": w.start_ms,
                            "end_ms": w.end_ms,
                            "lang": w.lang,
                            "confidence": w.confidence,
                            "aligned": w.aligned,
                        }
                        for w in rev3_align.words
                    ],
                    "animation_cues": SCENE_3_REVISED_CUES,
                },
            },
        )
        scene3_cue_after = next(
            c for c in rev3_plan["narration"]["timing"]["animation_cues"] if c["cue_id"] == "cue_hydrograph"
        )

        early_cue_frame = int(scene3_cue_before["proj_start_frame"]) + 4
        late_cue_frame = int(scene3_cue_after["proj_start_frame"]) + 4
        if not (early_cue_frame < int(scene3_cue_after["proj_start_frame"]) and late_cue_frame >= int(scene3_cue_before["proj_end_frame"])):
            raise RuntimeError(
                f"Scene 3 cue windows did not separate cleanly: before={scene3_cue_before}, after={scene3_cue_after}"
            )

        # Capture BEFORE-revision preview PNGs (Scenes 1, 2, 3 early, 3 late, 4)
        sample_specs = [
            ("scene1", 150),
            ("scene2", 510),
            ("scene3_early", early_cue_frame),
            ("scene3_late", late_cue_frame),
            ("scene4", 1230),
        ]
        before_previews: dict[str, dict[str, Any]] = {}
        for label, f_idx in sample_specs:
            p_res = await call(
                "preview",
                inp={
                    "project_id": pid,
                    "revision": rev_before_edit,
                    "frame": f_idx,
                    "quality": "standard",
                    "debug": True,
                    "timeout_ms": 600000,
                },
            )
            dst = out / f"preview_{label}_before.png"
            shutil.copyfile(p_res["path"], dst)
            before_previews[label] = {
                "frame": f_idx,
                "path": str(dst),
                "sha256": _sha256_file(dst),
                "render_backend": p_res.get("render_backend"),
            }

        # 6. Commit Scene 3 targeted revision, warm preview cache, & run post_edit_qa
        rev_after_edit = int((await call("timeline_patch", inp=rev3_plan["proposed_patch"]))["new_revision"])

        await call(
            "preview",
            inp={
                "project_id": pid,
                "revision": rev_after_edit,
                "frame": late_cue_frame,
                "quality": "standard",
                "debug": True,
                "timeout_ms": 600000,
            },
        )

        post_qa = await call(
            "director",
            inp={
                "action": "post_edit_qa",
                "project_id": pid,
                "revision": rev_after_edit,
                "previous_revision": rev_before_edit,
                "sample_frames": [f_idx for _, f_idx in sample_specs],
                "strict": True,
            },
        )
        if not post_qa.get("ready_for_export"):
            raise RuntimeError(f"post_edit_qa not ready for export: {post_qa}")

        after_previews: dict[str, dict[str, Any]] = {}
        for (label, f_idx), psample in zip(sample_specs, post_qa["preview_samples"]):
            dst = out / f"preview_{label}_after.png"
            shutil.copyfile(psample["path"], dst)
            after_previews[label] = {
                "frame": f_idx,
                "path": str(dst),
                "sha256": _sha256_file(dst),
                "render_backend": psample.get("render_backend"),
            }

        # Verify Scene 1, 2, 4 unchanged and Scene 3 shifted
        for untouched_label in ("scene1", "scene2", "scene4"):
            if before_previews[untouched_label]["sha256"] != after_previews[untouched_label]["sha256"]:
                raise RuntimeError(f"Untouched {untouched_label} preview changed after Scene 3 revision!")
        for shifted_label in ("scene3_early", "scene3_late"):
            if before_previews[shifted_label]["sha256"] == after_previews[shifted_label]["sha256"]:
                raise RuntimeError(f"Expected {shifted_label} preview to change after Scene 3 revision!")

        region_diff = post_qa["region_diff"]
        changed_ids = {c["clip_id"] for c in region_diff["changed_clips"]}
        if changed_ids != {"voice_3", "sub_3", "vcm_3"}:
            raise RuntimeError(f"Unexpected changed_clips in region_diff: {changed_ids}")
        for lo, hi in region_diff["changed_ranges"]:
            if lo < 2 * SCENE_FRAMES or hi > 3 * SCENE_FRAMES:
                raise RuntimeError(f"Changed range [{lo}, {hi}) escaped Scene 3 [720, 1080)")

        proj_after = _load_project_json(workspace, pid)
        for sc in scenes:
            _, voice_clip = proj_after.find_clip(sc.audio_id)
            if abs(float(voice_clip.gain_db) - (-3.0)) > 1e-6:
                raise RuntimeError(f"Expected {sc.audio_id}.gain_db == -3.0, got {voice_clip.gain_db}")

        ass_after_path = out / "subs_after_revision.ass"
        subtitle_ass.write_ass(proj_after, ass_after_path, fonts=["Noto Sans", "DejaVu Sans"])
        ass_after_text = ass_after_path.read_text(encoding="utf-8")
        if ass_after_text == ass_before_text or "\\kf" not in ass_after_text:
            raise RuntimeError("ASS karaoke subtitles did not update properly after Scene 3 revision")
        if "&H00C4B8B0" not in ass_after_text or "&H00FFFFFF" not in ass_after_text:
            raise RuntimeError("ASS karaoke style missing silver-gray/white color transition")

        sub3_before_words = proj_before.find_clip("sub_3")[1].words
        sub3_after_words = proj_after.find_clip("sub_3")[1].words
        hydro_w_before = next(w for w in sub3_before_words if "hydrograph" in w["text"].casefold())
        hydro_w_after = next(w for w in sub3_after_words if "hydrograph" in w["text"].casefold())
        if hydro_w_after["start_ms"] <= hydro_w_before["start_ms"] + 1000:
            raise RuntimeError(
                f"Scene 3 target term karaoke word did not shift enough: {hydro_w_before} -> {hydro_w_after}"
            )

        # Verify all ingested assets carry explicit local license provenance via asset_provider
        asset_provider_status = await call("asset_provider", inp={"action": "status", "project_id": pid})
        if int(asset_provider_status.get("count", 0)) < 10:
            raise RuntimeError(f"Expected >= 10 provenance-tracked assets, got: {asset_provider_status}")

        # 7. Export MP4 + SRT via render_export(strict=True, subtitles=True, review_token=...)
        qa_pre = await call("qa_inspect", inp={"project_id": pid, "revision": rev_after_edit, "strict": True})
        if qa_pre["preflight"]["blocks"]:
            raise RuntimeError(f"Pre-export QA blocks: {qa_pre['preflight']['blocks']}")
        for warn in qa_pre["preflight"]["warns"]:
            if warn.startswith("TEXT_OVERFLOW_RISK") or warn.startswith("LICENSE_UNVERIFIED"):
                raise RuntimeError(f"Unexpected pre-export QA warning: {warn}")
        for finding in post_qa.get("technical_findings", []):
            if finding.get("code") in {"TEXT_OVERFLOW_RISK", "LICENSE_UNVERIFIED"}:
                raise RuntimeError(f"Unexpected post_edit_qa finding: {finding}")
        review_token = qa_pre["review_token"]
        export_req = await call(
            "render_export",
            project_id=pid,
            revision=rev_after_edit,
            strict=True,
            subtitles=True,
            review_token=review_token,
            resolution=f"{OUT_WIDTH}x{OUT_HEIGHT}",
            preset="veryfast",
        )
        export_job = await wait_job(pid, export_req["job_id"], timeout_s=600.0)
        export_mp4_src = Path(export_job["artifacts"]["export"])
        export_srt_src = Path(export_job["artifacts"]["subtitles"])
        export_prov_src = Path(export_job["artifacts"]["asset_provenance"])

        qa_post = await call(
            "qa_inspect",
            inp={
                "project_id": pid,
                "revision": rev_after_edit,
                "strict": True,
                "artifact": str(export_mp4_src),
                "scopes": True,
            },
        )
        if qa_post["post_export"]["blocks"]:
            raise RuntimeError(f"Post-export QA blocks: {qa_post['post_export']['blocks']}")
        for warn in qa_post["post_export"]["warns"]:
            if warn.startswith("TEXT_OVERFLOW_RISK") or warn.startswith("LICENSE_UNVERIFIED"):
                raise RuntimeError(f"Unexpected post-export QA warning: {warn}")

        post_qa_with_artifact = await call(
            "director",
            inp={
                "action": "post_edit_qa",
                "project_id": pid,
                "revision": rev_after_edit,
                "previous_revision": rev_before_edit,
                "artifact": str(export_mp4_src),
                "strict": True,
            },
        )

        shutil.copyfile(export_mp4_src, out / "demo_b.mp4")
        shutil.copyfile(export_srt_src, out / "demo_b.srt")
        export_prov = json.loads(export_prov_src.read_text(encoding="utf-8"))

        # Preserve timeline & project state
        tl_full = await call("timeline_get", project_id=pid, summary=False, revision=rev_after_edit)
        proj_open_final = await call("project_open", project_id=pid)
        (out / "project_state.json").write_text(
            json.dumps({"project_open": proj_open_final, "timeline": tl_full}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        # Package editable.zip
        pkg_res = await call(
            "project_maintain",
            inp={
                "project_id": pid,
                "action": "package",
                "base_revision": rev_after_edit,
                "dest": str(out / "editable.zip"),
            },
        )

    # 8. Verify exported MP4 via ffprobe, pixel checks, and decoded audio metrics
    settings = Settings()
    probe = _ffprobe_json(settings.ffprobe, out / "demo_b.mp4")
    vstream = next(st for st in probe["streams"] if st["codec_type"] == "video")
    astream = next(st for st in probe["streams"] if st["codec_type"] == "audio")
    if (
        int(vstream["nb_read_frames"]) != TOTAL_FRAMES
        or vstream["r_frame_rate"] != f"{FPS_NUM}/{FPS_DEN}"
        or (int(vstream["width"]), int(vstream["height"])) != (OUT_WIDTH, OUT_HEIGHT)
        or vstream["codec_name"] != "h264"
        or vstream["pix_fmt"] != "yuv420p"
        or abs(float(vstream["duration"]) - 60.0) > 0.05
    ):
        raise RuntimeError(f"Unexpected exported video stream properties: {vstream}")
    if astream["codec_name"] != "aac" or int(astream["sample_rate"]) != 48000 or int(astream["channels"]) < 1:
        raise RuntimeError(f"Unexpected exported audio stream properties: {astream}")

    mp4_early_bgr = _extract_mp4_frame_bgr(out / "demo_b.mp4", early_cue_frame)
    mp4_late_bgr = _extract_mp4_frame_bgr(out / "demo_b.mp4", late_cue_frame)
    if _beacon_is_bright_green(mp4_early_bgr):
        raise RuntimeError("Exported MP4 must NOT show bright green cue_hydrograph beacon at old early frame")
    if not _beacon_is_bright_green(mp4_late_bgr):
        raise RuntimeError("Exported MP4 MUST show bright green cue_hydrograph beacon at revised late frame")

    exported_audio_metrics = _decode_audio_metrics(settings.ffmpeg_bin, out / "demo_b.mp4")
    loudness_metrics = scan_loudness(settings, out / "demo_b.mp4")
    if loudness_metrics.get("integrated_lufs") is None:
        raise RuntimeError(f"Failed to measure integrated LUFS: {loudness_metrics}")
    if exported_audio_metrics["peak_dbfs"] >= -1.0:
        raise RuntimeError(f"Expected peak headroom <= -1.0 dBFS after -3.0 dB gain, got {exported_audio_metrics}")
    exported_audio_metrics["integrated_lufs"] = loudness_metrics["integrated_lufs"]
    exported_audio_metrics["true_peak_dbtp"] = loudness_metrics["true_peak_dbtp"]
    exported_audio_metrics["lra"] = loudness_metrics["lra"]

    # 9. Verify editable.zip CRC, SHA-256 hashes, retained TSX source, and fresh MCP project_open
    zip_path = out / "editable.zip"
    zip_sha256 = _sha256_file(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        crc_bad = zf.testzip()
        if crc_bad is not None:
            raise RuntimeError(f"editable.zip failed CRC check on entry: {crc_bad}")
        names = set(zf.namelist())
        if "vidcraft-handoff.json" not in names:
            raise RuntimeError("editable.zip missing vidcraft-handoff.json")
        handoff = json.loads(zf.read("vidcraft-handoff.json"))
        vcm_arc = next((n for n in names if n.endswith(f"{built['sha256']}.vcm")), None)
        if vcm_arc is None:
            raise RuntimeError("editable.zip missing packaged .vcm module")
        vcm_zip_sha256 = hashlib.sha256(zf.read(vcm_arc)).hexdigest()
        if vcm_zip_sha256 != built["sha256"]:
            raise RuntimeError("Packaged .vcm SHA-256 mismatch inside editable.zip")
        with zf.open(vcm_arc) as vcm_fp, zipfile.ZipFile(vcm_fp) as mod_zip:
            if mod_zip.testzip() is not None:
                raise RuntimeError("Inner .vcm archive failed CRC check")
            mod_names = set(mod_zip.namelist())
            tsx_entry = next((n for n in mod_names if "scene.tsx" in n), None)
            if tsx_entry is None or "dist/scene.js" not in mod_names:
                raise RuntimeError(f"Retained TSX source or compiled JS missing in .vcm: {sorted(mod_names)}")
            retained_tsx_sha256 = hashlib.sha256(mod_zip.read(tsx_entry)).hexdigest()
            orig_tsx_sha256 = _sha256_file(vcm_src_dir / "src" / "scene.tsx")
            if retained_tsx_sha256 != orig_tsx_sha256:
                raise RuntimeError("Retained TSX source inside .vcm does not match authored source!")

    with tempfile.TemporaryDirectory(prefix="vidcraft-demo-b-reopen-") as reopen_tmp:
        reopen_ws = Path(reopen_tmp) / "workspace"
        reopen_proj_dir = reopen_ws / pid
        reopen_proj_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                target = (reopen_proj_dir / member.filename).resolve()
                if not target.is_relative_to(reopen_proj_dir.resolve()):
                    raise RuntimeError(f"Unsafe path in zip: {member.filename}")
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(member.filename))

        reopen_server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "vidcraft.mcp.server"],
            env={
                **os.environ,
                "VIDCRAFT_WORKSPACE": str(reopen_ws),
                "VIDCRAFT_ALLOWED_ROOTS": str(reopen_ws),
                "VIDCRAFT_TRUST_FILE": str(trust_file),
                "PYTHONPATH": str(module_path.parents[1]),
            },
        )
        async with stdio_client(reopen_server) as (r_read, r_write), ClientSession(r_read, r_write) as r_sess:
            await r_sess.initialize()
            reopen_raw = await r_sess.call_tool("project_open", {"project_id": pid})
            reopen_data = reopen_raw.structured_content
            if reopen_data is None and reopen_raw.content and reopen_raw.content[0].type == "text":
                reopen_data = json.loads(reopen_raw.content[0].text)
            if not isinstance(reopen_data, dict) or not reopen_data.get("ok"):
                raise RuntimeError(f"Reopened project_open failed: {reopen_data}")
            reopened = reopen_data["data"]
            if reopened["revision"] != rev_after_edit or reopened["duration_frames"] != TOTAL_FRAMES or reopened["missing"]:
                raise RuntimeError(f"Reopened ZIP project state mismatch: {reopened}")

    # 10. Compute warm TTS speedup & write structured evidence files
    cold_lat = speech_telemetry[0]["wall_sec"]
    warm_lats = [item["wall_sec"] for item in speech_telemetry[1:]]
    warm_mean = round(sum(warm_lats) / len(warm_lats), 4)
    warm_speedup = round(cold_lat / warm_mean, 2) if warm_mean > 0 else None

    audio_metrics = {
        "tts_backend": "vieneu-turbo",
        "voice_id": "minh-quan",
        "cold_first_segment_wall_sec": cold_lat,
        "warm_subsequent_mean_wall_sec": warm_mean,
        "warm_speedup_vs_first": warm_speedup,
        "segments": speech_telemetry,
        "forced_alignment": alignment_telemetry,
        "exported_mp4_audio_stream": {
            "codec": astream["codec_name"],
            "sample_rate": int(astream["sample_rate"]),
            "channels": int(astream["channels"]),
            "bit_rate": astream.get("bit_rate"),
        },
        "exported_mp4_pcm_metrics": exported_audio_metrics,
        "exported_mp4_loudness": loudness_metrics,
    }
    (out / "audio_metrics.json").write_text(json.dumps(audio_metrics, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    qa_report = {
        "pre_export_qa": qa_pre,
        "post_edit_qa": post_qa,
        "post_export_qa_inspect": qa_post,
        "post_edit_qa_with_artifact": post_qa_with_artifact,
    }
    (out / "qa_report.json").write_text(json.dumps(qa_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    provenance_doc = {
        "brief": BRIEF,
        "tts": {
            "backend": "vieneu-turbo",
            "model": "pnnbao-ump/VieNeu-TTS-v3-Turbo",
            "license": "Apache-2.0",
            "python": str(vieneu_py),
        },
        "forced_alignment": {
            "backend": alignment_telemetry[0]["backend"],
            "model": "small",
            "whisper_python": str(whisper_py),
            "hub_cache": str(hub_cache),
        },
        "vcm_module": {
            "module_id": MODULE_ID,
            "sha256": built["sha256"],
            "source_retained": built["source_retained"],
            "retained_tsx_sha256": retained_tsx_sha256,
            "license": "Apache-2.0",
        },
        "export_asset_provenance": export_prov,
        "asset_provider_status": asset_provider_status,
    }
    (out / "provenance.json").write_text(json.dumps(provenance_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    reproduce_md = (
        "# Demo B v2 — Multilingual Educational Video Reproduction\n\n"
        "## Prerequisites\n"
        f"- **VieNeu Python**: `{vieneu_py}`\n"
        f"- **Whisper Python**: `{whisper_py}`\n"
        f"- **HuggingFace Hub Cache**: `{hub_cache}`\n"
        "- **Node + esbuild**: host binaries on `PATH` for TSX VCM compilation\n"
        "- **Managed Chromium (Playwright) + FFmpeg / ffprobe + Noto Sans font**\n\n"
        "## Command\n"
        "```bash\n"
        "uv run python bench/demo_wave12_education_v2.py --out /tmp/vidcraft-wave12-evidence/demo_b\n"
        "```\n"
    )
    (out / "REPRODUCE.md").write_text(reproduce_md, encoding="utf-8")

    report = {
        "demo": "Demo B v2",
        "title": "Từ hạt mưa đến dòng sông / Hydrograph Dynamics",
        "project_id": pid,
        "revisions": {
            "before_scene3_edit": rev_before_edit,
            "after_scene3_edit": rev_after_edit,
        },
        "mcp_calls": mcp_calls,
        "total_wall_sec": round(time.monotonic() - wall_start, 4),
        "tts_summary": {
            "cold_first_wall_sec": cold_lat,
            "warm_mean_wall_sec": warm_mean,
            "warm_speedup_vs_first": warm_speedup,
            "scene3_lexicon_applied": applied_lexicon,
        },
        "alignment_summary": [
            {
                "segment": a["segment"],
                "phase": a["phase"],
                "matched_ratio": a["matched_ratio"],
                "word_count": a["word_count"],
                "duration_ms": a["duration_ms"],
                "wall_sec": a["wall_sec"],
            }
            for a in alignment_telemetry
        ],
        "scene3_revision_verification": {
            "cue_before": scene3_cue_before,
            "cue_after": scene3_cue_after,
            "cue_proj_frame_shift": int(scene3_cue_after["proj_start_frame"]) - int(scene3_cue_before["proj_start_frame"]),
            "cue_local_frame_shift": int(scene3_cue_after["local_start_frame"]) - int(scene3_cue_before["local_start_frame"]),
            "karaoke_word_before": hydro_w_before,
            "karaoke_word_after": hydro_w_after,
            "karaoke_start_ms_shift": int(hydro_w_after["start_ms"]) - int(hydro_w_before["start_ms"]),
            "region_diff": region_diff,
            "before_previews": before_previews,
            "after_previews": after_previews,
            "mp4_beacon_early_active": _beacon_is_bright_green(mp4_early_bgr),
            "mp4_beacon_late_active": _beacon_is_bright_green(mp4_late_bgr),
        },
        "export_verification": {
            "mp4_path": str(out / "demo_b.mp4"),
            "mp4_sha256": _sha256_file(out / "demo_b.mp4"),
            "srt_path": str(out / "demo_b.srt"),
            "srt_sha256": _sha256_file(out / "demo_b.srt"),
            "video_stream": {
                "codec": vstream["codec_name"],
                "pix_fmt": vstream["pix_fmt"],
                "width": int(vstream["width"]),
                "height": int(vstream["height"]),
                "r_frame_rate": vstream["r_frame_rate"],
                "nb_read_frames": int(vstream["nb_read_frames"]),
                "duration": float(vstream["duration"]),
            },
            "audio_stream": {
                "codec": astream["codec_name"],
                "sample_rate": int(astream["sample_rate"]),
                "channels": int(astream["channels"]),
            },
            "audio_metrics": exported_audio_metrics,
            "qa_summary": {
                "pre_export_blocks": len(qa_pre["preflight"]["blocks"]),
                "pre_export_warns": len(qa_pre["preflight"]["warns"]),
                "post_export_blocks": len(qa_post["post_export"]["blocks"]),
                "post_export_warns": len(qa_post["post_export"]["warns"]),
                "text_overflow_risk_warns": sum(
                    1 for w in qa_post["post_export"]["warns"] if w.startswith("TEXT_OVERFLOW_RISK")
                ),
                "license_unverified_warns": sum(
                    1 for w in qa_post["post_export"]["warns"] if w.startswith("LICENSE_UNVERIFIED")
                ),
            },
        },
        "handoff_verification": {
            "editable_zip": str(zip_path),
            "editable_zip_sha256": zip_sha256,
            "editable_zip_bytes": pkg_res["bytes"],
            "crc_ok": True,
            "vcm_sha256_matches_build": True,
            "retained_tsx_sha256": retained_tsx_sha256,
            "handoff_projects": list(handoff["projects"].keys()),
            "reopened_via_mcp": reopened,
        },
    }
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="Evidence directory outside the repository")
    out = parser.parse_args().out.resolve()
    repo_root = Path(__file__).resolve().parents[1]
    if out.is_relative_to(repo_root):
        parser.error("--out must be outside the repository")
    report = asyncio.run(run_demo(out))
    print(
        f"Demo B v2 complete: project={report['project_id']} "
        f"frames={report['export_verification']['video_stream']['nb_read_frames']} "
        f"duration={report['export_verification']['video_stream']['duration']}s "
        f"warm_speedup={report['tts_summary']['warm_speedup_vs_first']}x "
        f"cue_shift={report['scene3_revision_verification']['cue_proj_frame_shift']}f "
        f"out={out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
