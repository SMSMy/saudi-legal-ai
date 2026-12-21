"""
manifests.py — Read source manifests for the Saudi Legal AI MCP server.
"""
from __future__ import annotations

import json
import os
from typing import Optional

from saudi_legal_mcp.tools import get_repo_path


def read_manifest(source_id: str) -> Optional[dict]:
    """Load the JSON manifest for a regulation source.

    Returns the manifest dict if found, or None if not yet generated.
    Callers should handle None gracefully (manifests may not exist yet).
    """
    if (
        not isinstance(source_id, str)
        or not source_id.strip()
        or ".." in source_id
        or "/" in source_id
        or "\\" in source_id
        or ":" in source_id
        or "\x00" in source_id
    ):
        return None
    manifests_dir = get_repo_path() / "sources" / "manifests"
    manifest_path = manifests_dir / f"{source_id}.json"
    if os.path.normcase(os.path.dirname(os.path.abspath(manifest_path))) != os.path.normcase(
        os.path.abspath(manifests_dir)
    ):
        return None
    if manifest_path.is_symlink() and manifest_path.resolve().parent != manifests_dir.resolve():
        return None
    if not manifest_path.exists():
        return None
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def get_verification_status(source_id: str) -> str:
    """Return the verification_status for a source, defaulting to 'unverified'."""
    manifest = read_manifest(source_id)
    if manifest is None:
        return "unverified"
    return manifest.get("verification_status", "unverified")
