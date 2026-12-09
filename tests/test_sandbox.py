"""OS sandbox isolation: uid resolution, argv shape, real bwrap smoke."""

from __future__ import annotations

import os
import shutil
import sys

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.render.browser_executor import (
    BrowserExecutor,
    Rational,
    SandboxProfile,
    resolve_sandbox_uid,
    sandbox_prefix,
)


def test_browser_refuses_an_os_wrapper_on_unsupported_hosts(tmp_path, monkeypatch):
    (tmp_path / "entry.html").write_text("<!doctype html>", encoding="utf-8")

    def unexpected():
        pytest.fail("browser startup must stop before the capability probe")

    monkeypatch.setattr(BrowserExecutor, "probe", staticmethod(unexpected))
    monkeypatch.setattr(sys, "platform", "win32")
    executor = BrowserExecutor(tmp_path, "entry.html", width=32, height=32,
                               fps=Rational(num=30, den=1), sandbox=SandboxProfile(helper="bwrap"))
    with pytest.raises(DomainError) as caught:
        executor.start()
    assert caught.value.payload["code"] == "SANDBOX_UNAVAILABLE"


def test_resolve_uid_env_numeric(monkeypatch):
    monkeypatch.setenv("VIDCRAFT_SANDBOX_USER", "1234")
    assert resolve_sandbox_uid() == 1234


def test_resolve_uid_env_name(monkeypatch):
    if sys.platform == "win32":
        # Windows has no pwd/Unix users: a name cannot resolve, so the
        # resolver must fall back to the least-privileged generic id
        # (never root, never a Windows account lookup).
        monkeypatch.setenv("VIDCRAFT_SANDBOX_USER", "vidcraft-sbx")
        assert resolve_sandbox_uid() == 65534
        return
    import pwd

    try:
        want = pwd.getpwnam("vidcraft-sbx").pw_uid
    except KeyError:
        pytest.skip("vidcraft-sbx account not present")
    monkeypatch.setenv("VIDCRAFT_SANDBOX_USER", "vidcraft-sbx")
    assert resolve_sandbox_uid() == want


def test_resolve_uid_env_name_rejects_non_numeric_on_windows(monkeypatch):
    """Windows sandbox identity is numeric-or-fallback; documents the gap."""
    if sys.platform != "win32":
        pytest.skip("Windows-only numeric-identity contract")
    monkeypatch.setenv("VIDCRAFT_SANDBOX_USER", "not-a-user")
    uid = resolve_sandbox_uid()
    assert uid == 65534
    assert uid != 0


def test_resolve_uid_fallback_no_env(monkeypatch):
    monkeypatch.delenv("VIDCRAFT_SANDBOX_USER", raising=False)
    uid = resolve_sandbox_uid()
    assert isinstance(uid, int) and uid >= 0
    # Either the dedicated account or nobody — never root.
    assert uid != 0


def test_prefix_shape_and_no_secrets(tmp_path):
    if sys.platform != "linux" or shutil.which("bwrap") is None:
        pytest.skip("bwrap sandbox is Linux-only")
    comp, work = tmp_path / "comp", tmp_path / "work"
    comp.mkdir()
    work.mkdir()
    prefix = sandbox_prefix(SandboxProfile(user=1234),
                            composition_dir=comp, work_dir=work)
    assert "--unshare-all" in prefix  # implies no network namespace
    assert "--uid" in prefix and "--gid" in prefix
    assert "1234" in prefix
    assert "--clearenv" in prefix
    blob = " ".join(prefix)
    for secret in ("sk-", "token", "api_key"):
        assert secret not in blob.lower()


def test_prefix_relative_dir_rejected(tmp_path):
    if sys.platform != "linux" or shutil.which("bwrap") is None:
        pytest.skip("bwrap sandbox is Linux-only")
    with pytest.raises(Exception) as ei:
        sandbox_prefix(SandboxProfile(user=1234),
                        composition_dir="rel/comp", work_dir="/abs/work")
    payload = getattr(ei.value, "payload", {})
    assert payload.get("code") == "POLICY" or "absolute" in str(ei.value)


def test_bwrap_real_exec_smoke(tmp_path):
    """Really run bwrap as the sandbox uid when possible (root + bwrap).

    Skipped everywhere else; the shape test above still pins the argv.
    """
    if sys.platform != "linux" or shutil.which("bwrap") is None:
        pytest.skip("bwrap sandbox is Linux-only")
    if os.geteuid() != 0:
        pytest.skip("needs root to map sandbox uid")
    import subprocess

    comp, work = tmp_path / "comp", tmp_path / "work"
    comp.mkdir()
    work.mkdir()
    (comp / "hello.txt").write_text("hi", encoding="utf-8")
    prefix = sandbox_prefix(SandboxProfile(user=resolve_sandbox_uid()),
                            composition_dir=comp, work_dir=work)
    proc = subprocess.run([*prefix, "--", "/bin/true"],
                          capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode()[:500]
