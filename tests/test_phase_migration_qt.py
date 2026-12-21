"""Current floating-hub phase compatibility, without starting a live hub or PBI."""
import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
pytest.importorskip("PySide6")
from pbi_capsule_qt import (
    TaskSession, WorkbenchHubWindow, PHASE_ORDER, PHASE_TITLES, KIND_LABELS,
    get_effective_phase_order,
)


def session():
    return TaskSession("test::REQ-001", "REQ-001")


@pytest.mark.parametrize("event,status", [
    ("phase_started", "running"), ("phase_done", "done"),
    ("phase_failed", "failed"), ("phase_manual", "manual"),
])
def test_legacy_events_use_single_canonical_model_phase(event, status):
    sess = session()
    ev = {"event": event, "phase": "mcp", "detail": {"summary_lines": ["BPA: 1"]}}
    original = copy.deepcopy(ev)
    sess.apply_event(ev)
    assert sess.phases["model"]["status"] == status
    assert "mcp" not in sess.phases
    assert sess.phases["model"]["name"] == "模型修改与质检"
    assert ev == original


def test_optional_phases_only_appear_when_planned_or_observed():
    sess = session()
    assert get_effective_phase_order(sess.phases) == PHASE_ORDER
    sess.apply_event({"event": "phase_planned", "phase": "report"})
    sess.apply_event({"event": "phase_done", "phase": "spec"})
    assert get_effective_phase_order(sess.phases) == [
        "env", "spec", "refresh", "plan", "model", "report", "check"]
    assert sess.phases["spec"]["status"] == "done"
    assert sess.phases["report"]["status"] == "pending"


@pytest.mark.parametrize("items", [
    [("mcp", {"status": "done"}), ("model", {"status": "pending"})],
    [("model", {"status": "pending"}), ("mcp", {"status": "done"})],
])
def test_legacy_state_snapshot_keeps_meaningful_status(items):
    sess = session()
    document = {"phases": dict(items)}
    original = copy.deepcopy(document)
    sess.apply_document(document)
    assert sess.phases["model"]["status"] == "done"
    assert sess.phases["model"]["name"] == PHASE_TITLES["model"]
    assert "mcp" not in sess.phases
    assert document == original


def test_state_and_event_replay_accept_old_phase():
    sess = session()
    sess.apply_document({"phases": {"mcp": {"state": "fail"}}, "events": [
        {"event": "phase_done", "phase": "mcp"},
        {"event": "phase_done", "phase": "report"},
    ]})
    assert sess.phases["model"]["status"] == "done"
    assert sess.phases["report"]["status"] == "done"


def test_plans_route_report_categories_and_deduplicate_nested_events():
    sess = session()
    work_item = {"id": "WI-1", "phase": "report", "categories": [{
        "id": "CAT-1", "folder": "Report Layout", "steps": [{
            "id": "S-1", "kind": "visual", "target": "视觉对象 A",
        }],
    }]}
    for _ in range(2):
        sess.apply_event({"event": "goal_planned", "goal": {"work_items": [work_item]}})
        sess.apply_event({"event": "work_item_planned", "work_item": work_item})
    assert sess.categories["CAT-1"]["phase"] == "report"
    assert len(sess.categories["CAT-1"]["steps"]) == 1
    assert sess.steps_by_id["S-1"]["kind"] == "visual"
    assert "report" in get_effective_phase_order(sess.phases)


def test_plan_revision_updates_existing_steps_and_removes_stale_steps():
    sess = session()
    sess.apply_event({"event": "goal_planned", "goal": {"work_items": [{
        "id": "WI-1", "phase": "plan", "steps": [
            {"id": "S-1", "phase": "plan", "target": "指标 A", "dax": "1"},
            {"id": "S-2", "phase": "plan", "target": "指标 B", "dax": "2"},
        ],
    }]}})
    sess.apply_event({"event": "step_done", "step_id": "S-1"})
    sess.apply_event({"event": "goal_planned", "goal": {"work_items": [{
        "id": "WI-1", "phase": "plan", "steps": [
            {"id": "S-1", "phase": "plan", "target": "指标 A", "dax": "1 + 1"},
            {"id": "S-3", "phase": "model", "target": "临时关系",
             "amended": True},
        ],
    }]}})

    assert set(sess.steps_by_id) == {"S-1", "S-3"}
    assert sess.steps_by_id["S-1"]["dax"] == "1 + 1"
    assert sess.steps_by_id["S-1"]["status"] == "done"
    assert sess.steps_by_id["S-3"]["amended"] is True
    assert len(sess.categories["default"]["steps"]) == 2


def test_legacy_plan_category_uses_model_and_new_object_labels():
    sess = session()
    sess.apply_event({"event": "work_item_planned", "work_item": {
        "id": "OLD", "phase": "mcp", "steps": [{"id": "col", "kind": "column"}],
    }})
    assert sess.categories["default"]["phase"] == "model"
    assert KIND_LABELS["column"] == "列"
    assert set(KIND_LABELS) >= {
        "measure", "column", "calculation_group", "relationship", "table",
        "partition", "role", "parameter", "hierarchy", "page", "visual", "filter", "bookmark",
    }


def hub_state_host():
    host = WorkbenchHubWindow.__new__(WorkbenchHubWindow)
    host.expanded_tasks = {}
    host.selected_phases = {}
    host.expanded_folders = {}
    host.expanded_steps = {}
    return host


def test_hub_payload_contains_only_present_optional_phases():
    host = hub_state_host()
    sess = session()
    payload = host._serialize_session(sess)
    phase_ids = [phase["id"] for phase in payload["phases"]]
    assert "model" in phase_ids
    assert "spec" not in phase_ids
    assert "report" not in phase_ids
    assert "visual" not in phase_ids

    sess.apply_event({"event": "phase_done", "phase": "report"})
    sess.apply_event({"event": "phase_planned", "phase": "spec"})
    payload = host._serialize_session(sess)
    phase_ids = [phase["id"] for phase in payload["phases"]]
    assert "report" in phase_ids
    assert "spec" in phase_ids
    assert next(phase for phase in payload["phases"]
                if phase["id"] == "report")["title"] == PHASE_TITLES["report"]
