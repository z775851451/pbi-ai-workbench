"""Task modes and byte-accurate consumption receipts with offscreen Qt only."""
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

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
    widget = capsule.WorkbenchHubWindow({"item": "REQ-MODE", "workspace": str(tmp_path),
                                         "spool": str(spool)})
    widget.tick_timer.stop()
    widget.poll_timer.stop()
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def session(window):
    return window.sessions[window.session_order[0]]


def encode(event):
    return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")


def append(window, *events):
    with Path(session(window).spool).open("ab") as fh:
        for event in events:
            fh.write(encode(event))
    window._on_poll()


def texts(window):
    return [label.text() for label in window.findChildren(QLabel)]


@pytest.mark.parametrize("mode,label", [("real", "真实执行"), ("simulation", "模拟执行"),
                                        ("repair", "修复执行")])
def test_first_class_task_mode_label_and_changes(window, mode, label):
    sess = session(window)
    append(window, {"event": "task_started", "task_mode": mode})
    assert sess.task_mode == mode
    assert label in texts(window)
    append(window, {"event": "task_mode_changed", "task_mode": "repair"})
    assert sess.task_mode == "repair"
    assert "修复执行" in " ".join(texts(window))
    assert sess.is_simulation is (mode == "simulation")


@pytest.mark.parametrize("finish", [{"simulation": True}, {"detail": {"simulation": True}}, {}])
def test_simulation_finish_never_means_acceptance(window, finish):
    sess = session(window)
    append(window, {"event": "task_started", "task_mode": "simulation" if not finish else "real"},
           {"event": "phase_manual", "phase": "visual"},
           {"event": "task_finished", "ok": True, **finish})
    assert sess.status == "simulated"
    assert sess.current_text == "模拟完成，非真实验收"
    window.expanded_phases[f"{sess.key}:visual"] = True
    window._rebuild_ui()
    assert not any("签收" in b.text() for b in window.findChildren(QPushButton))
    assert not sess.mark_visual_signed_off()
    assert not sess.visual_verified
    window._signoff_task(sess)
    assert sess.status == "simulated" and not sess.visual_verified
    assert not (Path(sess.workspace) / "work-items" / sess.item_id / "spec.json").exists()


def test_simulation_phase_and_step_preserve_done_semantics_without_real_acceptance(window):
    sess = session(window)
    append(window, {"event": "step_planned", "step": {"id": "s", "name": "模拟指标"}},
           {"event": "step_done", "step_id": "s", "detail": {"simulation": True}},
           {"event": "phase_done", "phase": "model", "elapsed_seconds": 1.2,
            "detail": {"simulation": True}})
    assert sess.steps_by_id["s"]["status"] == "done"
    assert sess.phases["model"]["status"] == "done"
    assert sess.phases["model"]["time"] == "模拟完成"
    assert texts(window).count("模拟完成") >= 2
    assert "模拟完成" in sess.current_text
    assert not sess.mark_visual_signed_off()


def test_explicit_resume_updates_paused_ui_without_resetting_history(window):
    sess = session(window)
    append(window, {"event": "task_started", "task_mode": "real"},
           {"event": "phase_done", "phase": "init"},
           {"event": "task_paused", "reason": "检查状态"})
    assert sess.status == "paused"
    append(window, {"event": "task_resumed"})
    assert sess.status == "running"
    assert sess.phases["init"]["status"] == "done"
    assert "恢复" in sess.current_text


def test_real_finish_with_uncompleted_steps_does_not_claim_success(window):
    sess = session(window)
    append(window, {"event": "step_planned", "step": {"id": "pending", "name": "未执行"}},
           {"event": "task_finished", "ok": True})
    assert sess.status == "review"
    assert "仍有步骤未完成" in sess.current_text
    assert sess.steps_by_id["pending"]["status"] == "pending"


def test_real_manual_visual_still_allows_signoff(window):
    sess = session(window)
    append(window, {"event": "task_started", "task_mode": "real"},
           {"event": "phase_manual", "phase": "visual"}, {"event": "task_finished", "ok": True})
    window.expanded_phases[f"{sess.key}:visual"] = True
    window._rebuild_ui()
    assert any("签收" in b.text() for b in window.findChildren(QPushButton))
    assert sess.mark_visual_signed_off()
    assert sess.status == "done" and sess.visual_verified
    spec = Path(sess.workspace) / "work-items" / sess.item_id / "spec.json"
    assert json.loads(spec.read_text(encoding="utf-8"))["visual_verified"] is True


def test_simulation_cannot_change_existing_acceptance_file(window):
    sess = session(window)
    spec = Path(sess.workspace) / "work-items" / sess.item_id / "spec.json"
    spec.parent.mkdir(parents=True)
    original = '{"visual_verified": false, "status": "in_progress"}'
    spec.write_text(original, encoding="utf-8")
    append(window, {"event": "task_started", "task_mode": "simulation"})
    assert not sess.mark_visual_signed_off()
    assert spec.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("event,status,word", [("task_paused", "paused", "暂停"),
                                              ("task_stopped", "cancelled", "停止")])
def test_pause_stop_are_not_success_and_freeze_timer(window, monkeypatch, event, status, word):
    sess = session(window)
    append(window, {"event": "task_started", "time": "2026-12-07T08:00:00+00:00"},
           {"event": event, "reason": "用户要求", "time": "2026-12-07T08:00:12+00:00"})
    assert sess.status == status
    assert word in sess.current_text and "用户要求" in sess.current_text
    assert "未完成" in sess.current_text
    monkeypatch.setattr(capsule.time, "time", lambda: 9999999999)
    window._on_tick()
    assert sess.elapsed == 12


def test_binary_poll_waits_for_complete_newline_and_utf8(tmp_path):
    spool = tmp_path / "stream.jsonl"
    sess = capsule.TaskSession("local::TASK", "TASK", spool=str(spool))
    record = encode({"event": "task_started", "title": "独立需求"})
    split = record.index("独".encode("utf-8")) + 1
    spool.write_bytes(record[:split])
    assert not sess.poll_events()
    assert sess.file_offset == 0
    with spool.open("ab") as fh:
        fh.write(record[split:-1])
    assert not sess.poll_events()  # valid JSON still needs the terminating newline
    assert sess.file_offset == 0
    with spool.open("ab") as fh:
        fh.write(record[-1:])
    assert sess.poll_events()
    assert sess.title == "独立需求" and sess.file_offset == len(record)
    assert not sess.poll_events()


def test_poll_advances_bytes_for_blank_invalid_and_complete_records_only(tmp_path):
    spool = tmp_path / "stream.jsonl"
    first = encode({"event": "task_started", "title": "中文"}).replace(b"\n", b"\r\n")
    second = encode({"event": "task_finished", "ok": True})
    prefix = b"\ninvalid\n\xff\n[]\n" + first
    spool.write_bytes(prefix + second[:-1])
    sess = capsule.TaskSession("local::TASK", "TASK", spool=str(spool))
    assert sess.poll_events()
    assert sess.file_offset == len(prefix)
    assert sess.status == "running"
    with spool.open("ab") as fh:
        fh.write(b"\n")
    assert sess.poll_events()
    assert sess.file_offset == len(prefix + second)
    assert sess.status == "done"


def test_truncated_spool_restarts_byte_cursor_without_old_pending_receipts(tmp_path):
    spool = tmp_path / "stream.jsonl"
    receipt = tmp_path / "old.json"
    spool.write_bytes(encode({"event": "task_started", "title": "原任务" * 20,
                              "receipt_file": str(receipt), "receipt_token": "old"}))
    sess = capsule.TaskSession("local::TASK", "TASK", spool=str(spool))
    assert sess.poll_events() and sess.pending_receipts
    replacement = encode({"event": "task_started", "title": "新任务"})
    spool.write_bytes(replacement)
    assert sess.poll_events()
    assert sess.file_offset == len(replacement) and sess.title == "新任务"
    assert not sess.pending_receipts and not receipt.exists()


@pytest.mark.parametrize("marker", [{"receipt_file": "unused.json"}, {"receipt_token": "unused"}])
def test_incomplete_receipt_marker_never_schedules_ack(tmp_path, marker):
    spool = tmp_path / "stream.jsonl"
    spool.write_bytes(encode({"event": "task_finished", **marker}))
    sess = capsule.TaskSession("local::TASK", "TASK", spool=str(spool))
    assert sess.poll_events()
    assert not sess.pending_receipts


def test_state_only_poll_or_direct_apply_never_writes_receipt(tmp_path):
    receipt = tmp_path / "consumed.json"
    spool = tmp_path / "stream.jsonl"
    event = {"event": "task_finished", "receipt_file": str(receipt), "receipt_token": "state-only"}
    spool.write_bytes(encode(event))
    sess = capsule.TaskSession("local::TASK", "TASK", spool=str(spool))
    sess.apply_event(event)
    assert not receipt.exists()
    assert sess.poll_events()
    assert sess.status == "done" and sess.pending_receipts
    assert not receipt.exists()


def test_window_receipt_is_atomic_and_written_after_apply_and_render(window, tmp_path, monkeypatch):
    sess = session(window)
    receipt = tmp_path / "consumed.json"
    original = capsule._write_json
    checked = []

    def write(path, data):
        if path == receipt:
            assert sess.status == "simulated"
            assert "模拟完成，非真实验收" in " ".join(texts(window))
            checked.append(data)
        return original(path, data)

    monkeypatch.setattr(capsule, "_write_json", write)
    append(window, {"event": "task_started", "task_mode": "simulation", "title": "模拟验证"},
           {"event": "task_finished", "simulation": True, "receipt_file": str(receipt),
            "receipt_token": "final-token"})
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert checked
    assert data == checked[-1]
    assert data["ok"] is True and data["protocol"] == 2 and data["visible"] is True
    assert data["token"] == "final-token" and data["item"] == sess.item_id
    assert data["spool"] == sess.spool
    assert data["consumed_offset"] == Path(sess.spool).stat().st_size == sess.file_offset
    assert data["status"] == "simulated" and data["task_mode"] == "simulation"
    assert capsule._parse_iso_ts(data["updated_at"]) is not None
    assert not receipt.with_suffix(".json.tmp").exists()


def test_receipts_for_each_marked_event_and_partial_final_record(window, tmp_path):
    sess = session(window)
    first_receipt = tmp_path / "first.json"
    final_receipt = tmp_path / "final.json"
    first = encode({"event": "task_started", "title": "字节偏移", "receipt_file": str(first_receipt),
                    "receipt_token": "first"})
    final = encode({"event": "task_finished", "receipt_file": str(final_receipt), "receipt_token": "last"})
    Path(sess.spool).write_bytes(first + final[:-1])
    window._on_poll()
    assert json.loads(first_receipt.read_text(encoding="utf-8"))["consumed_offset"] == len(first)
    assert not final_receipt.exists()
    with Path(sess.spool).open("ab") as fh:
        fh.write(b"\n")
    window._on_poll()
    assert json.loads(final_receipt.read_text(encoding="utf-8"))["consumed_offset"] == len(first + final)


def test_hidden_window_receipt_is_honest_and_can_be_refreshed_on_restore(window, tmp_path):
    receipt = tmp_path / "hidden.json"
    window.hide()
    append(window, {"event": "task_finished", "receipt_file": str(receipt), "receipt_token": "hidden"})
    assert json.loads(receipt.read_text(encoding="utf-8"))["visible"] is False
    assert session(window).pending_receipts
    window._restore_from_tray()
    assert json.loads(receipt.read_text(encoding="utf-8"))["visible"] is True
    assert not session(window).pending_receipts


def test_register_preexisting_spool_receipt_needs_window_not_state_only(window, tmp_path):
    spool = tmp_path / "preexisting.jsonl"
    receipt = tmp_path / "preexisting.json"
    spool.write_bytes(encode({"event": "task_finished", "receipt_file": str(receipt),
                              "receipt_token": "preexisting"}))
    window.register_task({"item": "REQ-EXISTING", "spool": str(spool)})
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data["item"] == "REQ-EXISTING"
    assert data["visible"] is True
    assert data["consumed_offset"] == spool.stat().st_size


def test_window_renders_pending_events_even_if_session_was_polled_first(window, tmp_path, monkeypatch):
    sess = session(window)
    receipt = tmp_path / "prepolled.json"
    Path(sess.spool).write_bytes(encode({"event": "task_finished", "simulation": True,
                                        "receipt_file": str(receipt), "receipt_token": "prepolled"}))
    assert sess.poll_events()
    assert not receipt.exists()
    original = capsule._write_json

    def write(path, data):
        if path == receipt:
            assert "模拟完成，非真实验收" in " ".join(texts(window))
        return original(path, data)

    monkeypatch.setattr(capsule, "_write_json", write)
    window._on_poll()
    assert json.loads(receipt.read_text(encoding="utf-8"))["visible"] is True


def test_failed_receipt_write_retries_on_next_window_poll(window, tmp_path, monkeypatch):
    receipt = tmp_path / "retry.json"
    original = capsule._write_json

    def fail(path, data):
        if path == receipt:
            raise OSError("temporary sharing violation")
        return original(path, data)

    monkeypatch.setattr(capsule, "_write_json", fail)
    append(window, {"event": "task_finished", "receipt_file": str(receipt), "receipt_token": "retry"})
    assert not receipt.exists() and session(window).pending_receipts
    monkeypatch.setattr(capsule, "_write_json", original)
    window._on_poll()
    assert json.loads(receipt.read_text(encoding="utf-8"))["token"] == "retry"
    assert not session(window).pending_receipts


def test_env_overrides_and_defaults_do_not_touch_user_state(tmp_path):
    repo = Path(capsule.__file__).resolve().parent
    script = ("import json, sys; sys.path.insert(0, sys.argv[1]); import pbi_capsule_qt as q; "
              "print(json.dumps({'name':q.HUB_SERVER_NAME, 'dir':str(q.HUB_STATE_DIR), "
              "'file':str(q.HUB_STATE_FILE)}))")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PBI_WORKBENCH_HUB_NAME": "qt-test-" + uuid.uuid4().hex,
           "PBI_WORKBENCH_STATE_DIR": str(tmp_path / "isolated-state")}
    result = subprocess.run([sys.executable, "-c", script, str(repo)], env=env, capture_output=True,
                            text=True, encoding="utf-8", timeout=20, check=True)
    data = json.loads(result.stdout)
    assert data["name"] == env["PBI_WORKBENCH_HUB_NAME"]
    assert Path(data["dir"]) == tmp_path / "isolated-state"
    assert Path(data["file"]) == tmp_path / "isolated-state" / "hub-state.json"
    env.pop("PBI_WORKBENCH_HUB_NAME")
    env.pop("PBI_WORKBENCH_STATE_DIR")
    result = subprocess.run([sys.executable, "-c", script, str(repo)], env=env, capture_output=True,
                            text=True, encoding="utf-8", timeout=20, check=True)
    data = json.loads(result.stdout)
    assert data["name"] == "pbi-workbench-hub-v2"
    assert Path(data["dir"]) == Path.home() / ".pbi-workbench"
    assert not (tmp_path / "isolated-state").exists()  # importing never persists anything
