"""Configuration/contract loading for the L3 core (M1).

The v1 workspace config check is intentionally preserved: a missing or
mismatched ``version`` still raises the same ValueError text. The M0
``schema_version`` placeholder is advisory and never gates reads.
"""
from .fs import read_json
from .schema import SCHEMA_VERSION, is_supported

WORKSPACE_VERSION = 1


def load_workspace_config(workspace, *, expected_version=WORKSPACE_VERSION):
    """Load ``workspace.json`` and apply the v1 version guard."""
    cfg = read_json(workspace / "workspace.json")
    if cfg["version"] != expected_version:
        raise ValueError("Unsupported workspace version.")
    return cfg


def schema_version_of(document, default=None):
    """Return the document's schema marker; legacy documents return default."""
    if not isinstance(document, dict):
        return default
    return document.get("schema_version", default)
