"""VCM clip ops (schema 3.1): add / props / bindings / module + split/trim."""
import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Project, Track
from vidcraft.timeline.transaction import apply_ops

MID = "org.vidcraft.templates.product-showcase"
MHASH = "sha256:1111222233334444"


def _proj() -> Project:
    return Project(
        project_id="prj_vcm",
        tracks=[
            Track(id="V1", type="video"),
            Track(id="V2", type="overlay"),
            Track(id="A1", type="audio"),
            Track(id="T1", type="text"),
        ],
    )


def _op(**kw) -> dict:
    op = {
        "op": "add_vcm_clip",
        "track_id": "V1",
        "module_id": MID,
        "module_hash": MHASH,
        "duration_frames": 120,
    }
    op.update(kw)
    return op


def _add(p: Project, **kw):
    return apply_ops(p, [_op(**kw)])


def _vcm_clip(p: Project, **kw):
    nxt, _ = _add(p, **kw)
    c = nxt.track(kw.get("track_id", "V1")).clips[-1]
    return nxt, c


def test_add_append_and_explicit_frame():
    p = _proj()
    nxt, impact = _add(p)
    c = nxt.track("V1").clips[0]
    assert c.asset_id == "" and c.sequence_id == ""
    assert (c.start_frame, c.duration_frames) == (0, 120)
    assert (c.src_in, c.src_out) == (0, 120)
    assert c.vcm is not None
    assert c.vcm.module_id == MID and c.vcm.module_hash == MHASH
    assert c.vcm.entrypoint == "scene"
    assert c.vcm.props == {} and c.vcm.bindings == {}
    assert c.id in impact["touched"]
    # apply_ops works on a clone: the input project is untouched (dry-run safe)
    assert p.track("V1").clips == []

    nxt2, _ = _add(nxt, at_frame=200, duration_frames=30, src_in=10,
                   props={"title": "Laptop"}, bindings={"product_video": "asset_1"})
    c2 = nxt2.track("V1").clips[1]
    assert c2.start_frame == 200
    assert (c2.src_in, c2.src_out, c2.duration_frames) == (10, 40, 30)
    assert c2.vcm.props == {"title": "Laptop"}
    assert c2.vcm.bindings == {"product_video": "asset_1"}

    # append = after the farthest end on the track
    nxt3, _ = _add(nxt2)
    assert nxt3.track("V1").clips[2].start_frame == 230


def test_add_snaps_to_marker_within_tolerance():
    p = _proj()
    p.markers.append({"frame": 100, "label": "beat", "color": "blue"})
    nxt, impact = _add(p, at_frame=103, snap_frames=5)
    assert nxt.track("V1").clips[0].start_frame == 100
    assert impact["snapped"][0]["op"] == "add_vcm_clip"
    assert impact["snapped"][0]["applied"] == 100
    assert impact["snapped"][0]["snapped_to"] == "marker:beat"


def test_add_on_overlay_track():
    p = _proj()
    nxt, _ = _add(p, track_id="V2", at_frame=5)
    c = nxt.track("V2").clips[0]
    assert c.vcm is not None and c.start_frame == 5


def test_wrong_track_type_rejected():
    p = _proj()
    for tid in ("A1", "T1"):
        with pytest.raises(DomainError) as exc:
            _add(p, track_id=tid)
        assert exc.value.payload["code"] == "UNSUPPORTED"
        assert exc.value.payload["location"]["track_id"] == tid


def test_missing_track_and_locked_track_rejected():
    p = _proj()
    with pytest.raises(DomainError) as exc:
        _add(p, track_id="V9")
    assert exc.value.payload["code"] == "NOT_FOUND"

    locked, _ = apply_ops(p, [{"op": "set_lock", "track_id": "V1", "locked": True}])
    with pytest.raises(DomainError) as exc:
        _add(locked)
    assert exc.value.payload["code"] == "POLICY"


def test_zero_duration_and_negative_src_in_rejected():
    p = _proj()
    for dur in (0, -5):
        with pytest.raises(DomainError) as exc:
            _add(p, duration_frames=dur)
        assert exc.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError) as exc:
        _add(p, src_in=-1)
    assert exc.value.payload["code"] == "SCHEMA"


def test_negative_at_frame_rejected_and_input_untouched():
    p = _proj()
    before = p.model_dump()
    with pytest.raises(DomainError) as exc:
        _add(p, at_frame=-5)
    assert exc.value.payload["code"] == "SCHEMA"
    assert exc.value.payload["location"]["track_id"] == "V1"
    assert "at_frame" in exc.value.payload["message"]
    # refused before any mutation: the caller's project is untouched
    assert p.model_dump() == before
    assert p.track("V1").clips == []

    # typed ops reject it at the schema boundary too (None still means append)
    from pydantic import TypeAdapter, ValidationError

    from vidcraft.domain.operations import Op

    with pytest.raises(ValidationError):
        TypeAdapter(list[Op]).validate_python([_op(at_frame=-5)])
    ok = TypeAdapter(list[Op]).validate_python([_op(at_frame=None)])
    assert ok[0].at_frame is None


def test_empty_module_fields_rejected():
    p = _proj()
    for field in ("module_id", "module_hash", "entrypoint"):
        with pytest.raises(DomainError) as exc:
            _add(p, **{field: "" if field != "entrypoint" else " "})
        assert exc.value.payload["code"] == "SCHEMA"
        assert field in exc.value.payload["message"]


def test_bad_props_and_bindings_rejected():
    p = _proj()
    with pytest.raises(DomainError) as exc:
        _add(p, props=["not", "an", "object"])
    assert exc.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError) as exc:
        _add(p, bindings=["port"])
    assert exc.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError) as exc:
        _add(p, bindings={"": "asset_1"})
    assert exc.value.payload["code"] == "SCHEMA"


def test_video_overlap_rejected_like_insert_clip():
    p = _proj()
    nxt, _ = _add(p)  # 0..120
    with pytest.raises(DomainError) as exc:
        _add(nxt, at_frame=60)
    assert exc.value.payload["code"] == "OVERLAP"
    with pytest.raises(DomainError) as exc:
        apply_ops(nxt, [{"op": "insert_clip", "track_id": "V1",
                         "asset_id": "vid_a", "at_frame": 60,
                         "duration_frames": 10}])
    assert exc.value.payload["code"] == "OVERLAP"
    # touching is fine on both
    nxt2, _ = _add(nxt, at_frame=120)
    assert len(nxt2.track("V1").clips) == 2


def test_set_props_merge_replace_and_delete():
    p = _proj()
    nxt, c = _vcm_clip(p, props={"title": "A", "theme": {"bg": "dark"}})

    merged, _ = apply_ops(nxt, [{"op": "set_vcm_props", "clip_id": c.id,
                                 "props": {"title": "B", "theme": {"fg": "white"}}}])
    got = merged.find_clip(c.id)[1].vcm.props
    assert got["title"] == "B"
    assert got["theme"] == {"fg": "white"}  # nested object replaced wholesale

    deleted, _ = apply_ops(merged, [{"op": "set_vcm_props", "clip_id": c.id,
                                     "props": {"title": None}}])
    assert "title" not in deleted.find_clip(c.id)[1].vcm.props

    replaced, _ = apply_ops(nxt, [{"op": "set_vcm_props", "clip_id": c.id,
                                   "props": {"only": 1}, "mode": "replace"}])
    assert replaced.find_clip(c.id)[1].vcm.props == {"only": 1}


def test_set_props_rejects_non_dict_mode_and_missing_vcm():
    p = _proj()
    nxt, c = _vcm_clip(p)
    with pytest.raises(DomainError) as exc:
        apply_ops(nxt, [{"op": "set_vcm_props", "clip_id": c.id, "props": "nope"}])
    assert exc.value.payload["code"] == "SCHEMA"
    with pytest.raises(DomainError) as exc:
        apply_ops(nxt, [{"op": "set_vcm_props", "clip_id": c.id,
                         "props": {}, "mode": "deep"}])
    assert exc.value.payload["code"] == "SCHEMA"

    plain, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                              "asset_id": "vid_a", "duration_frames": 60}])
    cid = plain.track("V1").clips[0].id
    for op in ({"op": "set_vcm_props", "clip_id": cid, "props": {}},
               {"op": "set_vcm_binding", "clip_id": cid, "port": "p"},
               {"op": "set_vcm_module", "clip_id": cid,
                "module_id": MID, "module_hash": MHASH}):
        with pytest.raises(DomainError) as exc:
            apply_ops(plain, [op])
        assert exc.value.payload["code"] == "SCHEMA"
        assert "vcm" in exc.value.payload["message"]


def test_set_binding_set_and_clear():
    p = _proj()
    nxt, c = _vcm_clip(p, bindings={"product_video": "asset_1"})
    assert c.vcm.bindings == {"product_video": "asset_1"}

    nxt2, _ = apply_ops(nxt, [{"op": "set_vcm_binding", "clip_id": c.id,
                               "port": "hero_image", "asset_id": "asset_2"}])
    assert nxt2.find_clip(c.id)[1].vcm.bindings == {
        "product_video": "asset_1", "hero_image": "asset_2"}

    nxt3, _ = apply_ops(nxt2, [{"op": "set_vcm_binding", "clip_id": c.id,
                                "port": "product_video", "asset_id": ""}])
    assert nxt3.find_clip(c.id)[1].vcm.bindings == {"hero_image": "asset_2"}

    with pytest.raises(DomainError) as exc:
        apply_ops(nxt, [{"op": "set_vcm_binding", "clip_id": c.id, "port": ""}])
    assert exc.value.payload["code"] == "SCHEMA"


def test_set_module_keeps_timing_props_bindings():
    p = _proj()
    nxt, c = _vcm_clip(p, at_frame=30, duration_frames=60, src_in=5,
                       props={"title": "A"}, bindings={"product_video": "asset_1"})
    nxt2, _ = apply_ops(nxt, [{"op": "set_vcm_module", "clip_id": c.id,
                               "module_id": "org.example.price-card",
                               "module_hash": "sha256:ffffeeeeddddcccc",
                               "entrypoint": "price_card"}])
    got = nxt2.find_clip(c.id)[1]
    assert got.vcm.module_id == "org.example.price-card"
    assert got.vcm.module_hash == "sha256:ffffeeeeddddcccc"
    assert got.vcm.entrypoint == "price_card"
    assert (got.start_frame, got.duration_frames, got.src_in, got.src_out) == (30, 60, 5, 65)
    assert got.vcm.props == {"title": "A"}
    assert got.vcm.bindings == {"product_video": "asset_1"}

    with pytest.raises(DomainError) as exc:
        apply_ops(nxt, [{"op": "set_vcm_module", "clip_id": c.id,
                         "module_id": "", "module_hash": MHASH}])
    assert exc.value.payload["code"] == "SCHEMA"


def test_split_preserves_vcm_and_advances_src_in():
    p = _proj()
    nxt, c = _vcm_clip(p, at_frame=10, duration_frames=100, src_in=20,
                       props={"title": "A"}, bindings={"product_video": "asset_1"})
    assert (c.start_frame, c.duration_frames, c.src_in, c.src_out) == (10, 100, 20, 120)

    split, impact = apply_ops(nxt, [{"op": "split_at", "clip_id": c.id, "at_frame": 40}])
    clips = {x.id: x for x in split.track("V1").clips}
    left, right = clips[c.id], next(x for x in split.track("V1").clips if x.id != c.id)
    assert (left.start_frame, left.duration_frames, left.src_in, left.src_out) == (10, 30, 20, 50)
    assert (right.start_frame, right.duration_frames) == (40, 70)
    assert right.src_in == 50 and right.src_out == 120
    for half in (left, right):
        assert half.vcm is not None
        assert half.vcm.module_id == MID and half.vcm.module_hash == MHASH
        assert half.vcm.props == {"title": "A"}
        assert half.vcm.bindings == {"product_video": "asset_1"}
        assert half.id in impact["touched"]


def test_trim_works_on_vcm_clip():
    p = _proj()
    nxt, c = _vcm_clip(p, duration_frames=120)
    trimmed, _ = apply_ops(nxt, [{"op": "trim", "clip_id": c.id,
                                  "start_frame": 10, "duration_frames": 50}])
    got = trimmed.find_clip(c.id)[1]
    assert (got.start_frame, got.duration_frames, got.src_in, got.src_out) == (10, 50, 10, 60)
    assert got.vcm is not None and got.vcm.module_id == MID

    with pytest.raises(DomainError):
        apply_ops(nxt, [{"op": "trim", "clip_id": c.id, "duration_frames": 0}])


def test_move_keeps_vcm():
    p = _proj()
    nxt, c = _vcm_clip(p, duration_frames=60)
    moved, _ = apply_ops(nxt, [{"op": "move_clip", "clip_id": c.id,
                                "to_frame": 300, "to_track_id": "V2"}])
    got = moved.find_clip(c.id)[1]
    assert got.start_frame == 300 and got.track_id == "V2"
    assert got.vcm is not None and got.vcm.module_hash == MHASH


def test_exactly_one_source_enforced_at_patch():
    """No model validator (text/audio clips have no source); the transaction
    invariant refuses a VCM clip that also carries an asset."""
    p = _proj()
    nxt, c = _vcm_clip(p)
    with pytest.raises(DomainError) as exc:
        apply_ops(nxt, [{"op": "replace_clip", "clip_id": c.id, "asset_id": "vid_a"}])
    assert exc.value.payload["code"] == "SCHEMA"
    assert "exactly one source" in exc.value.payload["message"]


def test_typed_ops_parse_in_union():
    from pydantic import TypeAdapter

    from vidcraft.domain.operations import AddVcmClip, Op, SetVcmProps

    ops = TypeAdapter(list[Op]).validate_python([
        _op(props={"title": "A"}, snap_frames=3),
        {"op": "set_vcm_props", "clip_id": "clip_1", "props": {"a": 1}},
        {"op": "set_vcm_binding", "clip_id": "clip_1", "port": "p", "asset_id": "a1"},
        {"op": "set_vcm_module", "clip_id": "clip_1",
         "module_id": "org.x.y", "module_hash": "sha256:abc"},
    ])
    assert isinstance(ops[0], AddVcmClip) and ops[0].entrypoint == "scene"
    assert isinstance(ops[1], SetVcmProps) and ops[1].mode == "merge"
    # typed ops run through the same dispatcher
    nxt, _ = apply_ops(_proj(), ops[:1])
    assert nxt.track("V1").clips[0].vcm.props == {"title": "A"}


def test_preflight_scans_nested_projects_for_vcm():
    """A mounted sequence with a module clip must block too: the v1 compiler
    flattens nested clips, so silence would drop it."""
    from vidcraft.render import qa as QA

    nested = Project(project_id="nested_prj", tracks=[Track(id="V1", type="video")])
    nested, c = _vcm_clip(nested)
    parent = _proj()
    rep = QA.preflight(parent, {}, seq={"projects": {"nested_prj": nested}})
    blocks = [b for b in rep["blocks"] if b.startswith("VCM_NESTED_UNSUPPORTED")]
    assert len(blocks) == 1
    assert "nested_prj" in blocks[0] and c.id in blocks[0]
    assert "nested:nested_prj/" + c.id in blocks[0]

    plain_nested, _ = apply_ops(
        Project(project_id="plain_prj", tracks=[Track(id="V1", type="video")]),
        [{"op": "insert_clip", "track_id": "V1", "asset_id": "vid_a",
          "duration_frames": 30}],
    )
    rep2 = QA.preflight(parent, {}, seq={"projects": {"plain_prj": plain_nested}})
    assert not [b for b in rep2["blocks"]
                if b.startswith("VCM_NESTED_UNSUPPORTED")]


def test_preflight_blocks_vcm_until_compiler_lands(monkeypatch):
    from vidcraft.domain.models import Clip
    from vidcraft.render import qa as QA

    class _Trust:
        def __init__(self, trusted: bool) -> None:
            self.trusted = trusted

        def is_trusted(self, _sha256: str) -> bool:
            return self.trusted

    p = _proj()
    nxt, c = _vcm_clip(p)

    # Unapproved package hash: the trust gate blocks before any browser work.
    rep = QA.preflight(nxt, {}, trust_store=_Trust(False))
    assert rep["ok"] is False
    vcm_blocks = [b for b in rep["blocks"] if b.startswith("VCM_UNTRUSTED")]
    assert len(vcm_blocks) == 1
    assert c.id in vcm_blocks[0]
    assert MID in vcm_blocks[0]

    # Trusted + configured browser: the hybrid path will pre-render it, so
    # preflight no longer blocks on the old "not implemented" placeholder.
    monkeypatch.setattr(QA, "probe_render", lambda: {
        "configured": True, "reason": "test browser"})
    ok = QA.preflight(nxt, {}, trust_store=_Trust(True))
    assert not [b for b in ok["blocks"] if b.startswith("VCM_")]
    assert not [b for b in ok["blocks"] if b.startswith("NEEDS_EXTRA")]

    # Trusted but no managed browser: honest NEEDS_EXTRA, never a black frame.
    monkeypatch.setattr(QA, "probe_render", lambda: {
        "configured": False, "reason": "chromium missing"})
    missing = QA.preflight(nxt, {}, trust_store=_Trust(True))
    assert any(b.startswith("NEEDS_EXTRA") and "chromium missing" in b
               for b in missing["blocks"])

    # a disabled module clip does not ship picture, so it does not block
    disabled = _proj()
    disabled.track("V1").clips.append(Clip(
        id="c_off", asset_id="", track_id="V1", enabled=False,
        start_frame=0, duration_frames=30,
    ))
    assert not [b for b in QA.preflight(
        disabled, {}, trust_store=_Trust(False))["blocks"]
        if b.startswith("VCM_")]

    # projects without vcm never see this diagnostic
    plain, _ = apply_ops(_proj(), [{"op": "insert_clip", "track_id": "V1",
                                   "asset_id": "vid_a", "duration_frames": 30}])
    rep2 = QA.preflight(plain, {"vid_a": "a.mp4"}, trust_store=_Trust(False))
    assert not [b for b in rep2["blocks"] if b.startswith("VCM_")]
