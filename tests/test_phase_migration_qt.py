"""Current floating-hub phase compatibility, without starting a live hub or PBI."""
import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QLabel, QWidget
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
    assert sess.phases["model"]["name"] == "模型施工与 BPA"
    assert ev == original


def test_optional_phases_only_appear_when_planned_or_observed():
    sess = session()
    assert get_effective_phase_order(sess.phases) == PHASE_ORDER
    sess.apply_event({"event": "phase_planned", "phase": "report"})
    sess.apply_event({"event": "phase_done", "phase": "spec"})
    assert get_effective_phase_order(sess.phases) == [
        "init", "spec", "refresh", "model", "report", "check", "visual"]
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


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def card_host():
    # Build only the real card widgets; no singleton IPC, timers, tray or user state.
    host = WorkbenchHubWindow.__new__(WorkbenchHubWindow)
    QWidget.__init__(host)
    host.expanded_tasks = {"test::REQ-001": True}
    host.expanded_phases = {}
    host.expanded_folders = {}
    host.expanded_steps = {}
    return host


def test_current_card_renders_only_present_optional_phases(app):
    host = card_host()
    sess = session()
    card = host._build_task_card(sess, False)
    labels = [x.text() for x in card.findChildren(QLabel)]
    assert PHASE_TITLES["model"] in labels
    assert PHASE_TITLES["spec"] not in labels
    assert PHASE_TITLES["report"] not in labels
    card.deleteLater()
    sess.apply_event({"event": "phase_done", "phase": "report"})
    sess.apply_event({"event": "phase_planned", "phase": "spec"})
    card = host._build_task_card(sess, False)
    labels = [x.text() for x in card.findChildren(QLabel)]
    assert PHASE_TITLES["report"] in labels
    assert PHASE_TITLES["spec"] in labels
    card.deleteLater()
    host.deleteLater()
    app.processEvents()
