"""Tests for duration-aware test sharding and timing collection helpers."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / ".github" / "scripts"


def _load_script(name: str):
    path = SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_tooling_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shard = _load_script("test_shard")
collect = _load_script("collect_test_timings")


def _write_manifest(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _make_test_tree(root: Path) -> None:
    files = [
        "tests/test_alpha.py",
        "tests/nested/test_beta.py",
        "tests/nested/gamma_test.py",
        "tests/benchmarks/test_bench.py",
        "tests/core/test_core.py",
        "tests/core/nested/test_core_nested.py",
        "tests/helper.py",
        "tests/conftest.py",
    ]
    for relative in files:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# test module\n", encoding="utf-8")


def test_discovery_matches_file_patterns_and_excludes_core(tmp_path):
    _make_test_tree(tmp_path)
    modules = shard.discover_modules(tmp_path)
    assert modules == [
        "tests/benchmarks/test_bench.py",
        "tests/nested/gamma_test.py",
        "tests/nested/test_beta.py",
        "tests/test_alpha.py",
    ]
    assert all(module.startswith("tests/") for module in modules)
    assert all("\\" not in module for module in modules)
    with_core = shard.discover_modules(tmp_path, include_core=True)
    assert "tests/core/test_core.py" in with_core
    assert "tests/core/nested/test_core_nested.py" in with_core
    assert len(with_core) == len(modules) + 2
    assert "tests/helper.py" not in with_core
    assert "tests/conftest.py" not in with_core


def test_real_repo_discovery_excludes_core_and_keeps_benchmarks():
    modules = shard.discover_modules()
    assert modules
    assert "tests/benchmarks/test_expansion_bench.py" in modules
    assert not any(module.startswith("tests/core/") for module in modules)
    assert modules == sorted(modules)
    assert len(modules) == len(set(modules))
    with_core = shard.discover_modules(include_core=True)
    assert any(module.startswith("tests/core/") for module in with_core)


def test_partition_covers_every_module_exactly_once():
    files = shard.discover_modules()
    timings = shard.load_timings(REPO_ROOT / ".github" / "test-timings.json")
    weights = shard.module_weights(files, timings)
    shards = shard.assign_shards(files, weights, 4)
    flattened = [module for shard_files in shards for module in shard_files]
    assert sorted(flattened) == sorted(files)
    assert len(flattened) == len(set(flattened))
    assert len(flattened) == len(files)
    for shard_files in shards:
        assert len(shard_files) == len(set(shard_files))


def test_assignment_is_deterministic_across_repeated_calls():
    files = shard.discover_modules()
    timings = shard.load_timings(REPO_ROOT / ".github" / "test-timings.json")
    first_weights = shard.module_weights(files, timings)
    first = shard.assign_shards(files, first_weights, 4)
    for _ in range(3):
        repeated_files = shard.discover_modules()
        repeated_timings = shard.load_timings(REPO_ROOT / ".github" / "test-timings.json")
        repeated_weights = shard.module_weights(repeated_files, repeated_timings)
        assert repeated_files == files
        assert repeated_weights == first_weights
        assert shard.assign_shards(repeated_files, repeated_weights, 4) == first
        assert shard.shard_loads(first, first_weights) == shard.shard_loads(
            first, first_weights
        )


def test_lpt_known_weights_assignment_and_loads():
    files = [
        "tests/test_a.py",
        "tests/test_b.py",
        "tests/test_c.py",
        "tests/test_d.py",
        "tests/test_e.py",
        "tests/test_f.py",
    ]
    weights = {
        "tests/test_a.py": 10.0,
        "tests/test_b.py": 8.0,
        "tests/test_c.py": 7.0,
        "tests/test_d.py": 6.0,
        "tests/test_e.py": 5.0,
        "tests/test_f.py": 4.0,
    }
    shards = shard.assign_shards(files, weights, 2)
    assert shards == [
        ["tests/test_a.py", "tests/test_d.py", "tests/test_f.py"],
        ["tests/test_b.py", "tests/test_c.py", "tests/test_e.py"],
    ]
    assert shard.shard_loads(shards, weights) == [2000, 2000]
    assert shard.weight_units(10.0) == 1000
    assert shard.weight_units(0.001) == 1


def test_lpt_tie_breaks_on_assigned_count_then_index():
    files = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py"]
    weights = {
        "tests/test_a.py": 2.0,
        "tests/test_b.py": 1.0,
        "tests/test_c.py": 1.0,
        "tests/test_d.py": 1.0,
    }
    shards = shard.assign_shards(files, weights, 2)
    assert shards == [
        ["tests/test_a.py", "tests/test_d.py"],
        ["tests/test_b.py", "tests/test_c.py"],
    ]
    equal_weights = {path: 1.0 for path in files}
    assert shard.assign_shards(files, equal_weights, 3) == [
        ["tests/test_a.py", "tests/test_d.py"],
        ["tests/test_b.py"],
        ["tests/test_c.py"],
    ]


def test_uniform_weights_reproduce_legacy_slicing():
    files = shard.discover_modules()
    weights = {path: 3.0 for path in files}
    for count in (1, 2, 3, 4, 7):
        shards = shard.assign_shards(files, weights, count)
        assert shards == [files[index::count] for index in range(count)]
    assert shard.assign_shards(files, {}, 4) == [
        files[index::4] for index in range(4)
    ]


def test_missing_manifest_falls_back_with_warning(tmp_path, capsys):
    missing = tmp_path / "does-not-exist.json"
    timings = shard.load_timings(missing)
    captured = capsys.readouterr()
    assert "warning" in captured.err
    assert timings["schema"] == 1
    assert timings["default_seconds"] == 3.0
    assert timings["platforms"] == {"linux": {}, "windows": {}}
    assert shard.resolve_weight_seconds("tests/test_x.py", timings) == 3.0


@pytest.mark.parametrize(
    "payload",
    [
        "{not valid json",
        "[]",
        json.dumps({"schema": 2, "platforms": {}}),
        json.dumps({"schema": True, "platforms": {}}),
        json.dumps({"schema": 1, "default_seconds": -1, "platforms": {}}),
        json.dumps({"schema": 1, "default_seconds": False, "platforms": {}}),
        json.dumps({"schema": 1, "default_seconds": "fast", "platforms": {}}),
        json.dumps({"schema": 1, "default_seconds": 3.0, "platforms": []}),
        json.dumps(
            {
                "schema": 1,
                "default_seconds": 3.0,
                "platforms": {"linux": [], "windows": {}},
            }
        ),
    ],
)
def test_malformed_manifest_falls_back_with_warning(tmp_path, capsys, payload):
    manifest = tmp_path / "timings.json"
    manifest.write_text(payload, encoding="utf-8")
    timings = shard.load_timings(manifest)
    captured = capsys.readouterr()
    assert "warning" in captured.err
    assert timings["schema"] == 1
    assert isinstance(timings["default_seconds"], float)
    assert timings["default_seconds"] > 0
    assert isinstance(timings["platforms"], dict)
    assert shard.resolve_weight_seconds(
        "tests/test_a.py", timings, platform="linux"
    ) == timings["default_seconds"]


@pytest.mark.parametrize(
    "bad_value",
    [0, -5, -0.1, "5.0", True, False, None, [], {}, float("nan"), float("inf")],
)
def test_invalid_timing_values_are_rejected(tmp_path, capsys, bad_value):
    data = {
        "schema": 1,
        "default_seconds": 2.5,
        "platforms": {
            "linux": {
                "tests/test_bad.py": bad_value,
                "tests/test_good.py": 4.2,
            }
        },
    }
    manifest = tmp_path / "timings.json"
    # json.dumps emits NaN/Infinity literals that Python's parser accepts.
    manifest.write_text(json.dumps(data), encoding="utf-8")
    timings = shard.load_timings(manifest)
    captured = capsys.readouterr()
    assert "warning" in captured.err
    assert shard.resolve_weight_seconds("tests/test_bad.py", timings, platform="linux") == 2.5
    assert shard.resolve_weight_seconds("tests/test_good.py", timings, platform="linux") == 4.2


def test_platform_override_and_fallback_order(tmp_path):
    data = {
        "schema": 1,
        "default_seconds": 2.0,
        "platforms": {
            "linux": {
                "tests/test_both.py": 10.0,
                "tests/test_linux.py": 11.0,
            },
            "windows": {
                "tests/test_both.py": 20.0,
                "tests/test_windows.py": 21.0,
            },
        },
    }
    timings = shard.load_timings(_write_manifest(tmp_path / "timings.json", data))
    assert shard.resolve_weight_seconds("tests/test_both.py", timings, platform="linux") == 10.0
    assert shard.resolve_weight_seconds("tests/test_both.py", timings, platform="windows") == 20.0
    assert shard.resolve_weight_seconds(
        "tests/test_windows.py", timings, platform="linux"
    ) == 21.0
    assert shard.resolve_weight_seconds(
        "tests/test_linux.py", timings, platform="windows"
    ) == 11.0
    assert shard.resolve_weight_seconds("tests/test_missing.py", timings, platform="linux") == 2.0
    assert shard.resolve_weight_seconds("tests/test_both.py", timings, platform="macos") == 2.0
    assert shard.resolve_weight_seconds(
        "tests/test_linux.py", timings, platform="macos"
    ) == 2.0


def test_new_deleted_renamed_and_unknown_manifest_entries(tmp_path):
    data = {
        "schema": 1,
        "default_seconds": 1.5,
        "platforms": {
            "linux": {
                "tests/test_deleted.py": 99.0,
                "tests/test_old_name.py": 50.0,
                "tests/test_present.py": 7.0,
            }
        },
    }
    timings = shard.load_timings(_write_manifest(tmp_path / "timings.json", data))
    files = ["tests/test_new.py", "tests/test_present.py"]
    weights = shard.module_weights(files, timings, platform="linux")
    assert weights == {"tests/test_new.py": 1.5, "tests/test_present.py": 7.0}
    shards = shard.assign_shards(files, weights, 2)
    assert shards == [["tests/test_present.py"], ["tests/test_new.py"]]


def test_dry_run_output_is_deterministic_and_does_not_run_pytest(
    tmp_path, monkeypatch, capsys
):
    _make_test_tree(tmp_path)
    manifest = _write_manifest(
        tmp_path / ".github" / "test-timings.json",
        {
            "schema": 1,
            "default_seconds": 3.0,
            "platforms": {"linux": {"tests/test_alpha.py": 9.5}},
        },
    )
    monkeypatch.setattr(shard, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(shard, "DEFAULT_TIMINGS_PATH", manifest)

    def fail_run(*args, **kwargs):
        raise AssertionError("dry run must not invoke pytest")

    monkeypatch.setattr(shard.subprocess, "run", fail_run)
    assert shard.main(["0", "2", "--dry-run"]) == 0
    first = capsys.readouterr().out
    assert shard.main(["0", "2", "--list"]) == 0
    second = capsys.readouterr().out
    assert first == second
    assert "shard 0/2:" in first
    assert "load " in first
    assert "0: tests/test_alpha.py (9.5s)" in first


def test_empty_shard_skips_pytest_and_returns_zero(tmp_path, monkeypatch, capsys):
    _make_test_tree(tmp_path)
    manifest = _write_manifest(
        tmp_path / ".github" / "test-timings.json",
        {"schema": 1, "default_seconds": 3.0, "platforms": {"linux": {}}},
    )
    monkeypatch.setattr(shard, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(shard, "DEFAULT_TIMINGS_PATH", manifest)

    def fail_run(*args, **kwargs):
        raise AssertionError("empty shard must not invoke pytest")

    monkeypatch.setattr(shard.subprocess, "run", fail_run)
    assert shard.main(["5", "10"]) == 0
    output = capsys.readouterr().out
    assert "shard 5/10 has no test modules" in output
    assert shard.assign_shards(["tests/test_a.py"], {}, 3) == [
        ["tests/test_a.py"],
        [],
        [],
    ]


def test_invalid_cli_arguments_exit_with_user_error(tmp_path, monkeypatch):
    _make_test_tree(tmp_path)
    monkeypatch.setattr(shard, "REPO_ROOT", tmp_path)
    for argv in (["0", "0"], ["2", "2"], ["-1", "2"], ["3", "2"]):
        with pytest.raises(SystemExit) as excinfo:
            shard.main(argv)
        assert excinfo.value.code == 2


def test_collect_junit_xml_sums_and_ignores_unknown_or_malformed(tmp_path):
    _make_test_tree(tmp_path)
    junit_xml = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="8">
    <testcase classname="tests.test_alpha" name="test_one" time="0.14" />
    <testcase classname="tests.test_alpha" name="test_two" time="0.27" />
    <testcase classname="tests.nested.test_beta.TestGroup" name="test_three" time="1.04" />
    <testcase file="tests\\nested\\gamma_test.py" name="test_four" time="0.25" />
    <testcase classname="tests.test_missing" name="test_unknown" time="9.0" />
    <testcase classname="tests.test_alpha" name="no_time" />
    <testcase classname="tests.test_alpha" name="bad_time" time="fast" />
    <testcase classname="tests.test_alpha" name="negative" time="-1.0" />
  </testsuite>
</testsuites>
"""
    input_path = tmp_path / "junit.xml"
    input_path.write_text(junit_xml, encoding="utf-8")
    timings = collect.collect_junit_xml(input_path, repo_root=tmp_path)
    assert timings == {
        "tests/nested/gamma_test.py": 0.2,
        "tests/nested/test_beta.py": 1.0,
        "tests/test_alpha.py": 0.4,
    }
    assert list(timings) == sorted(timings)


def test_collect_json_recording_and_rounding(tmp_path):
    _make_test_tree(tmp_path)
    input_path = tmp_path / "recording.json"
    input_path.write_text(
        json.dumps(
            {
                "tests/test_alpha.py": 1.26,
                "tests/nested/test_beta.py": 0.01,
                "tests/unknown/test_missing.py": 5.0,
                "tests/helper.py": 4.0,
                "tests/core/test_core.py": "bad",
            }
        ),
        encoding="utf-8",
    )
    assert collect.collect_input(input_path, repo_root=tmp_path) == {
        "tests/nested/test_beta.py": 0.1,
        "tests/test_alpha.py": 1.3,
    }


def test_update_manifest_merges_platform_and_prunes_missing(tmp_path):
    _make_test_tree(tmp_path)
    output = tmp_path / "out" / "test-timings.json"
    output.parent.mkdir(parents=True)
    output.write_text(
        json.dumps(
            {
                "schema": 1,
                "default_seconds": 2.0,
                "platforms": {
                    "linux": {
                        "tests/test_alpha.py": 1.0,
                        "tests/test_deleted.py": 8.0,
                    },
                    "windows": {"tests/test_alpha.py": 5.0},
                },
            }
        ),
        encoding="utf-8",
    )
    junit_xml = """<testsuites><testsuite>
      <testcase classname="tests.nested.test_beta" name="test_a" time="2.34" />
      <testcase classname="tests.test_alpha" name="test_b" time="0.56" />
      <testcase classname="tests.test_missing" name="test_c" time="3.0" />
    </testsuite></testsuites>"""
    input_path = tmp_path / "junit.xml"
    input_path.write_text(junit_xml, encoding="utf-8")

    manifest = collect.update_manifest(
        input_path,
        output,
        platform="linux",
        default_seconds=3.0,
        repo_root=tmp_path,
    )
    expected = {
        "schema": 1,
        "default_seconds": 3.0,
        "platforms": {
            "linux": {
                "tests/nested/test_beta.py": 2.3,
                "tests/test_alpha.py": 0.6,
            },
            "windows": {"tests/test_alpha.py": 5.0},
        },
    }
    assert manifest == expected
    content = output.read_bytes()
    assert b"\r\n" not in content
    assert content.endswith(b"\n")
    assert json.loads(content.decode("utf-8")) == expected
    assert content.decode("utf-8") == json.dumps(expected, indent=2, sort_keys=True) + "\n"


def test_update_manifest_is_deterministic_and_creates_valid_file(tmp_path):
    _make_test_tree(tmp_path)
    input_path = tmp_path / "junit.xml"
    input_path.write_text(
        '<testsuite><testcase classname="tests.test_alpha" name="t" time="0.4"/>'
        "</testsuite>",
        encoding="utf-8",
    )
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    for output in (first, second):
        collect.update_manifest(
            input_path, output, platform="windows", repo_root=tmp_path
        )
    assert first.read_bytes() == second.read_bytes()
    manifest = shard.load_timings(first)
    assert manifest["schema"] == 1
    assert manifest["default_seconds"] == 3.0
    assert manifest["platforms"]["windows"] == {"tests/test_alpha.py": 0.4}
    assert manifest["platforms"]["linux"] == {}


def test_initial_repo_manifest_is_valid():
    timings = shard.load_timings(REPO_ROOT / ".github" / "test-timings.json")
    assert timings["schema"] == 1
    assert timings["default_seconds"] == 3.0
    assert set(timings["platforms"]) >= {"linux", "windows"}
