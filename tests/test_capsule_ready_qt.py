"""Readiness receipts use offscreen widgets and isolated IPC names only."""
import json
import os
import sys
import uuid

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication

import pbi_capsule_qt as capsule


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def payload(tmp_path):
    spool = tmp_path / "events.jsonl"
    spool.write_text("", encoding="utf-8")
    return {"item": "REQ-READY", "workspace": str(tmp_path),
            "spool": str(spool), "ready_file": str(tmp_path / "ready.json"),
            "ready_token": "test-request-token"}


@pytest.fixture
def window(app, monkeypatch, tmp_path, payload):
    # Never bind the real hub name, create a tray icon or read user history.
    monkeypatch.setattr(capsule, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(capsule.WorkbenchHubWindow, "_setup_tray", lambda self: None)
    monkeypatch.setattr(capsule.WorkbenchHubWindow, "_setup_ipc", lambda self: None)
    widget = capsule.WorkbenchHubWindow(payload)
    yield widget
    widget.tick_timer.stop()
    widget.poll_timer.stop()
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_receipt_requires_registered_session_and_shown_window(window, payload):
    ready = capsule.Path(payload["ready_file"])
    assert not ready.exists()  # register_task in constructor is not readiness
    assert not window._acknowledge_ready(payload)
    assert not ready.exists()
    window.show()
    assert window._acknowledge_ready(payload)
    receipt = json.loads(ready.read_text(encoding="utf-8"))
    assert {key: receipt[key] for key in (
        "ok", "token", "protocol", "visible", "item", "spool")} == {
        "ok": True, "token": payload["ready_token"], "protocol": 2,
        "visible": True, "item": payload["item"], "spool": payload["spool"],
    }
    assert receipt["consumed_offset"] == 0
    assert capsule._parse_iso_ts(receipt["updated_at"]) is not None

    assert window.windowTitle() == "PBI Workbench"
    assert not ready.with_suffix(".json.tmp").exists()


def test_replay_request_acknowledges_resolved_work_item(window, tmp_path):
    workspace = tmp_path / "PBI AI Workbench"
    work_item = workspace / "work-items" / "REQ-902"
    work_item.mkdir(parents=True)
    replay = work_item / "task-events.json"
    replay.write_text(json.dumps({"events": []}), encoding="utf-8")
    request = {
        "command": "replay",
        "replay": str(replay),
        "ready_file": str(tmp_path / "replay-ready.json"),
        "ready_token": "replay-request-token",
    }

    window.register_task(request)
    window.show()
    assert window._acknowledge_ready(request)
    receipt = json.loads(capsule.Path(request["ready_file"]).read_text(encoding="utf-8"))
    assert receipt["token"] == request["ready_token"]
    assert receipt["visible"] is True


def test_ready_receipt_reports_only_consumed_complete_bytes(window, payload):
    spool = capsule.Path(payload["spool"])
    first = (json.dumps({"event": "task_started", "title": "中文任务"}, ensure_ascii=False) + "\n").encode("utf-8")
    partial = json.dumps({"event": "task_finished"}).encode("utf-8")
    spool.write_bytes(first + partial)
    window._on_poll()
    window.show()
    assert window._acknowledge_ready(payload)
    receipt = json.loads(capsule.Path(payload["ready_file"]).read_text(encoding="utf-8"))
    assert receipt["protocol"] == 2
    assert receipt["consumed_offset"] == len(first)
    assert receipt["consumed_offset"] < spool.stat().st_size


@pytest.mark.parametrize("changed", [
    {"item": "REQ-WRONG"}, {"spool": "other-events.jsonl"},
    {"workspace": "another-workspace"},
])
def test_wrong_session_never_acknowledged(window, payload, changed):
    window.show()
    assert not window._acknowledge_ready({**payload, **changed})
    assert not capsule.Path(payload["ready_file"]).exists()


def test_unregistered_request_cannot_borrow_another_session(window, payload):
    window.show()
    window.sessions.clear()
    assert not window._acknowledge_ready(payload)
    assert not capsule.Path(payload["ready_file"]).exists()


@pytest.mark.parametrize("changed", [
    {"token": "another-request"}, {"ok": False}, {"protocol": 1},
    {"visible": False}, {"item": "REQ-WRONG"}, {"spool": "wrong.jsonl"},
])
def test_forward_receipt_rejects_stale_or_wrong_fields(payload, changed):
    receipt = {"ok": True, "token": payload["ready_token"], "protocol": 2,
               "visible": True, "item": payload["item"], "spool": payload["spool"]}
    capsule._write_json(capsule.Path(payload["ready_file"]), {**receipt, **changed})
    assert not capsule._ready_matches(payload)


@pytest.fixture
def isolated_server(app, monkeypatch):
    name = "pbi-ready-test-" + uuid.uuid4().hex
    monkeypatch.setattr(capsule, "HUB_SERVER_NAME", name)
    server = QLocalServer()
    assert server.listen(name), server.errorString()
    yield server
    server.close()
    app.processEvents()


def test_forward_registers_restores_and_echoes_current_token(
        window, payload, isolated_server, monkeypatch):
    window.server = isolated_server
    isolated_server.newConnection.connect(window._on_ipc_connection)
    request = {**payload, "item": "REQ-FORWARDED", "ready_token": "forward-token"}
    monkeypatch.setattr(capsule, "HUB_READY_TIMEOUT", 0.5)
    assert not window.isVisible()
    assert capsule._try_forward_to_running_hub(request)
    assert window.isVisible()
    assert any(sess.item_id == "REQ-FORWARDED" and sess.spool == request["spool"]
               for sess in window.sessions.values())
    receipt = json.loads(capsule.Path(payload["ready_file"]).read_text(encoding="utf-8"))
    assert receipt["token"] == "forward-token"
    assert receipt["item"] == "REQ-FORWARDED"
    assert not capsule._ready_matches(payload)


def test_connected_legacy_hub_without_ack_is_failure_not_new_hub(
        app, payload, isolated_server, monkeypatch):
    received = []

    def ignore_ready_protocol():
        sock = isolated_server.nextPendingConnection()
        if not sock.bytesAvailable():
            sock.waitForReadyRead(100)
        received.append(json.loads(bytes(sock.readAll()).decode("utf-8")))
        sock.disconnectFromServer()
        sock.deleteLater()

    isolated_server.newConnection.connect(ignore_ready_protocol)
    monkeypatch.setattr(capsule, "HUB_READY_TIMEOUT", 0.08)
    with pytest.raises(RuntimeError, match="did not acknowledge UI readiness"):
        capsule._try_forward_to_running_hub(payload)
    assert received[0]["ready_token"] == payload["ready_token"]
    assert isolated_server.isListening()
    assert not capsule.Path(payload["ready_file"]).exists()


def test_forward_without_cli_receipt_still_requires_ack(
        window, payload, isolated_server, monkeypatch):
    window.server = isolated_server
    isolated_server.newConnection.connect(window._on_ipc_connection)
    request = {k: v for k, v in payload.items() if not k.startswith("ready_")}
    monkeypatch.setattr(capsule, "HUB_READY_TIMEOUT", 0.5)
    assert capsule._try_forward_to_running_hub(request)
    assert "ready_file" not in request  # helper does not mutate caller's payload
    assert not capsule.Path(payload["ready_file"]).exists()


def test_absent_hub_returns_false(app, payload, monkeypatch):
    monkeypatch.setattr(capsule, "HUB_SERVER_NAME", "pbi-no-hub-" + uuid.uuid4().hex)
    assert not capsule._try_forward_to_running_hub(payload)


def test_listener_failure_never_removes_existing_server(app, monkeypatch):
    calls = []

    class BusyServer:
        def __init__(self, parent):
            pass

        def listen(self, name):
            calls.append(("listen", name))
            return False

        def errorString(self):
            return "address in use"

        @staticmethod
        def removeServer(name):
            pytest.fail("must not unlink an existing listener")

    monkeypatch.setattr(capsule, "QLocalServer", BusyServer)
    host = capsule.WorkbenchHubWindow.__new__(capsule.WorkbenchHubWindow)
    capsule.QWidget.__init__(host)
    try:
        with pytest.raises(RuntimeError, match="was not replaced"):
            host._setup_ipc()
        assert calls == [("listen", capsule.HUB_SERVER_NAME)]
    finally:
        host.deleteLater()


def test_main_creates_application_before_forwarding(monkeypatch):
    calls = []

    class Application:
        @staticmethod
        def instance():
            return None

        def __init__(self, argv):
            calls.append("app")

    def forward(payload):
        assert calls == ["app"]
        assert payload["ready_file"] == "ready.json"
        assert payload["ready_token"] == "cli-token"
        calls.append("forward")
        return True

    monkeypatch.setattr(capsule, "QApplication", Application)
    monkeypatch.setattr(capsule, "_try_forward_to_running_hub", forward)
    monkeypatch.setattr(sys, "argv", ["pbi_capsule_qt.py", "--ready-file", "ready.json",
                                    "--ready-token", "cli-token"])
    assert capsule.main() == 0
    assert calls == ["app", "forward"]


def test_initial_main_acknowledges_only_after_show(app, monkeypatch, payload, tmp_path):
    widgets = []
    events = []
    original_window = capsule.WorkbenchHubWindow
    original_acknowledge = original_window._acknowledge_ready

    def acknowledge(self, request):
        assert self.isVisible()
        assert self.sessions
        events.append("ready")
        return original_acknowledge(self, request)

    def make_window(request):
        widget = original_window(request)
        widgets.append(widget)
        assert not capsule.Path(request["ready_file"]).exists()
        return widget

    monkeypatch.setattr(capsule, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(original_window, "_setup_tray", lambda self: None)
    monkeypatch.setattr(original_window, "_setup_ipc", lambda self: None)
    monkeypatch.setattr(original_window, "_acknowledge_ready", acknowledge)
    monkeypatch.setattr(capsule, "WorkbenchHubWindow", make_window)
    monkeypatch.setattr(capsule, "_try_forward_to_running_hub", lambda request: False)
    monkeypatch.setattr(capsule.QApplication, "exec", lambda self: events.append("exec") or 0)
    monkeypatch.setattr(sys, "argv", ["pbi_capsule_qt.py", "--item", payload["item"],
        "--workspace", payload["workspace"], "--spool", payload["spool"],
        "--ready-file", payload["ready_file"], "--ready-token", payload["ready_token"]])
    try:
        assert capsule.main() == 0
        assert events == ["ready", "exec"]
        assert capsule._ready_matches(payload)
    finally:
        for widget in widgets:
            widget.tick_timer.stop()
            widget.poll_timer.stop()
            widget.close()
            widget.deleteLater()
        app.processEvents()


def test_hub_protocol_name_is_versioned():
    assert capsule.HUB_SERVER_NAME == (os.environ.get("PBI_WORKBENCH_HUB_NAME") or "pbi-workbench-hub-v2")


def test_standby_mode_does_not_register_dummy_task_and_stays_hidden(app, monkeypatch, tmp_path):
    widgets = []
    ready_file = tmp_path / "standby-ready.json"
    original_window = capsule.WorkbenchHubWindow

    def make_window(request, *, standby=False):
        widget = original_window(request, standby=standby)
        widgets.append(widget)
        return widget

    monkeypatch.setattr(capsule, "HUB_STATE_FILE", tmp_path / "hub-state.json")
    monkeypatch.setattr(original_window, "_setup_tray", lambda self: None)
    monkeypatch.setattr(original_window, "_setup_ipc", lambda self: None)
    monkeypatch.setattr(capsule, "WorkbenchHubWindow", make_window)
    monkeypatch.setattr(capsule, "_try_forward_to_running_hub", lambda request: False)
    monkeypatch.setattr(capsule.QApplication, "exec", lambda self: 0)
    monkeypatch.setattr(sys, "argv", [
        "pbi_capsule_qt.py", "--standby",
        "--ready-file", str(ready_file), "--ready-token", "standby-tok",
    ])
    try:
        assert capsule.main() == 0
        assert len(widgets) == 1
        assert widgets[0].sessions == {}
        assert not widgets[0].isVisible()
        assert capsule._ready_matches({
            "standby": True, "ready_file": str(ready_file), "ready_token": "standby-tok",
        })
    finally:
        for widget in widgets:
            widget.tick_timer.stop()
            widget.poll_timer.stop()
            widget.close()
            widget.deleteLater()
        app.processEvents()


def test_standby_ipc_ping_acknowledges_without_dummy_session(
        window, isolated_server, tmp_path, monkeypatch):
    window.server = isolated_server
    isolated_server.newConnection.connect(window._on_ipc_connection)
    ready_file = tmp_path / "standby-ipc.json"
    request = {
        "standby": True,
        "ready_file": str(ready_file),
        "ready_token": "ping-tok",
    }
    monkeypatch.setattr(capsule, "HUB_READY_TIMEOUT", 0.5)
    before_keys = list(window.sessions.keys())
    assert not window.isVisible()
    assert capsule._try_forward_to_running_hub(request)
    assert list(window.sessions.keys()) == before_keys
    assert not window.isVisible()
    assert capsule._ready_matches(request)


def test_resume_same_spool_preserves_offset_and_elapsed(window, payload):
    spool = capsule.Path(payload["spool"])
    first = (json.dumps({"event": "task_started", "title": "保持偏移", "time": "2026-12-16T02:00:00+00:00"}, ensure_ascii=False) + "\n").encode("utf-8")
    second = (json.dumps({"event": "task_paused", "reason": "测试暂停", "time": "2026-12-16T02:00:10+00:00"}, ensure_ascii=False) + "\n").encode("utf-8")
    spool.write_bytes(first + second)
    window._on_poll()
    key = next(iter(window.sessions))
    sess = window.sessions[key]
    assert sess.file_offset == len(first + second)
    assert sess.elapsed == 10
    window.register_task(payload)
    assert sess.file_offset == len(first + second)
    assert sess.elapsed == 10
