"""Current floating-hub widgets and TaskSession, never a visible production hub."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTextEdit

import pbi_capsule_qt as capsule


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    monkeypatch.setattr(capsule, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(capsule.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(capsule.WorkbenchHubWindow, "_setup_ipc", lambda self: None)
    spool = tmp_path / "events.jsonl"
    spool.write_bytes(b"")
    widget = capsule.WorkbenchHubWindow({"item": "REQ-TEST", "workspace": str(tmp_path),
                                         "spool": str(spool)})
    widget.tick_timer.stop()
    widget.poll_timer.stop()
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def task(window):
    return window.sessions[window.session_order[0]]


def labels(widget):
    return [label.text() for label in widget.findChildren(QLabel)]


def append(window, *events):
    with capsule.Path(task(window).spool).open("ab") as stream:
        for event in events:
            stream.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
    window._on_poll()


def test_current_hub_geometry_resize_and_collapse(window, app):
    assert window.windowTitle() == "PBI Workbench"
    assert window.minimumWidth() == 420
    assert window.devicePixelRatioF() > 0
    window.resize(560, 650)
    app.processEvents()
    size = window.size()
    append(window, {"event": "task_started", "title": "当前任务"})
    assert window.size() == size
    window._toggle_collapse()
    assert window.collapsed and window.isVisible()
    assert "当前任务" in " ".join(labels(window))
    append(window, {"event": "phase_done", "phase": "init"})
    assert task(window).phases["init"]["status"] == "done"
    window._toggle_collapse()
    assert not window.collapsed
    assert window.size() == size


def test_step_updates_are_independent_and_render_status(window):
    append(window, {"event": "work_item_planned", "work_item": {
        "id": "REQ-TEST", "phase": "model", "steps": [
            {"id": "s1", "name": "销售额"}, {"id": "s2", "name": "客户数"}]}},
        {"event": "step_started", "step_id": "s1"})
    sess = task(window)
    assert sess.steps_by_id["s1"]["status"] == "running"
    assert sess.steps_by_id["s2"]["status"] == "pending"
    assert "执行中" in labels(window)
    append(window, {"event": "step_done", "step_id": "s1", "detail": {"result": 730}})
    assert sess.steps_by_id["s1"]["status"] == "done"
    assert sess.steps_by_id["s1"]["detail"]["result"] == 730
    assert sess.steps_by_id["s2"]["status"] == "pending"
    assert "已完成" in labels(window)


def test_scroll_position_survives_poll_and_expansion_state(window, app):
    sess = task(window)
    append(window, {"event": "work_item_planned", "work_item": {
        "id": "REQ-TEST", "phase": "model", "steps": [
            {"id": f"s{i}", "name": f"指标 {i}"} for i in range(50)]}})
    app.processEvents()
    bar = window.scroll_area.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(100)
    window.expanded_steps[f"{sess.key}:s1"] = True
    append(window, {"event": "step_done", "step_id": "s2"})
    app.processEvents()
    assert window.scroll_area.verticalScrollBar().value() == 100
    assert window.expanded_steps[f"{sess.key}:s1"]


def test_phase_summary_and_canonical_model_phase(window):
    summary = ["Desktop 状态: 未运行", "Git 状态: 工作区干净", "断链对比: 无新增断链"]
    append(window, {"event": "phase_done", "phase": "mcp",
                    "detail": {"summary_lines": summary}})
    assert task(window).phases["model"]["status"] == "done"
    assert "mcp" not in task(window).phases
    assert all(text in " ".join(labels(window)) for text in summary)


def test_elapsed_freezes_after_finish(window, monkeypatch):
    append(window, {"event": "task_started", "time": "2026-12-07T08:00:00+00:00"},
           {"event": "task_finished", "ok": True, "time": "2026-12-07T08:01:05+00:00"})
    assert task(window).elapsed == 65
    monkeypatch.setattr(capsule.time, "time", lambda: 9999999999)
    window._on_tick()
    assert task(window).elapsed == 65
    assert "01:05" in labels(window)


def test_escape_hides_without_stopping_polling(window, app):
    window.poll_timer.start(350)
    window.setFocus()
    QTest.keyClick(window, Qt.Key.Key_Escape)
    app.processEvents()
    assert not window.isVisible()
    assert window.poll_timer.isActive()
    append(window, {"event": "task_finished", "ok": True})
    assert task(window).status == "done"


def test_expand_code_details_and_copy(window, app):
    sess = task(window)
    append(window, {"event": "step_planned", "step": {
        "id": "s1", "name": "销售额", "description": "把销售额加起来", "dax": "SUM ( Sales[Amount] )"}})
    window.expanded_steps[f"{sess.key}:s1"] = True
    window._rebuild_ui()
    app.processEvents()
    assert "把销售额加起来" in labels(window)
    assert any(ed.toPlainText() == "SUM ( Sales[Amount] )" for ed in window.findChildren(QTextEdit))
    copy = next(btn for btn in window.findChildren(QPushButton) if btn.text() == "复制")
    QTest.mouseClick(copy, Qt.MouseButton.LeftButton)
    assert QApplication.clipboard().text() == "SUM ( Sales[Amount] )"


def test_replay_resolves_project_and_work_item_directories(window, tmp_path, monkeypatch):
    workspace = tmp_path / "PBI AI Workbench"
    work_item = workspace / "work-items" / "REQ-902"
    project = tmp_path / "Power BI Project"
    work_item.mkdir(parents=True)
    project.mkdir()
    (workspace / "workspace.json").write_text(json.dumps({"project": str(project)}), encoding="utf-8")
    replay = work_item / "task-events.json"
    replay.write_text(json.dumps({"events": [{"event": "task_started", "title": "重放任务"},
                                             {"event": "task_finished", "ok": True}]}), encoding="utf-8")
    window.register_task({"item": "replay", "replay": str(replay)})
    sess = task(window)
    assert sess.item_id == "REQ-902" and sess.status == "done"
    assert capsule.Path(sess.workspace) == workspace
    assert capsule.Path(sess.project_dir) == project
    opened = []
    monkeypatch.setattr(window, "_open_dir", opened.append)
    window._open_dir(sess.project_dir)
    window._open_item_dir(sess)
    assert opened == [str(project), str(work_item)]


def test_archive_restore_and_hide_use_only_isolated_state(window):
    sess = task(window)
    append(window, {"event": "task_finished", "ok": True})
    window._archive_all_finished()
    assert sess.archived
    assert sess.key in json.loads(capsule.HUB_STATE_FILE.read_text(encoding="utf-8"))["archived"]
    window._restore_task(sess.key)
    assert not sess.archived
    window._hide_task(sess.key)
    assert sess.hidden
    assert sess.key in json.loads(capsule.HUB_STATE_FILE.read_text(encoding="utf-8"))["hidden"]
