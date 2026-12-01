"""Controlled offline VCM build worker (plan v3.6 §17A, §30, §43)."""

from .compiler import (
    compile_tree,
    esbuild_argv,
    plan_sources,
    refuse_lifecycle_scripts,
    run_version,
    scrubbed_env,
    tailwind_argv,
    worker_record,
)
from .toolchain import ALLOWED_BINARIES, ESBUILD_MIN, NODE_MIN_MAJOR, probe_toolchain

__all__ = [
    "ALLOWED_BINARIES",
    "ESBUILD_MIN",
    "NODE_MIN_MAJOR",
    "compile_tree",
    "esbuild_argv",
    "plan_sources",
    "probe_toolchain",
    "refuse_lifecycle_scripts",
    "run_version",
    "scrubbed_env",
    "tailwind_argv",
    "worker_record",
]
