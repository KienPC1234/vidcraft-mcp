"""Project health sees broken/missing `.vcm` modules, not only offline assets."""
from __future__ import annotations

import json

import vidcraft.app.maintain as maintain
from vidcraft.app.maintain import project_health
from vidcraft.app.projects import create_project
from vidcraft.codevideo.build import build_module
from vidcraft.domain.errors import err
from vidcraft.domain.models import Clip, VcmRef
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision

MODULE_ID = "org.example.health"


def _manifest(module_id: str = MODULE_ID) -> dict:
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": module_id,
        "version": "1.0.0",
        "runtime": {"type": "browser-html", "entry": "src/index.html"},
        "canvas": {
            "width": 1280,
            "height": 720,
            "fps": {"num": 30, "den": 1},
            "duration_frames": 60,
        },
        "entrypoints": [{
            "id": "scene",
            "role": "overlay",
            "entry": "src/index.html",
            "output_ports": [{"name": "rgba", "type": "video_frame"}],
        }],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output"],
        "license": "Apache-2.0",
    }


def _write_source(root, module_id: str = MODULE_ID):
    (root / "src").mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(_manifest(module_id)), encoding="utf-8")
    (root / "src" / "index.html").write_text(
        "<!doctype html><div id=stage></div>", encoding="utf-8")
    return root


def _settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _build_valid(s: Settings, project_id: str, tmp_path) -> dict:
    # Source directory name decides the archive name: health.vcm under the
    # project's .vidcraft/modules directory.
    source = _write_source(tmp_path / "build" / "health")
    return build_module(s, source, project_id=project_id)


def _add_vcm_clip(s: Settings, project_id: str, *, module_id: str,
                  module_hash: str, enabled: bool = True) -> None:
    p = load_project(s, project_id)
    p.track("V1").clips = [Clip(
        id="clip_vcm", asset_id="", track_id="V1",
        start_frame=0, duration_frames=60, src_in=0, src_out=60,
        vcm=VcmRef(module_id=module_id, module_hash=module_hash,
                   entrypoint="scene"),
        enabled=enabled,
    )]
    p.revision += 1
    save_revision(s, p)


def _vcm_codes(health: dict) -> list[str]:
    return [issue["code"] for issue in health["issues"]
            if issue["code"].startswith("VCM_")]


def test_valid_module_reference_has_no_vcm_issue(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Health")
    built = _build_valid(s, p.project_id, tmp_path)
    _add_vcm_clip(s, p.project_id, module_id=MODULE_ID,
                  module_hash=built["sha256"])

    h = project_health(s, p.project_id)

    assert _vcm_codes(h) == []
    assert h["issue_count"] == 0
    assert h["codevideo"] == {
        "modules": 1,
        "valid_modules": 1,
        "invalid_modules": 0,
        "issues": [],
        "skipped_disabled_vcm_clips": 0,
    }


def test_missing_module_blocks_and_counts(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Health")
    _add_vcm_clip(s, p.project_id, module_id="org.example.missing",
                  module_hash="0" * 64)

    h = project_health(s, p.project_id)

    issue = next(issue for issue in h["issues"]
                 if issue["code"] == "VCM_MODULE_MISSING")
    assert issue["severity"] == "block"
    assert issue["module_id"] == "org.example.missing"
    assert issue["clip_id"] == "clip_vcm"
    assert h["issue_count"] == len(h["issues"]) >= 1
    assert h["codevideo"]["modules"] == 0


def test_hash_mismatch_reports_expected_and_available(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Health")
    built = _build_valid(s, p.project_id, tmp_path)
    wrong = "0" * 64
    _add_vcm_clip(s, p.project_id, module_id=MODULE_ID, module_hash=wrong)

    h = project_health(s, p.project_id)

    issue = next(issue for issue in h["issues"]
                 if issue["code"] == "VCM_HASH_MISMATCH")
    assert issue["expected"] == wrong
    assert issue["available"] == [built["sha256"]]
    assert issue["module_id"] == MODULE_ID
    assert h["issue_count"] >= 1


def test_invalid_module_reports_broken_error_without_crashing(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Health")
    bad = s.project_dir(p.project_id) / ".vidcraft" / "modules" / MODULE_ID
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("{not json", encoding="utf-8")
    _add_vcm_clip(s, p.project_id, module_id=MODULE_ID,
                  module_hash="deadbeef")

    h = project_health(s, p.project_id)

    issue = next(issue for issue in h["issues"]
                 if issue["code"] == "VCM_MODULE_INVALID")
    assert issue["severity"] == "block"
    assert issue["error"]["code"] == "VCM_SCHEMA_INVALID"
    assert issue["module_id"] == MODULE_ID
    assert h["codevideo"]["modules"] == 1
    assert h["codevideo"]["valid_modules"] == 0
    assert h["codevideo"]["invalid_modules"] == 1


def test_unrelated_broken_module_does_not_mask_a_missing_one(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Health")
    bad = s.project_dir(p.project_id) / ".vidcraft" / "modules" / "org.example.other"
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("{not json", encoding="utf-8")
    _add_vcm_clip(s, p.project_id, module_id="org.example.missing",
                  module_hash="0" * 64)

    h = project_health(s, p.project_id)

    issue = next(issue for issue in h["issues"]
                 if issue["code"].startswith("VCM_"))
    assert issue["code"] == "VCM_MODULE_MISSING"
    assert issue["module_id"] == "org.example.missing"


def test_disabled_vcm_clip_is_skipped_not_blocked(tmp_path):
    s = _settings(tmp_path)
    p = create_project(s, "Health")
    _add_vcm_clip(s, p.project_id, module_id="org.example.missing",
                  module_hash="0" * 64, enabled=False)

    h = project_health(s, p.project_id)

    assert _vcm_codes(h) == []
    assert h["issue_count"] == 0
    assert h["codevideo"]["issues"] == []
    assert h["codevideo"]["skipped_disabled_vcm_clips"] == 1


def test_module_listing_failure_is_a_warning(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    p = create_project(s, "Health")

    def boom(*_args, **_kwargs):
        raise err("POLICY", "module directory is not readable")

    monkeypatch.setattr(maintain, "list_codevideo_modules", boom)

    h = project_health(s, p.project_id)

    issue = next(issue for issue in h["issues"]
                 if issue["code"] == "VCM_HEALTH_UNAVAILABLE")
    assert issue["severity"] == "warn"
    assert issue["error"]["code"] == "POLICY"
    assert issue["error"]["message"] == "module directory is not readable"
    assert h["issue_count"] == 1
    assert h["codevideo"] == {
        "modules": 0,
        "valid_modules": 0,
        "invalid_modules": 0,
        "issues": [issue],
        "skipped_disabled_vcm_clips": 0,
    }
