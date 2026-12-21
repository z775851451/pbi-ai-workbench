"""Windows capsule adaptation tests (platform-independent checks).

The real Windows box is offline in this session; these tests exercise the
Windows code path by patching ``sys.platform`` and by driving the renderer's
GUI-free ``--self-test`` entry point.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_windows_renderer_has_no_pyobjc_import():
    source = (REPO_ROOT / "pbi_capsule_win.py").read_text(encoding="utf-8")
    assert "AppKit" not in source
    assert "Foundation" not in source
    assert "import tkinter" in source


def test_capsule_renderer_dispatch(monkeypatch):
    import pbi_workbench as pbi

    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi.sys, "platform", "win32")
    helper, transport = pbi._capsule_renderer()
    assert helper.name == "pbi_capsule_qt.py"
    assert transport == "spool-qt"
    monkeypatch.setattr(pbi.sys, "platform", "darwin")
    helper, transport = pbi._capsule_renderer()
    assert helper.name == "pbi_capsule.py"
    assert transport == "pipe"


def test_spool_writer_writes_jsonl(tmp_path):
    import pbi_workbench as pbi

    target = tmp_path / "events.jsonl"
    writer = pbi._SpoolWriter(target)
    writer.write(json.dumps({"event": "task_started"}) + "\n")
    writer.flush()
    assert target.read_text(encoding="utf-8").strip() == (
        '{"event": "task_started"}')
    writer.close()
    assert writer._stream.closed is True


def test_windows_spool_process_dispatch(monkeypatch, tmp_path):
    """Ensure the Windows path returns a CapsuleProcess with a spool writer."""
    import pbi_workbench as pbi

    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi.sys, "platform", "win32")
    monkeypatch.setattr(pbi.subprocess, "CREATE_NO_WINDOW", 0x08000000,
                        raising=False)
    calls = {}

    class FakePopen:
        def __init__(self, argv, **kwargs):
            calls["argv"] = argv
            calls["kwargs"] = kwargs

    monkeypatch.setattr(pbi.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(pbi, "_capsule_spool_path",
                        lambda cid: tmp_path / (cid + ".jsonl"))
    proc = pbi._start_capsule_spool(
        REPO_ROOT / "pbi_capsule_win.py", "run", tmp_path, "REC-001")
    assert isinstance(proc, pbi.CapsuleProcess)
    assert proc.writer is not None
    assert "--spool" in calls["argv"]
    assert calls["kwargs"]["close_fds"] is True
    assert calls["kwargs"]["creationflags"] & getattr(
        subprocess, "CREATE_NO_WINDOW", 0x08000000)
    proc.close()


def test_qt_launch_and_replay_use_gui_runtime_without_console(monkeypatch, tmp_path):
    import pbi_workbench as pbi

    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi.sys, "platform", "win32")
    monkeypatch.setattr(pbi.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(pbi, "_capsule_qt_runtime", lambda: tmp_path / "pythonw.exe")
    monkeypatch.setattr(pbi, "_capsule_spool_path", lambda cid: tmp_path / "events.jsonl")
    ready_calls = []
    monkeypatch.setattr(
        pbi, "_wait_capsule_ready",
        lambda *a, **kw: ready_calls.append((a, kw)) or {"ok": True, "visible": True},
    )
    calls = []
    monkeypatch.setattr(pbi.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    helper = REPO_ROOT / "pbi_capsule_qt.py"
    monkeypatch.setattr(pbi, "_capsule_renderer", lambda: (helper, "spool-qt"))
    proc = pbi.start_capsule_process("run", tmp_path, "REQ-999")
    proc.close()
    assert pbi.launch_capsule_replay(tmp_path / "history.json")
    for argv, kwargs in calls:
        assert argv[0] == str(tmp_path / "pythonw.exe")
        assert argv[1] == str(helper)
        assert kwargs["creationflags"] & 0x08000000
    assert len(calls) == 2
    replay_argv = calls[1][0]
    assert replay_argv[replay_argv.index("--replay") + 1] == str(tmp_path / "history.json")
    assert "--ready-file" in replay_argv
    assert "--ready-token" in replay_argv
    assert len(ready_calls) == 2
    assert ready_calls[1][0][2:] == (None, "")


def test_qt_replay_requires_ready_ack(monkeypatch, tmp_path):
    import pbi_workbench as pbi

    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi.sys, "platform", "win32")
    monkeypatch.setattr(pbi, "_capsule_qt_runtime", lambda: tmp_path / "pythonw.exe")
    helper = REPO_ROOT / "pbi_capsule_qt.py"
    monkeypatch.setattr(pbi, "_capsule_renderer", lambda: (helper, "spool-qt"))
    monkeypatch.setattr(pbi, "_capsule_log", lambda _: subprocess.DEVNULL)
    monkeypatch.setattr(pbi.subprocess, "Popen", lambda *a, **kw: object())

    def no_ack(*args, **kwargs):
        raise ValueError("Capsule UI did not acknowledge this task.")

    monkeypatch.setattr(pbi, "_wait_capsule_ready", no_ack)
    with pytest.raises(ValueError, match="did not acknowledge"):
        pbi.launch_capsule_replay(tmp_path / "history.json")


def test_resolve_progress_mode_allows_windows(monkeypatch):
    import pbi_workbench as pbi

    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi.sys, "platform", "win32")
    monkeypatch.setattr(pbi, "progress_window_unavailable_reason", lambda: None)
    monkeypatch.setattr(pbi.sys.stdout, "isatty", lambda: True)
    assert pbi.resolve_progress_mode("on") == "window"
    assert pbi.resolve_progress_mode("off") == "off"
    monkeypatch.setattr(pbi.sys.stdout, "isatty", lambda: False)
    assert pbi.resolve_progress_mode("auto") == "window"
    assert pbi.resolve_progress_mode("on") == "window"
    monkeypatch.setattr(pbi.sys, "stdout", None)
    assert pbi.resolve_progress_mode("auto") == "window"
    assert pbi.resolve_progress_mode("off") == "off"
    monkeypatch.setattr(pbi, "progress_window_unavailable_reason",
                        lambda: "tkinter unavailable")
    assert pbi.resolve_progress_mode("auto") == "cli"
    assert pbi.resolve_progress_mode("on") == "cli"


def test_phase_click_toggles_bare_phase():
    """Phase rows are stored as bare names in CapsuleModel.expanded."""
    import pbi_capsule_win as cw

    model = cw.CapsuleModel()
    # Avoid constructing a real Tk window (headless CI).
    window = object.__new__(cw.CapsuleWindow)
    window.model = model
    window.rebuild = lambda: None

    class FakeLabel:
        _row_id = "phase:model"
        _row_level = 0
        _expandable = True

    window._on_row_click(type("Event", (), {"widget": FakeLabel()})())
    assert "model" in model.expanded
    assert "mcp" not in model.expanded
    assert "phase:mcp" not in model.expanded
    window._on_row_click(type("Event", (), {"widget": FakeLabel()})())
    assert "model" not in model.expanded


def test_tail_reads_appended_events_and_retries_partial_lines(tmp_path):
    import threading
    import pbi_capsule_win as cw

    spool = tmp_path / "live.jsonl"
    first = {"event": "task_started", "title": "实时任务"}
    second = {"event": "task_finished", "ok": True}
    spool.write_text(json.dumps(first, ensure_ascii=False) + "\n",
                     encoding="utf-8")
    model = cw.CapsuleModel()
    stop = threading.Event()
    watcher = threading.Thread(target=cw._tail, args=(spool, model, stop))
    watcher.start()
    try:
        assert model.events.get(timeout=3) == first
        text = json.dumps(second)
        with spool.open("a", encoding="utf-8") as stream:
            stream.write(text[:10])
        # Let the reader encounter an incomplete line before completing it.
        stop.wait(0.35)
        assert model.events.empty()
        with spool.open("a", encoding="utf-8") as stream:
            stream.write(text[10:] + "\n")
        assert model.events.get(timeout=3) == second
        stop.wait(0.2)
        assert model.events.empty()
    finally:
        stop.set()
        watcher.join(timeout=3)
    assert not watcher.is_alive()


def test_live_task_keeps_five_phases_and_records_real_events(monkeypatch, tmp_path):
    import types
    import pbi_workbench as pbi
    import pbi_capsule_win as cw

    folder = tmp_path / "work-items" / "REQ-999"
    folder.mkdir(parents=True)
    (folder / "item.json").write_text('{"title":"Live task"}')
    (folder / "plan.json").write_text(json.dumps({
        "work_items": [{"id": "REQ-999", "phase": "mcp",
                        "steps": [{"id": "measure1", "name": "Demo Value1 Show"}]}]
    }))
    spool = tmp_path / "stream.jsonl"
    monkeypatch.setattr(pbi, "start_capsule_process", lambda *a:
                        pbi.CapsuleProcess(None, pbi._SpoolWriter(spool)))
    args = types.SimpleNamespace(workspace=tmp_path, item="REQ-999",
                                 live_start=True, event_file=None)
    assert pbi._capsule_live_command(args)["ok"]
    model = cw.CapsuleModel()
    for line in spool.read_text(encoding="utf-8").splitlines():
        model.apply(json.loads(line))
    assert model.total_phases() == 5
    assert len([r for r in model.rows() if r.get("level") == 0]) == 5
    assert not model.finished
    saved = json.loads((folder / "task-events.json").read_text())
    assert any(e["event"] == "step_planned" for e in saved["events"])
    assert model.steps["measure1"]["name"] == "Demo Value1 Show"
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps([
        {"event": "phase_started", "phase": "mcp"},
        {"event": "phase_done", "phase": "mcp"}]))
    args.live_start = False
    args.event_file = event_file
    assert pbi._capsule_live_command(args)["events_written"] == 2
    history = json.loads((folder / "task-events.json").read_text())
    assert history["events"][-1]["elapsed_seconds"] >= 0
    args.live_start = True
    assert pbi._capsule_live_command(args)["reason"] == "live_session_already_exists"


def test_renderer_self_test_consumes_spool(tmp_path):
    spool = tmp_path / "events.jsonl"
    spool.write_text("\n".join([
        json.dumps({"event": "task_started", "item": "REC-001",
                    "title": "Windows probe", "workspace": str(tmp_path),
                    "time": "2026-12-06T10:00:00+00:00"}),
        json.dumps({"event": "phase_started", "phase": "init", "round": 1}),
        json.dumps({"event": "phase_done", "phase": "init", "round": 1}),
        json.dumps({"event": "task_finished", "ok": True, "round": 1}),
    ]) + "\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "pbi_capsule_win.py"),
         "--spool", str(spool), "--self-test"],
        capture_output=True, text=True, cwd=str(REPO_ROOT), timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert "REC-001" in proc.stdout
    assert "Windows probe" in proc.stdout


def test_renderer_self_test_consumes_replay(tmp_path):
    replay = tmp_path / "task-events.json"
    replay.write_text(json.dumps({
        "schema_version": 1, "version": 1, "events": [
            {"event": "task_started", "item": "REC-002", "title": "Replay",
             "workspace": str(tmp_path)},
            {"event": "phase_manual", "phase": "visual", "round": 1,
             "reason": "visual_verified=false"},
        ],
    }), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "pbi_capsule_win.py"),
         "--replay", str(replay), "--self-test"],
        capture_output=True, text=True, cwd=str(REPO_ROOT), timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert "REC-002" in proc.stdout
