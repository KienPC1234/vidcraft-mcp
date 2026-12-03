"""Wave 1 persistence/transaction repairs (A2/A3/A4/A6/A8a).

Regression tests — all synthetic fixtures, no network.
"""
from __future__ import annotations

import json
import threading

import pytest


def _settings(tmp_path, name="ws"):
    from vidcraft.settings import Settings

    return Settings(data_dir=tmp_path / name)


def _project_with_image(s, tmp_path, name="wave1"):
    """Project at r2 with one ingested image asset and no edit stacks."""
    from PIL import Image

    from vidcraft.app.projects import create_project
    from vidcraft.app.service import ingest_local
    from vidcraft.storage.store import load_project, save_revision
    from vidcraft.timeline.transaction import apply_ops

    p = create_project(s, name, "square_social")
    img = tmp_path / "pic.png"
    Image.new("RGB", (64, 64), (10, 200, 90)).save(img)
    aid = ingest_local(s, p.project_id, img)["asset_id"]
    p = load_project(s, p.project_id)
    nxt, _ = apply_ops(p, [{"op": "insert_clip", "track_id": "V1",
                            "asset_id": aid, "duration_frames": 30}])
    nxt.revision = p.revision + 1
    save_revision(s, nxt)
    return load_project(s, p.project_id), aid


class _Trust:
    def is_trusted(self, _h):
        return True


def _patch(s, pid, base, ops, request_id=""):
    from vidcraft.mcp.contracts import PatchIn
    from vidcraft.mcp.tools.timeline import timeline_patch_impl

    return timeline_patch_impl(s, _Trust(), PatchIn(
        project_id=pid, base_revision=base, ops=ops,
        request_id=request_id))


# A2: two-file commit is jointly atomic -------------------------------


def test_patch_failure_rolls_back_asset_manifest(tmp_path, monkeypatch):
    """Fault injection: save_revision raises AFTER apply_asset_edits wrote
    the live manifest -> timeline AND manifest must stay at pre-patch."""
    from vidcraft.app.service import get_assets_manifest
    from vidcraft.storage import store as _store
    from vidcraft.storage.store import load_project

    s = _settings(tmp_path)
    p, aid = _project_with_image(s, tmp_path)
    assert p.revision == 2
    assert get_assets_manifest(s, p.project_id)[aid].get("edit_stack", []) == []

    def _boom(_s, _proj):
        raise RuntimeError("injected commit failure")

    monkeypatch.setattr(_store, "save_revision", _boom)
    out = _patch(s, p.project_id, 2, [{
        "op": "image_adjust", "asset_id": aid,
        "operations": [{"op": "exposure", "params": {"ev": 1.0}}]}])
    assert out["ok"] is False

    back = load_project(s, p.project_id)
    assert back.revision == 2
    assert back.duration_frames() == p.duration_frames()
    assert get_assets_manifest(s, p.project_id)[aid].get("edit_stack", []) == []


# A4: locked patch+revert stay monotonic under threads -----------------


def test_threaded_patch_and_revert_no_gaps(tmp_path):
    """Concurrent patches + reverts (both hold project_lock) -> revision
    ids strictly increase with no gaps, overwrites, or torn snapshots."""
    from vidcraft.app.projects import create_project
    from vidcraft.mcp.contracts import HistoryIn
    from vidcraft.mcp.tools.timeline import timeline_history_impl
    from vidcraft.storage.store import list_revisions, load_project

    s = _settings(tmp_path)
    p = create_project(s, "race", "square_social")
    pid = p.project_id
    errors: list[str] = []

    def patch_worker(n):
        try:
            for i in range(3):
                for _ in range(25):
                    cur = load_project(s, pid).revision
                    out = _patch(s, pid, cur, [{
                        "op": "add_marker", "frame": n * 100 + i,
                        "label": f"w{n}m{i}"}])
                    if out["ok"] is True:
                        break
                    code = out.get("error", {}).get("code", "")
                    if code != "CONFLICT":
                        errors.append(f"patch: {out}")
                        return
                else:
                    errors.append("patch: too many conflicts")
                    return
        except Exception as e:  # noqa: BLE001
            errors.append(f"patch exc: {e!r}")

    def revert_worker():
        try:
            for _ in range(2):
                out = timeline_history_impl(
                    s, HistoryIn(project_id=pid, action="revert", revision=1))
                if out["ok"] is not True:
                    errors.append(f"revert: {out}")
                    return
        except Exception as e:  # noqa: BLE001
            errors.append(f"revert exc: {e!r}")

    threads = ([threading.Thread(target=patch_worker, args=(n,)) for n in range(4)]
               + [threading.Thread(target=revert_worker) for _ in range(2)])
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not any(t.is_alive() for t in threads), "thread hang"
    assert errors == [], errors[:3]

    revs = sorted(list_revisions(s, pid))
    assert revs == list(range(1, revs[-1] + 1)), revs  # no gaps/overwrites
    live = load_project(s, pid)
    assert live.revision == revs[-1]
    # every snapshot still decodes
    from vidcraft.domain.models import Project
    from vidcraft.storage.store import dot_dir

    for r in revs:
        Project.model_validate(json.loads(
            (dot_dir(s, pid) / f"timeline.v{r}.json").read_text(encoding="utf-8")))


# A6: durable idempotency across restarts; corruption is explicit ------


def test_restart_idempotency_replay_no_new_revision(tmp_path):
    """Journal entry survives a fresh Settings (restart): same id+ops ->
    idempotent_replay, no new revision."""
    from vidcraft.app.projects import create_project
    from vidcraft.storage.store import list_revisions, load_project

    s = _settings(tmp_path)
    p = create_project(s, "idem", "square_social")
    op = {"op": "insert_clip", "track_id": "V1",
          "asset_id": "vid_x", "duration_frames": 30}
    first = _patch(s, p.project_id, 1, [op], request_id="req-restart-1")
    assert first["ok"] is True, first
    assert first["data"]["new_revision"] == 2

    s2 = _settings(tmp_path)  # "restart": brand-new Settings, same dir
    replay = _patch(s2, p.project_id, 1, [op], request_id="req-restart-1")
    assert replay["ok"] is True, replay
    assert replay["data"].get("idempotent_replay") is True
    assert replay["data"]["new_revision"] == 2
    assert load_project(s2, p.project_id).revision == 2
    assert list_revisions(s2, p.project_id) == [1, 2]


def test_corrupt_journal_is_explicit_error_never_double_commit(tmp_path):
    """Garbage in the journal file -> explicit IDEMPOTENCY_CONFLICT (entry
    quarantined), and the ops are NOT committed."""
    from vidcraft.app.projects import create_project
    from vidcraft.storage import idempotency as _idem
    from vidcraft.storage.store import dot_dir, list_revisions, load_project

    s = _settings(tmp_path)
    p = create_project(s, "idemc", "square_social")
    op = {"op": "insert_clip", "track_id": "V1",
          "asset_id": "vid_x", "duration_frames": 30}
    rid = "req-corrupt-1"
    journal = dot_dir(s, p.project_id) / "idempotency" / f"{_idem._safe_request_id(rid)}.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("{not json", encoding="utf-8")

    out = _patch(s, p.project_id, 1, [op], request_id=rid)
    assert out["ok"] is False
    assert out["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert load_project(s, p.project_id).revision == 1
    assert list_revisions(s, p.project_id) == [1]
    # corrupt bytes preserved aside, canonical name gone (no silent reuse)
    quarantined = list(journal.parent.glob(journal.name + ".corrupt-*.json"))
    assert len(quarantined) == 1
    assert not journal.exists()


def test_record_failure_propagates_and_patch_warns(tmp_path, monkeypatch):
    """record() must not swallow IO failures; the patch path surfaces the
    failure as a warning while keeping the durable commit."""
    from vidcraft.app.projects import create_project
    from vidcraft.storage import idempotency as _idem
    from vidcraft.storage import store as _store
    from vidcraft.storage.store import load_project

    s = _settings(tmp_path)
    p = create_project(s, "idemw", "square_social")

    def _fail(_p, _o):
        raise OSError("disk full (injected)")

    _orig_write_json = _store.write_json
    monkeypatch.setattr(_store, "write_json", _fail)
    with pytest.raises(OSError):
        _idem.record(s, p.project_id, "req-x", "h", 1, {"new_revision": 2})
    monkeypatch.setattr(_store, "write_json", _orig_write_json)

    # patch level: commit stands, warning rides along (no silent swallow)
    monkeypatch.setattr(_idem, "record",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full (injected)")))
    out = _patch(s, p.project_id, 1, [{
        "op": "insert_clip", "track_id": "V1",
        "asset_id": "vid_x", "duration_frames": 30}], request_id="req-warn-1")
    assert out["ok"] is True, out
    assert any("idempotency journal not recorded" in w for w in out.get("warnings", []))
    assert load_project(s, p.project_id).revision == 2


# A8a: orphan snapshot ahead of live -----------------------------------


def test_orphan_snapshot_not_silently_clobbered(tmp_path):
    """timeline.vN exists ahead of live r(N-1) (crash orphan) -> next
    commit quarantines the orphan (bytes preserved) instead of
    overwriting it, and the new revision commits cleanly."""
    from vidcraft.app.projects import create_project
    from vidcraft.storage.store import dot_dir, list_revisions, load_project

    s = _settings(tmp_path)
    p = create_project(s, "orphan", "square_social")
    assert load_project(s, p.project_id).revision == 1
    dot = dot_dir(s, p.project_id)
    orphan = dot / "timeline.v2.json"
    orphan.write_text('{"forged": "orphan", "revision": 2}', encoding="utf-8")

    out = _patch(s, p.project_id, 1, [{
        "op": "insert_clip", "track_id": "V1",
        "asset_id": "vid_x", "duration_frames": 30}])
    assert out["ok"] is True, out
    assert out["data"]["new_revision"] == 2

    kept = list(dot.glob("timeline.v2.json.orphan-*.json"))
    assert len(kept) == 1
    assert json.loads(kept[0].read_text(encoding="utf-8")) == {"forged": "orphan", "revision": 2}
    live = load_project(s, p.project_id)
    assert live.revision == 2
    snap = json.loads((dot / "timeline.v2.json").read_text(encoding="utf-8"))
    assert snap["revision"] == 2 and "forged" not in snap
    assert list_revisions(s, p.project_id) == [1, 2]


def test_identical_snapshot_rewrite_is_not_orphan(tmp_path):
    """Re-saving the same revision (identical bytes, e.g. retry after a
    crash between snapshot and live publish) proceeds without quarantine."""
    from vidcraft.storage.store import dot_dir, load_project, save_revision

    s = _settings(tmp_path, name="ws2")
    from vidcraft.app.projects import create_project

    p = create_project(s, "retry", "square_social")
    proj = load_project(s, p.project_id)
    save_revision(s, proj)
    save_revision(s, proj)  # identical retry
    assert list(dot_dir(s, p.project_id).glob("*.orphan-*.json")) == []


# A3: concurrent write_json never tears ---------------------------------


def test_concurrent_write_json_never_torn(tmp_path):
    """Many threads, one path: every observed state decodes and equals a
    fully-written payload (no fixed-tmp clobber, no torn JSON)."""
    import random

    from vidcraft.storage.store import write_json

    target = tmp_path / "shared.json"
    payloads = [{"writer": i, "pad": "x" * 500, "vals": list(range(i, i + 20))}
                for i in range(8)]
    seen_bad: list[str] = []
    writer_errors: list[str] = []
    stop = threading.Event()

    def writer(pl):
        try:
            for _ in range(25):
                write_json(target, pl)
        except Exception as e:  # noqa: BLE001 — surfaced below, never silent
            writer_errors.append(f"{pl['writer']}: {e!r}")

    def reader():
        rng = random.Random(7)
        while not stop.is_set():
            try:
                raw = target.read_bytes()
            except OSError:
                continue
            try:
                obj = json.loads(raw.decode("utf-8"))
            except Exception as e:  # noqa: BLE001 — torn file would land here
                seen_bad.append(f"{e!r}")
                return
            if obj not in payloads:
                seen_bad.append(f"mixed payload: {raw[:80]!r}")
                return
            rng.random()

    rs = [threading.Thread(target=reader) for _ in range(3)]
    ws = [threading.Thread(target=writer, args=(pl,)) for pl in payloads]
    for t in rs:
        t.start()
    for t in ws:
        t.start()
    for t in ws:
        t.join(timeout=120)
    stop.set()
    for t in rs:
        t.join(timeout=30)
    assert seen_bad == [], seen_bad[:3]
    # No writer may die silently in a thread: transient Windows sharing
    # violations must be absorbed by the bounded retry, real errors must
    # surface here instead of hiding in stderr.
    assert writer_errors == [], writer_errors[:3]
    assert json.loads(target.read_text(encoding="utf-8")) in payloads
