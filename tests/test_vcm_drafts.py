"""Local draft authoring, exact-hash publication, and real TSX preview."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from click.testing import CliRunner

from vidcraft.app.projects import create_project
from vidcraft.codevideo.drafts import Drafts
from vidcraft.codevideo.trust import TrustStore
from vidcraft.domain.errors import DomainError
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, save_revision


@pytest.fixture
def authoring(tmp_path, monkeypatch):
    from vidcraft import cli

    settings = Settings(data_dir=tmp_path / "workspace", allowed_roots=(tmp_path,))
    monkeypatch.setattr(cli, "SETTINGS", settings)
    trust = TrustStore(tmp_path / "trust.json")
    monkeypatch.setenv("VIDCRAFT_TRUST_FILE", str(trust.path))
    project = create_project(settings, "Draft tests", "square_social")
    source = tmp_path / "source"
    source.mkdir()
    (source / "manifest.json").write_text(json.dumps({
        "format": "vidcraft.composition", "format_version": "1.1.0-draft",
        "id": "org.vidcraft.test.draft", "version": "1.0.0", "license": "CC0-1.0",
        "runtime": {"type": "browser-html", "entry": "index.html"},
        "canvas": {"width": 128, "height": 128, "duration_frames": 24, "fps": {"num": 24, "den": 1}},
        "entrypoints": [{"id": "main", "role": "overlay", "entry": "index.html",
                         "output_ports": [{"name": "rgba", "type": "video_frame"}]}],
    }), encoding="utf-8")
    (source / "index.html").write_text("<body>Draft</body>", encoding="utf-8")
    return Drafts(settings, trust), project.project_id, source


def _require_error(code, fn, *args, **kwargs):
    with pytest.raises(DomainError) as exc:
        fn(*args, **kwargs)
    assert exc.value.payload["code"] == code
    return exc.value.payload


def test_cli_build_pending_approval_publish_and_reopen(authoring):
    from vidcraft.cli import main

    drafts, project, source = authoring
    runner = CliRunner()

    def invoke(action, *args, exit_code=0):
        result = runner.invoke(main, ["codevideo", "draft", action, project, *map(str, args)])
        assert result.exit_code == exit_code, result.output or repr(result.exception)
        return json.loads(result.output)

    start = invoke("create", source, "--base-revision", 1)["data"]
    session = start["session_id"]
    locked_revision = ("--base-draft-revision", 1)
    assert start["draft_revision"] == 1
    assert start["execution"] == "approved_build_only"
    built = invoke("build", session, *locked_revision)["data"]
    sha = built["builds"][start["revisions"][0]["tree_sha256"]]["sha256"]
    assert not drafts.trust.is_trusted(sha)
    assert invoke("publish", session, *locked_revision, exit_code=1)["error"]["code"] == "VCM_UNTRUSTED"

    pending = invoke("request-approval", session, *locked_revision)["data"]
    assert pending["status"] == "pending"
    assert pending["package"].startswith(".vidcraft/cache/")
    assert not drafts.trust.is_trusted(sha)
    drafts.trust.approve(sha)
    published = invoke("publish", session, *locked_revision)["data"]
    module = drafts.settings.project_dir(project) / ".vidcraft" / "modules" / published["name"]
    reopened = invoke("create", module, "--from-package")["data"]
    assert reopened["origin_sha256"] == sha
    assert reopened["revisions"] == start["revisions"]
    assert load_project(drafts.settings, project).revision == 1

    assert invoke("discard", session, *locked_revision, "--yes")["data"]["discarded"]
    assert module.is_file()
    assert invoke("status", session, exit_code=1)["error"]["code"] == "NOT_FOUND"


def test_optimistic_concurrency_and_project_conflicts(authoring):
    drafts, project, source = authoring
    session = drafts.create(project, source).session_id
    (source / "index.html").write_text("<body>Changed</body>", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = [executor.submit(drafts.update, project, session, 1, source) for _ in range(2)]
        winner, conflicts = [], []
        for job in jobs:
            try:
                winner.append(job.result().draft_revision)
            except DomainError as exc:
                conflicts.append(exc.payload["code"])
    assert winner == [2]
    assert conflicts == ["CONFLICT"]
    built = drafts.build(project, session, 2)
    sha = built.builds[built.revisions[-1].tree_sha256].sha256
    assert sha
    drafts.trust.approve(sha)
    timeline = load_project(drafts.settings, project)
    timeline.revision += 1
    save_revision(drafts.settings, timeline)
    _require_error("CONFLICT", drafts.publish, project, session, 2)
    assert not (drafts.settings.project_dir(project) / ".vidcraft" / "modules").exists()


def test_draft_path_restrictions_and_tampered_artifact(authoring, tmp_path):
    drafts, project, source = authoring
    session = drafts.create(project, source).session_id
    _require_error("SCHEMA", drafts.status, project, "../session")
    try:
        (source / "escape.js").symlink_to(tmp_path / "other.js")
    except OSError:
        pass
    else:
        _require_error("POLICY", drafts.update, project, session, 1, source)
        (source / "escape.js").unlink()

    built = drafts.build(project, session, 1)
    sha = built.builds[built.revisions[-1].tree_sha256].sha256
    assert sha
    result = drafts.request_approval(project, session, 1)
    artifact = drafts.settings.project_dir(project) / result["package"]
    _require_error("VCM_UNTRUSTED", drafts.create, project, artifact, from_package=True)
    drafts.trust.approve(sha)
    artifact.write_bytes(b"not the approved artifact")
    _require_error("CONFLICT", drafts.publish, project, session, 1)


def test_expired_draft_rejects_build_and_allows_discard(authoring, monkeypatch):
    from vidcraft.codevideo import drafts as implementation

    drafts, project, source = authoring
    monkeypatch.setattr(implementation, "DRAFT_LIFETIME", -timedelta(hours=1))
    session = drafts.create(project, source).session_id
    assert drafts.status(project, session).expires_at < datetime.now(timezone.utc)
    _require_error("CONFLICT", drafts.build, project, session, 1)
    assert drafts.discard(project, session, 1)["discarded"]


def test_invalid_manifest_and_module_identity_are_draft_diagnostics(authoring):
    drafts, project, source = authoring
    session = drafts.create(project, source).session_id
    manifest = source / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["runtime"]["type"] = "secret-marker"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    bad = drafts.update(project, session, 1, source)
    assert bad.draft_revision == 2
    assert bad.revisions[-1].diagnostics[0].source_file == "manifest.json"
    assert "secret-marker" not in bad.model_dump_json()
    assert not drafts.build(project, session, 2).builds
    data["runtime"]["type"] = "browser-html"
    data["id"] = "org.vidcraft.renamed"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    changed = drafts.update(project, session, 2, source)
    assert changed.revisions[-1].diagnostics[0].recovery == "restore_module_id"
    assert not drafts.build(project, session, 3).builds


def test_real_tsx_revisions_preview_and_revert(authoring, monkeypatch):
    from PIL import Image

    from vidcraft.codevideo import runtime
    from vidcraft.codevideo.worker import compiler
    from vidcraft.mcp import server

    if not runtime.probe_render()["configured"] or not runtime.probe_build()["configured"]:
        pytest.skip("needs managed Chromium and the pinned local JS toolchain")
    drafts, project, source = authoring
    monkeypatch.setattr(server, "SETTINGS", drafts.settings)
    monkeypatch.setattr(server, "TRUST_STORE", drafts.trust)
    (source / "index.html").write_text(
        '<!doctype html><script defer src="dist/app.js"></script>', encoding="utf-8")
    script = source / "app.tsx"

    def write(color):
        script.write_text(
            f'const color: string = "{color}";\n'
            'const React = { createElement(tag: string, _props: unknown, title: string) {\n'
            '    const node = document.createElement(tag); node.textContent = title; return node; } };\n'
            'document.body.append(<strong>Editable JSX title</strong>);\n'
            'const host = window as Window & { VidCraft?: { seek(frame: number): void } };\n'
            'host.VidCraft = { seek(frame) { document.body.style.background = color;\n'
            'document.body.dataset.frame = String(frame); } };\n',
            encoding="utf-8",
        )

    write("red")
    session = drafts.create(project, source).session_id
    project_dir = drafts.settings.project_dir(project)
    run_child = compiler._run_child

    def run_in_scratch(argv, *, cwd, source_file):
        assert cwd.name.startswith("vcm-src-")
        assert not cwd.is_relative_to(project_dir)
        run_child(argv, cwd=cwd, source_file=source_file)

    monkeypatch.setattr(compiler, "_run_child", run_in_scratch)

    def approved_frame(revision, want):
        built = drafts.build(project, session, revision)
        outcome = built.builds[built.revisions[-1].tree_sha256]
        assert outcome.status == "built", outcome.diagnostics
        pending = drafts.request_approval(project, session, revision)
        assert pending["status"] == "pending"
        path = project_dir / pending["package"]

        def preview():
            return server.codevideo(server.CodeVideoIn(
                action="preview", project_id=project, entrypoint="main", path=str(path), frame=4,
            ))

        assert preview()["error"]["code"] == "VCM_UNTRUSTED"
        drafts.trust.approve(pending["sha256"])
        result = preview()
        assert result["ok"], result
        with Image.open(result["data"]["path"]) as image:
            assert image.convert("RGB").getpixel((64, 64)) == want
        return outcome.sha256

    initial = approved_frame(1, (255, 0, 0))
    script.write_text('const x = <strong>Broken</em>;', encoding="utf-8")
    drafts.update(project, session, 1, source)
    failed = drafts.build(project, session, 2)
    diagnostic = failed.builds[failed.revisions[-1].tree_sha256].diagnostics[0]
    assert diagnostic.code == "JSX_MISMATCHED_TAG"
    assert (diagnostic.source_file, diagnostic.line) == ("app.tsx", 1)
    _require_error("CONFLICT", drafts.request_approval, project, session, 2)

    write("green")
    drafts.update(project, session, 2, source)
    selected = approved_frame(3, (0, 128, 0))
    write("blue")
    drafts.update(project, session, 3, source)
    approved_frame(4, (0, 0, 255))

    drafts.revert(project, session, 4, 3)
    assert drafts.publish(project, session, 5)["sha256"] == selected
    drafts.revert(project, session, 5, 1)
    assert drafts.publish(project, session, 6)["sha256"] == initial
    initial_path = project_dir / drafts.request_approval(project, session, 6)["package"]
    assert drafts.trust.revoke(initial)
    _require_error("VCM_UNTRUSTED", drafts.publish, project, session, 6)
    denied = server.codevideo(server.CodeVideoIn(
        action="preview", project_id=project, entrypoint="main", path=str(initial_path), frame=4,
    ))
    assert denied["error"]["code"] == "VCM_UNTRUSTED"


def test_controlled_source_refuses_tailwind_before_tool_runs(authoring, monkeypatch):
    from vidcraft.codevideo import build
    from vidcraft.codevideo.worker import toolchain

    drafts, project, source = authoring
    (source / "app.tsx").write_text("const n: number = 1;", encoding="utf-8")
    (source / "style.css").write_text("body { color: red; }", encoding="utf-8")
    monkeypatch.setattr(toolchain, "probe_toolchain", lambda: {})
    monkeypatch.setattr(build, "probe_build", lambda: pytest.fail("Build tools must not launch"))
    start = drafts.create(project, source)
    result = drafts.build(project, start.session_id, 1)
    diag = result.builds[result.revisions[-1].tree_sha256].diagnostics[0]
    assert diag.code == "UNSUPPORTED"
    assert diag.recovery == "use_plain_css_under_dist"


def test_draft_build_and_source_storage_bounds(authoring, monkeypatch):
    from vidcraft.codevideo import drafts as implementation

    drafts, project, source = authoring
    monkeypatch.setattr(implementation, "MAX_DRAFTS", 1)
    start = drafts.create(project, source)
    _require_error("POLICY", drafts.create, project, source)
    monkeypatch.setattr(implementation, "MAX_FILES", 2)
    extra = source / "extra.js"
    extra.write_text("const x = 1;", encoding="utf-8")
    _require_error("POLICY", drafts.update, project, start.session_id, 1, source)
    assert drafts.status(project, start.session_id).draft_revision == 1
    extra.unlink()

    folder = drafts.settings.project_dir(project) / ".vidcraft" / "cache" / "vcm-drafts" / start.session_id
    snapshot = folder / "sources" / start.revisions[0].tree_sha256 / "index.html"
    snapshot.write_text("unexpected replacement", encoding="utf-8")
    _require_error("CONFLICT", drafts.build, project, start.session_id, 1)
    assert not drafts.status(project, start.session_id).builds


def test_draft_controlled_builder_ignores_ambient_config_and_rejects_owned_config(authoring, monkeypatch):
    from vidcraft.codevideo import build
    from vidcraft.codevideo.worker import compiler, toolchain

    drafts, project, source = authoring
    assert "--tsconfig-raw={}" in compiler.esbuild_argv(
        "esbuild", source / "app.tsx", source / "compiled.js", ignore_tsconfig=True,
    )
    (source / "app.tsx").write_text("const n: number = 1;", encoding="utf-8")
    (source / "tsconfig.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(toolchain, "probe_toolchain", lambda: {})
    monkeypatch.setattr(build, "probe_build", lambda: pytest.fail("Build tools must not launch"))
    session = drafts.create(project, source)
    result = drafts.build(project, session.session_id, 1)
    assert result.builds[result.revisions[-1].tree_sha256].diagnostics[0].recovery == "remove_tsconfig_from_draft"
