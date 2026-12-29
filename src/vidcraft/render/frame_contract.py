"""Shared frame-capture contract constants (renderer-agnostic).

`FRAME_CONTEXT_VERSION` versions the browser frame context shared by the
optional browser renderers and the preview signature. It lives here so
ordinary preview/export code does not need to import a browser executor.
"""
from __future__ import annotations

FRAME_CONTEXT_VERSION = 1

__all__ = ["FRAME_CONTEXT_VERSION"]
