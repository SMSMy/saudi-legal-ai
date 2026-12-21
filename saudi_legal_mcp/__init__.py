"""Saudi Legal AI MCP package."""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version as _dist_version

try:
    __version__ = _dist_version("saudi-legal-ai")
except PackageNotFoundError:  # pragma: no cover - source tree without install
    __version__ = "0.9.4"
