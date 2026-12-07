"""Host directory rules and lock ownership, without rendering dependencies."""
from pathlib import Path

import pytest

from vidcraft import platforms
from vidcraft.storage.locks import file_lock


@pytest.mark.parametrize(("system", "config", "cache"), [
    ("linux", ("xdg", "vidcraft"), ("xdg-cache",)),
    ("win32", ("roaming", "VIDCraft"), ("local",)),
    ("darwin", ("Library", "Application Support", "VIDCraft"), ("Library", "Caches")),
])
def test_host_directories(monkeypatch, tmp_path, system, config, cache):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(platforms.sys, "platform", system)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert platforms.user_config_dir() == tmp_path.joinpath(*config)
    assert platforms.user_cache_home() == tmp_path.joinpath(*cache)


def test_lock_releases_when_the_caller_import_fails(tmp_path):
    path = tmp_path / "write.lock"
    with pytest.raises(ImportError, match="caller dependency"):
        with file_lock(path):
            raise ImportError("caller dependency")
    with file_lock(path, timeout_s=0.1):
        pass
