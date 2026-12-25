"""Event primitives for the L3 core (M1 / M3 / M5a).

Provides the canonical event type registry, v1/M3 envelope builder,
v1-compatible document reader, and unified M5a event-stream unwrapping for
gateway exports (``core.events.envelope``, JSON-RPC 2.0 ``task.event``
notifications, NDJSON/JSONL streams, and SSE ``text/event-stream`` frames).

Pure stdlib only; never imports UI libraries.
"""
import json
from pathlib import Path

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

    The v1 CLI emits bare events; this helper is the seam M2/M4 use to wrap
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


def unwrap_event(record):
    """Normalize any v1/M3/gateway event wrapper into a canonical event dict.

    Supported inputs:
    - Raw v1/M3 event dict: ``{"event": "phase_started", ...}``
    - ``core.events.envelope`` wrapper: ``{"schema": "pbi-workbench.event/v1",
      "type": "...", "payload": {...}, ...}``
    - JSON-RPC 2.0 notification from ``gateway stdio``:
      ``{"jsonrpc": "2.0", "method": "task.event", "params": {"event": ...}}``
    - CLI ``gateway submit --stream-events`` line: ``{"seq": 0, "event": {...}}``

    Returns ``None`` for non-event records (e.g. JSON-RPC responses).
    """
    if not isinstance(record, dict):
        return None

    # 1. JSON-RPC 2.0 notification from M4 gateway stdio
    if record.get("jsonrpc") == "2.0":
        if record.get("method") != "task.event":
            return None
        params = record.get("params")
        if not isinstance(params, dict):
            return None
        inner = unwrap_event(params.get("event"))
        if inner is None:
            return None
        if params.get("item") and not inner.get("item"):
            inner["item"] = params["item"]
        if params.get("workspace") and not inner.get("workspace"):
            inner["workspace"] = params["workspace"]
        if params.get("task_id") and not inner.get("task_id"):
            inner["task_id"] = params["task_id"]
        if params.get("seq") is not None and inner.get("seq") is None:
            inner["seq"] = params["seq"]
        inner.setdefault("source", "gateway")
        return inner

    # 2. Gateway --stream-events wrapper: {"seq": 0, "event": {...}}
    if isinstance(record.get("event"), dict):
        inner = unwrap_event(record["event"])
        if inner is None:
            return None
        if record.get("seq") is not None and inner.get("seq") is None:
            inner["seq"] = record["seq"]
        if record.get("item") and not inner.get("item"):
            inner["item"] = record["item"]
        if record.get("task_id") and not inner.get("task_id"):
            inner["task_id"] = record["task_id"]
        inner.setdefault("source", "gateway")
        return inner

    # 3. core.events.envelope wrapper: {"schema": "pbi-workbench.event/v1", "type": ..., "payload": {...}}
    if isinstance(record.get("payload"), dict) and (
        record.get("type") or str(record.get("schema", "")).startswith("pbi-workbench.event/")
    ):
        inner = dict(record["payload"])
        if not inner.get("event") and record.get("type"):
            inner["event"] = record["type"]
        if not isinstance(inner.get("event"), str) or not inner["event"]:
            return None
        for meta_key in ("task_id", "seq", "event_id", "actor", "source", "item", "workspace"):
            if record.get(meta_key) is not None and inner.get(meta_key) is None:
                inner[meta_key] = record[meta_key]
        return inner

    # 4. Bare envelope without payload (minimal type-only envelope)
    if (
        not record.get("event")
        and isinstance(record.get("type"), str)
        and str(record.get("schema", "")).startswith("pbi-workbench.event/")
    ):
        normalized = dict(record)
        normalized["event"] = record["type"]
        return normalized

    # 5. Raw v1 / M3 event dict
    if isinstance(record.get("event"), str) and record["event"]:
        return dict(record)

    return None


def parse_sse_lines(lines):
    """Parse SSE (``text/event-stream``) lines into unwrapped event dicts."""
    events = []
    frame_id = None
    frame_event = None
    data_lines = []

    def _flush():
        nonlocal frame_id, frame_event, data_lines
        if not data_lines:
            frame_id = None
            frame_event = None
            return
        raw_data = "\n".join(data_lines).strip()
        data_lines = []
        parsed = None
        try:
            parsed = json.loads(raw_data)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            ev = unwrap_event(parsed)
            if ev is None and frame_event:
                candidate = dict(parsed)
                candidate.setdefault("event", frame_event)
                ev = unwrap_event(candidate)
            if ev is not None:
                if frame_id is not None and ev.get("seq") is None:
                    try:
                        ev["seq"] = int(frame_id)
                    except ValueError:
                        pass
                ev.setdefault("source", "gateway")
                events.append(ev)
        frame_id = None
        frame_event = None

    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            _flush()
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if not sep:
            continue
        if value.startswith(" "):
            value = value[1:]
        if field == "id":
            frame_id = value
        elif field == "event":
            frame_event = value
        elif field == "data":
            data_lines.append(value)

    _flush()
    return events


def _inject_context(events, *, item=None, task_id=None, workspace=None):
    out = []
    for raw in events:
        ev = unwrap_event(raw)
        if ev is None:
            continue
        if item and not ev.get("item"):
            ev["item"] = item
        if task_id and not ev.get("task_id"):
            ev["task_id"] = task_id
        if workspace and not ev.get("workspace"):
            ev["workspace"] = workspace
        out.append(ev)
    return out


def _extract_from_object(doc):
    if isinstance(doc, list):
        return _inject_context(doc)
    if not isinstance(doc, dict):
        return []
    # JSON-RPC 2.0 response wrapper (e.g. saved task.events response)
    if doc.get("jsonrpc") == "2.0" and isinstance(doc.get("result"), dict):
        return _extract_from_object(doc["result"])
    # Document with events list (v1 task-events.json OR gateway get_events response)
    if isinstance(doc.get("events"), list):
        return _inject_context(
            doc["events"],
            item=doc.get("item"),
            task_id=doc.get("task_id"),
            workspace=doc.get("workspace"),
        )
    # Single event / notification / envelope object
    single = unwrap_event(doc)
    return [single] if single is not None else []


def extract_events_from_text(text):
    """Parse events from JSON document, JSON array, NDJSON/JSONL, or SSE text."""
    stripped = (text or "").strip()
    if not stripped:
        return []

    # Fast path: single JSON document or array
    if stripped[0] in ("{", "["):
        try:
            doc = json.loads(stripped)
            return _extract_from_object(doc)
        except ValueError:
            pass

    lines = text.splitlines()
    # SSE stream detection
    if any(line.startswith("data:") for line in lines):
        sse_events = parse_sse_lines(lines)
        if sse_events:
            return sse_events

    # NDJSON / JSONL fallback (spool, gateway events --jsonl, gateway stdio log)
    events = []
    for line in lines:
        chunk = line.strip()
        if not chunk:
            continue
        try:
            obj = json.loads(chunk)
        except ValueError:
            continue
        events.extend(_extract_from_object(obj))
    return events


def read_event_stream(source):
    """Read normalized events from a file path, dict, or list (v1 or gateway export)."""
    if source is None:
        return []
    if isinstance(source, (dict, list)):
        return _extract_from_object(source)
    path = Path(source)
    text = path.read_text(encoding="utf-8-sig")
    return extract_events_from_text(text)
