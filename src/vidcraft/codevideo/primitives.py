"""Reusable deterministic creative primitives and VCM module scaffolding (W13-08).

Provides a zero-dependency, offline JS runtime (``vidcraft_primitives.js``)
and TypeScript declarations (``vidcraft_primitives.d.ts``) attached to
``window.VidCraftPrimitives``, plus ``scaffold_vcm_module`` to generate a
schema-valid starter VCM package ready for ``codevideo(action="build")``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from vidcraft.codevideo.manifest import FORMAT_NAME, load_manifest
from vidcraft.domain.errors import err
from vidcraft.settings import Settings, is_path_allowed

_SVG_TAGS = (
    "svg",
    "path",
    "rect",
    "circle",
    "line",
    "text",
    "g",
    "polyline",
    "polygon",
    "defs",
    "linearGradient",
    "stop",
    "clipPath",
    "ellipse",
    "tspan",
    "marker",
    "pattern",
)

PRIMITIVES_JS = f"""/* VIDCraft Deterministic Creative Primitives Runtime (offline, no wallclock). */
(function (globalScope) {{
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";
  var SVG_TAGS = Object.create(null);
  {json.dumps(list(_SVG_TAGS))}.forEach(function (t) {{ SVG_TAGS[t] = true; }});

  var Fragment = Symbol.for("VidCraftPrimitives.Fragment");

  function clamp01(x) {{
    var n = Number(x);
    if (!Number.isFinite(n)) return 0;
    return n <= 0 ? 0 : n >= 1 ? 1 : n;
  }}

  function lerp(a, b, t) {{
    return Number(a) + (Number(b) - Number(a)) * Number(t);
  }}

  function rangeProgress(frame, start, end) {{
    var f = Number(frame);
    var s = Number(start);
    var e = Number(end);
    if (!Number.isFinite(f) || !Number.isFinite(s) || !Number.isFinite(e)) return 0;
    if (e <= s) return f >= s ? 1 : 0;
    return clamp01((f - s) / (e - s));
  }}

  function easeOutCubic(t) {{
    var c = clamp01(t);
    var inv = 1 - c;
    return 1 - inv * inv * inv;
  }}

  function easeInOutCubic(t) {{
    var c = clamp01(t);
    return c < 0.5 ? 4 * c * c * c : 1 - Math.pow(-2 * c + 2, 3) / 2;
  }}

  function springProgress(frame, start, fps, opts) {{
    var f = Number(frame);
    var s = Number(start);
    var rate = Number(fps) > 0 ? Number(fps) : 24;
    if (!Number.isFinite(f) || !Number.isFinite(s) || f <= s) return 0;
    var cfg = opts || {{}};
    var damping = Number(cfg.damping) > 0 ? Number(cfg.damping) : 14;
    var stiffness = Number(cfg.stiffness) > 0 ? Number(cfg.stiffness) : 120;
    var mass = Number(cfg.mass) > 0 ? Number(cfg.mass) : 1;

    var elapsed = (f - s) / rate;
    var substepsPerSec = Math.max(rate * 4, 120);
    var totalSteps = Math.min(2400, Math.max(1, Math.round(elapsed * substepsPerSec)));
    var dt = elapsed / totalSteps;

    var x = 0;
    var v = 0;
    for (var i = 0; i < totalSteps; i++) {{
      var accel = (-stiffness * (x - 1) - damping * v) / mass;
      v += accel * dt;
      x += v * dt;
    }}
    return Math.max(0, Math.min(1.25, x));
  }}

  function safeRect(width, height, marginPct) {{
    var w = Math.max(0, Number(width) || 0);
    var h = Math.max(0, Number(height) || 0);
    var m = marginPct === undefined ? 0.06 : Math.max(0, Math.min(0.45, Number(marginPct) || 0));
    var mx = w * m;
    var my = h * m;
    return {{
      x: mx,
      y: my,
      width: Math.max(0, w - 2 * mx),
      height: Math.max(0, h - 2 * my),
      right: w - mx,
      bottom: h - my,
      marginX: mx,
      marginY: my
    }};
  }}

  function cameraTransform(panX, panY, zoom, cx, cy) {{
    var px = Number(panX) || 0;
    var py = Number(panY) || 0;
    var z = Number(zoom) > 0 ? Number(zoom) : 1;
    var ox = Number(cx) || 0;
    var oy = Number(cy) || 0;
    return (
      "translate(" + ox + "px, " + oy + "px) " +
      "scale(" + z + ") " +
      "translate(" + (-ox + px) + "px, " + (-oy + py) + "px)"
    );
  }}

  function scaleLinear(domainMin, domainMax, rangeMin, rangeMax) {{
    var d0 = Number(domainMin);
    var d1 = Number(domainMax);
    var r0 = Number(rangeMin);
    var r1 = Number(rangeMax);
    var span = d1 - d0;
    return function (value) {{
      if (!Number.isFinite(span) || span === 0) return (r0 + r1) / 2;
      return r0 + ((Number(value) - d0) / span) * (r1 - r0);
    }};
  }}

  function _formatPt(pt) {{
    if (Array.isArray(pt)) return Number(pt[0]).toFixed(2) + " " + Number(pt[1]).toFixed(2);
    return Number(pt.x).toFixed(2) + " " + Number(pt.y).toFixed(2);
  }}

  function polylinePath(points) {{
    if (!Array.isArray(points) || points.length === 0) return "";
    var parts = ["M " + _formatPt(points[0])];
    for (var i = 1; i < points.length; i++) {{
      parts.push("L " + _formatPt(points[i]));
    }}
    return parts.join(" ");
  }}

  function areaPath(points, baselineY) {{
    if (!Array.isArray(points) || points.length === 0) return "";
    var by = Number(baselineY).toFixed(2);
    var firstX = Array.isArray(points[0]) ? Number(points[0][0]).toFixed(2) : Number(points[0].x).toFixed(2);
    var lastPt = points[points.length - 1];
    var lastX = Array.isArray(lastPt) ? Number(lastPt[0]).toFixed(2) : Number(lastPt.x).toFixed(2);
    var parts = ["M " + firstX + " " + by];
    for (var i = 0; i < points.length; i++) {{
      parts.push("L " + _formatPt(points[i]));
    }}
    parts.push("L " + lastX + " " + by + " Z");
    return parts.join(" ");
  }}

  function niceTicks(minVal, maxVal, count) {{
    var lo = Number(minVal);
    var hi = Number(maxVal);
    var n = Math.max(2, Math.floor(Number(count) || 5));
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) return [0, 1];
    if (lo === hi) return [lo];
    if (lo > hi) {{
      var tmp = lo;
      lo = hi;
      hi = tmp;
    }}
    var rawRange = hi - lo;
    var roughStep = rawRange / (n - 1);
    var mag = Math.pow(10, Math.floor(Math.log10(roughStep)));
    var norm = roughStep / mag;
    var niceNorm = norm <= 1.5 ? 1 : norm <= 3 ? 2 : norm <= 7 ? 5 : 10;
    var step = niceNorm * mag;
    var start = Math.floor(lo / step) * step;
    var end = Math.ceil(hi / step) * step;
    var ticks = [];
    for (var v = start; v <= end + step * 1e-6; v += step) {{
      ticks.push(Number(v.toFixed(6)));
      if (ticks.length > 64) break;
    }}
    return ticks;
  }}

  function sampleAudioEnvelope(envelopeDb, frame, fpsNum, fpsDen, floorDb, ceilDb) {{
    if (!Array.isArray(envelopeDb) || envelopeDb.length === 0) return 0;
    var num = Number(fpsNum) > 0 ? Number(fpsNum) : 30;
    var den = Number(fpsDen) > 0 ? Number(fpsDen) : 1;
    var fl = floorDb === undefined ? -60 : Number(floorDb);
    var ce = ceilDb === undefined ? 0 : Number(ceilDb);
    var sec = Math.max(0, (Number(frame) * den) / num);
    var idx0 = Math.min(envelopeDb.length - 1, Math.floor(sec));
    var idx1 = Math.min(envelopeDb.length - 1, idx0 + 1);
    var frac = Math.max(0, Math.min(1, sec - Math.floor(sec)));
    var db0 = Number(envelopeDb[idx0]);
    var db1 = Number(envelopeDb[idx1]);
    var db = lerp(Number.isFinite(db0) ? db0 : fl, Number.isFinite(db1) ? db1 : fl, frac);
    var span = ce - fl;
    if (!Number.isFinite(span) || span <= 0) return 0;
    return clamp01((db - fl) / span);
  }}

  function _appendChild(parent, child) {{
    if (child === null || child === undefined || typeof child === "boolean") return;
    if (Array.isArray(child)) {{
      for (var i = 0; i < child.length; i++) {{
        _appendChild(parent, child[i]);
      }}
      return;
    }}
    if (typeof child === "object" && child.nodeType) {{
      parent.appendChild(child);
      return;
    }}
    parent.appendChild(document.createTextNode(String(child)));
  }}

  function h(tag, props) {{
    var children = Array.prototype.slice.call(arguments, 2);
    if (tag === Fragment) {{
      var frag = document.createDocumentFragment();
      _appendChild(frag, children);
      return frag;
    }}
    if (typeof tag === "function") {{
      var merged = Object.assign({{}}, props || {{}}, {{ children: children }});
      return tag(merged);
    }}
    var isSvg = Boolean(SVG_TAGS[tag]);
    var el = isSvg ? document.createElementNS(SVG_NS, tag) : document.createElement(tag);
    if (props) {{
      var keys = Object.keys(props);
      for (var i = 0; i < keys.length; i++) {{
        var k = keys[i];
        var v = props[k];
        if (k === "children" || v === null || v === undefined || v === false) continue;
        if (k === "style" && typeof v === "object") {{
          Object.assign(el.style, v);
        }} else if (k === "className") {{
          el.setAttribute("class", String(v));
        }} else if (k === "htmlFor") {{
          el.setAttribute("for", String(v));
        }} else if (k === "ref" && typeof v === "function") {{
          v(el);
        }} else if (v === true) {{
          el.setAttribute(k, "");
        }} else {{
          el.setAttribute(k, String(v));
        }}
      }}
    }}
    _appendChild(el, children);
    return el;
  }}

  var api = {{
    clamp01: clamp01,
    lerp: lerp,
    rangeProgress: rangeProgress,
    easeOutCubic: easeOutCubic,
    easeInOutCubic: easeInOutCubic,
    springProgress: springProgress,
    safeRect: safeRect,
    cameraTransform: cameraTransform,
    scaleLinear: scaleLinear,
    polylinePath: polylinePath,
    areaPath: areaPath,
    niceTicks: niceTicks,
    sampleAudioEnvelope: sampleAudioEnvelope,
    h: h,
    Fragment: Fragment
  }};

  globalScope.VidCraftPrimitives = api;
}})(typeof window !== "undefined" ? window : globalThis);
"""

PRIMITIVES_DTS = """/* TypeScript declarations for VIDCraft Deterministic Creative Primitives. */
export interface SafeRect {
  x: number;
  y: number;
  width: number;
  height: number;
  right: number;
  bottom: number;
  marginX: number;
  marginY: number;
}

export interface SpringOptions {
  damping?: number;
  stiffness?: number;
  mass?: number;
}

export interface Point2D {
  x: number;
  y: number;
}

export interface VidCraftPrimitivesAPI {
  clamp01(x: number): number;
  lerp(a: number, b: number, t: number): number;
  rangeProgress(frame: number, start: number, end: number): number;
  easeOutCubic(t: number): number;
  easeInOutCubic(t: number): number;
  springProgress(frame: number, start: number, fps: number, opts?: SpringOptions): number;
  safeRect(width: number, height: number, marginPct?: number): SafeRect;
  cameraTransform(panX: number, panY: number, zoom: number, cx: number, cy: number): string;
  scaleLinear(domainMin: number, domainMax: number, rangeMin: number, rangeMax: number): (v: number) => number;
  polylinePath(points: Array<Point2D | [number, number]>): string;
  areaPath(points: Array<Point2D | [number, number]>, baselineY: number): string;
  niceTicks(min: number, max: number, count?: number): number[];
  sampleAudioEnvelope(
    envelopeDb: number[],
    frame: number,
    fpsNum: number,
    fpsDen: number,
    floorDb?: number,
    ceilDb?: number
  ): number;
  h(tag: unknown, props: Record<string, unknown> | null, ...children: unknown[]): Node;
  Fragment: symbol;
}

declare global {
  const VidCraftPrimitives: VidCraftPrimitivesAPI;
  interface Window {
    VidCraftPrimitives: VidCraftPrimitivesAPI;
    VidCraft?: {
      seek(frame: number): void | Promise<void>;
    };
    __VCM_PROPS__?: Record<string, unknown>;
    __VCM_MEDIA__?: Record<string, string>;
  }
  namespace JSX {
    interface IntrinsicElements {
      [elemName: string]: Record<string, unknown>;
    }
  }
}
"""


def _sanitize_module_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", raw.casefold()).strip("_")
    return cleaned or "scene"


def _starter_index_html(*, title: str, width: int, height: int, include_primitives: bool) -> str:
    prim_tag = '  <script src="vidcraft_primitives.js"></script>\n' if include_primitives else ""
    safe_title = title.replace("<", "&lt;").replace(">", "&gt;")
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{safe_title}</title>
  <style>
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      width: {width}px;
      height: {height}px;
      overflow: hidden;
      background: transparent;
      font-family: "DejaVu Sans", "Liberation Sans", system-ui, -apple-system, sans-serif;
    }}
    #root {{
      position: relative;
      width: 100%;
      height: 100%;
      overflow: hidden;
    }}
  </style>
</head>
<body>
  <div id="root"></div>
{prim_tag}  <script src="dist/main.js"></script>
</body>
</html>
"""


_PRIMITIVES_TSX_TEMPLATE = """/* @jsx h */
/* @jsxFrag Fragment */
const {
  h,
  Fragment,
  safeRect,
  rangeProgress,
  easeOutCubic,
  springProgress,
  scaleLinear,
  polylinePath,
  areaPath,
  niceTicks,
} = window.VidCraftPrimitives;

const WIDTH = __WIDTH__;
const HEIGHT = __HEIGHT__;
const FPS_NUM = __FPS_NUM__;
const FPS_DEN = __FPS_DEN__;
const DURATION_FRAMES = __DURATION_FRAMES__;
const DEFAULT_TITLE = __DEFAULT_TITLE__;

const root = document.getElementById("root")!;

function renderFrame(frame: number): void {
  const props = (window as unknown as { __VCM_PROPS__?: Record<string, unknown> }).__VCM_PROPS__ || {};
  const heading = typeof props.title === "string" && props.title ? props.title : DEFAULT_TITLE;
  const safe = safeRect(WIDTH, HEIGHT, 0.06);
  const intro = springProgress(frame, 0, FPS_NUM / FPS_DEN, { damping: 16, stiffness: 130, mass: 1 });
  const reveal = easeOutCubic(rangeProgress(frame, 0, Math.max(1, DURATION_FRAMES - 1)));

  const chartLeft = safe.x + 64;
  const chartRight = safe.right - 32;
  const chartTop = safe.y + 130;
  const chartBottom = safe.bottom - 56;

  const xScale = scaleLinear(0, 5, chartLeft, chartRight);
  const yScale = scaleLinear(0, 100, chartBottom, chartTop);
  const ticks = niceTicks(0, 100, 5);
  const series = [18, 34, 49, 68, 82, 94];
  const points = series.map((val, idx) => [
    xScale(idx),
    yScale(val * (0.2 + 0.8 * reveal)),
  ] as [number, number]);

  root.replaceChildren(
    <div style={{ width: `${WIDTH}px`, height: `${HEIGHT}px`, position: "relative", background: "#0b132b", color: "#f8fafc" }}>
      <svg width={String(WIDTH)} height={String(HEIGHT)} viewBox={`0 0 ${WIDTH} ${HEIGHT}`}>
        <g opacity={String(Math.min(1, intro))}>
          <text
            x={String(safe.x)}
            y={String(safe.y + 44)}
            fill="#f8fafc"
            font-size="42"
            font-weight="700"
          >
            {heading}
          </text>
          <text
            x={String(safe.x)}
            y={String(safe.y + 82)}
            fill="#94a3b8"
            font-size="22"
          >
            {`Frame ${frame} / ${DURATION_FRAMES}`}
          </text>
          {ticks.map((tk) => (
            <g>
              <line
                x1={String(chartLeft)}
                y1={String(yScale(tk))}
                x2={String(chartRight)}
                y2={String(yScale(tk))}
                stroke="#1e293b"
                stroke-width="2"
              />
              <text
                x={String(chartLeft - 14)}
                y={String(yScale(tk) + 6)}
                fill="#94a3b8"
                font-size="18"
                text-anchor="end"
              >
                {String(tk)}
              </text>
            </g>
          ))}
          <path d={areaPath(points, chartBottom)} fill="rgba(56, 189, 248, 0.22)" />
          <path d={polylinePath(points)} fill="none" stroke="#38bdf8" stroke-width="5" stroke-linecap="round" />
        </g>
      </svg>
    </div>
  );
}

(window as unknown as { VidCraft: { seek(frame: number): void } }).VidCraft = {
  seek(frame: number) {
    renderFrame(frame);
  },
};
"""


def _starter_main_tsx(
    *,
    title: str,
    width: int,
    height: int,
    fps_num: int,
    fps_den: int,
    duration_frames: int,
    include_primitives: bool,
) -> str:
    if include_primitives:
        return (
            _PRIMITIVES_TSX_TEMPLATE
            .replace("__WIDTH__", str(width))
            .replace("__HEIGHT__", str(height))
            .replace("__FPS_NUM__", str(fps_num))
            .replace("__FPS_DEN__", str(fps_den))
            .replace("__DURATION_FRAMES__", str(duration_frames))
            .replace("__DEFAULT_TITLE__", json.dumps(title))
        )

    return f"""const WIDTH = {width};
const HEIGHT = {height};
const DURATION_FRAMES = {duration_frames};
const DEFAULT_TITLE = {json.dumps(title)};

const root = document.getElementById("root")!;
const stage = document.createElement("div");
stage.style.width = `${{WIDTH}}px`;
stage.style.height = `${{HEIGHT}}px`;
stage.style.padding = "64px";
stage.style.background = "#0b132b";
stage.style.color = "#f8fafc";
const heading = document.createElement("h1");
heading.style.margin = "0";
stage.appendChild(heading);
root.appendChild(stage);

(window as unknown as {{ VidCraft: {{ seek(frame: number): void }} }}).VidCraft = {{
  seek(frame: number) {{
    const props = (window as unknown as {{ __VCM_PROPS__?: Record<string, unknown> }}).__VCM_PROPS__ || {{}};
    const title = typeof props.title === "string" && props.title ? props.title : DEFAULT_TITLE;
    heading.textContent = `${{title}} (${{frame}}/${{DURATION_FRAMES}})`;
  }},
}};
"""


def _safe_write_scaffold_file(target_dir: Path, rel: str, content: str) -> None:
    resolved_root = target_dir.resolve()
    dest = target_dir / rel
    if dest.parent.is_symlink() or dest.is_symlink():
        raise err(
            "POLICY",
            f"Refusing to overwrite symlink in scaffold target: {rel}",
            location={"entry": rel},
        )
    if dest.parent.resolve() != resolved_root:
        raise err(
            "POLICY",
            f"Scaffold file parent escapes target directory: {rel}",
            location={"entry": rel},
        )
    if dest.exists() and dest.resolve().parent != resolved_root:
        raise err(
            "POLICY",
            f"Scaffold target file resolves outside directory: {rel}",
            location={"entry": rel},
        )
    dest.write_text(content, encoding="utf-8")


def scaffold_vcm_module(
    s: Settings,
    *,
    path: str | Path = "",
    module_id: str = "",
    title: str = "Untitled Composition",
    width: int = 1920,
    height: int = 1080,
    fps_num: int = 24,
    fps_den: int = 1,
    duration_frames: int = 120,
    project_id: str = "",
    force: bool = False,
    include_primitives: bool = True,
) -> dict[str, Any]:
    """Generate a schema-valid starter TSX VCM source directory with optional primitives."""
    if width <= 0 or height <= 0 or fps_num <= 0 or fps_den <= 0 or duration_frames <= 0:
        raise err(
            "SCHEMA",
            "Scaffold dimensions, fps, and duration_frames must be positive",
            location={"width": width, "height": height, "fps_num": fps_num, "fps_den": fps_den, "duration_frames": duration_frames},
        )

    raw_path = str(path).strip()
    if raw_path:
        candidate = Path(raw_path).expanduser()
    elif project_id.strip():
        slug = _sanitize_module_slug(module_id or title)
        candidate = s.project_dir(project_id.strip()) / "vcm_sources" / slug
    else:
        raise err(
            "SCHEMA",
            "codevideo scaffold needs path (or project_id)",
            location={"path": raw_path},
        )

    if not is_path_allowed(s, candidate):
        raise err(
            "POLICY",
            "Scaffold target path is outside approved roots",
            location={"path": str(candidate)},
        )
    if candidate.is_symlink():
        raise err("POLICY", "Scaffold target must not be a symlink", location={"path": str(candidate)})

    target_dir = candidate.resolve()
    if target_dir.exists() and not target_dir.is_dir():
        raise err("SCHEMA", "Scaffold target exists and is not a directory", location={"path": str(target_dir)})
    if target_dir.exists() and any(target_dir.iterdir()) and not force:
        raise err(
            "CONFLICT",
            "Scaffold target directory is not empty; pass force=true to overwrite",
            location={"path": str(target_dir)},
            suggestions=[{"force": True}],
        )

    slug = _sanitize_module_slug(module_id or target_dir.name or title)
    resolved_id = module_id.strip() or f"org.vidcraft.generated.{slug}"
    resolved_title = title.strip() or "Untitled Composition"

    target_dir.mkdir(parents=True, exist_ok=True)
    manifest_data: dict[str, Any] = {
        "format": FORMAT_NAME,
        "format_version": "1.1.0-draft",
        "id": resolved_id,
        "version": "1.0.0",
        "runtime": {
            "type": "browser-html",
            "entry": "index.html",
            "seek_api": "window.VidCraft.seek",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": int(width),
            "height": int(height),
            "fps": {"num": int(fps_num), "den": int(fps_den)},
            "duration_frames": int(duration_frames),
            "alpha_mode": "straight",
            "color_space": "srgb",
            "background": "transparent",
        },
        "entrypoints": [
            {
                "id": "scene",
                "role": "scene",
                "entry": "index.html",
                "input_ports": [{"name": "title", "type": "text", "required": False}],
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "capabilities": ["rgba-output", "deterministic-seek"],
        "license": "Apache-2.0",
    }

    written: list[str] = []
    manifest_path = target_dir / "manifest.json"
    _safe_write_scaffold_file(target_dir, "manifest.json", json.dumps(manifest_data, indent=2) + "\n")
    written.append("manifest.json")

    _safe_write_scaffold_file(
        target_dir,
        "index.html",
        _starter_index_html(
            title=resolved_title,
            width=int(width),
            height=int(height),
            include_primitives=include_primitives,
        ),
    )
    written.append("index.html")

    _safe_write_scaffold_file(
        target_dir,
        "main.tsx",
        _starter_main_tsx(
            title=resolved_title,
            width=int(width),
            height=int(height),
            fps_num=int(fps_num),
            fps_den=int(fps_den),
            duration_frames=int(duration_frames),
            include_primitives=include_primitives,
        ),
    )
    written.append("main.tsx")

    if include_primitives:
        _safe_write_scaffold_file(target_dir, "vidcraft_primitives.js", PRIMITIVES_JS)
        _safe_write_scaffold_file(target_dir, "vidcraft_primitives.d.ts", PRIMITIVES_DTS)
        written.extend(["vidcraft_primitives.js", "vidcraft_primitives.d.ts"])

    load_manifest(manifest_path)
    return {
        "path": str(target_dir),
        "module_id": resolved_id,
        "title": resolved_title,
        "files": sorted(written),
        "include_primitives": include_primitives,
        "next_actions": ["codevideo(action='build', retain_source=True)"],
    }
