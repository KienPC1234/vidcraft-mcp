"""macOS user directories and font search roots."""
from pathlib import Path


def config_home() -> Path:
    return Path.home() / "Library" / "Application Support"


def cache_home() -> Path:
    return Path.home() / "Library" / "Caches"


def font_dirs() -> tuple[Path, ...]:
    return (Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library" / "Fonts")
