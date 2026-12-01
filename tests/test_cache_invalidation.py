"""Cache invalidation: content-addressed keys + manifest verify, no reuse.

No ffmpeg, no browser, no network. Projects are lowered with
``lower_project``; segments are keyed with ``planner.segment_key``;
payloads live in a ``CacheStore`` rooted at ``tmp_path``.

Guarantees proved here
----------------------
* Any node/param/timing/input edit re-keys exactly the segments whose
  transitive closure changed; unrelated segments keep their keys.
* A marker-only revision bump changes nothing (the fingerprint commits to
  graph content, not the optimistic-lock counter).
* ``verify_manifest`` / ``is_usable`` only trust ``CacheStore.get``
  -validated entries. Missing directories, key mismatches, unreadable
  metas and interrupted puts (temp dirs never published) all force a
  re-render — partial payloads are never presented as done.
* Different content must use a different key: publishing under an existing
  key is an idempotent same-bytes overwrite, never a merge.
"""
from __future__ import annotations

from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.render import planner
from vidcraft.render.cache import (
    build_segment_manifest,
    is_usable,
    verify_manifest,
)
from vidcraft.render.cache_keys import manifest_key, plan_fingerprint
from vidcraft.render.cache_store import CacheStore
from vidcraft.render.ir_v2 import validate_plan
from vidcraft.render.lowering import lower_project


def _project(tracks: list[Track], *, project_id: str = "prj_cache",
             revision: int = 3) -> Project:
    return Project(
        project_id=project_id,
        revision=revision,
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=640, height=360),
        tracks=tracks,
    )


def _clip(clip_id: str, track_id: str, *, start: int = 0, duration: int = 60,
          asset_id: str = "asset_raw", **kwargs) -> Clip:
    src_in = kwargs.pop("src_in", 0)
    src_out = kwargs.pop("src_out", src_in + duration)
    return Clip(id=clip_id, asset_id=asset_id, track_id=track_id,
                start_frame=start, duration_frames=duration,
                src_in=src_in, src_out=src_out, **kwargs)


def _two_scene_project() -> Project:
    return _project([
        Track(id="V1", type="video", clips=[
            _clip("v1", "V1", start=0, duration=120),
            _clip("v2", "V1", start=120, duration=120),
        ]),
    ])


def _plan(project: Project):
    plan, diagnostics = lower_project(project, asset_meta={})
    validate_plan(plan)
    assert not any(d["severity"] == "block" for d in diagnostics)
    return plan


def _fill(store: CacheStore, manifest: dict, *, tag: bytes = b"seg") -> None:
    for entry in manifest["segments"]:
        store.put(entry["key"], {f"{entry['id']}.mp4": tag + entry["id"].encode()})


# ---------------------------------------------------------------------------
# content addressing
# ---------------------------------------------------------------------------

def test_shared_chain_rekeys_conservatively() -> None:
    """One edit re-keys every segment sharing the concat/encode/mux chain.

    The segment closure (``planner._segment_subplan``) follows transitive
    producers, and the tail chain spans the whole plan — so an edit to any
    scene conservatively re-keys both segments here. Documented behavior:
    a false miss is allowed, a false hit is not.
    """
    plan = _plan(_two_scene_project())
    segments = planner.plan_segments(plan, chunk_frames=120)
    assert len(segments) == 2
    before = {s.id: planner.segment_key(plan, s) for s in segments}

    changed = _two_scene_project()
    changed.track("V1").clips[1].src_in = 10  # only the second scene moves
    after_plan = _plan(changed)
    after = {s.id: planner.segment_key(after_plan, s)
             for s in planner.plan_segments(after_plan, chunk_frames=120)}

    assert after["seg_0_120"] != before["seg_0_120"]
    assert after["seg_120_240"] != before["seg_120_240"]


def test_disjoint_subgraphs_rekey_independently() -> None:
    """Segments with disjoint closures do NOT invalidate each other."""
    from vidcraft.render.ir_v2 import IRNodeV2, RenderPlanV2

    def _chain(prefix: str, asset: str) -> RenderPlanV2:
        return RenderPlanV2(
            project_revision=3, width=640, height=360,
            timebase=Timebase(fps_num=30, fps_den=1),
            nodes=[
                IRNodeV2(id=f"{prefix}_src", kind="media_decode",
                         params={"asset_id": asset},
                         start_frame=0 if prefix == "a" else 120,
                         duration_frames=120),
                IRNodeV2(id=f"{prefix}_enc", kind="encode",
                         inputs={"frame": f"{prefix}_src"},
                         start_frame=0 if prefix == "a" else 120,
                         duration_frames=120),
            ],
            outputs=["a_enc", "b_enc"],
        )

    before_plan = _chain("a", "asset_a")
    before_plan.nodes.extend(_chain("b", "asset_b").nodes)
    validate_plan(before_plan)
    segments = planner.plan_segments(before_plan, chunk_frames=120)
    before = {s.id: planner.segment_key(before_plan, s) for s in segments}

    edited = _chain("a", "asset_a")
    edited.nodes.extend(_chain("b", "asset_CHANGED").nodes)
    validate_plan(edited)
    after = {s.id: planner.segment_key(edited, s)
             for s in planner.plan_segments(edited, chunk_frames=120)}

    assert after["seg_0_120"] == before["seg_0_120"]
    assert after["seg_120_240"] != before["seg_120_240"]


def test_param_timing_and_input_edits_all_rekey() -> None:
    baseline = plan_fingerprint(_plan(_two_scene_project()))

    timing = _two_scene_project()
    timing.track("V1").clips[0].duration_frames = 100
    assert plan_fingerprint(_plan(timing)) != baseline

    params = _two_scene_project()
    params.canvas.width = 1280  # delivery-relevant, never a block
    assert plan_fingerprint(_plan(params)) != baseline

    inputs = _two_scene_project()
    inputs.track("V1").clips[0].asset_id = "asset_other"
    assert plan_fingerprint(_plan(inputs)) != baseline


def test_revision_bump_and_diagnostics_do_not_rekey() -> None:
    project = _two_scene_project()
    plan = _plan(project)
    before = (plan_fingerprint(plan),
              build_segment_manifest(plan)["manifest_key"])

    project.revision = 999  # optimistic-lock counter, not a render input
    plan2 = _plan(project)
    assert plan_fingerprint(plan2) == before[0]
    assert build_segment_manifest(plan2)["manifest_key"] == before[1]

    noisy = plan.model_copy(deep=True)
    noisy.diagnostics = [{"code": "X", "message": "not an input"}]
    assert plan_fingerprint(noisy) == before[0]


def test_manifest_key_is_order_insensitive_but_entry_sensitive() -> None:
    entries = [{"id": "a", "key": "k1"}, {"id": "b", "key": "k2"}]
    assert manifest_key(entries) == manifest_key(list(reversed(entries)))
    assert manifest_key([{"id": "a", "key": "k1"}]) != manifest_key(entries)


def test_same_key_overwrite_is_idempotent_same_bytes(tmp_path) -> None:
    store = CacheStore(tmp_path / "cache")
    plan = _plan(_two_scene_project())
    manifest = build_segment_manifest(plan)
    key = manifest["segments"][0]["key"]
    store.put(key, {"seg.mp4": b"bytes-v1"})
    assert store.get(key) is not None
    # Same address, same bytes: idempotent republish, still valid.
    store.put(key, {"seg.mp4": b"bytes-v1"})
    assert store.get(key) is not None
    # Different content MUST use a different key (never a merge into one).
    other = manifest_key([{"id": "seg_0_120", "payload": "bytes-v2"}])
    assert other != key


# ---------------------------------------------------------------------------
# manifest verify: complete / missing / invalid / interrupted
# ---------------------------------------------------------------------------

def test_full_manifest_verifies_complete_and_usable(tmp_path) -> None:
    store = CacheStore(tmp_path / "cache")
    manifest = build_segment_manifest(_plan(_two_scene_project()))
    _fill(store, manifest)
    report = verify_manifest(manifest, store)
    assert report["manifest_intact"] is True
    assert report["complete"] is True
    assert report["missing"] == [] and report["invalid"] == []
    assert is_usable(manifest, store) is True


def test_edited_plan_manifest_misses_changed_segments(tmp_path) -> None:
    store = CacheStore(tmp_path / "cache")
    old_manifest = build_segment_manifest(_plan(_two_scene_project()))
    _fill(store, old_manifest)

    changed = _two_scene_project()
    changed.track("V1").clips[1].src_in = 10
    new_manifest = build_segment_manifest(_plan(changed))
    assert new_manifest["manifest_key"] != old_manifest["manifest_key"]

    report = verify_manifest(new_manifest, store)
    assert report["complete"] is False
    assert is_usable(new_manifest, store) is False
    # Conservative closure: the shared concat/encode/mux chain means both
    # segments re-key on any scene edit (a false miss, never a false hit).
    assert sorted(report["missing"]) == ["seg_0_120", "seg_120_240"]
    assert report["cached"] == []
    assert report["reusable_nodes"] == 0


def test_interrupted_put_is_never_reused(tmp_path) -> None:
    store = CacheStore(tmp_path / "cache")
    manifest = build_segment_manifest(_plan(_two_scene_project()))
    target = manifest["segments"][0]["key"]
    # Simulate a killed render: temp dir + partial bytes, never published.
    interrupted = store.root / ".tmp-interrupted"
    interrupted.mkdir(parents=True)
    (interrupted / "partial.mp4").write_bytes(b"half")
    _fill(store, {"segments": manifest["segments"][1:]})

    assert store.get(target) is None
    report = verify_manifest(manifest, store)
    assert report["complete"] is False
    assert report["missing"] == ["seg_0_120"]
    assert ".tmp-interrupted" not in str(store.stats())
    assert is_usable(manifest, store) is False


def test_key_mismatch_and_unreadable_meta_verify_as_invalid(tmp_path) -> None:
    import json

    store = CacheStore(tmp_path / "cache")
    manifest = build_segment_manifest(_plan(_two_scene_project()))
    _fill(store, manifest)

    victim = manifest["segments"][0]["key"]
    victim_dir = store.key_path(victim)
    meta_path = victim_dir / "meta.json"
    document = json.loads(meta_path.read_text(encoding="utf-8"))
    document["key"] = "0" * 64  # tampered meta: address no longer matches
    meta_path.write_text(json.dumps(document), encoding="utf-8")

    assert store.get(victim) is None
    report = verify_manifest(manifest, store)
    assert report["invalid"] == ["seg_0_120"]
    assert report["complete"] is False

    # Unreadable meta degrades to invalid too, never to a hit.
    victim2 = manifest["segments"][1]["key"]
    (store.key_path(victim2) / "meta.json").write_bytes(b"\xff\xfe{nope")
    assert store.get(victim2) is None
    report = verify_manifest(manifest, store)
    assert report["invalid"] == ["seg_0_120", "seg_120_240"]
    assert is_usable(manifest, store) is False


def test_tampered_manifest_entry_list_fails_intact(tmp_path) -> None:
    store = CacheStore(tmp_path / "cache")
    manifest = build_segment_manifest(_plan(_two_scene_project()))
    _fill(store, manifest)
    assert verify_manifest(manifest, store)["complete"] is True

    forged = dict(manifest)
    forged["segments"] = [dict(manifest["segments"][0])]
    assert verify_manifest(forged, store)["manifest_intact"] is False
    assert is_usable(forged, store) is False


def test_missing_cache_root_verifies_as_all_missing(tmp_path) -> None:
    store = CacheStore(tmp_path / "no-such-cache")
    manifest = build_segment_manifest(_plan(_two_scene_project()))
    report = verify_manifest(manifest, store)
    assert report["complete"] is False
    assert sorted(report["missing"]) == ["seg_0_120", "seg_120_240"]
    assert report["reusable_nodes"] == 0
