"""Regression tests for Phase 1 logic alignment and Phase 2 collapsed checklist UI."""
import json
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

from conftest import pbi
import pbi_progress_model as pm


def _write_plan(workspace, item="REQ-201", *, pending=None, status="draft"):
    if not (workspace / "work-items" / item / "item.json").is_file():
        pbi.new_item(workspace, item, "指标口径与模型改造")
    folder = workspace / "work-items" / item
    plan = {
        "item": item,
        "title": "指标口径与模型改造",
        "status": status,
        "filters_and_scope": ["2026 Q1"],
        "visuals": [],
        "acceptance_checks": ["dscmd 校验通过"],
        "decisions": {
            "confirmed": [{"topic": "scope", "value": "含全渠道"}],
            "pending": pending if pending is not None else [],
        },
        "work_items": [{
            "id": "WI-1",
            "categories": [{
                "id": "CAT-1",
                "name": "销售基础指标",
                "folder": "Sales\\Base",
                "steps": [
                    {
                        "id": "S1",
                        "action": "add",
                        "kind": "measure",
                        "name": "Sales[Net Sales]",
                        "dax": "SUM(Sales[Amount])",
                        "description": "净销售额",
                    },
                    {
                        "id": "S2",
                        "action": "modify",
                        "kind": "measure",
                        "name": "Sales[Gross Sales]",
                        "dax": "SUM(Sales[Gross])",
                        "old_dax": "SUM(Sales[OldGross])",
                        "description": "毛销售额",
                    },
                ],
            }],
        }],
    }
    (folder / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return folder


def _attach_live_session(workspace, folder, item):
    spool = workspace / f"{item}-spool.jsonl"
    spool.write_text("", encoding="utf-8")
    (folder / "capsule-live.jsonl").write_text(
        json.dumps({"event": "task_started", "item": item, "title": "指标口径与模型改造"}) + "\n",
        encoding="utf-8",
    )
    (folder / "capsule-session.json").write_text(
        json.dumps({"spool": str(spool), "consumption_ack": False}),
        encoding="utf-8",
    )
    return spool


# ---------------------------------------------------------------------------
# Phase 1: CLI contract gates & capsule event precision
# ---------------------------------------------------------------------------

def test_apply_plan_confirm_blocks_unresolved_pending_decisions(workspace):
    folder = _write_plan(
        workspace, "REQ-201",
        pending=[{"topic": "returns", "question": "是否扣除退货?"}],
    )
    draft = pbi.apply_plan(workspace, "REQ-201", model_engine="manual")
    assert draft["ok"] is True
    assert draft["waiting_for_confirmation"] is True
    assert draft["confirmation_summary"]["pending_decisions_count"] == 1
    assert draft["confirmation_summary"]["step_count"] == 2
    assert draft["next_action"] == "ask_user_confirmation_then_run_apply_plan_confirm"

    blocked = pbi.apply_plan(workspace, "REQ-201", model_engine="manual", confirm=True)
    assert blocked["ok"] is False
    assert blocked["reason"] == "pending_decisions_unresolved"
    assert blocked["status"] == "draft"
    assert len(blocked["pending_decisions"]) == 1
    assert json.loads((folder / "spec.json").read_text(encoding="utf-8"))["status"] == "draft"


def test_apply_plan_manual_confirm_does_not_bulk_start_steps(workspace):
    folder = _write_plan(workspace, "REQ-202", pending=[])
    _attach_live_session(workspace, folder, "REQ-202")

    confirmed = pbi.apply_plan(workspace, "REQ-202", model_engine="manual", confirm=True)
    assert confirmed["ok"] is True
    assert confirmed["waiting_for_model_execution"] is True

    events = [
        json.loads(line)
        for line in (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert not any(ev.get("event") == "step_started" for ev in events)
    assert any(ev.get("event") == "phase_done" and ev.get("phase") == "plan" for ev in events)
    assert any(ev.get("event") == "phase_started" and ev.get("phase") == "model" for ev in events)


def test_capsule_step_supports_started_rejects_unknown_id_and_emits_progress(workspace):
    folder = _write_plan(workspace, "REQ-203", pending=[])
    _attach_live_session(workspace, folder, "REQ-203")

    unknown = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-203", live_start=False, resume=False,
        sync_plan=False, event_file=None, finish=False, force=False,
        step=["NO_SUCH_STEP"], status="done", phase=None, phase_status=None, reason=None,
    ))
    assert unknown["ok"] is False
    assert unknown["reason"] == "unknown_step_id"
    assert unknown["unknown_step_ids"] == ["NO_SUCH_STEP"]
    assert unknown["known_step_ids"] == ["S1", "S2"]

    started = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-203", live_start=False, resume=False,
        sync_plan=False, event_file=None, finish=False, force=False,
        step=["S1"], status="started", phase=None, phase_status=None, reason=None,
    ))
    assert started["ok"] is True

    done = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-203", live_start=False, resume=False,
        sync_plan=False, event_file=None, finish=False, force=False,
        step=["S1"], status="done", phase=None, phase_status=None, reason=None,
    ))
    assert done["ok"] is True

    events = [
        json.loads(line)
        for line in (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(ev["event"] == "step_started" and ev["step_id"] == "S1" for ev in events)
    assert any(ev["event"] == "step_done" and ev["step_id"] == "S1" for ev in events)
    progress = [ev for ev in events if ev["event"] == "phase_progress" and ev.get("phase") == "model"]
    assert progress and progress[-1]["done"] == 1 and progress[-1]["total"] == 2


def test_capsule_phase_started_and_fresh_task_start_events(workspace, monkeypatch):
    # Fresh headless start must not emit task_resumed
    started = pbi._task_command(SimpleNamespace(
        workspace=workspace, item="REQ-204", action="start",
        title="全新任务", task_mode="real", headless=True, reason=None,
    ))
    assert started["ok"] is True
    folder = workspace / "work-items" / "REQ-204"
    events = [
        json.loads(line)
        for line in (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert not any(ev["event"] == "task_resumed" for ev in events)

    # phase-status started works
    ph_res = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-204", live_start=False, resume=False,
        sync_plan=False, event_file=None, finish=False, force=False,
        step=None, status=None, phase="env", phase_status="started", reason=None,
    ))
    assert ph_res["ok"] is True
    events = [
        json.loads(line)
        for line in (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert events[-1]["event"] == "phase_started"
    assert events[-1]["phase"] == "env"


def test_task_finish_honestly_reports_warnings_for_uncompleted_steps(workspace):
    pbi._task_command(SimpleNamespace(
        workspace=workspace, item="REQ-205", action="start",
        title="诚实收尾", task_mode="real", headless=True, reason=None,
    ))
    folder = _write_plan(workspace, "REQ-205", pending=[])
    # Mark only S1 done; S2 remains uncompleted
    pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-205", live_start=False, resume=False,
        sync_plan=False, event_file=None, finish=False, force=False,
        step=["S1"], status="done", phase=None, phase_status=None, reason=None,
    ))
    finished = pbi._task_command(SimpleNamespace(
        workspace=workspace, item="REQ-205", action="finish",
        title=None, task_mode=None, headless=True, reason="user_close",
    ))
    assert finished["ok"] is True
    assert finished["warnings"]
    assert any("S2" in w for w in finished["warnings"])


def test_capsule_checklist_and_focus_cli_command(workspace):
    pbi._task_command(SimpleNamespace(
        workspace=workspace, item="REQ-206", action="start",
        title="清单驱动", task_mode="real", headless=True, reason=None,
    ))
    folder = workspace / "work-items" / "REQ-206"
    checklist_json = json.dumps([
        {"title": "环境与索引就绪", "status": "done"},
        {"title": "核对销售额度量口径", "status": "in_progress"},
        {"title": "DAX 校验与输出", "status": "pending"},
    ], ensure_ascii=False)
    res = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-206", live_start=False, resume=False,
        sync_plan=False, event_file=None, finish=False, force=False,
        step=None, status=None, phase=None, phase_status=None, reason=None,
        checklist=checklist_json, checklist_file=None, focus="核对销售额度量口径",
    ))
    assert res["ok"] is True
    events = [
        json.loads(line)
        for line in (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert events[-1]["event"] == "checklist_updated"
    assert events[-1]["focus"] == "核对销售额度量口径"
    assert len(events[-1]["steps"]) == 3


# ---------------------------------------------------------------------------
# Phase 1B & Phase 2: Qt TaskSession state sync, views & collapsed checklist
# ---------------------------------------------------------------------------

def test_qt_session_phase_planned_detail_clears_confirmation_on_step_and_shows_model_steps(workspace):
    pytest.importorskip("PySide6")
    import pbi_capsule_qt as qt

    folder = _write_plan(workspace, "REQ-207", pending=[])
    pbi.apply_plan(workspace, "REQ-207", model_engine="manual")

    events = []
    prev = pbi.PROGRESS._events
    pbi.PROGRESS.set_event_sink(events)
    try:
        pbi._emit_plan(folder)
    finally:
        pbi.PROGRESS.set_event_sink(prev)

    sess = qt.TaskSession("ws::REQ-207", "REQ-207", workspace=str(workspace))
    sess.apply_event({"event": "task_started", "title": "指标口径与模型改造"})
    for ev in events:
        sess.apply_event(ev)

    assert sess.phases["plan"]["detail"].get("awaiting_confirmation") is True
    assert sess.is_awaiting_plan_confirmation() is True

    # Even if spec.json wasn't refreshed yet, step_started must immediately clear awaiting_plan_confirmation
    # and auto-advance plan phase from pending -> done
    sess.apply_event({"event": "step_started", "step_id": "S1"})
    assert sess.is_awaiting_plan_confirmation() is False
    assert sess.phases["plan"]["status"] == "done"
    assert sess.phases["model"]["status"] == "running"

    host = qt.WorkbenchHubWindow.__new__(qt.WorkbenchHubWindow)
    host.expanded_tasks = {sess.key: True}
    host.selected_phases = {}
    host._manual_selected_phases = set()
    host._last_auto_phases = {}
    host.expanded_folders = {}
    host.expanded_steps = {}

    payload = host._serialize_session(sess)
    model_ph = next(ph for ph in payload["phases"] if ph["id"] == "model")
    assert len(model_ph["categories"]) == 1
    assert [st["id"] for st in model_ph["categories"][0]["steps"]] == ["S1", "S2"]
    assert payload["checklist_total"] == 4
    assert payload["checklist"][1]["status"] == "done"
    assert payload["checklist"][2]["status"] == "in_progress"


def test_derive_checklist_custom_override_and_pure_model_done_badge():
    pytest.importorskip("PySide6")
    import pbi_capsule_qt as qt

    # Pure model task done (visual_verified=False) must NOT say "已签收交付"
    html = qt.HUB_HTML
    assert "s.visual_verified ? '已签收交付' : '已完成'" in html

    sess = qt.TaskSession("ws::REQ-208", "REQ-208")
    sess.apply_event({"event": "task_started", "title": "自定义清单"})
    sess.apply_event({
        "event": "checklist_updated",
        "focus": "渲染 HTML 配色底图",
        "steps": [
            {"title": "升级脚本并生成配置表", "status": "done"},
            {"title": "渲染 HTML 配色底图", "status": "in_progress"},
            {"title": "校验配色与幂等性", "status": "pending"},
        ],
    })
    info = sess.build_checklist()
    assert info["focus_text"] == "渲染 HTML 配色底图"
    assert info["checklist_done"] == 1
    assert info["checklist_total"] == 3
    assert info["checklist"][1]["status"] == "in_progress"
    assert info["active_step"]["title"] == "渲染 HTML 配色底图"

    # active_step priority: failed > in_progress > pending > done
    failed_res = pm.derive_checklist({}, {}, {}, custom_checklist=[
        {"title": "步1", "status": "done"},
        {"title": "步2", "status": "in_progress"},
        {"title": "步3", "status": "failed"},
    ])
    assert failed_res["active_step"]["title"] == "步3"

    pending_res = pm.derive_checklist({}, {}, {}, custom_checklist=[
        {"title": "步1", "status": "done"},
        {"title": "步2", "status": "pending"},
    ])
    assert pending_res["active_step"]["title"] == "步2"

    done_res = pm.derive_checklist({}, {}, {}, custom_checklist=[
        {"title": "步1", "status": "done"},
        {"title": "步2", "status": "done"},
    ])
    assert done_res["active_step"]["title"] == "步2"


def test_collapsed_window_keeps_recent_finished_and_adapts_height(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    import pbi_capsule_qt as qt

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_ipc", lambda self: None)

    spool = tmp_path / "events.jsonl"
    spool.write_text("", encoding="utf-8")
    win = qt.WorkbenchHubWindow({"item": "REQ-COLL", "workspace": str(tmp_path), "spool": str(spool)})
    win.tick_timer.stop()
    win.poll_timer.stop()
    try:
        sess = win.sessions[win.session_order[0]]
        sess.apply_event({"event": "task_started", "title": "折叠态清单自适应测试"})
        sess.apply_event({
            "event": "checklist_updated",
            "steps": [
                {"title": "环境检查", "status": "done"},
                {"title": "方案确认", "status": "done"},
                {"title": "核心指标修改", "status": "done"},
                {"title": "DAX 对数校验", "status": "done"},
            ],
        })
        sess.apply_event({"event": "task_finished", "ok": True})

        win.collapsed = True
        win._apply_window_geometry(initial=False)
        shown = win._collapsed_sessions()
        assert len(shown) == 1
        assert shown[0].item_id == "REQ-COLL"
        assert 380 <= win.width() <= 460
        assert 110 <= win.height() <= 170
        assert "opacity:0.42" not in qt.HUB_HTML
        assert "stepFraction" in qt.HUB_HTML

        # Archiving clears the collapsed view back to idle pill
        sess.archived = True
        win._apply_window_geometry(initial=False)
        assert win._collapsed_sessions() == []
        assert win.height() == 66
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_plan_phase_separates_planned_status_and_amended_steps_from_model():
    pytest.importorskip("PySide6")
    import pbi_capsule_qt as qt

    sess = qt.TaskSession("ws::REQ-SEP", "REQ-SEP")
    sess.apply_event({"event": "task_started", "title": "方案与执行视图隔离"})
    sess.apply_event({"event": "phase_done", "phase": "plan"})
    sess.apply_event({
        "event": "goal_planned",
        "goal": {
            "work_items": [{
                "id": "WI-1", "phase": "plan",
                "categories": [{
                    "id": "cat1", "name": "核心指标", "phase": "plan", "execution_phase": "model",
                    "steps": [
                        {"id": "S1", "action": "add", "kind": "measure", "target": "毛利额", "phase": "plan", "execution_phase": "model"},
                        {"id": "S2", "action": "add", "kind": "relationship", "target": "临时关系", "phase": "plan", "execution_phase": "model", "amended": True},
                    ],
                }],
            }]
        },
    })
    sess.apply_event({"event": "phase_started", "phase": "model"})
    sess.apply_event({"event": "step_done", "step_id": "S1"})
    sess.apply_event({"event": "step_started", "step_id": "S2"})

    host = qt.WorkbenchHubWindow.__new__(qt.WorkbenchHubWindow)
    host.expanded_tasks = {sess.key: True}
    host.selected_phases = {}
    host._manual_selected_phases = set()
    host._last_auto_phases = {}
    host.expanded_folders = {}
    host.expanded_steps = {}

    payload = host._serialize_session(sess)
    plan_ph = next(ph for ph in payload["phases"] if ph["id"] == "plan")
    model_ph = next(ph for ph in payload["phases"] if ph["id"] == "model")

    plan_steps = plan_ph["categories"][0]["steps"]
    assert [st["id"] for st in plan_steps] == ["S1"]
    assert plan_steps[0]["status"] == "planned_confirmed"
    assert plan_steps[0]["amended"] is False

    model_steps = model_ph["categories"][0]["steps"]
    assert [(st["id"], st["status"], st["amended"]) for st in model_steps] == [
        ("S1", "done", False),
        ("S2", "running", True),
    ]


def test_apply_window_geometry_skips_redundant_resize_when_unchanged(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    import pbi_capsule_qt as qt

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_ipc", lambda self: None)

    spool = tmp_path / "events.jsonl"
    spool.write_text("", encoding="utf-8")
    win = qt.WorkbenchHubWindow({"item": "REQ-GEO", "workspace": str(tmp_path), "spool": str(spool)}, collapsed=True)
    win.tick_timer.stop()
    win.poll_timer.stop()
    try:
        resize_calls = []
        orig_resize = win.resize
        monkeypatch.setattr(win, "resize", lambda *a: (resize_calls.append(a), orig_resize(*a)))
        win._apply_window_geometry(initial=False)
        win._apply_window_geometry(initial=False)
        assert resize_calls == []
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_active_timer_pauses_during_pause_plan_confirmation_and_manual_visual(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    import pbi_capsule_qt as qt

    sess = qt.TaskSession("ws::REQ-TMR", "REQ-TMR")
    # 00:00 start -> 00:20 plan draft awaiting confirmation (20s active)
    sess.apply_event({"event": "task_started", "title": "计时测试", "time": "2026-12-18T10:00:00+00:00"})
    sess.apply_event({
        "event": "phase_planned", "phase": "plan",
        "detail": {"awaiting_confirmation": True, "summary_lines": ["方案待确认"]},
        "time": "2026-12-18T10:00:20+00:00",
    })
    assert sess.is_awaiting_plan_confirmation() is True
    assert sess.is_timer_running() is False
    assert sess.elapsed == 20

    # Wait 30 minutes while awaiting plan confirmation -> still 20s!
    sess.apply_event({"event": "phase_done", "phase": "plan", "time": "2026-12-18T10:30:20+00:00"})
    assert sess.is_timer_running() is True
    assert sess.elapsed == 20

    # Run model for 15s -> pause for 10m -> resume -> run 10s -> manual visual
    sess.apply_event({"event": "phase_started", "phase": "model", "time": "2026-12-18T10:30:20+00:00"})
    sess.apply_event({"event": "task_paused", "reason": "待复核", "time": "2026-12-18T10:30:35+00:00"})
    assert sess.is_timer_running() is False
    assert sess.elapsed == 35

    sess.apply_event({"event": "task_resumed", "time": "2026-12-18T10:40:35+00:00"})
    assert sess.is_timer_running() is True
    assert sess.elapsed == 35

    sess.apply_event({"event": "phase_done", "phase": "model", "time": "2026-12-18T10:40:45+00:00"})
    sess.apply_event({"event": "phase_manual", "phase": "visual", "reason": "待签收", "time": "2026-12-18T10:40:45+00:00"})
    assert sess.is_timer_running() is False
    assert sess.elapsed == 45

    # Replay session must never advance timer during _on_tick()
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_ipc", lambda self: None)
    replay_file = tmp_path / "task-events.json"
    replay_file.write_text(json.dumps({
        "events": [
            {"event": "task_started", "title": "回放", "time": "2026-12-18T10:00:00+00:00"},
            {"event": "phase_started", "phase": "model", "time": "2026-12-18T10:02:00+00:00"},
        ]
    }), encoding="utf-8")
    win = qt.WorkbenchHubWindow({"item": "REQ-REP", "replay": str(replay_file)}, collapsed=True)
    win.tick_timer.stop()
    win.poll_timer.stop()
    try:
        rep_sess = win.sessions[win.session_order[0]]
        assert rep_sess.is_replay is True
        assert rep_sess.elapsed == 120
        monkeypatch.setattr(qt.time, "time", lambda: 9999999999.0)
        win._on_tick()
        assert rep_sess.elapsed == 120
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_drag_to_edge_docks_vertical_cylinders_and_drag_out_restores_capsule(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication
    import pbi_capsule_qt as qt

    app = QApplication.instance() or QApplication([])
    state_file = tmp_path / "hub-state.json"
    monkeypatch.setattr(qt, "HUB_STATE_FILE", state_file)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_ipc", lambda self: None)

    spools = []
    for idx in range(3):
        sp = tmp_path / f"events_{idx}.jsonl"
        sp.write_text("", encoding="utf-8")
        spools.append(sp)

    win = qt.WorkbenchHubWindow({"item": "REQ-DOCK-1", "workspace": str(tmp_path), "spool": str(spools[0])}, collapsed=True)
    win.tick_timer.stop()
    win.poll_timer.stop()
    try:
        assert not hasattr(win.bridge, "toggleDock")
        assert win.edge_dock == "none"

        win.register_task({"item": "REQ-DOCK-2", "workspace": str(tmp_path), "spool": str(spools[1])})
        win.register_task({"item": "REQ-DOCK-3", "workspace": str(tmp_path), "spool": str(spools[2])})
        assert len(win._edge_sessions()) == 2

        screen = win.screen() or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()

        # Drag collapsed capsule near right edge -> docks as vertical 3D cylinders (max 2)
        win.move(geo.right() - win.width(), geo.top() + 100)
        win.bridge.dragEnd()
        assert win.edge_dock == "right"
        assert win.width() <= 56
        assert json.loads(state_file.read_text(encoding="utf-8"))["edge_dock"] == "right"

        # Drag outward >= 36px from right edge -> restores collapsed capsule continuously
        win.bridge.dragStart(500, 200)
        win.bridge.dragMove(450, 210)
        win.bridge.dragEnd()
        assert win.edge_dock == "none"
        assert win.width() >= 380

        # Drag near left edge -> docks on left edge
        win.move(geo.left(), geo.top() + 100)
        win.bridge.dragEnd()
        assert win.edge_dock == "left"
        assert win.x() <= geo.left()

        # Click cylinder -> undocks back to collapsed capsule
        win.bridge.undockFromEdge()
        assert win.edge_dock == "none"
        assert win.width() >= 380

        assert "VerticalCylinderLiquid" in qt.HUB_HTML
        assert "renderEdgeDocked" in qt.HUB_HTML
        assert "body.dark .cyl-pill" in qt.HUB_HTML
        assert "toggleDock" not in qt.HUB_HTML
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_inactive_unarchived_tasks_allow_archive_and_custom_phase_renders(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    import pbi_capsule_qt as qt

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_ipc", lambda self: None)

    spool = tmp_path / "events.jsonl"
    spool.write_text("", encoding="utf-8")
    win = qt.WorkbenchHubWindow({"item": "REQ-ARCH", "workspace": str(tmp_path), "spool": str(spool)}, collapsed=True)
    win.tick_timer.stop()
    win.poll_timer.stop()
    try:
        sess = next(iter(win.sessions.values()))
        # Freshly initialized task with no running phase/step -> can_archive is True
        assert sess.is_actively_running() is False
        assert win._serialize_session(sess)["can_archive"] is True

        # During plan awaiting confirmation -> NOT actively running -> can_archive is True
        sess.apply_event({"event": "task_started", "title": "方案待确认归档测试"})
        sess.apply_event({
            "event": "phase_planned", "phase": "plan",
            "detail": {"awaiting_confirmation": True, "summary_lines": ["待确认"]},
        })
        assert sess.is_actively_running() is False
        assert win._serialize_session(sess)["can_archive"] is True

        # Actively executing model step -> is_actively_running True -> can_archive False
        sess.apply_event({"event": "phase_started", "phase": "model"})
        assert sess.is_actively_running() is True
        assert win._serialize_session(sess)["can_archive"] is False

        # Custom phase placed after plan with custom title
        sess.apply_event({
            "event": "phase_done", "phase": "data_probe", "title": "源表探查", "after": "plan",
            "reason": "抽样校对一致",
        })
        ser = win._serialize_session(sess)
        phase_ids = [p["id"] for p in ser["phases"]]
        assert phase_ids == ["env", "plan", "data_probe", "model", "check"]
        probe = next(p for p in ser["phases"] if p["id"] == "data_probe")
        assert probe["title"] == "源表探查"
        assert probe["summary_lines"] == ["抽样校对一致"]

        # Finish without check executed -> session marked review instead of false done
        sess.apply_event({"event": "phase_done", "phase": "model"})
        sess.apply_event({"event": "task_finished", "ok": True, "check_executed": False})
        assert sess.status == "review"
        assert "check" in sess.current_text
        assert win._serialize_session(sess)["can_archive"] is True
        assert "s.can_archive" in qt.HUB_HTML
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_output_phase_always_last_and_open_output_file_guard(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    import pbi_capsule_qt as qt
    import pbi_progress_model as pm

    assert pm.get_effective_phase_order({"output": {"status": "done"}}) == [
        "env", "plan", "model", "check", "output"
    ]
    assert pm.get_effective_phase_order({
        "output": {"status": "done"},
        "visual": {"status": "done"},
        "custom_tail": {"status": "done"},
    }) == ["env", "plan", "model", "check", "visual", "custom_tail", "output"]

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_ipc", lambda self: None)

    out_file = tmp_path / "deliverable.md"
    out_file.write_text("# Deliverable\n", encoding="utf-8")
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("secret", encoding="utf-8")

    spool = tmp_path / "events.jsonl"
    spool.write_text("", encoding="utf-8")
    win = qt.WorkbenchHubWindow({"item": "REQ-OUT", "workspace": str(tmp_path), "spool": str(spool)}, collapsed=False)
    win.tick_timer.stop()
    win.poll_timer.stop()
    try:
        sess = next(iter(win.sessions.values()))
        sess.apply_event({"event": "task_started", "title": "产出打开测试"})
        sess.apply_event({
            "event": "phase_done",
            "phase": "output",
            "detail": {
                "summary_lines": ["自动归集 1 个产出文件"],
                "outputs": [{
                    "name": "deliverable.md",
                    "path": str(out_file),
                    "ext": "MD",
                    "source": "工作项产出",
                    "purpose": "Deliverable",
                }],
            },
        })
        ser = win._serialize_session(sess)
        assert [p["id"] for p in ser["phases"]] == ["env", "plan", "model", "check", "output"]
        assert ser["phases"][-1]["outputs"][0]["name"] == "deliverable.md"
        assert win._open_output_file(sess.key, str(out_file)) is True
        assert win._open_output_file(sess.key, str(outside_file)) is False
        assert win._open_output_file(sess.key, str(tmp_path / "missing.md")) is False
        assert "openOutputEl" in qt.HUB_HTML
        assert "body.dark .output-row" in qt.HUB_HTML
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_capsule_complexity_tracks_badges_and_auto_upgrade_event(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    import pbi_capsule_qt as qt

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(qt.WorkbenchHubWindow, "_setup_ipc", lambda self: None)

    spool = tmp_path / "events.jsonl"
    spool.write_text("", encoding="utf-8")
    win = qt.WorkbenchHubWindow({"item": "REQ-CX", "workspace": str(tmp_path), "spool": str(spool)}, collapsed=True)
    win.tick_timer.stop()
    win.poll_timer.stop()
    try:
        sess = next(iter(win.sessions.values()))
        sess.apply_event({"event": "task_started", "title": "定点调整度量", "complexity": "targeted"})
        sess.apply_event({"event": "phase_done", "phase": "check"})
        ser_targeted = win._serialize_session(sess)
        assert ser_targeted["complexity"] == "targeted"
        assert ser_targeted["complexity_label"] == "定点流"
        assert [p["id"] for p in ser_targeted["phases"]] == ["env", "model", "check"]
        assert ser_targeted["aqua"]["fishCount"] <= 2

        # Upgrade dynamically from targeted -> complex
        sess.apply_event({
            "event": "task_complexity_changed",
            "complexity": "complex",
            "reasons": ["包含表/列/关系等非度量对象"],
        })
        ser_complex = win._serialize_session(sess)
        assert ser_complex["complexity"] == "complex"
        assert ser_complex["complexity_label"] == "完整流"
        assert [p["id"] for p in ser_complex["phases"]] == ["env", "plan", "model", "check"]
        assert "自动升档为完整流" in ser_complex["complexity_notice"]

        # Light complexity renders 2-step track & fish cap 1
        sess.apply_event({"event": "task_started", "title": "轻量只读核对", "complexity": "light"})
        ser_light = win._serialize_session(sess)
        assert ser_light["complexity_label"] == "轻量"
        assert [p["id"] for p in ser_light["phases"]] == ["env", "check"]
        assert ser_light["aqua"]["fishCount"] <= 1
        assert "cx-dot" in qt.HUB_HTML
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()
