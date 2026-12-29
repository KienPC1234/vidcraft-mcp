"""Text/caption/marker ops."""
from __future__ import annotations

from vidcraft.domain import errors as E
from vidcraft.domain.captions import karaoke_plain_text
from vidcraft.domain.language import DEFAULT_LANG
from vidcraft.domain.models import Clip, Track

from .context import OpCtx, cid, create_clip_id, ensure_unlocked, must_find_unlocked, op_get
from .validators import validate_words


def handle_add_text(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    track_id = op_get(op, "track_id", "T1")
    try:
        track = nxt.track(track_id)
    except KeyError:
        track = Track(id=track_id, type="text", clips=[])
        nxt.tracks.append(track)
    else:
        ensure_unlocked(nxt, track.id, "add_text")
        if track.type != "text":
            raise E.err("SCHEMA", "add_text requires a text track",
                        location={"track_id": track.id})
    text = op_get(op, "text")
    clip = Clip(
        id=create_clip_id(nxt, op, "txt"),
        asset_id="",
        track_id=track.id,
        start_frame=int(op_get(op, "start_frame", 0)),
        duration_frames=int(op_get(op, "duration_frames", 60)),
        text=text,
        lang=op_get(op, "lang", DEFAULT_LANG),
        style_id=op_get(op, "style_id", ""),
        font_family=str(op_get(op, "font_family", "") or ""),
        text_style=dict(op_get(op, "text_style", {}) or {}),
        template_instance_id=str(op_get(op, "template_instance_id", "") or ""),
        template_role=str(op_get(op, "template_role", "") or ""),
    )
    track.clips.append(clip)
    ctx.touched.append(clip.id)


def handle_set_text(ctx: OpCtx, op) -> None:
    """In-place caption text edit; keeps clip identity/timing/style intact."""
    nxt = ctx.nxt
    track, c = must_find_unlocked(nxt, cid(op), "set_text")
    if track.type != "text":
        raise E.err(
            "SCHEMA",
            "set_text needs a text-track clip",
            location={"clip_id": c.id, "track_id": track.id},
            suggestions=[{"op": "add_text",
                          "hint": "captions live on text tracks"}],
        )
    text = op_get(op, "text")
    if not isinstance(text, str):
        raise E.err("SCHEMA", "set_text text must be a string",
                    location={"clip_id": c.id})
    if len(text) > 6000:
        raise E.err(
            "SCHEMA",
            "set_text text must be at most 6000 characters",
            location={"clip_id": c.id, "length": len(text)},
            details={"limit_chars": 6000},
        )
    if c.words and text != c.text:
        if not text.strip():
            # Clearing the caption also drops stale karaoke word timings so
            # ASS and the SRT sidecar stay in agreement.
            c.words = []
        else:
            raise E.err(
                "SCHEMA",
                "set_text cannot change a karaoke clip that has word timings; "
                "update words with caption_words",
                location={"clip_id": c.id, "track_id": track.id},
                suggestions=[{
                    "op": "caption_words",
                    "clip_id": c.id,
                    "hint": "supply word timings matching the new caption text",
                }],
            )
    c.text = text
    ctx.touched.append(c.id)


def handle_add_marker(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    frame = int(op_get(op, "frame"))
    if frame < 0:
        raise E.err("SCHEMA", "marker frame must be >= 0",
                    location={"frame": frame})
    nxt.markers.append({
        "frame": frame,
        "label": op_get(op, "label", ""),
        "color": op_get(op, "color", "blue"),
        "lang": op_get(op, "lang", DEFAULT_LANG),
    })
    ctx.touched.append(f"marker@{frame}")


def handle_caption_words(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "caption_words")
    if _t.type != "text":
        raise E.err("SCHEMA", "caption_words needs a text-track clip",
                    location={"clip_id": c.id})
    raw = op_get(op, "words", [])
    if not isinstance(raw, list) or not raw:
        raise E.err("SCHEMA", "caption_words needs a non-empty words list",
                    location={"clip_id": c.id})
    mode = op_get(op, "mode", "replace")
    if mode not in ("append", "replace"):
        raise E.err("SCHEMA", "caption_words mode must be append|replace",
                    location={"clip_id": c.id})
    words = validate_words(raw, c.id)
    c.words = words if mode == "replace" else sorted(
        (c.words or []) + words, key=lambda w: w["start_ms"])
    # Keep the clip text authoritative for SRT/subtitles in sync with the
    # word tokens burnt as ASS karaoke (same spacing rules as _karaoke_text).
    c.text = karaoke_plain_text(c.words, c.text)
    ctx.touched.append(c.id)


def handle_set_caption_font(ctx: OpCtx, op) -> None:
    nxt = ctx.nxt
    _t, c = must_find_unlocked(nxt, cid(op), "set_caption_font")
    if _t.type != "text":
        raise E.err("SCHEMA", "set_caption_font needs a text-track clip",
                    location={"clip_id": c.id, "track_id": _t.id})
    fam = op_get(op, "family", "")
    fam = str(fam or "").strip()
    if len(fam) > 64 or any(ord(ch) < 32 for ch in fam):
        raise E.err("SCHEMA", "font family must be 0..64 printable chars",
                    location={"clip_id": c.id})
    c.font_family = fam
    ctx.touched.append(c.id)


def handle_import_srt(ctx: OpCtx, op) -> None:  # noqa: ARG001
    raise E.err("UNSUPPORTED",
                "import_srt is expanded server-side (timeline_patch) into add_text ops",
                location={}, recoverable=True,
                suggestions=[{"hint": "call timeline_patch; the server expands SRT cues"}])
