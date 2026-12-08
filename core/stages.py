"""Six-stage lifecycle model for M2 (architecture §6).

v1 remains the default engine. These are pure definitions used by the
``--engine=v2`` path; they never mutate v1 events or capsule state.
"""
STAGE_ORDER = ("scope", "discover", "plan", "execute", "verify", "accept")

STAGE_GOALS = {
    "scope": "需求与口径定稿",
    "discover": "理解项目现状",
    "plan": "计划可执行",
    "execute": "完成实际改动",
    "verify": "独立验证",
    "accept": "人工验收",
}

# Legacy phase -> (stage, compatibility mode)
PHASE_TO_STAGE = {
    "init": ("discover", "substep"),
    "refresh": ("discover", "substep"),
    "model": ("execute", "dual_write"),
    "mcp": ("execute", "dual_write"),
    "check": ("verify", "dual_write"),
    "visual": ("accept", "manual"),
}

# task_type -> stage requirement: required | light | optional | conditional | none
APPLICABILITY = {
    "feature": dict(scope="required", discover="required", plan="required",
                    execute="required", verify="required", accept="conditional"),
    "change": dict(scope="required", discover="required", plan="required",
                   execute="required", verify="required", accept="conditional"),
    "fix": dict(scope="light", discover="required", plan="optional",
                execute="required", verify="required", accept="conditional"),
    "refactor": dict(scope="required", discover="required", plan="required",
                     execute="required", verify="required", accept="conditional"),
    "investigate": dict(scope="required", discover="required", plan="optional",
                        execute="execute", verify="required", accept="required"),
    "visual": dict(scope="required", discover="optional", plan="required",
                   execute="required", verify="optional", accept="required"),
}


def stage_for_phase(phase):
    """Map a v1 phase to its v2 stage; unknown phases stay unmapped."""
    return PHASE_TO_STAGE.get(phase, (None, None))


def required_stages(task_type="change", affects_visual=False):
    """Return stages that must run for a task type / visual-impact pair."""
    matrix = APPLICABILITY.get(task_type, APPLICABILITY["change"])
    required = []
    for stage in STAGE_ORDER:
        level = matrix.get(stage, "required")
        if level in ("required", "execute", "light"):
            required.append(stage)
        elif level == "conditional" and stage == "accept" and affects_visual:
            required.append(stage)
    return required


def validate_order(order):
    """Check that a configured stage order is a legal subset of STAGE_ORDER."""
    if not isinstance(order, (list, tuple)):
        return {"ok": False, "errors": ["stages.order must be a list"]}
    errors = []
    seen = set()
    last = -1
    for item in order:
        if item not in STAGE_ORDER:
            errors.append("unknown stage: %s" % item)
            continue
        if item in seen:
            errors.append("duplicate stage: %s" % item)
        seen.add(item)
        rank = STAGE_ORDER.index(item)
        if rank < last:
            errors.append("stage out of order: %s" % item)
        last = max(last, rank)
    return {"ok": not errors, "errors": errors}
