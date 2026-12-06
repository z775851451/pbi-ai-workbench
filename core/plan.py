"""Plan document interfaces for the L3 core (M1).

The v1 CLI only reads plan.json and emits capsule events; it never generates
or strongly validates a plan. M1 exposes the validation seam (returning a
report rather than raising) so M2 can enable it without changing v1 behaviour.
"""
from pathlib import Path

from .fs import read_json
from .schema import SCHEMA_VERSION


def plan_document(item, work_items=None, plan_ver=1, **extra):
    """Build a minimal schema-versioned plan document shell.

    Not used by the v1 CLI itself; provided for agents/tools that generate
    plan.json so new documents carry the M0 placeholder.
    """
    doc = {
        "schema_version": SCHEMA_VERSION,
        "version": 1,
        "item": item,
        "plan_ver": plan_ver,
        "work_items": work_items or [],
    }
    doc.update(extra)
    return doc


def load_plan(folder):
    """Read plan.json permissively; missing/corrupt files yield ``{}``.

    This is the exact v1 ``_load_plan`` behaviour, now owned by core.
    """
    plan_path = Path(folder) / "plan.json"
    if not plan_path.is_file():
        return {}
    try:
        return read_json(plan_path)
    except (OSError, ValueError):
        return {}


def validate_plan(doc):
    """Structurally validate a plan document and return a report.

    M1 keeps this advisory: legacy (schema-less) documents are accepted as-is,
    and the report is the only output. M2 can promote failures to CLI errors.
    """
    errors = []
    if not isinstance(doc, dict):
        return {"ok": False, "errors": ["plan must be an object"]}
    seen = set()
    for index, work_item in enumerate(doc.get("work_items") or []):
        if not isinstance(work_item, dict):
            errors.append("work_items[%d] must be an object" % index)
            continue
        wi_id = work_item.get("id")
        if wi_id:
            if wi_id in seen:
                errors.append("duplicate work_item id: %s" % wi_id)
            seen.add(wi_id)
        for category in work_item.get("categories") or []:
            if not isinstance(category, dict):
                errors.append("category under %s must be an object" % wi_id)
                continue
            for step in category.get("steps") or []:
                if not isinstance(step, dict):
                    errors.append("step under %s must be an object" % category.get("id"))
                    continue
                step_id = step.get("id")
                if step_id:
                    if step_id in seen:
                        errors.append("duplicate step id: %s" % step_id)
                    seen.add(step_id)
    return {"ok": not errors, "errors": errors}
