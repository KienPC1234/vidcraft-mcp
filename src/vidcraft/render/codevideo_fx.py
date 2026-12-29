"""H3 frame-input VCM pipeline: author script, frame staging, render, transitions."""
from __future__ import annotations

import hashlib
import io
import shutil
import tempfile
from fractions import Fraction
from html.parser import HTMLParser
from itertools import repeat
from pathlib import Path
from typing import Any, Callable, Iterator

from PIL import Image

from vidcraft.domain.errors import err
from vidcraft.domain.models import Project
from vidcraft.render import ffmpeg_backend
from vidcraft.render.browser_executor import Rational, SandboxProfile
from vidcraft.render.codevideo_contract import (
    _FX_FILE,
    _FRAME_PATTERN,
    _META_FILE,
    _check_cancelled,
    _check_marker_clip,
    _check_neighbor_sides,
    _find_neighbor_transition,
    _frame_fx_arity,
    _missing_neighbor_asset,
    _neighbor_style_tag,
    _overlay_track_of,
    _required_frame_ports,
    _static_placement,
    _unsupported_fx_contract,
)
from vidcraft.render.codevideo_prepare import (
    _cache_root,
    _cached_movie,
    _composition_dir,
    _fx_cache_key,
    _is_info_enforced,
    _isolation_tag,
    _publish_movie,
    _resolve_isolation,
    _slot_start_sec,
    _write_fx_meta,
    _write_normalized_frame_png,
)
from vidcraft.render.vcm_frame_fx import frame_fx_sequence
from vidcraft.settings import Settings

# ------------------------------------------------- H3 frame-input helpers


class _InlineScriptCollector(HTMLParser):
    """Collect inline (``src``-less) ``<script>`` bodies in document order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._current: list[str] | None = None
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str,
                        attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            names = {str(name).lower() for name, _ in attrs}
            self._current = [] if "src" not in names else None

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._current.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._current is not None:
            self.chunks.append("".join(self._current))
            self._current = None


def _read_author_js(composition: Path, entry: str, *,
                    clip_id: str) -> tuple[str, str]:
    """Return ``(author_js, source_sha256)`` for a frame-input entrypoint.

    The entry file is read from the verified composition copy (the trust
    gate in :func:`prepare_codevideo_project` already approved its hash).
    HTML entries contribute their inline (``src``-less) ``<script>`` bodies
    in document order — external scripts stay out of scope because the
    frame-input stage runs with ``allow_network=False`` and only stages
    inlined source; any other file type is treated as raw author JS. The
    hash commits to the raw file bytes and keys the H3 cache.
    """
    root = composition.resolve()
    if not entry or Path(entry).is_absolute():
        raise err(
            "BROWSER_LOAD_FAILED",
            f"entry {entry!r} must be a relative path inside the composition",
            location={"entry": entry},
        )
    target = (root / Path(entry)).resolve()
    if not target.is_relative_to(root):
        raise err(
            "BROWSER_LOAD_FAILED",
            "entry must resolve inside the composition directory; path "
            "traversal and symlink escapes are refused",
            location={"entry": entry},
        )
    if not target.is_file():
        raise err(
            "VCM_ENTRYPOINT_MISSING",
            f"entrypoint file {entry!r} is missing inside the trusted "
            "composition",
            location={"entry": entry},
            details={"entry": entry, "reason": "entry_file_missing"},
        )
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise err(
            "VCM_ENTRYPOINT_MISSING",
            f"entrypoint file {entry!r} cannot be read: "
            f"{exc.__class__.__name__}",
            location={"entry": entry},
            details={"entry": entry, "reason": "entry_file_unreadable"},
        ) from None
    source_sha256 = hashlib.sha256(raw).hexdigest()
    if target.suffix.lower() in (".html", ".htm"):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise err(
                "VCM_ENTRYPOINT_MISSING",
                f"entrypoint file {entry!r} is not valid UTF-8",
                location={"entry": entry},
                details={"entry": entry, "reason": "entry_file_not_utf8"},
            ) from exc
        collector = _InlineScriptCollector()
        try:
            collector.feed(text)
            collector.close()
        except Exception as exc:  # noqa: BLE001 - malformed neighbour markup
            raise err(
                "VCM_ENTRYPOINT_MISSING",
                f"entrypoint file {entry!r} does not parse as HTML: "
                f"{exc.__class__.__name__}",
                location={"entry": entry},
                details={"entry": entry, "reason": "entry_file_not_html"},
            ) from None
        author_js = "\n;\n".join(
            chunk for chunk in (part.strip() for part in collector.chunks)
            if chunk
        )
    else:
        try:
            author_js = raw.decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise err(
                "VCM_ENTRYPOINT_MISSING",
                f"entrypoint file {entry!r} is not valid UTF-8",
                location={"entry": entry},
                details={"entry": entry, "reason": "entry_file_not_utf8"},
            ) from exc
    if not author_js:
        raise _unsupported_fx_contract(
            clip_id,
            f"entrypoint file {entry!r} provides no inline author script "
            "installing window.VidCraftFx.render(progress)",
            {"entry": entry, "reason": "no_inline_author_script"},
        )
    return author_js, source_sha256


def _fit_rgba(png_bytes: bytes, width: int, height: int) -> bytes:
    """Decode a PNG to straight-RGBA bytes at exactly ``width`` x ``height``.

    Host-decoded footage is fitted to the project canvas before staging so
    every frame-input render composites 1:1. Inputs already at canvas size
    pass through untouched; anything else is scaled to fill with LANCZOS
    (aspect is not preserved — modules must declare a matching canvas).
    """
    try:
        with Image.open(io.BytesIO(png_bytes)) as img:
            rgba = img.convert("RGBA")
            if rgba.size != (width, height):
                rgba = rgba.resize((width, height),
                                   Image.Resampling.LANCZOS)
            return rgba.tobytes("raw", "RGBA")
    except Exception as exc:  # noqa: BLE001 - corrupt neighbour bytes
        raise err(
            "MEDIA",
            "bound footage frame is not decodable: "
            f"{exc.__class__.__name__}",
            location={"bytes": len(png_bytes)},
        ) from None


def _fx_progress(index: int, duration: int) -> float:
    """Clip-local A/B mix for frame ``index``: ``index / (duration - 1)``.

    Frame 0 is all-A (``0.0``), the last frame is all-B (``1.0``); a
    single-frame clip is ``0.0`` (no division by zero). Deterministic in the
    clip-local index, so trims move the input footage and the mix together.
    """
    if duration <= 1:
        return 0.0
    return index / (duration - 1)
def _decode_fx_inputs(s: Settings, asset: Path, kind: str, duration: int,
                      project_fps: Fraction, src_in: int, asset_info: dict,
                      out_dir: Path, width: int, height: int,
                      *, clip_id: str, port: str,
                      start_sec: Fraction | None = None,
                      placement: dict | None = None,
                      side_label: str = "") -> Iterator[bytes]:
    """Batch-decode to disk and fit one frame at a time for Chromium."""
    def fit(path: Path) -> bytes:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise err("MEDIA", f"VCM clip {clip_id!r} cannot read frame port {port!r}",
                      location={"clip_id": clip_id, "port": port}) from exc
        if placement is not None:
            return _fit_static_placement(raw, width, height, placement,
                                         clip_id=clip_id, side_label=side_label)
        return _fit_rgba(raw, width, height)

    if kind == "image":
        return repeat(fit(asset), duration)
    paths = ffmpeg_backend.extract_slot_frames(
        s, asset, duration, project_fps, out_dir,
        start_sec=(start_sec if start_sec is not None
                   else _slot_start_sec(src_in, project_fps, asset_info)))
    return (fit(path) for path in paths)


def _fit_static_placement(raw: bytes, width: int, height: int,
                          placement: dict, *, clip_id: str,
                          side_label: str) -> bytes:
    """Bake a static placement into straight-RGBA canvas bytes (Pillow).

    Geometry mirrors the v1 full-canvas picture chain
    (``ffmpeg_backend`` fill/fit base, zoom re-center, flip last):
    ``fill`` resizes the source to cover the canvas preserving aspect,
    ``fit`` resizes to fit and pads black centered; the zoom resizes that
    base; the crop window is the numeric ``x``/``y`` origin (or centered
    when unset, exactly the v1 default); flip transposes last. A pan
    outside the cover window or a zoom that no longer covers the canvas
    raises ``UNSUPPORTED`` (v1 fails the same encode instead of guessing),
    so this function never invents framing.
    """
    try:
        with Image.open(io.BytesIO(raw)) as img:
            source = img.convert("RGBA")
    except Exception as exc:  # noqa: BLE001 - corrupt neighbour bytes
        raise err(
            "MEDIA",
            "bound footage frame is not decodable: "
            f"{exc.__class__.__name__}",
            location={"bytes": len(raw)},
        ) from None
    sw, sh = source.size
    if sw <= 0 or sh <= 0:
        raise err(
            "MEDIA",
            "bound footage frame has no pixels to place",
            location={"clip_id": clip_id, "side": side_label},
        )
    mode = placement["mode"]
    if mode == "fit":
        scale = min(width / sw, height / sh)
        fw = max(1, int(sw * scale + 0.5))
        fh = max(1, int(sh * scale + 0.5))
        fitted = source.resize((fw, fh), Image.Resampling.LANCZOS)
        base = Image.new("RGBA", (width, height), (0, 0, 0, 255))
        base.paste(fitted, ((width - fw) // 2, (height - fh) // 2))
    else:
        if sw * height >= sh * width:  # source wider: height constrains
            cw = max(width, (sw * height + sh - 1) // sh)
            ch = height
        else:
            cw = width
            ch = max(height, (sh * width + sw - 1) // sw)
        base = source.resize((cw, ch), Image.Resampling.LANCZOS)
    bw, bh = base.size
    sx, sy = float(placement["sx"]), float(placement["sy"])
    if sx != 1.0 or sy != 1.0:
        zw, zh = max(1, int(bw * sx + 0.5)), max(1, int(bh * sy + 0.5))
        base = base.resize((zw, zh), Image.Resampling.LANCZOS)
        bw, bh = zw, zh
    if bw < width or bh < height:
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} zoom ({sx:g}x{sy:g}) no longer covers "
            f"the {width}x{height} canvas: zoom-outs that reveal the edge "
            "stay v1 (v1 fails the same crop instead of padding)",
            {"side": side_label, "zoom": [sx, sy],
             "canvas": [width, height]},
        )
    ox = int(placement["x"] + 0.5) if placement["x"] is not None \
        else (bw - width) // 2
    oy = int(placement["y"] + 0.5) if placement["y"] is not None \
        else (bh - height) // 2
    if not (0 <= ox <= bw - width and 0 <= oy <= bh - height):
        raise _unsupported_fx_contract(
            clip_id,
            f"neighbor {side_label} pans to ({ox}, {oy}) outside the "
            f"{bw}x{bh} cover window for a {width}x{height} canvas: pans "
            "beyond the handles stay v1",
            {"side": side_label, "origin": [ox, oy],
             "cover": [bw, bh], "canvas": [width, height]},
        )
    frame = base.crop((ox, oy, ox + width, oy + height))
    flip = placement["flip"]
    if flip in ("h", "hv"):
        frame = frame.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip in ("v", "hv"):
        frame = frame.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return frame.tobytes("raw", "RGBA")


def _prepare_frame_fx(
    s: Settings,
    *,
    project: Project,
    original: Any,
    ref: Any,
    manifest: Any,
    entrypoint: Any,
    role: str,
    package: Path,
    package_sha: str,
    assets: dict[str, Path],
    meta: dict,
    project_fps_frac: Fraction,
    width: int,
    height: int,
    sandbox: SandboxProfile | None = None,
    isolation_info: dict[str, Any] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> tuple[Path, str, bool, dict | None]:
    """Render one frame-input VCM clip.

    Returns ``(output, key, rendered, consumption)``. ``rendered`` is
    ``False`` on a cache hit (no browser starts, no bytes are rewritten).
    ``consumption`` is None for standalone clips, or the neighbor
    auto-bind plan (transition/sides/marker) for overlay transition
    markers that exactly cover one timeline overlap. Inputs resolve and
    digest before any browser starts, so missing assets fail as ``MEDIA``
    without launching Chromium. Per-frame renders run through
    :mod:`vidcraft.render.vcm_frame_fx` with
    ``progress = local_frame / (duration - 1)``; the opaque PNG captures are
    encoded host-side to single-threaded H.264.
    """
    clip_id = str(original.id)
    frame_ports = _required_frame_ports(entrypoint)
    need = _frame_fx_arity(role)

    neighbor: tuple[Any, Any, Any, Any] | None = None
    marker_live: Any = original
    if role == "transition":
        # The marker is never a transition side: that overlap model stays
        # unsupported (it would double-render the fold).
        neighbours = sorted(
            str(getattr(item, "id", ""))
            for item in (project.transitions or [])
            if int(getattr(item, "duration_frames", 0) or 0) > 0
            and clip_id in (str(getattr(item, "left_clip_id", "")),
                            str(getattr(item, "right_clip_id", "")))
        )
        if neighbours:
            raise _unsupported_fx_contract(
                clip_id,
                "a VCM transition clip cannot be a timeline transition "
                "side: it either binds two assets (standalone) or marks "
                "one overlap from an overlay track (neighbor auto-bind) "
                f"(overlapping: {', '.join(neighbours)})",
                {"entrypoint": entrypoint.id, "role": role,
                 "transitions": neighbours},
            )
        manual = {str(name): str(asset_id)
                  for name, asset_id in (ref.bindings or {}).items()
                  if str(asset_id or "")}
        if not manual:
            live = original
            for track in project.tracks:
                for cand in track.clips:
                    if str(cand.id) == clip_id and cand.enabled:
                        live = cand
                        break
            marker_live = live
            candidates = _find_neighbor_transition(project, live)
            if len(candidates) > 1:
                raise _unsupported_fx_contract(
                    clip_id,
                    f"ambiguous transition marker matches "
                    f"{len(candidates)} timeline overlaps: bind two assets "
                    "manually or narrow the "
                    "marker to exactly one overlap window",
                    {"entrypoint": entrypoint.id, "role": role,
                     "candidates": [str(t.id) for t, _, _, _ in candidates]},
                )
            if candidates:
                _, _, left, right = candidates[0]
                _check_marker_clip(clip_id, original)
                _check_neighbor_sides(clip_id, left, right,
                                      int(original.duration_frames))
                neighbor = candidates[0]

    bound = {str(name): str(asset_id)
             for name, asset_id in (ref.bindings or {}).items()
             if str(asset_id or "")}
    # Manual bindings always win: a standalone mix is independent of any
    # timeline transition (the old behavior for this combination). Neighbor
    # auto-bind only fires with zero bindings.
    if neighbor is None:
        missing = sorted(set(frame_ports) - set(bound))
        extra = sorted(set(bound) - set(frame_ports))
        if missing or extra:
            parts = []
            if missing:
                parts.append("missing bindings for required frame port(s): "
                             + ", ".join(missing))
            if extra:
                parts.append("extra bindings outside the frame ports: "
                             + ", ".join(extra))
            raise _unsupported_fx_contract(
                clip_id,
                f"entrypoint {entrypoint.id!r} role {role!r} needs exactly "
                f"{need} bound video_frame input(s) "
                f"({', '.join(frame_ports)}); " + "; ".join(parts),
                {"entrypoint": entrypoint.id, "role": role,
                 "frame_ports": frame_ports, "missing": missing,
                 "extra": extra},
            )

    declared_slots = sorted(
        str(binding.name) for binding in (manifest.media_bindings or []))
    if declared_slots:
        raise _unsupported_fx_contract(
            clip_id,
            f"entrypoint {entrypoint.id!r} declares host-composite media "
            f"bindings ({', '.join(declared_slots)}) alongside frame-input "
            "ports; H3 v1 cannot stage media slots",
            {"entrypoint": entrypoint.id,
             "media_bindings": declared_slots},
        )

    if int(ref.local_offset_frames or 0) != 0:
        raise _unsupported_fx_contract(
            clip_id,
            f"local_offset_frames={ref.local_offset_frames} has no module "
            "timeline to offset in the progress-driven H3 path; trim the "
            "input asset instead",
            {"entrypoint": entrypoint.id,
             "local_offset_frames": ref.local_offset_frames},
        )

    if width % 2 or height % 2:
        raise _unsupported_fx_contract(
            clip_id,
            "the opaque H.264 encode needs even canvas dims (yuv420p); got "
            f"{width}x{height}",
            {"canvas": [width, height]},
        )

    duration = int(original.duration_frames)
    src_in = int(original.src_in)
    if duration <= 0:
        raise err(
            "SCHEMA",
            f"VCM clip {clip_id!r} has no duration to render",
            location={"clip_id": clip_id, "duration_frames": duration},
        )
    if src_in < 0:
        raise err(
            "SCHEMA",
            f"VCM clip {clip_id!r} has a negative src_in",
            location={"clip_id": clip_id, "src_in": src_in},
            suggestions=[{"hint": "trim forward or set src_in to 0"}],
        )

    # Primary video clips are picture-only in both v1 and H3. Explicit audio
    # tracks preserve their mix on the folded output clock.
    # Resolve + digest every input before any browser starts. Manual binds
    # decode whole bound assets; neighbor auto-bind decodes the left tail
    # and right head through the same fps-filter clock (mixed-rate safe).
    from vidcraft.storage.store import sha256_file as _sha_file

    bound_paths: dict[str, Path] = {}
    media_digest: dict[str, str] = {}
    # (port, asset_id, frames, src_in, start_sec override).
    decode_plan: list[tuple[str, str, int, int, Fraction | None]] = []
    neighbor_tag = ""
    placements: dict[str, dict | None] = {}
    labels: dict[str, str] = {}
    _manual_ports = list(frame_ports) if neighbor is None else []
    for port in _manual_ports:
        asset_id = bound[port]
        asset_path = assets.get(asset_id)
        if asset_path is None or not Path(asset_path).exists():
            raise err(
                "MEDIA",
                f"VCM clip {clip_id!r} binds frame port {port!r} to a "
                f"missing asset {asset_id!r} (ingest or relink it first)",
                location={"clip_id": clip_id, "port": port,
                          "asset_id": asset_id},
                suggestions=[{"action": "project_maintain",
                              "hint": "action=relink"}],
            )
        info = meta.get(asset_id) or {}
        digest = str(info.get("sha256", "") or "") or _sha_file(
            Path(asset_path))
        bound_paths[port] = Path(asset_path)
        media_digest[port] = digest
        decode_plan.append((port, bound[port], duration, src_in, None))
    if neighbor is not None:
        tr, _, left, right = neighbor
        d = int(original.duration_frames)
        placements = {
            frame_ports[0]: _static_placement(clip_id, "left", left),
            frame_ports[1]: _static_placement(clip_id, "right", right),
        }
        labels = {frame_ports[0]: "left", frame_ports[1]: "right"}
        for port, side, tail in ((frame_ports[0], left, True),
                                (frame_ports[1], right, False)):
            asset_id = str(side.asset_id)
            asset_path = assets.get(asset_id)
            if asset_path is None or not Path(asset_path).exists():
                raise _missing_neighbor_asset(
                    clip_id, port, asset_id)
            info = meta.get(asset_id) or {}
            info = info if isinstance(info, dict) else {}
            digest = str(info.get("sha256", "") or "") or _sha_file(
                Path(asset_path))
            bound_paths[port] = Path(asset_path)
            media_digest[port] = digest
            if tail:
                tail_start = _slot_start_sec(
                    int(side.src_in), project_fps_frac, info) \
                    + Fraction(int(side.duration_frames) - d, 1) \
                    / project_fps_frac
                decode_plan.append(
                    (port, asset_id, d, int(side.src_out) - d, tail_start))
            else:
                head_start = _slot_start_sec(
                    int(side.src_in), project_fps_frac, info)
                decode_plan.append(
                    (port, asset_id, d, int(side.src_in), head_start))
        neighbor_tag = (
            str(getattr(tr, "id", "")) + ":" + str(left.id) + ":"
            + str(right.id) + ":" + str(d) + ":"
            + media_digest[frame_ports[0]][:16] + ":"
            + media_digest[frame_ports[1]][:16] + ":"
            # Side windows are part of the identity: a slip/trim edit that
            # keeps the same assets and overlap must invalidate the cached
            # pixels (review finding: stale transition footage otherwise).
            + f"{int(left.start_frame)}:{int(left.duration_frames)}:"
            + f"{int(left.src_in)}:{int(left.src_out)}:"
            + f"{int(right.start_frame)}:{int(right.duration_frames)}:"
            + f"{int(right.src_in)}:{int(right.src_out)}"
            # Static styling is part of the identity too: the same windows
            # with a different placement must re-render (empty for plain
            # sides, so existing cache entries keep their exact keys).
            + _neighbor_style_tag(placements)
        )

    media_clock = {
        port: str(start if start is not None else
                  _slot_start_sec(src, project_fps_frac, meta.get(asset_id) or {}))
        for port, asset_id, _frames, src, start in decode_plan
        if (meta.get(asset_id) or {}).get("kind") != "image"
    }
    props = dict(ref.props or {})
    if isolation_info is None:
        resolved_sandbox, resolved_iso = _resolve_isolation(s, sandbox)
    else:
        resolved_sandbox, resolved_iso = sandbox, isolation_info
    iso_tag = _isolation_tag(resolved_sandbox, resolved_iso)
    require_isolated = _is_info_enforced(resolved_iso)
    _check_cancelled(cancel)
    composition = _composition_dir(s, package, package_sha)
    author_js, author_sha = _read_author_js(
        composition, entrypoint.entry, clip_id=clip_id)
    key = _fx_cache_key(
        package_sha,
        entrypoint.entry,
        entrypoint.id,
        props,
        media_digest,
        duration,
        src_in,
        width,
        height,
        project_fps_frac,
        author_sha,
        neighbor_tag,
        media_clock,
        iso_tag,
    )
    consumption: dict | None = None
    if neighbor is not None:
        tr, _, left, right = neighbor
        marker_track = _overlay_track_of(project, original)
        consumption = {
            "transition_id": str(getattr(tr, "id", "")),
            "left_id": str(left.id), "right_id": str(right.id),
            "track_id": str(left.track_id),
            "marker_id": clip_id,
            "marker_track_id": (str(marker_track.id)
                                if marker_track is not None else ""),
            "duration": int(original.duration_frames),
            "insert_at": int(marker_live.start_frame),
            "left_window": {
                "start": int(left.start_frame),
                "duration": int(left.duration_frames),
                "src_in": int(left.src_in),
                "src_out": int(left.src_out),
            },
            "right_window": {
                "start": int(right.start_frame),
                "duration": int(right.duration_frames),
                "src_in": int(right.src_in),
                "src_out": int(right.src_out),
            },
        }
    cache_dir = _cache_root(s) / key
    cached = _cached_movie(cache_dir, key, _FX_FILE,
                           require_isolated=require_isolated)
    if cached is not None:
        return cached, key, False, consumption

    _check_cancelled(cancel)
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".framefx-", dir=cache_dir.parent))
    try:
        inputs: dict[str, Iterator[bytes]] = {}
        for port, asset_id, frames, src, start in decode_plan:
            _check_cancelled(cancel)
            info = meta.get(asset_id) or {}
            inputs[port] = _decode_fx_inputs(
                s, bound_paths[port], str(info.get("kind", "") or ""),
                frames, project_fps_frac, src,
                info if isinstance(info, dict) else {},
                staging / "slots" / port, width, height,
                clip_id=clip_id, port=port, start_sec=start,
                placement=placements.get(port),
                side_label=labels.get(port, ""))
        frame_dir = staging / "frames"
        frame_dir.mkdir(parents=True, exist_ok=True)
        fps = Rational(num=project_fps_frac.numerator, den=project_fps_frac.denominator)
        slots = ("a",) if role == "effect" else ("a", "b")
        from vidcraft.render import codevideo_render as facade

        sequence = getattr(facade, "frame_fx_sequence", frame_fx_sequence)
        with sequence(
            width, height, fps, author_js, slots, props,
            sandbox=resolved_sandbox, settings=s,
            duration_frames=duration, cancel=cancel,
        ) as render:
            for index, frame_inputs in enumerate(zip(*(inputs[port] for port in frame_ports), strict=True)):
                _check_cancelled(cancel)
                result = render(frame_inputs, _fx_progress(index, duration))
                _check_cancelled(cancel)
                assert result.png is not None
                _write_normalized_frame_png(
                    result.png,
                    frame_dir / f"frame_{index:06d}.png",
                    str(getattr(manifest.canvas, "alpha_mode", "straight") or "straight"),
                )
        _check_cancelled(cancel)
        ffmpeg_backend.encode_opaque_png_sequence(
            s, frame_dir, _FRAME_PATTERN,
            project_fps_frac.numerator, project_fps_frac.denominator,
            staging / _FX_FILE,
            timeout=max(600, duration * 30),
        )
        _check_cancelled(cancel)
        _write_fx_meta(
            staging / _META_FILE,
            key,
            module_id=ref.module_id,
            module_hash=package_sha,
            entry=entrypoint.entry,
            entrypoint=entrypoint.id,
            role=role,
            frame_ports=frame_ports,
            props=props,
            author_sha256=author_sha,
            duration=duration,
            src_in=src_in,
            width=width,
            height=height,
            project_fps=project_fps_frac,
            media_digest=media_digest,
            neighbor=(None if neighbor is None else {
                "transition_id": str(getattr(neighbor[0], "id", "")),
                "left_id": str(neighbor[2].id),
                "right_id": str(neighbor[3].id),
                "duration_frames": int(original.duration_frames),
            }),
            isolation=resolved_iso,
        )
        shutil.rmtree(frame_dir, ignore_errors=True)
        shutil.rmtree(staging / "slots", ignore_errors=True)
        published = _publish_movie(staging, cache_dir, key, _FX_FILE)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return cache_dir / _FX_FILE, key, published, consumption
def _consume_neighbor_transition(prepared: Project, consumption: dict,
                                 fx_asset_id: str, fx_overlay: Path,
                                 out_assets: dict, out_meta: dict,
                                 report: dict, key: str) -> None:
    """Fold a neighbor-consumed timeline transition into prepared output.

    Trims the sides (left loses its overlapped tail, right shifts past its
    overlapped head), inserts the opaque H3 output on the video track at
    the marker window, drops the marker from its overlay track, and removes
    the consumed transition so v1 never folds the same overlap twice.
    Prepared windows are re-validated against the plan: anything already
    trimmed by an earlier consumption refuses loudly (shared-clip
    overlaps stay a v1 feature).
    """
    from vidcraft.domain.models import Clip as _Clip

    tr_id = consumption["transition_id"]
    track = prepared.track(consumption["track_id"])
    marker_track = prepared.track(consumption["marker_track_id"])
    d = int(consumption["duration"])
    tr = next((t for t in prepared.transitions
               if str(getattr(t, "id", "")) == tr_id), None)
    if tr is None:
        raise _unsupported_fx_contract(
            consumption["marker_id"],
            f"transition {tr_id!r} was already consumed by another marker: "
            "overlaps sharing clips stay a v1 feature",
            {"transition_id": tr_id},
        )
    left = next((c for c in track.clips if c.id == consumption["left_id"]),
                None)
    right = next((c for c in track.clips if c.id == consumption["right_id"]),
                 None)
    if left is None or right is None:
        raise _unsupported_fx_contract(
            consumption["marker_id"],
            f"sides of transition {tr_id!r} left the prepared timeline",
            {"transition_id": tr_id},
        )
    for side, window in ((left, consumption["left_window"]),
                         (right, consumption["right_window"])):
        if (int(side.start_frame) != int(window["start"])
                or int(side.duration_frames) != int(window["duration"])
                or int(side.src_in) != int(window["src_in"])
                or int(side.src_out) != int(window["src_out"])):
            raise _unsupported_fx_contract(
                consumption["marker_id"],
                f"side {side.id!r} changed under transition {tr_id!r}: "
                "overlaps sharing clips stay a v1 feature",
                {"side": str(side.id), "transition_id": tr_id},
            )
    if int(left.duration_frames) <= d or int(right.duration_frames) <= d:
        raise _unsupported_fx_contract(
            consumption["marker_id"],
            f"handles of transition {tr_id!r} no longer exceed the "
            f"{d}-frame overlap",
            {"transition_id": tr_id},
        )
    for index, clip in enumerate(track.clips):
        if clip.id == left.id:
            track.clips[index] = clip.model_copy(update={
                "duration_frames": int(clip.duration_frames) - d,
                "src_out": int(clip.src_out) - d,
            })
        elif clip.id == right.id:
            # Head-trim only: the start stays on the fold boundary (the
            # folded output is gapless: L' + H3 + R' with no transition).
            track.clips[index] = clip.model_copy(update={
                "src_in": int(clip.src_in) + d,
                "duration_frames": int(clip.duration_frames) - d,
            })
    r_start = int(right.start_frame)
    from vidcraft.render.subtitles import remap_captions

    prepared.tracks = remap_captions(prepared, [(r_start, d)]).tracks
    h3_id = consumption["marker_id"] + "~xfade"
    # Post-fold clock (mirrors the v1 _xfade_shift rule): content at or
    # after the right boundary sits d frames earlier; visual clips whose
    # window intersects the consumed B-head region have no proven mapping
    # and stay v1. Audio mixes by delay, so positioned beds shift with the
    # same rule and spanning beds ride through untouched.
    for other_track in prepared.tracks:
        if other_track.type == "text" or other_track.muted:
            continue
        for index, clip in enumerate(other_track.clips):
            if clip.id in (left.id, right.id, consumption["marker_id"],
                           h3_id) or not clip.enabled:
                continue
            cs = int(clip.start_frame)
            ce = cs + int(clip.duration_frames)
            if other_track.type == "audio":
                if cs >= r_start:
                    other_track.clips[index] = clip.model_copy(update={
                        "start_frame": cs - d})
                continue
            if cs < r_start + d and ce > r_start:
                raise _unsupported_fx_contract(
                    consumption["marker_id"],
                    "clip " + str(clip.id) + " intersects the consumed "
                    "overlap window: re-time it outside the fold or use a "
                    "v1 native transition",
                    {"clip_id": str(clip.id), "transition_id": tr_id},
                )
            if cs >= r_start + d:
                other_track.clips[index] = clip.model_copy(update={
                    "start_frame": cs - d})
    # Other VCM markers live on the same rule: anything intersecting the
    # consumed window refuses before it can render at a stale position.
    insert_at = next(i for i, clip in enumerate(track.clips)
                     if clip.id == consumption["left_id"])
    track.clips.insert(insert_at + 1, _Clip(
        id=h3_id,
        asset_id=fx_asset_id, track_id=track.id,
        start_frame=int(consumption["insert_at"]),
        duration_frames=d, src_in=0, src_out=d))
    # Track order must follow timeline order: insert by index alone could
    # misorder when authored order differs from timing order.
    track.clips.sort(key=lambda c: (int(c.start_frame), str(c.id)))
    marker_track.clips = [c for c in marker_track.clips
                          if c.id != consumption["marker_id"]]
    prepared.transitions = [t for t in prepared.transitions
                            if str(getattr(t, "id", "")) != tr_id]
    out_assets[fx_asset_id] = fx_overlay
    out_meta[fx_asset_id] = {"kind": "video", "alpha": False, "vcm": True}
    report["assets"].append(fx_asset_id)
    report["cache_keys"].append(key)
