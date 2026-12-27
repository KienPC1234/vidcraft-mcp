"""Phase P10: advanced versioning, selective sync, variants, and portable handoff."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from vidcraft.app.assets import get_assets_manifest
from vidcraft.app.maintain import (
    delivery_report,
    import_package,
    missing_media_report,
    package_project,
    project_health,
    relink_project,
    validate_package,
    validate_project_portable,
)
from vidcraft.app.projects import create_project, open_project
from vidcraft.app.service import asset_paths, ingest_local
from vidcraft.app.variants import (
    create_snapshot,
    create_variant,
    diff_variants,
    get_variant,
    list_snapshots,
    list_variants,
    merge_variants,
    restore_snapshot,
    revert_variant,
    selective_sync,
    timeline_diff,
    variant_patch,
    visual_frame_diff,
)
from vidcraft.domain.errors import DomainError
from vidcraft.render import ffmpeg_backend, qa
from vidcraft.settings import Settings
from vidcraft.storage.store import (
    list_revisions,
    load_project,
    read_manifest,
    save_revision,
)
from vidcraft.timeline.transaction import apply_ops

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.fixtures.creator_fixtures import generate_creator_fixture_pack  # noqa: E402


def _save_ops(s: Settings, project_id: str, ops: list[dict]) -> int:
    loaded = load_project(s, project_id)
    nxt, _ = apply_ops(loaded, ops)
    nxt.revision = loaded.revision + 1
    save_revision(s, nxt)
    return nxt.revision


def _text_clips(project) -> list[dict]:
    return [clip.model_dump(mode="json") for track in project.tracks
            if track.type == "text" for clip in track.clips]


def _audio_tracks(project) -> list[dict]:
    return [track.model_dump(mode="json") for track in project.tracks
            if track.type == "audio"]


def _make_caption_project(tmp_path: Path) -> tuple[Settings, object, dict]:
    s = Settings(data_dir=tmp_path / "ws", allowed_roots=(tmp_path.resolve(),))
    pack = generate_creator_fixture_pack(s, tmp_path / "fixtures")
    project = create_project(s, "P10 Variants", profile="youtube_landscape", media_mode="copy")
    vid = ingest_local(s, project.project_id, pack.clip_a)
    aud = ingest_local(s, project.project_id, pack.audio_tone)
    rev = _save_ops(s, project.project_id, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": vid["asset_id"], "duration_frames": 30},
        {"op": "insert_clip", "track_id": "A1", "asset_id": aud["asset_id"], "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "text": "Base caption",
         "start_frame": 0, "duration_frames": 20, "style_id": "caption.punchy_vi",
         "lang": "vi"},
    ])
    return s, project, {"pack": pack, "revision": rev, "video": vid, "audio": aud}


def test_p10_timeline_diff_is_deterministic_and_structured(tmp_path: Path) -> None:
    s, project, ctx = _make_caption_project(tmp_path)
    pid = project.project_id
    before = load_project(s, pid)
    variant = create_variant(s, pid, "A", base_revision=ctx["revision"])
    old_text = _text_clips(get_variant(s, pid, "A"))[0]["id"]
    patched = variant_patch(
        s, pid, "A",
        [
            {"op": "remove_clip", "clip_id": old_text},
            {"op": "add_text", "track_id": "T1", "text": "Variant A caption",
             "start_frame": 0, "duration_frames": 25, "lang": "vi"},
        ],
        base_revision=variant["revision"],
    )
    assert patched["applied"] is True
    assert patched["dry_run"] is False
    assert patched["diff"]["summary"]["clips_added"] == 1
    assert patched["diff"]["summary"]["clips_removed"] == 1
    after = get_variant(s, pid, "A")

    diff1 = timeline_diff(before, after)
    diff2 = timeline_diff(before, after)
    assert json.dumps(diff1, sort_keys=True) == json.dumps(diff2, sort_keys=True)
    assert diff1["summary"]["has_changes"] is True
    assert "clips" in diff1["summary"]["changed_sections"]
    added = diff1["clips"]["added"]
    assert len(added) == 1 and added[0]["text"] == "Variant A caption"
    assert added[0]["track_id"] == "T1"
    assert len(diff1["clips"]["removed"]) == 1
    assert diff1["base_fingerprint"] != diff1["target_fingerprint"]
    # Same timeline (only revision differs) is not reported as a change.
    moved_rev = after.model_copy(deep=True)
    moved_rev.revision = 99
    assert timeline_diff(after, moved_rev)["summary"]["has_changes"] is False
    # Variant diff helper mirrors the structured diff.
    vdiff = diff_variants(s, pid, "main", "A")
    assert vdiff["source"] == "main" and vdiff["target"] == "A"
    assert vdiff["summary"]["clips_added"] == 1


def test_p10_variants_are_independent_and_captions_sync_preserves_audio(tmp_path: Path) -> None:
    s, project, ctx = _make_caption_project(tmp_path)
    pid = project.project_id
    rev = ctx["revision"]
    manifest_before = read_manifest(s, pid)
    assert "variants" not in manifest_before and "snapshots" not in manifest_before

    a = create_variant(s, pid, "A", base_revision=rev)
    b = create_variant(s, pid, "B", base_revision=rev)
    assert a["revision"] == 1 and b["revision"] == 1
    assert [v["name"] for v in list_variants(s, pid)] == ["A", "B"]
    manifest_after = read_manifest(s, pid)
    assert manifest_after["name"] == manifest_before["name"]
    assert manifest_after["profile_id"] == manifest_before["profile_id"]
    assert set(manifest_after["variants"]) == {"A", "B"}

    # Edit captions on A only.
    old_text = _text_clips(get_variant(s, pid, "A"))[0]["id"]
    variant_patch(
        s, pid, "A",
        [
            {"op": "remove_clip", "clip_id": old_text},
            {"op": "add_text", "track_id": "T1", "text": "Variant A synced caption",
             "start_frame": 0, "duration_frames": 24, "style_id": "caption.punchy_vi",
             "lang": "vi"},
        ],
        base_revision=1,
    )
    assert _text_clips(get_variant(s, pid, "B"))[0]["text"] == "Base caption"
    assert _text_clips(load_project(s, pid))[0]["text"] == "Base caption"

    # Captions-only sync A -> B; audio track must be identical before/after.
    b_before = get_variant(s, pid, "B")
    audio_before = _audio_tracks(b_before)
    dry = selective_sync(s, pid, "A", "B", scope="captions", dry_run=True)
    assert dry["status"] == "dry_run" and dry["changed"] is True
    assert get_variant(s, pid, "B").revision == 1
    report = selective_sync(s, pid, "A", "B", scope="captions", base_revision=1)
    assert report["status"] == "applied"
    assert report["audio_tracks_untouched"] is True
    assert report["target_revision"] == 2
    b_after = get_variant(s, pid, "B")
    assert _text_clips(b_after)[0]["text"] == "Variant A synced caption"
    assert _audio_tracks(b_after) == audio_before
    assert b_after.revision == 2
    # Source variant and main timeline remain untouched.
    assert get_variant(s, pid, "A").revision == 2
    assert _text_clips(load_project(s, pid))[0]["text"] == "Base caption"
    assert "A" in [v["name"] for v in list_variants(s, pid)]

    # A second caption edit on B conflicts with further A changes -> refused.
    b_text = _text_clips(b_after)[0]["id"]
    variant_patch(
        s, pid, "B",
        [
            {"op": "remove_clip", "clip_id": b_text},
            {"op": "add_text", "track_id": "T1", "text": "B local caption",
             "start_frame": 0, "duration_frames": 24, "lang": "vi"},
        ],
        base_revision=2,
    )
    a_text = _text_clips(get_variant(s, pid, "A"))[0]["id"]
    variant_patch(
        s, pid, "A",
        [
            {"op": "remove_clip", "clip_id": a_text},
            {"op": "add_text", "track_id": "T1", "text": "A second caption",
             "start_frame": 0, "duration_frames": 24, "lang": "vi"},
        ],
        base_revision=2,
    )
    with pytest.raises(DomainError) as exc_info:
        selective_sync(s, pid, "A", "B", scope="captions")
    assert exc_info.value.payload["code"] == "CONFLICT"
    assert _text_clips(get_variant(s, pid, "B"))[0]["text"] == "B local caption"

    # Whole-timeline merge also refuses when target diverged.
    c = create_variant(s, pid, "C", base_revision=rev)
    assert c["revision"] == 1
    # C is clean at base, so fast-forward merge of A is allowed.
    merged = merge_variants(s, pid, "A", "C")
    assert merged["status"] == "applied"
    assert _text_clips(get_variant(s, pid, "C"))[0]["text"] == "A second caption"
    with pytest.raises(DomainError) as merge_exc:
        merge_variants(s, pid, "A", "B")
    assert merge_exc.value.payload["code"] == "CONFLICT"


def test_p10_named_snapshots_revert_and_restore_keep_assets(tmp_path: Path) -> None:
    s, project, ctx = _make_caption_project(tmp_path)
    pid = project.project_id
    rev = ctx["revision"]
    assets_before = get_assets_manifest(s, pid)
    revisions_before = list_revisions(s, pid)

    snap = create_snapshot(s, pid, "before_edit", label="baseline", base_revision=rev)
    assert snap["created"] is True and snap["source"] == "main"
    # Same name + same content is idempotent; different content conflicts.
    again = create_snapshot(s, pid, "before_edit", label="baseline")
    assert again["created"] is False
    rev3 = _save_ops(s, pid, [
        {"op": "add_text", "track_id": "T1", "text": "Main edit",
         "start_frame": 25, "duration_frames": 10, "lang": "en"},
    ])
    assert rev3 == 3
    with pytest.raises(DomainError) as dup:
        create_snapshot(s, pid, "before_edit", label="different")
    assert dup.value.payload["code"] == "CONFLICT"

    restored = restore_snapshot(s, pid, "before_edit", base_revision=rev3)
    assert restored["new_revision"] == 4
    assert restored["assets_untouched"] is True
    assert len(_text_clips(load_project(s, pid))) == 1
    assert _text_clips(load_project(s, pid))[0]["text"] == "Base caption"
    assert get_assets_manifest(s, pid) == assets_before
    assert set(revisions_before).issubset(set(list_revisions(s, pid)))

    # Variant named snapshot + revert to revision 1 + restore snapshot.
    create_variant(s, pid, "A", base_revision=4)
    old_text = _text_clips(get_variant(s, pid, "A"))[0]["id"]
    variant_patch(
        s, pid, "A",
        [
            {"op": "remove_clip", "clip_id": old_text},
            {"op": "add_text", "track_id": "T1", "text": "Variant snapshot text",
             "start_frame": 0, "duration_frames": 20, "lang": "vi"},
        ],
        base_revision=1,
    )
    vsnap = create_snapshot(s, pid, "a_text_edit", variant="A", label="A v2")
    assert vsnap["source"] == "variant:A"
    assert [row["name"] for row in list_snapshots(s, pid)] == ["a_text_edit", "before_edit"]
    variant_patch(
        s, pid, "A",
        [{"op": "add_marker", "frame": 5, "label": "temp"}],
        base_revision=2,
    )
    reverted = revert_variant(s, pid, "A", 1, base_revision=3)
    assert reverted["new_revision"] == 4
    assert _text_clips(get_variant(s, pid, "A"))[0]["text"] == "Base caption"
    restored_a = restore_snapshot(s, pid, "a_text_edit", target_variant="A", base_revision=4)
    assert restored_a["new_revision"] == 5
    assert _text_clips(get_variant(s, pid, "A"))[0]["text"] == "Variant snapshot text"
    assert get_assets_manifest(s, pid) == assets_before


def test_p10_visual_frame_diff_is_deterministic(tmp_path: Path) -> None:
    a = tmp_path / "frame_a.png"
    b = tmp_path / "frame_b.png"
    c = tmp_path / "frame_c.png"
    img = Image.new("RGB", (64, 48), (10, 20, 30))
    img.save(a)
    img.save(b)
    draw = ImageDraw.Draw(img)
    draw.rectangle([8, 10, 23, 25], fill=(200, 100, 50))
    img.save(c)
    same = visual_frame_diff(a, b)
    assert same["identical"] is True
    assert same["changed_pixels"] == 0
    assert same["bbox"] is None
    assert same["fingerprint_a"] == same["fingerprint_b"]
    changed = visual_frame_diff(a, c)
    assert changed["identical"] is False
    assert changed["bbox"] == [8, 10, 24, 26]
    assert changed["changed_pixels"] == 16 * 16
    assert changed["max_abs_diff"] == 190
    assert changed == visual_frame_diff(a, c)
    d = tmp_path / "frame_d.png"
    Image.new("RGB", (32, 32), (0, 0, 0)).save(d)
    with pytest.raises(DomainError) as exc_info:
        visual_frame_diff(a, d)
    assert exc_info.value.payload["code"] == "SCHEMA"


def test_p10_delivery_profiles_and_structured_reports(tmp_path: Path) -> None:
    s, project, ctx = _make_caption_project(tmp_path)
    pid = project.project_id
    # Delivery profiles seeded new projects.
    for profile in ("tiktok_vertical", "youtube_shorts", "instagram_reels"):
        made = create_project(s, f"Profile {profile}", profile=profile)
        assert made.canvas.width == 1080 and made.canvas.height == 1920
    report = delivery_report(s, pid, "tiktok_vertical")
    assert report["profile"] == "tiktok_vertical"
    assert report["platform"] == "tiktok"
    assert report["safe_zone"] == {"top": 132, "bottom": 520, "left": 60, "right": 120}
    assert set(report["platform_profiles"]) >= {
        "tiktok_vertical", "youtube_shorts", "instagram_reels"}
    assert report["safe_zone"]["bottom"] > 400
    health = project_health(s, pid)
    assert health["status"] == "ok"
    assert health["missing_media"] == []
    assert health["delivery"]["export_ready"] is True
    assert health["portable_validation"]["valid"] is True
    missing = missing_media_report(s, pid)
    assert missing["status"] == "ok" and missing["count"] == 0


def test_p10_legacy_project_fixture_loads_unchanged(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    pid = "legacy_project"
    project_dir = ws / pid
    (project_dir / ".vidcraft").mkdir(parents=True)
    legacy_manifest = {
        "schema_version": 2,
        "project_id": pid,
        "name": "Legacy Wave 1-13",
        "profile_id": "square_social",
        "custom_legacy_key": {"kept": True},
    }
    manifest_file = project_dir / ".vidcraft" / "project.json"
    manifest_file.write_text(json.dumps(legacy_manifest, indent=2), encoding="utf-8")
    timeline = {
        "schema_version": "3.0",
        "project_id": pid,
        "revision": 2,
        "profile_id": "square_social",
        "tracks": [{
            "id": "T1", "type": "text",
            "clips": [{
                "id": "txt_legacy", "asset_id": "", "track_id": "T1",
                "start_frame": 0, "duration_frames": 30, "text": "Legacy caption",
            }],
        }],
    }
    (project_dir / ".vidcraft" / "timeline.json").write_text(
        json.dumps(timeline, indent=2), encoding="utf-8")
    s = Settings(data_dir=ws, allowed_roots=(tmp_path.resolve(),))
    opened = open_project(s, pid)
    assert opened["name"] == "Legacy Wave 1-13"
    assert opened["revision"] == 2
    loaded = load_project(s, pid)
    assert loaded.schema_version == "3.1"
    assert _text_clips(loaded)[0]["text"] == "Legacy caption"
    assert read_manifest(s, pid) == legacy_manifest

    # Additive variant metadata preserves the legacy manifest keys and timeline.
    create_variant(s, pid, "legacy_variant", base_revision=2)
    updated = read_manifest(s, pid)
    assert updated["custom_legacy_key"] == {"kept": True}
    assert updated["name"] == "Legacy Wave 1-13"
    assert "legacy_variant" in updated["variants"]
    assert _text_clips(load_project(s, pid))[0]["text"] == "Legacy caption"

    # v1 root-level timeline.json remains readable through load_project fallback.
    v1_pid = "legacy_v1_project"
    v1_dir = ws / v1_pid
    v1_dir.mkdir(parents=True)
    v1_timeline = dict(timeline, project_id=v1_pid)
    (v1_dir / "timeline.json").write_text(json.dumps(v1_timeline), encoding="utf-8")
    loaded_v1 = load_project(s, v1_pid)
    assert loaded_v1.project_id == v1_pid
    assert loaded_v1.revision == 2


def test_p10_package_extract_validate_relink_export_e2e(tmp_path: Path) -> None:
    ws1 = tmp_path / "ws one"
    external = tmp_path / "external footage" / "clip_a.mp4"
    external.parent.mkdir(parents=True)
    s1 = Settings(data_dir=ws1, allowed_roots=(tmp_path.resolve(),))
    pack = generate_creator_fixture_pack(s1, tmp_path / "fixtures")
    external.write_bytes(pack.clip_a.read_bytes())
    project = create_project(s1, "P10 Handoff", profile="tiktok_vertical", media_mode="link")
    pid = project.project_id
    linked = ingest_local(s1, pid, external, mode="link")
    rev = _save_ops(s1, pid, [
        {"op": "insert_clip", "track_id": "V1", "asset_id": linked["asset_id"],
         "duration_frames": 30},
        {"op": "add_text", "track_id": "T1", "text": "Handoff caption",
         "start_frame": 0, "duration_frames": 24, "lang": "vi"},
    ])
    # Variants and snapshots travel inside the portable ZIP.
    create_variant(s1, pid, "Shorts", base_revision=rev)
    create_snapshot(s1, pid, "handoff_base", variant="Shorts")
    zpath = tmp_path / "handoff.zip"
    packaged = package_project(s1, pid, str(zpath), base_revision=rev)
    assert Path(packaged["package"]).is_file()
    assert packaged["revision"] == rev
    assert linked["asset_id"] in packaged["linked_asset_ids"]
    assert packaged["portable_validation"]["valid"] is True
    assert packaged["package_validation"]["valid"] is True
    validation = validate_package(zpath)
    assert validation["valid"] is True
    assert validation["layout"] == "project"
    assert validation["root_project_id"] == pid
    assert validation["project_ids"] == [pid]

    # Move external footage; fresh workspace must detect missing media then relink.
    real_bytes = external.read_bytes()
    external.unlink()
    moved_dir = tmp_path / "moved footage"
    moved_dir.mkdir()
    moved_file = moved_dir / "clip_a.mp4"
    moved_file.write_bytes(real_bytes)

    ws2 = tmp_path / "Fresh Workspace 2026"
    s2 = Settings(data_dir=ws2, allowed_roots=(tmp_path.resolve(),))
    imported = import_package(s2, zpath, project_id=pid)
    assert imported["imported"] is True
    assert imported["project_ids"] == [pid]
    opened = open_project(s2, pid)
    assert linked["asset_id"] in opened["missing"]
    assert [v["name"] for v in list_variants(s2, pid)] == ["Shorts"]
    assert [s["name"] for s in list_snapshots(s2, pid)] == ["handoff_base"]
    assert get_variant(s2, pid, "Shorts").revision == 1
    portable_before = validate_project_portable(s2, pid)
    assert portable_before["valid"] is True
    assert portable_before["status"] == "warnings"
    missing = missing_media_report(s2, pid)
    assert missing["count"] == 1
    assert missing["missing"][0]["asset_id"] == linked["asset_id"]
    assert missing["missing"][0]["media_mode"] == "link"
    assert missing["missing"][0]["relinkable"] is True

    relinked = relink_project(s2, pid, [str(moved_dir)])
    assert relinked["status"] == "relinked"
    assert relinked["relinked"] == [linked["asset_id"]]
    assert relinked["still_missing"] == []
    assert relinked["missing_media"] == []
    assert relinked["summary"]["relinked"] == 1
    assert missing_media_report(s2, pid)["count"] == 0

    current = load_project(s2, pid)
    pre = qa.preflight(current, {k: str(v) for k, v in asset_paths(s2, pid).items()},
                       get_assets_manifest(s2, pid), s2)
    assert not [item for item in pre["blocks"] if item.startswith("MISSING_ASSET")]
    export_path = ws2 / "export.mp4"
    ffmpeg_backend.render_project(
        s2, current, asset_paths(s2, pid), export_path, crf=30, preset="ultrafast")
    assert export_path.is_file() and export_path.stat().st_size > 1000
    probe = subprocess.run(
        [s2.ffprobe_bin, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height", "-of", "json", str(export_path)],
        capture_output=True, text=True, timeout=30, shell=False,
    )
    assert probe.returncode == 0, probe.stderr
    media_info = json.loads(probe.stdout)
    assert float(media_info["format"]["duration"]) > 0.5
    video_streams = [st for st in media_info["streams"] if st.get("codec_type") == "video"]
    assert video_streams and video_streams[0]["width"] == 1080
    assert video_streams[0]["height"] == 1920
