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

    monkeypatch.setattr(pbi.sys, "platform", "win32")
    helper, transport = pbi._capsule_renderer()
    assert helper.name == "pbi_capsule_win.py"
    assert transport == "spool"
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

    monkeypatch.setattr(pbi.sys, "platform", "win32")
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
    proc.close()


def test_resolve_progress_mode_allows_windows(monkeypatch):
    import pbi_workbench as pbi

    monkeypatch.setattr(pbi.sys, "platform", "win32")
    monkeypatch.setattr(pbi, "progress_window_unavailable_reason", lambda: None)
    monkeypatch.setattr(pbi.sys.stdout, "isatty", lambda: True)
    assert pbi.resolve_progress_mode("on") == "window"
    assert pbi.resolve_progress_mode("off") == "off"
    monkeypatch.setattr(pbi.sys.stdout, "isatty", lambda: False)
    assert pbi.resolve_progress_mode("auto") == "cli"


def test_phase_click_toggles_bare_phase():
    """Phase rows are stored as bare names in CapsuleModel.expanded."""
    import pbi_capsule_win as cw

    model = cw.CapsuleModel()
    # Avoid constructing a real Tk window (headless CI).
    window = object.__new__(cw.CapsuleWindow)
    window.model = model
    window.rebuild = lambda: None

    class FakeLabel:
        _row_id = "phase:mcp"
        _row_level = 0
        _expandable = True

    window._on_row_click(type("Event", (), {"widget": FakeLabel()})())
    assert "mcp" in model.expanded
    assert "phase:mcp" not in model.expanded
    window._on_row_click(type("Event", (), {"widget": FakeLabel()})())
    assert "mcp" not in model.expanded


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
