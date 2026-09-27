"""Compatibility entry point.

The backend lives in the `aurora` package now — see aurora/__init__.py for the
layering, or ARCHITECTURE.md for the agent loop. This module exists so that
`uvicorn backend:app` keeps working; new code should use `aurora.app:app`.
"""

from __future__ import annotations

from aurora.app import app, create_app        # noqa: F401  (re-exported)

__all__ = ["app", "create_app"]
