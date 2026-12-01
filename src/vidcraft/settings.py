"""Global settings: env, ffmpeg discovery, approved roots. Multi-platform."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path


def _data_dir() -> Path:
    """Workspace root: video projects live here, source code stays in repo.

    Priority: VIDCRAFT_WORKSPACE > VIDCRAFT_DATA (deprecated alias)
    > storage.workspace in user config.toml > ./projects (dev legacy, if present)
    > ~/VIDCraft (open-source default, outside the repo).
    """
    for key in ("VIDCRAFT_WORKSPACE", "VIDCRAFT_DATA"):
        raw = os.environ.get(key, "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
    try:
        from vidcraft.config.manager import effective_workspace, load

        cfg_ws = effective_workspace(load())
        if cfg_ws:
            return Path(cfg_ws).expanduser().resolve()
    except Exception:  # noqa: BLE001 — config errors never break startup
        pass
    legacy = Path.cwd() / "projects"
    if legacy.exists():
        return legacy.resolve()
    return Path.home() / "VIDCraft"


def _which(name: str, override: str = "") -> str:
    if override:
        return override
    found = shutil.which(name)
    return found or name  # let subprocess raise a clear error later


def _allowed_roots() -> tuple:
    import tempfile

    raw = os.environ.get("VIDCRAFT_ALLOWED_ROOTS", "")
    roots = []
    if raw.strip():
        for part in raw.split(os.pathsep):
            part = part.strip().strip('"').strip("'")
            if part:
                try:
                    roots.append(Path(part).expanduser().resolve())
                except Exception:  # noqa: BLE001
                    continue
    # always allow cwd + data dir + system temp (tests, upload staging).
    # multi-platform, no hardcoded C:\ or /tmp.
    candidates = [Path.cwd().resolve(), _data_dir()]
    try:
        candidates.append(Path(tempfile.gettempdir()).resolve())
    except Exception:  # noqa: BLE001
        pass
    for p in candidates:
        if p not in roots:
            roots.append(p)
    return tuple(roots)


def is_path_allowed(s: "Settings", p: Path) -> bool:
    """Canonicalize + resolve symlinks, ensure inside an approved root. Blocks UNC escapes."""
    try:
        rp = p.expanduser().resolve()
    except Exception:  # noqa: BLE001
        return False
    # block UNC / network paths on Windows explicitly
    if os.name == "nt" and str(rp).startswith("\\\\"):
        return False
    return any(rp == r or r in rp.parents for r in s.allowed_roots)


def _caption_fonts() -> tuple:
    """ASS font stack, first match wins in fontconfig. Override with
    VIDCRAFT_FONTS="Font A,Font B". Default order: metric-compatible
    DejaVu first, Windows-native Arial second, Linux-common third."""
    raw = os.environ.get("VIDCRAFT_FONTS", "")
    if raw.strip():
        return tuple(p.strip() for p in raw.split(",") if p.strip())
    return ("DejaVu Sans", "Arial", "Liberation Sans")


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=_data_dir)
    ffmpeg_bin: str = _which("ffmpeg", os.environ.get("VIDCRAFT_FFMPEG", ""))
    ffprobe_bin: str = _which("ffprobe", os.environ.get("VIDCRAFT_FFPROBE", ""))
    whisper_model: str = os.environ.get("WHISPER_MODEL", "tiny")
    caption_fonts: tuple = field(default_factory=_caption_fonts)
    # caps (master §17.2) — fail fast before decode
    max_file_mb: int = int(os.environ.get("VIDCRAFT_MAX_FILE_MB", "500"))
    max_duration_sec: float = float(os.environ.get("VIDCRAFT_MAX_DURATION_SEC", "7200"))
    max_pixels: int = int(os.environ.get("VIDCRAFT_MAX_PIXELS", "33177600"))
    # approved roots for local ingest (master §17.1, AGENTS §4). Empty = cwd + data_dir.
    allowed_roots: tuple = field(default_factory=lambda: _allowed_roots())

    @property
    def ffmpeg(self) -> str:
        return self.ffmpeg_bin

    @property
    def ffprobe(self) -> str:
        return self.ffprobe_bin

    def project_dir(self, project_id: str) -> Path:
        from vidcraft.storage.project_id import validate_project_id

        validate_project_id(project_id)
        return self.data_dir / project_id

    @property
    def registry_path(self) -> Path:
        """Workspace-level project catalog (SQLite). Index only, not source of truth."""
        return self.data_dir / "projects.sqlite"

    @property
    def shared_cache_dir(self) -> Path:
        """Workspace-level cache. Deletable, rebuildable, never source of truth."""
        return self.data_dir / "cache"

    def ensure_project_dirs(self, project_id: str) -> dict[str, Path]:
        root = self.project_dir(project_id)
        paths = {
            "root": root,
            "assets": root / "assets" / "originals",
            "proxies": root / "assets" / "proxies",
            "thumbs": root / "assets" / "thumbs",
            "meta": root / "meta",
            "renders": root / "renders",
        }
        for p in paths.values():
            p.mkdir(parents=True, exist_ok=True)
        return paths


SETTINGS = Settings()
