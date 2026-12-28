"""Optional, experimental Remotion adapter for VIDCraft.

This package is pure Python and never imports Node or installs Remotion. The
Node runtime lives outside the wheel under ``integrations/remotion`` (or
``VIDCRAFT_REMOTION_RUNTIME``) and is enabled only when the operator installs
its pinned dependencies and supplies a local browser executable.
"""
from .contracts import (
    REMOTION_CONFIG_NAME,
    REMOTION_RUNTIME_TYPE,
    RemotionFps,
    RemotionSourceConfig,
    load_source_config,
    validate_props,
    validate_source_tree,
)
from .probe import (
    REMOTION_LICENSE_NOTICE,
    probe_remotion,
    remotion_root,
    require_remotion,
)
from .service import (
    build_remotion_module,
    build_remotion_player,
    render_remotion_media,
    render_remotion_still,
)

__all__ = [
    "REMOTION_CONFIG_NAME",
    "REMOTION_LICENSE_NOTICE",
    "REMOTION_RUNTIME_TYPE",
    "RemotionFps",
    "RemotionSourceConfig",
    "build_remotion_module",
    "build_remotion_player",
    "load_source_config",
    "probe_remotion",
    "remotion_root",
    "render_remotion_media",
    "render_remotion_still",
    "require_remotion",
    "validate_props",
    "validate_source_tree",
]
