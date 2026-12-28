"""Offline contract tests for change-aware CI routing and workflow safety."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/change_scope.py"
WORKFLOW = ROOT / ".github/workflows/ci.yml"


def _load_scope_module():
    spec = importlib.util.spec_from_file_location("change_scope_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _workflow() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(data: dict) -> dict:
    # PyYAML 1.1 parses the bare `on:` key as boolean True.
    return data.get("on") or data.get(True)


def test_docs_and_skills_only_paths_are_classified_lightweight() -> None:
    scope = _load_scope_module()
    for paths in (
        ["README.md"],
        ["docs/STATUS.md", "docs/architecture/README.md"],
        ["skills/vidcraft/SKILL.md", "skills/vidcraft/agents/openai.yaml"],
        ["CONTRIBUTING.md", "skills/vidcraft-asset-finder/references/guide.md"],
    ):
        result = scope.classify_paths(paths)
        assert result["docs_only"] is True, paths
        assert result["heavy"] is False, paths
        assert result["scope"] == "docs_only"
        assert result["changed_files"] == len(paths)


@pytest.mark.parametrize(
    "paths",
    [
        ["src/vidcraft/providers/service.py"],
        ["tests/test_wave9_providers.py"],
        [".github/workflows/ci.yml"],
        ["pyproject.toml"],
        ["uv.lock"],
        ["docs/STATUS.md", "src/vidcraft/mcp/server.py"],
        ["assets/logo.bin"],
        ["docs/diagram.png"],
        ["README.md", "integrations/remotion/worker.mjs"],
    ],
)
def test_code_dependency_workflow_and_unknown_paths_force_full_ci(paths) -> None:
    scope = _load_scope_module()
    result = scope.classify_paths(paths)
    assert result["heavy"] is True
    assert result["docs_only"] is False
    assert result["scope"] == "full"


def test_empty_diff_and_missing_or_failed_git_diff_fail_open() -> None:
    scope = _load_scope_module()
    assert scope.classify_paths([])["heavy"] is True
    assert scope.classify_git("", "abc")["heavy"] is True
    assert scope.classify_git("0" * 40, "abc")["heavy"] is True
    assert scope.classify_git("abc", "def", force_heavy=True)["heavy"] is True

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(scope, "_git_changed_files", lambda _b, _h: (_ for _ in ()).throw(RuntimeError("boom")))
        failed = scope.classify_git("abc", "def")
        assert failed["heavy"] is True
        assert failed["reason"].startswith("diff_error")
    finally:
        monkeypatch.undo()


def test_path_categories_are_distinct_and_renames_use_both_paths() -> None:
    scope = _load_scope_module()
    assert scope.classify_path("docs/STATUS.md") == "docs"
    assert scope.classify_path("skills/vidcraft/SKILL.md") == "skills"
    assert scope.classify_path("src/vidcraft/providers/nasa.py") == "providers"
    assert scope.classify_path(".github/workflows/ci.yml") == "workflow_or_dependency"
    assert scope.classify_path("tests/test_wave9_providers.py") == "provider_tests"
    # An added non-doc path after a rename means full verification.
    assert scope.classify_paths(["docs/new.md", "src/renamed.py"])["heavy"] is True


def test_workflow_triggers_avoid_duplicate_branch_push_and_path_filter_hiding() -> None:
    data = _workflow()
    triggers = _triggers(data)
    assert triggers["push"]["branches"] == ["master"]
    assert "pull_request" in triggers
    assert "workflow_dispatch" in triggers
    # Workflow-level path filters would skip required checks entirely; routing
    # must happen inside always-present jobs instead.
    assert "paths" not in triggers["push"]
    assert "paths-ignore" not in triggers["push"]
    assert "pull_request" in triggers
    assert not triggers["pull_request"]
    concurrency = data["concurrency"]
    # PR runs share a group and cancel stale pushes; non-PR runs get a unique
    # run id so master/manual runs never cancel or supersede each other.
    assert "github.event_name == 'pull_request'" in concurrency["group"]
    assert "github.run_id" in concurrency["group"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_required_jobs_always_report_and_heavy_work_is_guarded() -> None:
    data = _workflow()
    jobs = data["jobs"]
    for name in ("changes", "core", "integration", "ci-ok"):
        assert name in jobs
    assert jobs["core"]["needs"] == "changes"
    assert jobs["integration"]["needs"] == "changes"
    assert set(jobs["ci-ok"]["needs"]) == {"changes", "core", "integration"}
    assert jobs["ci-ok"]["if"] == "always()"
    assert jobs["ci-ok"]["steps"][0]["env"]["CORE_RESULT"] == "${{ needs.core.result }}"

    # Scope job must have full history to compute base/head diffs.
    scope_checkout = jobs["changes"]["steps"][0]
    assert scope_checkout["with"]["fetch-depth"] == 0
    scope_step = jobs["changes"]["steps"][1]
    assert "change_scope.py" in scope_step["run"]
    assert "FORCE_HEAVY" in scope_step["env"]

    core_steps = jobs["core"]["steps"]
    heavy_core = [s for s in core_steps if s.get("name") == "Core tests (code change)"]
    light_core = [s for s in core_steps if s.get("name") == "Documentation and skill checks (docs/skills-only change)"]
    assert heavy_core and "needs.changes.result != 'success'" in heavy_core[0]["if"]
    assert light_core and "needs.changes.result == 'success'" in light_core[0]["if"]
    assert "test_expansion_skills.py" in light_core[0]["run"]
    assert "test_p11_hardening.py" in light_core[0]["run"]
    assert '-k "documentation or rfc"' in light_core[0]["run"]

    integration_steps = jobs["integration"]["steps"]
    assert "needs.changes.result == 'success'" in integration_steps[0]["if"]
    heavy_steps = [s for s in integration_steps if "needs.changes.result != 'success'" in str(s.get("if", ""))]
    assert len(heavy_steps) >= 8
    combined_conditions = [str(s.get("if", "")) for s in heavy_steps]
    assert all(
        "needs.changes.result != 'success' || needs.changes.outputs.heavy == 'true'" in cond
        for cond in combined_conditions
    )
    # OS/shard-gated heavy steps must parenthesize the fail-open expression so
    # a classifier failure cannot run Linux-only steps on Windows or vice versa.
    os_conditions = [cond for cond in combined_conditions if "runner.os" in cond]
    assert os_conditions and all(
        "(needs.changes.result != 'success' || needs.changes.outputs.heavy == 'true')" in cond
        for cond in os_conditions
    )
    parity = [s for s in integration_steps if s.get("name") == "Core parity on integration Python (shard 0)"]
    assert parity and "tests/core" in parity[0]["run"] and "matrix.shard == 0" in parity[0]["if"]
    names = [s.get("name", s.get("uses", "")) for s in integration_steps]
    assert any("Run regression suite" in str(n) for n in names)
    assert any("Smoke installed wheel" in str(n) for n in names)
    assert any("test_shard.py" in str(s.get("run", "")) for s in integration_steps)
    # Expensive browser installs must be skipped on cache hits, with deps still installed on Linux.
    assert any("cache-hit != 'true'" in str(s.get("if", "")) and "install --with-deps chromium" in str(s.get("run", "")) for s in integration_steps)
    assert any("cache-hit == 'true'" in str(s.get("if", "")) and "install-deps chromium" in str(s.get("run", "")) for s in integration_steps)
    assert any(
        s.get("id") == "chromium-cache"
        and "actions/cache@" in str(s.get("uses", ""))
        and "hashFiles('uv.lock')" in str(s.get("with", {}).get("key", ""))
        for s in integration_steps
    )


def test_workflow_does_not_pass_secrets_to_pull_requests_or_enable_auto_merge() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "pull_request_target" not in text
    assert "secrets." not in text
    assert "--auto" not in text
    assert "auto-merge" not in text.lower()
    # Windows full integration remains available through manual dispatch.
    assert "workflow_dispatch" in text
    assert "windows-latest" in text


def test_classify_git_handles_real_rename_and_unavailable_diff(tmp_path, monkeypatch) -> None:
    import subprocess

    scope = _load_scope_module()

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True, timeout=20
        ).stdout

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    git("config", "user.email", "ci@example.test")
    git("config", "user.name", "CI Test")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/old.md").write_text("# doc\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "initial")
    base = git("rev-parse", "HEAD").strip()

    git("mv", "docs/old.md", "src_renamed.py")
    (tmp_path / "src_renamed.py").write_text("# code\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "rename doc to code")
    head = git("rev-parse", "HEAD").strip()
    result = scope.classify_git(base, head)
    assert result["heavy"] is True
    assert "src_renamed.py" in result["changes"]

    # Doc-only real diff stays lightweight.
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs/new.md").write_text("# new\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "docs only")
    docs_head = git("rev-parse", "HEAD").strip()
    docs_only = scope.classify_git(head, docs_head)
    assert docs_only["docs_only"] is True and docs_only["heavy"] is False

    # Invalid ref fails open to full CI.
    broken = scope.classify_git("does-not-exist", docs_head)
    assert broken["heavy"] is True and broken["reason"].startswith("diff_error")
