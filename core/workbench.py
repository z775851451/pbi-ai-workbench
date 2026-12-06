"""Project config (``workbench.yaml``) loading and layered merge for M2."""
from pathlib import Path

from .schema import SCHEMA_VERSION
from .stages import STAGE_ORDER, validate_order
from .yaml import load as load_yaml

BUILTIN_CONFIG = {
    "schema": "pbi-workbench/project/v1",
    "profile": {"extends": ["builtin/pbi-default@1"]},
    "naming": {
        "measure": "{domain}_{metric}_{variant}",
        "display_folder_separator": "\\",
        "max_folder_depth": 3,
        "require_description": True,
    },
    "folders": {"roots": ["Sales", "Finance", "Inventory", "Common"]},
    "verification": {
        "packs": {
            "default": ["pbi.structure", "pbi.dax.static"],
            "measure": ["pbi.structure", "pbi.dax.static", "pbi.reconcile"],
            "visual": ["pbi.report.structure"],
        },
        # 13.3 #3 default: only pbi-tools is allowlisted.
        "command_allowlist": ["pbi-tools"],
        "timeout_seconds": 300,
    },
    "stages": {"order": list(STAGE_ORDER), "accept": {"required_when": ["affects_visual"]}},
    "agents": {"allowed": ["codex", "hermes", "claude-code"], "default": "codex"},
    "gate": {
        "require_evidence": True,
        "approvals": {"high": ["spec_approval", "visual_acceptance"],
                      "medium": ["visual_acceptance"], "low": []},
    },
    "evidence": {
        # 13.3 #4 default: project_lifetime is sufficient; no cleanup command.
        "retention": "project_lifetime",
        "redact": [],
    },
    "engine": {"version": "1.x", "mode": "v1"},
}


def _deep_merge(base, override):
    result = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        elif isinstance(value, list) and isinstance(result.get(key), list):
            merged = list(result[key])
            for item in value:
                if item not in merged:
                    merged.append(item)
            result[key] = merged
        else:
            result[key] = value
    return result


def load_workbench_config(workspace, *, path=None):
    """Load builtin defaults overlaid by ``<workspace>/workbench.yaml``."""
    ws = Path(workspace)
    config_path = Path(path) if path else ws / "workbench.yaml"
    project = dict(BUILTIN_CONFIG)
    if config_path.is_file():
        doc = load_yaml(config_path)
        if not isinstance(doc, dict):
            raise ValueError("workbench.yaml must be a mapping")
        schema = doc.get("schema")
        if schema != BUILTIN_CONFIG["schema"]:
            raise ValueError("Unsupported workbench.yaml schema: %s" % schema)
        project = _deep_merge(project, doc)
    order_report = validate_order((project.get("stages") or {}).get("order"))
    if not order_report["ok"]:
        raise ValueError("Invalid stages.order: %s" % "; ".join(order_report["errors"]))
    return project


def v2_enabled(config_or_flag):
    """Resolve the v2 engine flag without changing v1 default behaviour."""
    if config_or_flag is True:
        return True
    if isinstance(config_or_flag, dict):
        mode = ((config_or_flag.get("engine") or {}).get("mode") or "v1")
        return mode == "v2"
    return False
