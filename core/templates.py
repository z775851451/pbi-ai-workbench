"""Task template resolution for M2 (architecture §8.3/§8.4)."""
from pathlib import Path

from .yaml import load as load_yaml

BUILTIN_DIR = Path(__file__).resolve().parent / "templates"


def _template_from_yaml(path):
    doc = load_yaml(path)
    if not isinstance(doc, dict):
        raise ValueError("template must be an object: %s" % path)
    return doc


def load_template(name, root=None):
    """Load a built-in or project-local template by id."""
    candidates = []
    if root:
        candidates.append(Path(root) / (name + ".yaml"))
    candidates.append(BUILTIN_DIR / (name + ".yaml"))
    for path in candidates:
        if path.is_file():
            return _template_from_yaml(path)
    raise FileNotFoundError("template not found: %s" % name)


def list_templates(root=None):
    names = set()
    for folder in ([Path(root)] if root else []) + [BUILTIN_DIR]:
        if folder.is_dir():
            names.update(path.stem for path in folder.glob("*.yaml"))
    return sorted(names)


def match_template(item, templates=None, root=None):
    """Score templates by explicit id, task_type, scope and priority."""
    meta = (item or {}).get("meta") or {}
    explicit = meta.get("template")
    if explicit:
        return load_template(explicit, root=root), "explicit"

    task_type = meta.get("task_type")
    scopes = set(meta.get("scope") or [])
    candidates = templates or [load_template(name, root=root)
                               for name in list_templates(root)]
    best, best_score = None, float("-inf")
    for template in candidates:
        match = template.get("match") or {}
        score = int(match.get("priority") or 0)
        if task_type and task_type in (match.get("task_type") or []):
            score += 10
        if scopes.intersection(match.get("scope_any") or []):
            score += 5
        if score > best_score:
            best, best_score = template, score
    if best is None:
        return load_template("default", root=root), "fallback"
    return best, "matched"


def template_stages(template):
    """Return stage requirement dict with built-in defaults filled in."""
    stages = dict(template.get("stages") or {})
    return stages


def template_dod(template):
    dod = template.get("dod") or {}
    return {
        "verifications": list(dod.get("verifications") or []),
        "evidence": list(dod.get("evidence") or []),
        "approvals": list(dod.get("approvals") or []),
    }
