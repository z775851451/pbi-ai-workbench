"""Event primitives for the L3 core (M1).

M1 provides the *interfaces* and v1-compatible readers only. The v2 envelope
and stage/phase double-write belong to M2 and are deliberately not enabled
here; emitting them now would break the frozen CLI snapshots.
"""
EVENT_TYPES = (
    "task_started", "goal_planned", "work_item_planned", "category_planned",
    "step_planned", "phase_started", "phase_progress", "phase_done",
    "phase_failed", "phase_manual", "round_started", "step_started",
    "step_done", "step_failed", "step_manual", "task_finished",
    "toggle_phase", "toggle_node",
    "evidence_collected", "gate_passed", "gate_failed",
)


def envelope(event, *, schema="pbi-workbench.event/v1", event_id=None,
             seq=None, actor=None, source="cli"):
    """Build an envelope without mutating the v1 event payload.

    The v1 CLI emits bare events; this helper is the seam M2 will use to wrap
    them. ``source``/``actor`` are kept as keyword-only to make adoption
    explicit rather than accidental.
    """
    if event not in EVENT_TYPES:
        raise ValueError("Unknown event type: %s" % event)
    return {
        "schema": schema,
        "event_id": event_id,
        "seq": seq,
        "actor": actor or {"kind": "system", "id": "legacy"},
        "source": source,
        "type": event,
    }


def read_events(document):
    """Yield events from a v1 task-events.json document.

    Tolerates legacy documents without ``schema_version``; does not inject
    fields into events (M1 behaviour must stay byte-identical).
    """
    if not isinstance(document, dict):
        return []
    return list(document.get("events") or [])


def fold_events(events, reducer, initial=None):
    """Left-fold events with ``reducer(state, event) -> state``."""
    state = initial
    for event in events:
        state = reducer(state, event)
    return state
