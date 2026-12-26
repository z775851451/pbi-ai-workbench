"""M5b tests: Capsule v2 multi-task view, visual conventions, and auto-close policy."""

from __future__ import annotations

import ast
import json
import threading
import time
from pathlib import Path

import pytest

import pbi_progress_model as pm
from conftest import build_workspace, pbi, write_csv
from core import events as core_events
from core import gateway as core_gateway


REPO_ROOT = Path(__file__).resolve().parent.parent


def _assert_unique_row_ids(rows):
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids)), f"duplicate row ids detected: {ids}"


def _make_gateway_request(tmp_path, ws, item_id, title, measure_name):
    actual = write_csv(tmp_path / f"{item_id}_actual.csv", [["key", "Metric"], ["A", "100"]])
    baseline = write_csv(tmp_path / f"{item_id}_baseline.csv", [["key", "Metric"], ["A", "100"]])
    return {
        "workspace": str(ws),
        "item": item_id,
        "title": title,
        "plan": {
            "version": 1,
            "item": item_id,
            "plan_ver": 1,
            "work_items": [
                {
                    "id": f"WI-{item_id}",
                    "phase": "mcp",
                    "title": f"建模变更 {item_id}",
                    "categories": [
                        {
                            "id": "C01",
                            "root": "Sales",
                            "name": "Sales Metrics",
                            "steps": [
                                {
                                    "id": f"M-{item_id}",
                                    "name": measure_name,
                                    "action": "add",
                                    "description": "核心度量口径",
                                }
                            ],
                        }
                    ],
                }
            ],
        },
        "actual": str(actual),
        "baseline": str(baseline),
        "keys": ["key"],
        "metrics": ["Metric"],
        "scope": "dev",
        "mcp_changes": {"1": [{"id": f"M-{item_id}", "target": measure_name, "action": "add"}]},
        "row_counts": [{"table": "Sales", "source_rows": 100, "model_rows": 100}],
        "evidence_gate": True,
    }


def test_m5b_no_ui_dependencies_and_no_tk_pump():
    """core/ and pbi_progress_model.py stay UI-free; no Apple Tk update() pump anywhere."""
    forbidden_ui = {"AppKit", "Foundation", "objc", "tkinter", "PySide6", "PyQt5", "PyQt6"}

    targets = [REPO_ROOT / "pbi_progress_model.py"] + sorted((REPO_ROOT / "core").glob("*.py"))
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_ui, f"{path.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_ui, f"{path.name} imports {node.module}"

    qt_src = (REPO_ROOT / "pbi_capsule_qt.py").read_text(encoding="utf-8")
    qt_tree = ast.parse(qt_src)
    for node in ast.walk(qt_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in {"tkinter", "AppKit"}
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in {"tkinter", "AppKit"}


def test_resolve_autoclose_seconds_policy():
    """Default autoclose is 30s; PBI_CAPSULE_AUTOCLOSE=0/false/off disables it."""
    assert pm.DEFAULT_AUTOCLOSE_SECONDS == 30.0
    assert pm.resolve_autoclose_seconds({}) == 30.0
    assert pm.resolve_autoclose_seconds({"PBI_CAPSULE_AUTOCLOSE": ""}) == 30.0
    assert pm.resolve_autoclose_seconds({"PBI_CAPSULE_AUTOCLOSE": "   "}) == 30.0

    for zero_val in ("0", "0.0", "-1", "false", "FALSE", "off", "no", "never"):
        assert pm.resolve_autoclose_seconds({"PBI_CAPSULE_AUTOCLOSE": zero_val}) == 0.0

    assert pm.resolve_autoclose_seconds({"PBI_CAPSULE_AUTOCLOSE": "12"}) == 12.0
    assert pm.resolve_autoclose_seconds({"PBI_CAPSULE_AUTOCLOSE": "45.5"}) == 45.5
    assert pm.resolve_autoclose_seconds({"PBI_CAPSULE_AUTOCLOSE": "not-a-number"}) == 30.0


def test_multitask_gateway_http_hub_same_screen_and_click_switch(tmp_path):
    """MultiTaskCapsuleModel follows multiple M4 gateway tasks on one screen with click-to-switch."""
    ws = build_workspace(tmp_path)
    gw = pbi.create_agent_gateway()

    server = core_gateway.create_http_server(gw, host="127.0.0.1", port=0)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        r1 = gw.submit_task(_make_gateway_request(tmp_path, ws, "REQ-501", "GMV 度量构建", "Sales[Total GMV]"))
        r2 = gw.submit_task(_make_gateway_request(tmp_path, ws, "REQ-502", "利润率指标核对", "Sales[Gross Margin %]"))
        assert r1["ok"] is True
        assert r2["ok"] is True

        follower = pm.GatewayEventFollower(
            f"http://127.0.0.1:{port}",
            workspace=str(ws),
            poll_interval=0.05,
        )
        multi = pm.MultiTaskCapsuleModel(env={})
        count = multi.follow(follower, timeout=10.0, stop_when_all_finished=True)
        assert count > 0

        items = multi.task_list_items()
        assert len(items) == 2
        item_ids = {it["item_id"] for it in items}
        assert item_ids == {"REQ-501", "REQ-502"}
        # Both gateway tasks emitted visual phase_manual -> ◌ (never green ✓)
        for it in items:
            assert it["has_manual"] is True
            assert it["icon"] == "◌"
            assert it["tone"] == "manual"

        # Exactly one active task is highlighted initially
        selected_items = [it for it in items if it["selected"]]
        assert len(selected_items) == 1
        assert selected_items[0]["highlighted"] is True
        first_key = selected_items[0]["key"]
        second_key = next(it["key"] for it in items if it["key"] != first_key)

        rows_before = multi.rows()
        _assert_unique_row_ids(rows_before)
        switcher_rows = [r for r in rows_before if r["kind"] == "task"]
        assert len(switcher_rows) == 2
        assert sum(1 for r in switcher_rows if r["selected"] and r["highlighted"]) == 1

        # Click-to-switch via row ID ("task:<key>")
        assert multi.handle_row_click("task:" + second_key) is True
        assert multi.active_task_key == second_key
        assert multi.active_model().item_id == multi.tasks[second_key].item_id

        items_after = multi.task_list_items()
        assert next(it for it in items_after if it["key"] == second_key)["selected"] is True
        assert next(it for it in items_after if it["key"] == first_key)["selected"] is False

        rows_after = multi.rows()
        _assert_unique_row_ids(rows_after)
        active_switcher = [r for r in rows_after if r["kind"] == "task" and r["selected"]]
        assert len(active_switcher) == 1
        assert active_switcher[0]["task_key"] == second_key

        # Switch back by item_id
        assert multi.select_task("REQ-501") is True
        assert multi.active_model().item_id == "REQ-501"
        assert multi.select_task("NON-EXISTENT") is False
    finally:
        server.shutdown()
        server.server_close()


def test_multitask_phase_manual_draws_dotted_circle_never_green_check():
    """phase_manual MUST render ◌ (tone='manual') and NEVER green ✓."""
    multi = pm.MultiTaskCapsuleModel(env={})
    events = [
        {
            "event": "task_started",
            "item": "REQ-601",
            "title": "视觉待签收任务",
            "time": "2026-12-25T01:00:00+00:00",
        },
        {
            "event": "phase_done",
            "item": "REQ-601",
            "phase": "env",
            "elapsed_seconds": 0.4,
            "time": "2026-12-25T01:00:01+00:00",
        },
        {
            "event": "phase_manual",
            "item": "REQ-601",
            "phase": "visual",
            "reason": "visual_verified=false",
            "detail": {"visual_verified": False},
            "time": "2026-12-25T01:00:03+00:00",
        },
        {
            "event": "task_finished",
            "item": "REQ-601",
            "ok": True,
            "time": "2026-12-25T01:00:05+00:00",
        },
    ]
    multi.apply_many(events)

    items = multi.task_list_items()
    assert len(items) == 1
    item = items[0]
    assert item["has_manual"] is True
    assert item["status"] == "manual"
    assert item["icon"] == "◌"
    assert item["tone"] == "manual"
    assert item["icon"] != "✓"
    assert item["tone"] != "done"
    assert "待人工确认" in item["status_line"]

    rows = multi.rows(include_task_list=True)
    _assert_unique_row_ids(rows)
    task_row = next(r for r in rows if r["kind"] == "task")
    assert task_row["icon"] == "◌"
    assert task_row["tone"] == "manual"

    visual_row = next(r for r in rows if r["id"] == "phase:visual")
    assert visual_row["icon"] == "◌"
    assert visual_row["tone"] == "manual"
    assert visual_row["icon"] != "✓"
    assert visual_row["tone"] != "done"


def test_multitask_task_finished_freezes_elapsed(monkeypatch):
    """task_finished freezes elapsed duration so time advancing does not drift it."""
    multi = pm.MultiTaskCapsuleModel(env={})
    env1 = core_events.envelope("task_started", event_id="T1:0", seq=0, source="gateway")
    env1["payload"] = {
        "event": "task_started",
        "item": "REQ-701",
        "title": "冻结耗时验证",
        "time": "2026-12-25T02:00:00+00:00",
    }
    env2 = core_events.envelope("task_finished", event_id="T1:1", seq=1, source="gateway")
    env2["payload"] = {
        "event": "task_finished",
        "item": "REQ-701",
        "ok": True,
        "time": "2026-12-25T02:00:12+00:00",
    }
    multi.apply(env1)
    multi.apply(env2)

    model = multi.active_model()
    assert model.finished is True
    frozen_sec = model.elapsed_seconds()
    assert frozen_sec == pytest.approx(12.0, abs=0.05)

    # Advance wall clock by 10 minutes — elapsed must remain frozen
    monkeypatch.setattr(pm.time, "time", lambda: model.finished_at + 600.0)
    assert model.elapsed_seconds() == pytest.approx(frozen_sec, abs=1e-6)
    assert multi.task_list_items()[0]["elapsed"] == "0:12"


def test_multitask_autoclose_default_30s_and_env_zero_persistent():
    """Success defaults to 30s autoclose; PBI_CAPSULE_AUTOCLOSE=0 stays resident; failure cancels."""
    # Case A: Default 30s after ALL tasks finish with ok=True
    m_default = pm.MultiTaskCapsuleModel(env={})
    assert m_default.autoclose_seconds == 30.0

    m_default.apply({"event": "task_started", "item": "REQ-801", "title": "任务A"}, now_ts=100.0)
    m_default.apply({"event": "task_started", "item": "REQ-802", "title": "任务B"}, now_ts=101.0)
    m_default.apply({"event": "task_finished", "item": "REQ-801", "ok": True}, now_ts=105.0)
    # Task B still running -> not armed yet
    assert m_default.autoclose_deadline is None
    assert m_default.should_autoclose(now_ts=200.0) is False

    # Task B succeeds -> armed for 110 + 30 = 140
    m_default.apply({"event": "task_finished", "item": "REQ-802", "ok": True}, now_ts=110.0)
    assert m_default.autoclose_deadline == pytest.approx(140.0)
    assert m_default.autoclose_remaining(now_ts=125.0) == pytest.approx(15.0)
    assert m_default.should_autoclose(now_ts=139.9) is False
    assert m_default.should_autoclose(now_ts=140.0) is True

    # New task arrives before close -> cancels deadline until it also succeeds
    m_default.apply({"event": "task_started", "item": "REQ-803", "title": "任务C"}, now_ts=130.0)
    assert m_default.autoclose_deadline is None
    assert m_default.should_autoclose(now_ts=200.0) is False

    # Case B: PBI_CAPSULE_AUTOCLOSE=0 stays resident
    m_persist = pm.MultiTaskCapsuleModel(env={"PBI_CAPSULE_AUTOCLOSE": "0"})
    assert m_persist.autoclose_seconds == 0.0
    m_persist.apply({"event": "task_started", "item": "REQ-811"}, now_ts=100.0)
    m_persist.apply({"event": "task_finished", "item": "REQ-811", "ok": True}, now_ts=110.0)
    assert m_persist.autoclose_deadline is None
    assert m_persist.autoclose_remaining(now_ts=500.0) is None
    assert m_persist.should_autoclose(now_ts=500.0) is False

    # Case C: Any failed task prevents auto-close
    m_fail = pm.MultiTaskCapsuleModel(env={})
    m_fail.apply({"event": "task_started", "item": "REQ-821"}, now_ts=100.0)
    m_fail.apply({"event": "task_finished", "item": "REQ-821", "ok": False}, now_ts=110.0)
    assert m_fail.autoclose_deadline is None
    assert m_fail.should_autoclose(now_ts=500.0) is False


def test_multitask_handle_row_click_toggles_only_active_task():
    """Clicking phase rows toggles only the selected task while preserving unique row IDs."""
    multi = pm.MultiTaskCapsuleModel(env={})
    multi.apply({"event": "task_started", "item": "REQ-901", "title": "任务一"})
    multi.apply({"event": "phase_started", "item": "REQ-901", "phase": "model"})
    multi.apply({"event": "task_started", "item": "REQ-902", "title": "任务二"})
    multi.apply({"event": "phase_started", "item": "REQ-902", "phase": "check"})

    assert multi.select_task("REQ-901") is True
    was_expanded = "model" in multi.tasks["REQ-901"].expanded
    assert multi.handle_row_click("phase:model") is True
    assert ("model" in multi.tasks["REQ-901"].expanded) is (not was_expanded)
    # Task 2's expansion set is untouched
    assert "check" in multi.tasks["REQ-902"].expanded
    _assert_unique_row_ids(multi.rows())


def test_capsule_qt_m5b_contract_static_and_ast():
    """Static/AST contract verification for pbi_capsule_qt.py M5b features (works headless)."""
    src = (REPO_ROOT / "pbi_capsule_qt.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    classes = {
        node.name: {
            item.name
            for item in node.body
            if isinstance(item, ast.FunctionDef)
        }
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }

    assert "selectTask" in classes["HubBridge"]
    assert {"select_task", "_refresh_autoclose", "_autoclose_remaining"}.issubset(
        classes["WorkbenchHubWindow"]
    )
    assert "is_timer_running" in classes["TaskSession"]

    # Visual & UX conventions in HUB_HTML
    assert ".task-switcher" in src
    assert ".task-pill.active" in src
    assert "bridge.selectTask" in src
    assert "else if (p.status === 'manual') txt = `◌ ${txt}`;" in src
    assert "s.visual_verified ? '已签收交付' : '已完成'" in src
    assert "resolve_autoclose_seconds" in src
    assert "self.finished" in src


def test_capsule_qt_m5b_runtime_when_pyside6_available(monkeypatch):
    """Runtime verification of TaskSession & WorkbenchHubWindow M5b helpers if PySide6 is present."""
    pytest.importorskip("PySide6")
    import pbi_capsule_qt as qt

    # 1. TaskSession freezes timer on task_finished
    sess1 = qt.TaskSession("ws::REQ-951", "REQ-951")
    sess1.apply_event({"event": "task_started", "title": "任务一", "time": "2026-12-25T03:00:00+00:00"})
    assert sess1.is_timer_running() is True
    sess1.apply_event({"event": "task_finished", "ok": True, "time": "2026-12-25T03:00:10+00:00"})
    assert sess1.finished is True
    assert sess1.is_timer_running() is False

    # 2. WorkbenchHubWindow select_task + _refresh_autoclose
    host = qt.WorkbenchHubWindow.__new__(qt.WorkbenchHubWindow)
    sess2 = qt.TaskSession("ws::REQ-952", "REQ-952")
    sess2.apply_event({"event": "task_started", "title": "任务二", "time": "2026-12-25T03:00:00+00:00"})
    sess2.apply_event({"event": "phase_manual", "phase": "visual", "reason": "visual_verified=false"})

    host.sessions = {sess1.key: sess1, sess2.key: sess2}
    host.session_order = [sess1.key, sess2.key]
    host.expanded_tasks = {sess1.key: True, sess2.key: False}
    host.selected_phases = {}
    host._manual_selected_phases = set()
    host._last_auto_phases = {}
    host.expanded_folders = {}
    host.expanded_steps = {}
    host.selected_task_key = sess1.key
    host.active_tab = "active"
    host._is_standby = False
    host._autoclose_seconds = 30.0
    host._autoclose_deadline = None
    host._push_state_to_web = lambda: None

    assert host.select_task(sess2.key) is True
    assert host.selected_task_key == sess2.key
    p1 = host._serialize_session(sess1)
    p2 = host._serialize_session(sess2)
    assert p1["selected"] is False
    assert p2["selected"] is True
    assert p2["has_manual"] is True
    assert p2["needs_attention"] is True

    # Auto-close waits until all tasks finish ok=True
    assert host._refresh_autoclose(now_ts=100.0) is False
    assert host._autoclose_deadline is None
    sess2.apply_event({"event": "task_finished", "ok": True, "time": "2026-12-25T03:00:15+00:00"})
    assert host._refresh_autoclose(now_ts=110.0) is False
    assert host._autoclose_deadline == pytest.approx(140.0)
    assert host._refresh_autoclose(now_ts=140.0) is True

    # PBI_CAPSULE_AUTOCLOSE=0 stays resident
    host._autoclose_seconds = pm.resolve_autoclose_seconds({"PBI_CAPSULE_AUTOCLOSE": "0"})
    assert host._refresh_autoclose(now_ts=500.0) is False
    assert host._autoclose_deadline is None


def test_multitask_same_item_id_across_distinct_workspaces_stays_isolated():
    """M5b hardening: same item_id in two different workspaces must not merge into one task."""
    multi = pm.MultiTaskCapsuleModel(env={})
    multi.apply({
        "event": "task_started", "workspace": "/tmp/ws-alpha",
        "item": "REQ-100", "title": "Alpha 任务",
    }, now_ts=10.0)
    multi.apply({
        "event": "task_started", "workspace": "/tmp/ws-beta",
        "item": "REQ-100", "title": "Beta 任务",
    }, now_ts=11.0)
    multi.apply({
        "event": "phase_done", "workspace": "/tmp/ws-alpha", "item": "REQ-100", "phase": "model",
    }, now_ts=12.0)
    multi.apply({
        "event": "phase_failed", "workspace": "/tmp/ws-beta", "item": "REQ-100", "phase": "check",
    }, now_ts=13.0)

    items = multi.task_list_items()
    assert len(items) == 2
    by_key = {it["key"]: it for it in items}
    assert set(by_key.keys()) == {"ws-alpha::REQ-100", "ws-beta::REQ-100"}
    assert by_key["ws-beta::REQ-100"]["status"] == "fail"
    assert by_key["ws-alpha::REQ-100"]["status"] != "fail"

    # Even if beta emits task_finished(ok=True), failed phase blocks autoclose
    multi.apply({"event": "task_finished", "workspace": "/tmp/ws-alpha", "item": "REQ-100", "ok": True}, now_ts=15.0)
    multi.apply({"event": "task_finished", "workspace": "/tmp/ws-beta", "item": "REQ-100", "ok": True}, now_ts=16.0)
    assert multi.autoclose_deadline is None
    assert multi.should_autoclose(now_ts=100.0) is False

    # Bare (workspace-less) task still upgrades cleanly when workspace is learned later
    m2 = pm.MultiTaskCapsuleModel(env={})
    m2.apply({"event": "task_started", "item": "REQ-200", "title": "Bare"})
    m2.apply({"event": "phase_done", "workspace": "/tmp/ws-gamma", "item": "REQ-200", "phase": "model"})
    assert len(m2.task_order) == 1
    assert m2.task_meta[m2.task_order[0]]["workspace"] == "/tmp/ws-gamma"


def test_capsule_qt_js_attr_escaping_contract():
    """M5b hardening: HUB_HTML uses jsAttr() for inline JS string arguments (quotes/backslashes)."""
    src = (REPO_ROOT / "pbi_capsule_qt.py").read_text(encoding="utf-8")
    assert "function jsAttr(s)" in src
    assert "onclick=\"bridge.selectTask('${kJs}')\"" in src
    assert "onclick=\"handleCardClick(event, '${kJs}')\"" in src
