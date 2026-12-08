"""Deterministic advisory Brief -> shot-plan -> EDL compiler (Wave 8 director MVP).

Advisory only. This module never writes ``timeline.json``, never renders,
never touches the network, and never calls an LLM: it compiles an
:class:`EditBrief` into an :class:`EditPlan` (shot list) and an :class:`EDL`
(ordered lists of *existing* ``domain/operations.py`` ops). The agent
applies the EDL with ``timeline_patch`` (``dry_run`` first, ``base_revision``
lock, ``request_id`` idempotency) and renders through the normal
storyboard -> preview -> export path.

Text discipline (security, AGENTS.md rule 4/11):

* Every free-text field (``goal``, ``label``, ``text``) is **DATA** — stored
  verbatim, never interpreted as an instruction. This module builds no shell
  commands, no SQL, no URLs, and no dynamic code from text.
* No locale is ever assumed. Every caption/marker/transcript reference
  carries a BCP-47 ``lang`` tag. ``"en"`` is the default and means *"tag
  unset"*, never *"content is English"*: serializers record ``lang_set``
  alongside ``lang`` so reviewers can tell an explicit tag from a default.
* Matching is script-agnostic: :func:`script_agnostic_contains` is a plain
  casefold substring with no stemming, no stop-words, and no
  language-specific rules, so English, Vietnamese, Korean, or any other
  Unicode script behaves identically.

What the director does NOT do (honesty): no creative judgment, no automatic
quality verdicts, no shot selection by "score". It lays out exactly what the
brief asks for; meaning stays with the reviewing agent.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from typing import Any

from pydantic import BaseModel, Field, field_validator

from vidcraft.domain.errors import DomainError, ErrorDetail, err
from vidcraft.domain.language import BCP47_PATTERN, DEFAULT_LANG

# ---------------------------------------------------------------------------
# Language tags + script-agnostic matching (no hardcoded locale)
# ---------------------------------------------------------------------------

#: Pragmatic BCP-47 well-formedness check (RFC 5646 grandfathered tags aside):
#: 2-8 alpha primary subtag followed by 2-8 alphanumerics. Case-insensitive;
#: callers should pass through the original casing for display and compare
#: casefolded. Good for en, vi, en-US, zh-Hant, ko, fr-CA, ...
BCP47_RE = re.compile(BCP47_PATTERN)

#: Manifest asset ids are opaque handles minted by ingest, never paths.
ASSET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def normalize_lang(tag: str | None) -> tuple[str, bool]:
    """Return ``(lang, lang_set)``: empty/blank input defaults to ``"en"``
    with ``lang_set=False`` ("tag unset"); anything else is stripped and
    returned verbatim with ``lang_set=True`` (validated by callers)."""
    raw = (tag or "").strip()
    if not raw:
        return DEFAULT_LANG, False
    return raw, True


def is_bcp47(tag: str) -> bool:
    """Well-formedness check only — never a judgment about the content."""
    return bool(BCP47_RE.match(tag.strip()))


def script_agnostic_contains(haystack: str, needle: str) -> bool:
    """Casefold substring search with no language-specific rules.

    ``str.casefold`` handles Unicode case mappings (German sharp-s, Greek
    sigma, Armenian, ...) uniformly; there is no stemming, no stop-word
    list, and no per-language branch, so a Vietnamese query and a Korean
    query follow the exact same code path. Empty needle never matches.
    """
    if not needle:
        return False
    return needle.casefold() in haystack.casefold()


# ---------------------------------------------------------------------------
# Brief (input)
# ---------------------------------------------------------------------------


class BriefFootage(BaseModel):
    """One footage reference inside a brief. ``asset_id`` is an opaque
    manifest handle (never a path); ``label`` is DATA for agent logs only."""

    asset_id: str
    src_in: int = Field(default=0, ge=0)
    use_frames: int | None = Field(default=None, ge=1)
    label: str = ""
    lang: str = ""

    @field_validator("asset_id")
    @classmethod
    def _asset_is_handle(cls, v: str) -> str:
        v = v.strip()
        if not ASSET_ID_RE.match(v):
            raise ValueError(
                "asset_id must be an ingest manifest handle "
                "(alphanumerics, dot, dash, underscore; never a path)"
            )
        return v

    @field_validator("lang")
    @classmethod
    def _lang_wellformed(cls, v: str) -> str:
        raw = (v or "").strip()
        if raw and not is_bcp47(raw):
            raise ValueError(f"lang must be a BCP-47 tag, got {v!r}")
        return raw  # "" = tag unset; compile_brief normalizes to ("en", False)


class BriefCaption(BaseModel):
    """A burned-in caption requested by the brief. ``text`` is DATA."""

    text: str
    start_frame: int = Field(ge=0)
    duration_frames: int = Field(gt=0)
    lang: str = ""
    style_id: str = "caption.punchy_vi"

    @field_validator("text")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("caption text must be non-empty")
        return v

    @field_validator("lang")
    @classmethod
    def _lang_wellformed(cls, v: str) -> str:
        raw = (v or "").strip()
        if raw and not is_bcp47(raw):
            raise ValueError(f"lang must be a BCP-47 tag, got {v!r}")
        return raw  # "" = tag unset; compile_brief normalizes to ("en", False)


class BriefMarker(BaseModel):
    """A timeline marker requested by the brief. ``label`` is DATA."""

    frame: int = Field(ge=0)
    label: str = ""
    lang: str = ""
    color: str = "blue"

    @field_validator("lang")
    @classmethod
    def _lang_wellformed(cls, v: str) -> str:
        raw = (v or "").strip()
        if raw and not is_bcp47(raw):
            raise ValueError(f"lang must be a BCP-47 tag, got {v!r}")
        return raw  # "" = tag unset; compile_brief normalizes to ("en", False)


class BriefDuck(BaseModel):
    """Voice-over-music sidechain policy (mirrors the ``set_ducking`` op)."""

    voice_track: str = "A1"
    music_tracks: list[str] = Field(default_factory=list)
    threshold_db: float = -20.0
    ratio: float = 8.0
    attack_ms: float = 20.0
    release_ms: float = 400.0


class EditBrief(BaseModel):
    """Authorial intent in, deterministic plan out. ``goal`` is DATA."""

    goal: str
    lang: str = ""
    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)
    target_duration_frames: int = Field(gt=0)
    aspect: str = "16:9"
    footage: list[BriefFootage] = Field(min_length=1)
    captions: list[BriefCaption] = Field(default_factory=list)
    markers: list[BriefMarker] = Field(default_factory=list)
    transition_effect_id: str = "transition.crossfade"
    transition_frames: int = Field(default=12, ge=0)
    duck: BriefDuck | None = None
    loudness_target_lufs: float | None = None
    license_policy: str = "workspace_only"

    @field_validator("goal")
    @classmethod
    def _goal_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("goal must be non-empty (it is stored as DATA)")
        return v

    @field_validator("lang")
    @classmethod
    def _lang_wellformed(cls, v: str) -> str:
        raw = (v or "").strip()
        if raw and not is_bcp47(raw):
            raise ValueError(f"lang must be a BCP-47 tag, got {v!r}")
        return raw  # "" = tag unset; compile_brief normalizes to ("en", False)

    @field_validator("aspect")
    @classmethod
    def _aspect_shape(cls, v: str) -> str:
        if not re.match(r"^\d+:\d+$", v.strip()):
            raise ValueError("aspect must look like '16:9', '9:16', or '1:1'")
        return v.strip()

    @field_validator("transition_effect_id")
    @classmethod
    def _transition_known(cls, v: str) -> str:
        from vidcraft.render.transitions import natives

        if v not in natives():
            raise ValueError(
                f"unknown transition {v!r}; known: {sorted(natives())}"
            )
        return v

    @field_validator("license_policy")
    @classmethod
    def _license_closed(cls, v: str) -> str:
        allowed = {"workspace_only", "workspace_and_attached_licenses"}
        if v not in allowed:
            raise ValueError(f"license_policy must be one of {sorted(allowed)}")
        return v


# ---------------------------------------------------------------------------
# Plan (shot list) + EDL (existing ops)
# ---------------------------------------------------------------------------


class PlannedShot(BaseModel):
    index: int = Field(ge=0)
    asset_id: str
    src_in: int = Field(ge=0)
    start_frame: int = Field(ge=0)
    duration_frames: int = Field(gt=0)
    transition_in_effect: str = "transition.cut"
    transition_in_frames: int = Field(ge=0)


class PlannedCaption(BaseModel):
    text: str
    start_frame: int = Field(ge=0)
    duration_frames: int = Field(gt=0)
    lang: str = DEFAULT_LANG
    lang_set: bool = False
    style_id: str = "caption.punchy_vi"


class PlannedMarker(BaseModel):
    frame: int = Field(ge=0)
    label: str = ""
    lang: str = DEFAULT_LANG
    lang_set: bool = False
    color: str = "blue"


class EditPlan(BaseModel):
    """Deterministic shot plan compiled from a brief."""

    plan_id: str
    brief_goal: str
    lang: str = DEFAULT_LANG
    lang_set: bool = False
    fps_num: int
    fps_den: int
    target_duration_frames: int
    aspect: str
    shots: list[PlannedShot] = Field(min_length=1)
    captions: list[PlannedCaption] = Field(default_factory=list)
    markers: list[PlannedMarker] = Field(default_factory=list)
    duck: BriefDuck | None = None
    loudness_target_lufs: float | None = None
    total_frames: int = Field(gt=0)


class EDLStep(BaseModel):
    """One atomic ``timeline_patch`` worth of ops (all-or-nothing per step).

    Step 1 (``layout``) never references clip ids — clip ids are minted by
    the transaction at commit time, so step 2 (``transitions``) is compiled
    from the post-commit ``timeline_get`` summary via
    :meth:`EDL.transition_ops`.
    """

    label: str
    ops: list[dict[str, Any]]


class EDL(BaseModel):
    """Ordered, advisory edit decision list. Every emitted op validates
    against the ``domain/operations.py`` ``Op`` union."""

    edl_id: str
    plan_id: str
    steps: list[EDLStep] = Field(min_length=1)
    #: shot index -> (left shot, right shot) pairs wired by transitions.
    transition_pairs: list[tuple[int, int]] = Field(default_factory=list)
    transition_effect_id: str = "transition.crossfade"
    transition_frames: int = Field(ge=0)

    # -- op builders (existing ops only) -----------------------------------

    def layout_ops(self) -> list[dict[str, Any]]:
        """Step-1 ops: no clip-id references, one atomic patch."""
        for step in self.steps:
            if step.label == "layout":
                return [dict(op) for op in step.ops]
        return []

    def transition_ops(self, v1_clip_ids: Collection[str]) -> list[dict[str, Any]]:
        """Step-2 ops wiring consecutive V1 clips.

        ``v1_clip_ids`` is the V1 track's clip ids in timeline (start-frame)
        order, read from ``timeline_get`` after the layout patch commits.
        Shot ``i`` maps to ``v1_clip_ids[i]`` because layout inserts shots
        sequentially from frame 0.
        """
        ids = list(v1_clip_ids)
        ops: list[dict[str, Any]] = []
        for left_idx, right_idx in self.transition_pairs:
            try:
                left, right = ids[left_idx], ids[right_idx]
            except IndexError:
                raise err(
                    "SCHEMA",
                    f"transition pair ({left_idx}, {right_idx}) out of range "
                    f"for {len(ids)} V1 clips",
                    location={"pair": [left_idx, right_idx],
                              "v1_clip_count": len(ids)},
                    suggestions=[{"action": "read timeline_get and pass V1 clip ids in start order"}],
                )
            if self.transition_frames == 0 or self.transition_effect_id == "transition.cut":
                continue  # a cut needs no transition object
            ops.append({
                "op": "set_transition",
                "left_clip_id": left,
                "right_clip_id": right,
                "effect_id": self.transition_effect_id,
                "duration_frames": self.transition_frames,
            })
        return ops

    def lang_tags(self) -> list[dict[str, Any]]:
        """BCP-47 sidecar: every caption/marker carries its tag.

        ``add_text``/``add_marker`` ops have no ``lang`` field (timeline
        schema is frozen), so tags travel here, index-aligned with the
        layout ``add_text``/``add_marker`` ops: ``"en"`` with
        ``lang_set=false`` means "tag unset", never "content is English".
        """
        tags: list[dict[str, Any]] = []
        cap_meta = list(self.caption_langs)
        mark_meta = list(self.marker_langs)
        cap_idx = mark_idx = 0
        for step in self.steps:
            if step.label != "layout":
                continue
            for op in step.ops:
                if op.get("op") == "add_text":
                    meta = dict(cap_meta[cap_idx]) if cap_idx < len(cap_meta) else {}
                    tags.append({"kind": "caption", "index": cap_idx,
                                 "text": op.get("text", ""), **meta})
                    cap_idx += 1
                elif op.get("op") == "add_marker":
                    meta = dict(mark_meta[mark_idx]) if mark_idx < len(mark_meta) else {}
                    tags.append({"kind": "marker", "index": mark_idx,
                                 "label": op.get("label", ""), **meta})
                    mark_idx += 1
        return tags

    # -- validation (typed envelopes, never tracebacks) --------------------

    def validate_ops(
        self,
        asset_ids: Collection[str] | None = None,
        track_ids: Collection[str] | None = None,
        v1_clip_ids: Collection[str] | None = None,
    ) -> list[ErrorDetail]:
        """Validate every emitted op against ``domain/operations.py``.

        Returns a list of :mod:`domain.errors` payloads (``[]`` = valid).
        ``asset_ids`` (manifest keys) enables license-by-design checks;
        ``track_ids`` enables missing-track checks; ``v1_clip_ids`` additionally
        validates the transition patch.
        """
        from pydantic import TypeAdapter, ValidationError

        from vidcraft.domain.operations import Op

        adapter: TypeAdapter = TypeAdapter(list[Op])
        errors: list[ErrorDetail] = []
        known_assets = set(asset_ids or [])
        known_tracks = set(track_ids or [])

        def _check_op(op: dict[str, Any], where: str, index: int) -> None:
            try:
                adapter.validate_python([op])
            except ValidationError as ve:
                errors.append(err(
                    "SCHEMA",
                    f"Invalid op at {where}[{index}]: "
                    f"{str(ve.errors(include_url=False)[:2])[:300]}",
                    location={"step": where, "op_index": index,
                              "op": op.get("op")},
                    suggestions=[{"action": "fix op fields per op_inspect"}],
                ).payload)
                return
            tag = op.get("op")
            if tag == "insert_clip" and known_assets and op.get("asset_id") not in known_assets:
                errors.append(err(
                    "NOT_FOUND",
                    f"insert_clip references unknown asset {op.get('asset_id')!r} "
                    "(license-by-design: every byte needs a manifest record)",
                    location={"step": where, "op_index": index,
                              "asset_id": op.get("asset_id")},
                    suggestions=[{"action": "asset_ingest first, then reference its asset_id"}],
                ).payload)
            if tag in ("insert_clip", "add_text") and known_tracks and op.get("track_id") not in known_tracks:
                # add_text auto-creates text tracks server-side, so only
                # insert_clip targets are strict here.
                if tag == "insert_clip":
                    errors.append(err(
                        "SCHEMA",
                        f"insert_clip targets unknown track {op.get('track_id')!r}",
                        location={"step": where, "op_index": index,
                                  "track_id": op.get("track_id")},
                        suggestions=[{"action": "add an add_track op first, or use an existing track"}],
                    ).payload)
            if tag == "set_ducking" and known_tracks:
                missing = [t for t in (op.get("music_tracks") or [])
                           if t not in known_tracks]
                if missing:
                    errors.append(err(
                        "SCHEMA",
                        f"set_ducking references missing music tracks {missing}",
                        location={"step": where, "op_index": index,
                                  "music_tracks": op.get("music_tracks")},
                        suggestions=[{"action": "add_track for each music bus first"}],
                    ).payload)

        for step in self.steps:
            for i, op in enumerate(step.ops):
                _check_op(op, step.label, i)
        if v1_clip_ids is not None:
            try:
                t_ops = self.transition_ops(v1_clip_ids)
            except DomainError as de:
                errors.append(de.payload)
            else:
                for i, op in enumerate(t_ops):
                    _check_op(op, "transitions", i)
        return errors

    def to_ops(self, v1_clip_ids: Collection[str] | None = None) -> list[dict[str, Any]]:
        """Emit ready-to-apply ``timeline_patch`` ops (layout patch).

        Pass ``v1_clip_ids`` to append the bound transition patch ops after
        a ``{"patch": "transitions"}`` separator is NOT used — instead the
        two patches stay separate calls; this returns the layout ops, and
        :meth:`transition_ops` returns the follow-up patch. Raises
        :class:`DomainError` (typed envelope) when invalid.
        """
        problems = self.validate_ops(v1_clip_ids=v1_clip_ids)
        if problems:
            first = problems[0]
            raise DomainError(first)
        return self.layout_ops()

    # -- sidecar bookkeeping (index-aligned with layout add_text/add_marker
    # ops; filled by compile_brief) --------------------------------------
    caption_langs: list[dict[str, Any]] = Field(default_factory=list)
    marker_langs: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Compiler (pure, deterministic, offline)
# ---------------------------------------------------------------------------


def _digest(payload: Mapping[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def compile_brief(
    brief: EditBrief | Mapping[str, Any],
    *,
    asset_ids: Collection[str] | None = None,
    asset_frames: Mapping[str, int] | None = None,
    track_ids: Collection[str] | None = None,
) -> tuple[EditPlan, EDL]:
    """Compile a brief into a shot plan + EDL. Pure function: no I/O,
    no network, no clock, no randomness — the same brief always yields the
    same ``(plan_id, edl_id)``. Raises :class:`DomainError` on invalid input.
    """
    if not isinstance(brief, EditBrief):
        try:
            brief = EditBrief.model_validate(dict(brief))
        except Exception as exc:
            from pydantic import ValidationError as _VE

            if isinstance(exc, _VE):
                bits = []
                for e in exc.errors(include_url=False)[:3]:
                    loc = ".".join(str(p) for p in e.get("loc", ())) or "brief"
                    bits.append(f"{loc}: {e.get('msg', 'invalid')}")
                raise err(
                    "SCHEMA",
                    "Invalid EditBrief: " + "; ".join(bits),
                    location={"field": "brief"},
                    suggestions=[{"action": "fill goal, footage[>=1], and target_duration_frames"}],
                )
            raise
    assert isinstance(brief, EditBrief)

    known_assets = set(asset_ids or [])
    if known_assets:
        missing = [f.asset_id for f in brief.footage if f.asset_id not in known_assets]
        if missing:
            raise err(
                "NOT_FOUND",
                f"Brief references assets without manifest records {missing} "
                "(license-by-design: ingest first)",
                location={"missing_assets": missing},
                suggestions=[{"action": "asset_ingest each source, then recompile"}],
            )
    if asset_frames:
        for f in brief.footage:
            budget = asset_frames.get(f.asset_id)
            if budget is None:
                continue
            want = (f.use_frames or 0) + f.src_in
            if f.use_frames is not None and want > budget:
                raise err(
                    "SCHEMA",
                    f"Footage {f.asset_id!r} window [{f.src_in}, {want}) exceeds "
                    f"asset length {budget} frames",
                    location={"asset_id": f.asset_id},
                    suggestions=[{"action": "shrink use_frames or shift src_in"}],
                )

    # -- shot durations: explicit use_frames win, remainder shared ---------
    n = len(brief.footage)
    explicit = [f.use_frames or 0 for f in brief.footage]
    if sum(explicit) > brief.target_duration_frames:
        raise err(
            "SCHEMA",
            f"use_frames sum {sum(explicit)} exceeds target "
            f"{brief.target_duration_frames}",
            location={"target_duration_frames": brief.target_duration_frames},
            suggestions=[{"action": "lower use_frames or raise target_duration_frames"}],
        )
    flex = [i for i in range(n) if explicit[i] == 0]
    durations = list(explicit)
    if flex:
        rest = brief.target_duration_frames - sum(explicit)
        share, leftover = divmod(rest, len(flex))
        for k, i in enumerate(flex):
            durations[i] = share + (leftover if k == len(flex) - 1 else 0)
        if any(d <= 0 for d in durations):
            raise err(
                "SCHEMA",
                "Target duration too small to give every shot >= 1 frame",
                location={"target_duration_frames": brief.target_duration_frames,
                          "shot_count": n},
                suggestions=[{"action": "raise target_duration_frames"}],
            )

    # -- transition handles: every joined shot must cover the overlap -----
    if brief.transition_frames > 0 and brief.transition_effect_id != "transition.cut":
        short = [d for d in durations if d < brief.transition_frames]
        if short:
            raise err(
                "SCHEMA",
                f"transition_frames={brief.transition_frames} exceeds shortest "
                f"shot ({min(short)} frames); xfade needs handles on both sides",
                location={"transition_frames": brief.transition_frames},
                suggestions=[{"action": "lengthen shots or shorten the transition"}],
            )

    # -- lay shots sequentially from frame 0 -------------------------------
    shots: list[PlannedShot] = []
    cursor = 0
    for i, (foot, dur) in enumerate(zip(brief.footage, durations)):
        shots.append(PlannedShot(
            index=i, asset_id=foot.asset_id, src_in=foot.src_in,
            start_frame=cursor, duration_frames=dur,
            transition_in_effect=(brief.transition_effect_id if i else "transition.cut"),
            transition_in_frames=(brief.transition_frames if i else 0),
        ))
        cursor += dur
    total = cursor

    for cap in brief.captions:
        if cap.start_frame + cap.duration_frames > total:
            raise err(
                "SCHEMA",
                f"Caption {cap.text[:40]!r} window exceeds plan length {total}",
                location={"caption": cap.text[:60]},
                suggestions=[{"action": "move the caption inside the plan span"}],
            )
    for mark in brief.markers:
        if mark.frame > total:
            raise err(
                "SCHEMA",
                f"Marker {mark.label[:40]!r} at frame {mark.frame} exceeds plan length {total}",
                location={"marker": mark.label[:60]},
                suggestions=[{"action": "move the marker inside the plan span"}],
            )

    plan_captions = [
        PlannedCaption(text=c.text, start_frame=c.start_frame,
                       duration_frames=c.duration_frames,
                       lang=normalize_lang(c.lang)[0],
                       lang_set=normalize_lang(c.lang)[1],
                       style_id=c.style_id)
        for c in brief.captions
    ]
    plan_markers = [
        PlannedMarker(frame=m.frame, label=m.label,
                      lang=normalize_lang(m.lang)[0],
                      lang_set=normalize_lang(m.lang)[1],
                      color=m.color)
        for m in brief.markers
    ]

    plan_id = "plan_" + _digest({
        "goal": brief.goal, "fps": [brief.fps_num, brief.fps_den],
        "target": brief.target_duration_frames, "aspect": brief.aspect,
        "footage": [f.model_dump() for f in brief.footage],
        "captions": [c.model_dump() for c in brief.captions],
        "markers": [m.model_dump() for m in brief.markers],
        "transition": [brief.transition_effect_id, brief.transition_frames],
        "duck": brief.duck.model_dump() if brief.duck else None,
        "loudness": brief.loudness_target_lufs,
    })
    plan = EditPlan(
        plan_id=plan_id, brief_goal=brief.goal,
        lang=normalize_lang(brief.lang)[0],
        lang_set=normalize_lang(brief.lang)[1],
        fps_num=brief.fps_num, fps_den=brief.fps_den,
        target_duration_frames=brief.target_duration_frames,
        aspect=brief.aspect, shots=shots, captions=plan_captions,
        markers=plan_markers, duck=brief.duck,
        loudness_target_lufs=brief.loudness_target_lufs, total_frames=total,
    )

    # -- EDL: layout patch (no clip ids) ------------------------------------
    layout: list[dict[str, Any]] = []
    for shot in shots:
        layout.append({
            "op": "insert_clip", "track_id": "V1", "asset_id": shot.asset_id,
            "at_frame": shot.start_frame, "duration_frames": shot.duration_frames,
            "src_in": shot.src_in,
        })
    for pcap in plan_captions:
        layout.append({
            "op": "add_text", "track_id": "T1", "text": pcap.text,
            "start_frame": pcap.start_frame, "duration_frames": pcap.duration_frames,
            "style_id": pcap.style_id, "lang": pcap.lang,
        })
    for pmark in plan_markers:
        layout.append({
            "op": "add_marker", "frame": pmark.frame,
            "label": pmark.label, "color": pmark.color, "lang": pmark.lang,
        })
    if brief.duck is not None:
        layout.append({
            "op": "set_ducking", "voice_track": brief.duck.voice_track,
            "music_tracks": list(brief.duck.music_tracks),
            "threshold_db": brief.duck.threshold_db, "ratio": brief.duck.ratio,
            "attack_ms": brief.duck.attack_ms, "release_ms": brief.duck.release_ms,
        })
    if brief.loudness_target_lufs is not None:
        layout.append({
            "op": "set_loudness", "target_lufs": brief.loudness_target_lufs,
            "true_peak": -1.5, "enabled": True, "mode": "single",
        })

    pairs = [(i, i + 1) for i in range(len(shots) - 1)]
    edl = EDL(
        edl_id="edl_" + _digest({"plan": plan_id, "layout": layout,
                                 "transition": [brief.transition_effect_id,
                                                brief.transition_frames]}),
        plan_id=plan_id,
        steps=[EDLStep(label="layout", ops=layout)],
        transition_pairs=pairs,
        transition_effect_id=brief.transition_effect_id,
        transition_frames=brief.transition_frames,
        # Sidecar mirrors (index-aligned with layout add_text/add_marker ops).
        caption_langs=[{"lang": c.lang, "lang_set": c.lang_set}
                       for c in plan_captions],
        marker_langs=[{"lang": m.lang, "lang_set": m.lang_set}
                      for m in plan_markers],
    )

    problems = edl.validate_ops(asset_ids=known_assets or None,
                            track_ids=set(track_ids or ()))
    if problems:
        raise DomainError(problems[0])
    return plan, edl


def validate_brief(
    brief: EditBrief | Mapping[str, Any],
    *,
    asset_ids: Collection[str] | None = None,
    asset_frames: Mapping[str, int] | None = None,
    track_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Advisory validate/compile entry point.

    Returns ``{"ok": True, "plan": ..., "edl": ..., "lang_tags": ...}`` or
    ``{"ok": False, "error": {...}}`` with a :mod:`domain.errors` payload —
    never a traceback.
    """
    try:
        plan, edl = compile_brief(brief, asset_ids=asset_ids,
                                  asset_frames=asset_frames, track_ids=track_ids)
    except DomainError as de:
        return de.envelope()
    except Exception as exc:  # noqa: BLE001 — contract: envelope, not traceback
        return err("INTERNAL", f"edit_plan failed: {str(exc)[:200]}").envelope()
    return {"ok": True, "plan": plan.model_dump(),
            "edl": {"edl_id": edl.edl_id, "plan_id": edl.plan_id,
                    "layout_ops": edl.layout_ops(),
                    "transition_pairs": [list(p) for p in edl.transition_pairs],
                    "transition_effect_id": edl.transition_effect_id,
                    "transition_frames": edl.transition_frames},
            "lang_tags": edl.lang_tags()}


# ---------------------------------------------------------------------------
# Brief-from-SRT path (user cues with timestamps, never ML-guessed)
# ---------------------------------------------------------------------------


def brief_from_srt(
    cues: Collection[Mapping[str, Any]] | None = None,
    *,
    srt_text: str | None = None,
    lang: str = "",
    style_id: str = "caption.punchy_vi",
    fps_num: int = 30,
    fps_den: int = 1,
) -> list[BriefCaption]:
    """Build brief captions from an existing SRT import result.

    Accepts either pre-parsed ``cues`` (``[{start_ms, end_ms, text}]`` — the
    shape returned by ``render/captions.py:parse_srt``, ``media`` transcript
    attachments, and STT word-timing segments) or raw ``srt_text`` (parsed
    with that same ``parse_srt``; pass exactly one of the two). Cue timings
    (milliseconds) convert to integer frames in the caller's rational
    timebase (``fps_num``/``fps_den`` — supports 30000/1001); a single
    rounding happens here at the boundary, never float seconds downstream.

    BCP-47 discipline: ``lang`` is the default tag for the whole import (one
    SRT file = one language track; ``""`` means tag unset, normalized to
    ``("en", False)`` by :class:`BriefCaption` validation). A cue may carry
    its own ``lang`` key to override the default (e.g. two transcript
    attachments merged into one caption track); every override is validated
    and a bad tag raises a typed ``SCHEMA`` error, never a traceback.

    Pure function: no I/O, no network, no clock, no randomness. Text stays
    DATA (stored verbatim, never interpreted). Raises :class:`DomainError`.
    """
    if (cues is None) == (srt_text is None):
        raise err(
            "SCHEMA",
            "brief_from_srt needs exactly one of cues or srt_text",
            location={"field": "cues|srt_text"},
            suggestions=[{"action": "pass pre-parsed cues, or raw srt_text (not both)"}],
        )
    if srt_text is not None:
        from vidcraft.render.captions import parse_srt as _parse_srt

        parsed, skipped = _parse_srt(srt_text)
        if not parsed:
            raise err(
                "SCHEMA",
                f"No valid cues in SRT text (skipped {skipped})",
                location={"field": "srt_text"},
                suggestions=[{"action": "check the SubRip timestamps and cue bodies"}],
            )
        cues = parsed
    assert cues is not None
    if fps_num <= 0 or fps_den <= 0:
        raise err(
            "SCHEMA",
            f"Rational timebase needs positive fps_num/fps_den, got {fps_num}/{fps_den}",
            location={"field": "fps_num|fps_den"},
            suggestions=[{"action": "pass the project timebase (e.g. 30/1 or 30000/1001)"}],
        )
    default_raw = (lang or "").strip()
    if default_raw and not is_bcp47(default_raw):
        raise err(
            "SCHEMA",
            f"lang must be a BCP-47 tag, got {lang!r}",
            location={"field": "lang"},
            suggestions=[{"action": "use a tag like 'en', 'vi', or 'en-US'"}],
        )
    fps = fps_num / fps_den
    out: list[BriefCaption] = []
    for i, cue in enumerate(cues):
        try:
            start_ms = float(cue["start_ms"])
            end_ms = float(cue["end_ms"])
        except (KeyError, TypeError, ValueError):
            raise err(
                "SCHEMA",
                f"cues[{i}] needs numeric start_ms/end_ms",
                location={"cue_index": i},
                suggestions=[{"action": "use parse_srt output or transcript cues verbatim"}],
            )
        text = str(cue.get("text", ""))
        if not text.strip():
            raise err(
                "SCHEMA",
                f"cues[{i}] has empty text (captions must be non-empty)",
                location={"cue_index": i},
                suggestions=[{"action": "drop empty cues before importing"}],
            )
        if not end_ms > start_ms:
            raise err(
                "SCHEMA",
                f"cues[{i}] end_ms ({end_ms}) must be after start_ms ({start_ms})",
                location={"cue_index": i},
                suggestions=[{"action": "fix the cue timestamps (no zero-length cues)"}],
            )
        cue_lang = str(cue.get("lang", "") or "").strip() or default_raw
        if cue_lang and not is_bcp47(cue_lang):
            raise err(
                "SCHEMA",
                f"cues[{i}] lang must be a BCP-47 tag, got {cue.get('lang')!r}",
                location={"cue_index": i},
                suggestions=[{"action": "use a tag like 'en', 'vi', or 'ko'"}],
            )
        start_frame = int(round(start_ms / 1000.0 * fps))
        duration_frames = max(1, int(round((end_ms - start_ms) / 1000.0 * fps)))
        out.append(BriefCaption(text=text, start_frame=start_frame,
                               duration_frames=duration_frames,
                               lang=cue_lang, style_id=style_id))
    if not out:
        raise err(
            "SCHEMA",
            "No valid cues to import (empty cue list)",
            location={"field": "cues"},
        )
    return out
