"""`.vcm` ZIP package validation, extraction and deterministic building."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from vidcraft.codevideo.package import (
    _validate_entry_name,
    build_package,
    extract_package,
    inspect_package,
)
from vidcraft.domain.errors import DomainError


def _manifest_dict():
    return {
        "format": "vidcraft.composition",
        "format_version": "1.1.0-draft",
        "id": "org.vidcraft.tests.package",
        "version": "0.1.0",
        "runtime": {
            "type": "browser-html",
            "entry": "src/index.html",
            "deterministic": True,
            "offline": True,
        },
        "canvas": {
            "width": 1920,
            "height": 1080,
            "fps": {"num": 30, "den": 1},
            "duration_frames": 60,
            "alpha_mode": "straight",
            "background": "transparent",
            "color_space": "srgb",
        },
        "entrypoints": [
            {
                "id": "main",
                "role": "scene",
                "entry": "src/index.html",
                "input_ports": [],
                "output_ports": [{"name": "rgba", "type": "video_frame"}],
            }
        ],
        "media_bindings": [],
        "dependencies": [],
        "assets": [],
        "capabilities": ["rgba-output"],
        "license": "Apache-2.0",
    }


def _write_tree(root):
    (root / "src").mkdir(parents=True)
    (root / "assets").mkdir()
    (root / "manifest.json").write_text(json.dumps(_manifest_dict()), encoding="utf-8")
    (root / "src" / "index.html").write_text("<!doctype html><div id=stage></div>", encoding="utf-8")
    (root / "src" / "scene.js").write_text("export function renderAt() {}", encoding="utf-8")
    (root / "assets" / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    return root


def _raw_zip(path, entries):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return path


def _raw_zip_infos(path, infos):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for info, data in infos:
            archive.writestr(info, data)
    return path


def _manifest_zip(path, manifest_data, files):
    entries = [("manifest.json", json.dumps(manifest_data).encode("utf-8"))]
    entries.extend(files)
    return _raw_zip(path, entries)


def _large_payload(size=1_500_000):
    payload = bytearray()
    block = b"vidcraft-vcm-streaming-test"
    while len(payload) < size:
        block = hashlib.sha256(block).digest()
        payload.extend(block)
    return bytes(payload[:size])


def test_build_inspect_extract_round_trip(tmp_path):
    source = _write_tree(tmp_path / "source")
    package = build_package(source, tmp_path / "package.vcm")

    summary = inspect_package(package)
    assert summary["manifest"].id == "org.vidcraft.tests.package"
    assert summary["files"] == [
        "assets/logo.svg",
        "manifest.json",
        "src/index.html",
        "src/scene.js",
    ]
    assert summary["total_bytes"] == sum(
        (source / rel).stat().st_size for rel in summary["files"]
    )
    assert summary["sha256"] == hashlib.sha256(package.read_bytes()).hexdigest()
    assert summary["warnings"] == []

    dest = tmp_path / "extracted"
    returned = extract_package(package, dest)
    assert returned == dest
    for rel in summary["files"]:
        assert (dest / rel).read_bytes() == (source / rel).read_bytes()
    assert not any(path.name.startswith(".vcm-extract-") for path in tmp_path.iterdir())


def test_inspect_hash_uses_chunked_hashing_without_read_bytes(tmp_path, monkeypatch):
    package = build_package(_write_tree(tmp_path / "source"), tmp_path / "package.vcm")
    expected = hashlib.sha256(package.read_bytes()).hexdigest()

    def _read_bytes_disabled(self):
        raise OSError("Path.read_bytes is disabled for this test")

    monkeypatch.setattr(Path, "read_bytes", _read_bytes_disabled)
    summary = inspect_package(package)
    assert summary["sha256"] == expected


def test_build_streams_file_larger_than_one_chunk_and_round_trips(tmp_path):
    source = _write_tree(tmp_path / "source")
    payload = _large_payload(1_500_000)
    (source / "assets" / "large.bin").write_bytes(payload)

    package = build_package(source, tmp_path / "large.vcm")
    with zipfile.ZipFile(package) as archive:
        info = archive.getinfo("assets/large.bin")
        assert info.file_size == len(payload)
        assert info.compress_size > 0
        assert archive.read("assets/large.bin") == payload

    dest = tmp_path / "extracted"
    extract_package(package, dest)
    assert (dest / "assets" / "large.bin").read_bytes() == payload


@pytest.mark.parametrize("name", ["../evil.txt", "/etc/passwd", "C:\\x.js"])
def test_unsafe_entry_paths_are_rejected(tmp_path, name):
    package = _raw_zip(tmp_path / "evil.vcm", [(name, b"nope")])
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    # Windows ZIP readers may normalize "\" to "/" before we see the name;
    # the security invariant is rejection + stable reporting, not the raw
    # separator. Compare separator-normalized forms.
    got = str(caught.value.payload["details"]["entry"]).replace("\\", "/")
    assert got == name.replace("\\", "/")


@pytest.mark.parametrize("name", ["src/bad\x01.js", "src/bad\x7f.js"])
def test_control_characters_in_entry_names_are_rejected(tmp_path, name):
    package = _raw_zip(tmp_path / "control.vcm", [(name, b"nope")])
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    assert "control" in caught.value.payload["message"]


def test_nul_in_entry_name_is_rejected():
    # zipfile truncates filenames at NUL, so exercise the validator directly.
    with pytest.raises(DomainError) as caught:
        _validate_entry_name(
            "src/bad\x00.js",
            max_path=180,
            is_dir=False,
            source_file="nul.vcm",
        )
    assert caught.value.payload["code"] == "POLICY"
    assert "control" in caught.value.payload["message"]


@pytest.mark.parametrize(
    "name",
    ["src/bad /x.js", "src/bad./x.js", "src/ bad.js"],
)
def test_windows_unsafe_path_components_are_rejected(tmp_path, name):
    package = _raw_zip(tmp_path / "windows.vcm", [(name, b"nope")])
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    assert caught.value.payload["details"]["entry"] == name


@pytest.mark.parametrize("name", ["src/con.js", "SRC/COM1.css", "src/nul"])
def test_windows_reserved_device_names_are_rejected(tmp_path, name):
    package = _raw_zip(tmp_path / "reserved.vcm", [(name, b"nope")])
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    assert "reserved" in caught.value.payload["message"]


def test_case_insensitive_duplicate_entries_are_rejected(tmp_path):
    package = _raw_zip(
        tmp_path / "case.vcm",
        [("src/A.js", b"a"), ("src/a.js", b"b")],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    assert caught.value.payload["details"]["entry"] == "src/a.js"
    assert "case-insensitively" in caught.value.payload["message"]


def test_symlink_entry_is_rejected(tmp_path):
    info = zipfile.ZipInfo("src/link.js")
    info.external_attr = 0o120777 << 16
    package = _raw_zip_infos(tmp_path / "symlink.vcm", [(info, b"target")])
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    assert caught.value.payload["details"]["entry"] == "src/link.js"


def test_encrypted_entry_is_rejected(tmp_path):
    package = _raw_zip(tmp_path / "encrypted.vcm", [("src/secret.js", b"x")])
    data = bytearray(package.read_bytes())
    first = data.find(b"src/secret.js")
    second = data.find(b"src/secret.js", first + 1)
    assert first > 0 and second > 0
    # Local header: name starts at +30, flags at +6 => name_index - 24.
    # Central header: name starts at +46, flags at +8 => name_index - 38.
    data[first - 24 : first - 22] = (0x1).to_bytes(2, "little")
    data[second - 38 : second - 36] = (0x1).to_bytes(2, "little")
    package.write_bytes(bytes(data))
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    assert caught.value.payload["details"]["entry"] == "src/secret.js"


def test_entry_count_limit(tmp_path):
    package = build_package(_write_tree(tmp_path / "source"), tmp_path / "package.vcm")
    with pytest.raises(DomainError) as caught:
        inspect_package(package, limits={"max_entries": 2})
    details = caught.value.payload["details"]
    assert caught.value.payload["code"] == "POLICY"
    assert details["entry"] == "src/index.html"
    assert details["limit"] == {"name": "max_entries", "value": 2}


def test_single_file_limit(tmp_path):
    manifest = json.dumps(_manifest_dict()).encode("utf-8")
    package = _raw_zip(
        tmp_path / "large.vcm",
        [
            ("manifest.json", manifest),
            ("src/large.bin", bytes(range(256)) * 12),
        ],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(
            package,
            limits={"max_file": 2000, "max_manifest": 10000, "max_ratio": 10000},
        )
    details = caught.value.payload["details"]
    assert caught.value.payload["code"] == "POLICY"
    assert details["entry"] == "src/large.bin"
    assert details["limit"] == {"name": "max_file", "value": 2000}


def test_compression_ratio_limit(tmp_path):
    manifest = json.dumps(_manifest_dict()).encode("utf-8")
    package = _raw_zip(
        tmp_path / "ratio.vcm",
        [
            ("manifest.json", manifest),
            ("src/bomb.bin", b"A" * 100_000),
        ],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(package, limits={"max_ratio": 20, "max_manifest": 10000})
    details = caught.value.payload["details"]
    assert caught.value.payload["code"] == "POLICY"
    assert details["entry"] == "src/bomb.bin"
    assert details["limit"]["name"] == "max_ratio"


def test_missing_and_nested_manifest_are_rejected(tmp_path):
    missing = _raw_zip(tmp_path / "missing.vcm", [("src/index.html", b"<html></html>")])
    with pytest.raises(DomainError) as caught:
        inspect_package(missing)
    assert caught.value.payload["code"] == "POLICY"
    assert "missing" in caught.value.payload["message"]

    nested = _raw_zip(
        tmp_path / "nested.vcm",
        [
            ("sub/manifest.json", json.dumps(_manifest_dict()).encode("utf-8")),
            ("src/index.html", b"<html></html>"),
        ],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(nested)
    assert caught.value.payload["code"] == "POLICY"
    assert "root" in caught.value.payload["message"]


def test_missing_manifest_reference_runtime_entry_is_rejected(tmp_path):
    data = _manifest_dict()
    data["runtime"]["entry"] = "src/missing-runtime.html"
    package = _manifest_zip(
        tmp_path / "missing-runtime.vcm",
        data,
        [("src/index.html", b"<html></html>")],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    payload = caught.value.payload
    assert payload["code"] == "VCM_SCHEMA_INVALID"
    assert payload["location"]["source_file"] == "manifest.json"
    assert payload["details"]["missing"] == ["src/missing-runtime.html"]
    assert payload["suggestions"]


def test_missing_manifest_reference_entrypoint_entry_is_rejected(tmp_path):
    data = _manifest_dict()
    data["entrypoints"][0]["entry"] = "src/missing-entrypoint.html"
    package = _manifest_zip(
        tmp_path / "missing-entrypoint.vcm",
        data,
        [("src/index.html", b"<html></html>")],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    payload = caught.value.payload
    assert payload["code"] == "VCM_SCHEMA_INVALID"
    assert payload["location"]["source_file"] == "manifest.json"
    assert payload["details"]["missing"] == ["src/missing-entrypoint.html"]
    assert payload["suggestions"]


def test_missing_manifest_reference_design_tokens_is_rejected(tmp_path):
    data = _manifest_dict()
    data["design_tokens"] = "src/tokens.json"
    package = _manifest_zip(
        tmp_path / "missing-tokens.vcm",
        data,
        [("src/index.html", b"<html></html>")],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    payload = caught.value.payload
    assert payload["code"] == "VCM_SCHEMA_INVALID"
    assert payload["location"]["source_file"] == "manifest.json"
    assert payload["details"]["missing"] == ["src/tokens.json"]
    assert payload["suggestions"]


def test_build_rejects_source_tree_with_missing_entrypoint_file(tmp_path):
    source = _write_tree(tmp_path / "source")
    data = _manifest_dict()
    data["entrypoints"][0]["entry"] = "src/missing-entrypoint.html"
    (source / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    output = tmp_path / "missing.vcm"

    with pytest.raises(DomainError) as caught:
        build_package(source, output)
    payload = caught.value.payload
    assert payload["code"] == "VCM_SCHEMA_INVALID"
    assert payload["location"]["source_file"] == "manifest.json"
    assert payload["details"]["missing"] == ["src/missing-entrypoint.html"]
    assert not output.exists()


def test_extract_refuses_to_overwrite_non_empty_destination(tmp_path):
    package = build_package(_write_tree(tmp_path / "source"), tmp_path / "package.vcm")
    dest = tmp_path / "existing"
    dest.mkdir()
    keep = dest / "keep.txt"
    keep.write_text("keep", encoding="utf-8")

    with pytest.raises(DomainError) as caught:
        extract_package(package, dest)
    assert caught.value.payload["code"] == "POLICY"
    assert keep.read_text(encoding="utf-8") == "keep"


def test_extract_never_writes_outside_destination(tmp_path):
    package = _raw_zip(tmp_path / "evil.vcm", [("../evil.txt", b"owned")])
    dest = tmp_path / "out"
    with pytest.raises(DomainError):
        extract_package(package, dest)
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path.parent / "evil.txt").exists()
    assert not dest.exists()
    assert not any(path.name.startswith(".vcm-extract-") for path in tmp_path.iterdir())


def test_build_rejects_case_insensitive_duplicate_files(tmp_path):
    source = _write_tree(tmp_path / "source")
    # On case-insensitive filesystems (Windows/macOS default) the second
    # write collapses onto the first — there is no second file to reject,
    # and the output stays a valid single-entry package. The ZIP-level
    # test above (test_case_insensitive_duplicate_entries_are_rejected)
    # proves the strict invariant where two entries can coexist.
    probe_a = source / "src" / "probe_case_a.tmp"
    probe_b = source / "src" / "PROBE_CASE_A.tmp"
    try:
        probe_a.write_text("a", encoding="utf-8")
        probe_b.write_text("b", encoding="utf-8")
        case_sensitive = (
            probe_a.exists() and probe_b.exists()
            and probe_a.read_text(encoding="utf-8") == "a"
        )
    finally:
        for p in (probe_a, probe_b):
            try:
                p.unlink()
            except OSError:
                pass
    if not case_sensitive:
        pytest.skip("case-insensitive filesystem: second write collapses")
    (source / "src" / "SCENE.js").write_text("duplicate", encoding="utf-8")
    with pytest.raises(DomainError) as caught:
        build_package(source, tmp_path / "package.vcm")
    assert caught.value.payload["code"] == "POLICY"
    assert caught.value.payload["details"]["entry"] == "src/scene.js"
    assert "case-insensitively" in caught.value.payload["message"]


def test_case_insensitive_unicode_collision_rejected(tmp_path):
    """NFC vs NFD for the same visual name must collide (portable .vcm)."""
    import unicodedata

    nfc = unicodedata.normalize("NFC", "src/café.js")
    nfd = unicodedata.normalize("NFD", "src/café.js")
    assert nfc != nfd  # sanity: two byte-forms, one visual name
    package = _raw_zip(
        tmp_path / "unicode.vcm",
        [(nfc, b"a"), (nfd, b"b")],
    )
    with pytest.raises(DomainError) as caught:
        inspect_package(package)
    assert caught.value.payload["code"] == "POLICY"
    assert "case-insensitively" in caught.value.payload["message"]


def test_build_rejects_symlinked_directories(tmp_path):
    source = _write_tree(tmp_path / "source")
    target = tmp_path / "outside"
    target.mkdir()
    link = source / "src" / "linked"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    with pytest.raises(DomainError) as caught:
        build_package(source, tmp_path / "package.vcm")
    assert caught.value.payload["code"] == "POLICY"
    assert caught.value.payload["details"]["entry"] == "src/linked"
    assert "symlinked directories" in caught.value.payload["message"]


def test_build_excludes_junk_dirs_and_is_deterministic(tmp_path):
    source = _write_tree(tmp_path / "source")
    (source / "dist").mkdir()
    (source / "dist" / "bundle.js").write_text("console.log('bundle')", encoding="utf-8")
    (source / "node_modules" / "pkg").mkdir(parents=True)
    (source / "node_modules" / "pkg" / "index.js").write_text("junk", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "config").write_text("[core]", encoding="utf-8")

    first = build_package(source, tmp_path / "first.vcm")
    second = build_package(source, tmp_path / "second.vcm")

    assert first.read_bytes() == second.read_bytes()
    assert hashlib.sha256(first.read_bytes()).hexdigest() == hashlib.sha256(
        second.read_bytes()
    ).hexdigest()
    files = inspect_package(first)["files"]
    assert not any(rel.startswith("node_modules/") for rel in files)
    assert not any(rel.startswith(".git/") for rel in files)
    assert "dist/bundle.js" in files
