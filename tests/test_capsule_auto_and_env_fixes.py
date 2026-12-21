"""Regression tests for auto-capsule launch, TMDL lock check, env gating,
status recovery, focus tracking, and track-aligned progress calculation.
"""
import ctypes
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import pbi
import pbi_task_runtime as runtime


def _sample_plan(item="REQ-101", status="draft", pending=None):
    return {
        "item": item,
        "title": "复杂模型关系与指标重构",
        "status": status,
        "filters_and_scope": ["2026 Q1"],
        "visuals": [],
        "acceptance_checks": ["dscmd 校验通过"],
        "decisions": {
            "confirmed": [{"topic": "brand", "value": "Brand 唯一维表"}],
            "pending": pending if pending is not None else [],
        },
        "work_items": [{
            "id": "WI-001",
            "categories": [{
                "id": "C1",
                "name": "简化模型",
                "folder": "简化模型",
                "steps": [
                    {
                        "id": "S001",
                        "kind": "table",
                        "action": "modify",
                        "name": "Dim_Brand",
                        "description": "简化品牌维表",
                    },
                    {
                        "id": "S002",
                        "kind": "measure",
                        "action": "modify",
                        "name": "Sales[Net Sales]",
                        "description": "更新主度量",
                    },
                ],
            }],
        }],
    }


def _make_item_with_plan(workspace, item="REQ-101", **plan_kwargs):
    pbi.new_item(workspace, item, "初始标题")
    folder = workspace / "work-items" / item
    (folder / "plan.json").write_text(
        json.dumps(_sample_plan(item=item, **plan_kwargs), ensure_ascii=False),
        encoding="utf-8",
    )
    return folder


# ---------------------------------------------------------------------------
# 1. Auto-capsule launch when complex plan JSON / complexity is ready
# ---------------------------------------------------------------------------

def test_apply_plan_auto_launches_capsule_when_ui_available(workspace, monkeypatch):
    folder = _make_item_with_plan(workspace, "REQ-101")
    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi, "_capsule_renderer", lambda: (Path("pbi_capsule_qt.py"), "spool-qt"))
    launched = []

    def fake_live(args):
        if getattr(args, "live_start", False):
            launched.append(args.item)
            spool = workspace / "auto-spool.jsonl"
            spool.write_text("", encoding="utf-8")
            (folder / "capsule-live.jsonl").write_text(
                json.dumps({"event": "task_started", "item": args.item}) + "\n",
                encoding="utf-8",
            )
            (folder / "capsule-session.json").write_text(
                json.dumps({"spool": str(spool), "consumption_ack": False}),
                encoding="utf-8",
            )
            return {"ok": True, "receipt": {"ok": True, "visible": True, "protocol": 2}}
        if getattr(args, "sync_plan", False):
            return {"ok": True, "events_written": 1}
        return {"ok": True}

    monkeypatch.setattr(pbi, "_capsule_live_command", fake_live)
    result = pbi.apply_plan(workspace, "REQ-101", model_engine="manual")

    assert result["ok"] is True
    assert result["capsule_auto_started"] is True
    assert launched == ["REQ-101"]
    assert runtime.load_state(folder)["state"] == "active"


def test_apply_plan_no_capsule_flag_suppresses_auto_launch(workspace, monkeypatch):
    _make_item_with_plan(workspace, "REQ-102")
    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi, "_capsule_renderer", lambda: (Path("pbi_capsule_qt.py"), "spool-qt"))

    def fake_live(args):
        if getattr(args, "live_start", False):
            pytest.fail("--no-capsule must suppress automatic capsule launch")
        return {"ok": True}

    monkeypatch.setattr(pbi, "_capsule_live_command", fake_live)
    result = pbi.apply_plan(workspace, "REQ-102", model_engine="manual", no_capsule=True)

    assert result["ok"] is True
    assert "capsule_auto_started" not in result


def test_new_command_with_complex_route_auto_starts_capsule(workspace, monkeypatch):
    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    seen = []

    def fake_live(args):
        seen.append((args.item, getattr(args, "live_start", False)))
        return {"ok": True, "receipt": {"ok": True, "visible": True, "protocol": 2}}

    monkeypatch.setattr(pbi, "_capsule_live_command", fake_live)
    result = pbi._execute_command(SimpleNamespace(
        command="new", workspace=workspace, item="REQ-103", title="复杂任务",
        task_mode="real", complexity="complex", start_capsule=False, no_capsule=False,
    ))

    assert result["ok"] is True
    assert seen == [("REQ-103", True)]


# ---------------------------------------------------------------------------
# 2. TMDL lock check optimization (read-only observers, retry, --live skip)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(os.name != "nt", reason="Windows CreateFileW share-mode check")
def test_tmdl_lock_check_ignores_shared_readonly_reader_and_detects_exclusive_lock(tmp_path):
    target = tmp_path / "Dim_Brand.tmdl"
    target.write_text("table Dim_Brand\n", encoding="utf-8")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    create_file.restype = ctypes.c_void_p
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int
    invalid = ctypes.c_void_p(-1).value

    # Benign read-only observer allowing shared read/write/delete (e.g. OneDrive / preview)
    ro_handle = create_file(str(target), 0x80000000, 7, None, 3, 0x80, None)
    assert ro_handle != invalid
    try:
        assert pbi._file_has_exclusive_open_handle(target, retries=0) is False
    finally:
        close_handle(ro_handle)

    # Exclusive lock held persistently must still be detected as busy
    ex_handle = create_file(str(target), 0xC0000000, 0, None, 3, 0x80, None)
    assert ex_handle != invalid
    try:
        assert pbi._file_has_exclusive_open_handle(target, retries=1, retry_delay=0.02) is True
    finally:
        close_handle(ex_handle)

    # Brief transient exclusive lock released during retry should not false-fail
    transient = create_file(str(target), 0xC0000000, 0, None, 3, 0x80, None)
    assert transient != invalid

    def release_soon():
        time.sleep(0.05)
        close_handle(transient)

    thread = threading.Thread(target=release_soon)
    thread.start()
    try:
        assert pbi._file_has_exclusive_open_handle(target, retries=4, retry_delay=0.04) is False
    finally:
        thread.join()


def test_environment_detail_live_mode_skips_disk_tmdl_lock_check(workspace, monkeypatch):
    folder = _make_item_with_plan(workspace, "REQ-104")
    cfg = pbi.config(workspace)
    monkeypatch.setattr(
        pbi, "_file_has_exclusive_open_handle",
        lambda _path: pytest.fail("live mode should not run disk TMDL lock probe"),
    )

    detail = pbi._environment_detail(
        cfg["project"], cfg["materials"], cfg["pbip"], folder, live=True)

    assert any("实时连接模式" in line for line in detail["summary_lines"])


# ---------------------------------------------------------------------------
# 3. Env gating before contract write & clean recovery on retry
# ---------------------------------------------------------------------------

def test_apply_plan_env_failure_blocks_draft_contract_write_and_recovers_on_retry(
        workspace, monkeypatch):
    folder = _make_item_with_plan(workspace, "REQ-105")
    spool = workspace / "env-spool.jsonl"
    spool.write_text("", encoding="utf-8")
    (folder / "capsule-live.jsonl").write_text(
        json.dumps({"event": "task_started", "item": "REQ-105"}) + "\n",
        encoding="utf-8",
    )
    (folder / "capsule-session.json").write_text(
        json.dumps({"spool": str(spool), "consumption_ack": False}),
        encoding="utf-8",
    )
    original_spec = (folder / "spec.json").read_text(encoding="utf-8")
    original_meta = (folder / "item.json").read_text(encoding="utf-8")

    # First run: env fails due to busy TMDL
    monkeypatch.setattr(
        pbi, "_file_has_exclusive_open_handle",
        lambda file_path: Path(file_path).suffix == ".tmdl",
    )
    failed = pbi.apply_plan(workspace, "REQ-105", model_engine="manual")
    assert failed["ok"] is False
    assert failed["phase"] == "env"
    assert "占用" in failed["reason"]
    # Spec & metadata must NOT have been overwritten with the new plan while env failed
    assert (folder / "spec.json").read_text(encoding="utf-8") == original_spec
    assert (folder / "item.json").read_text(encoding="utf-8") == original_meta

    # Second run: conflict resolved -> env succeeds -> spec written & plan synced
    monkeypatch.setattr(pbi, "_file_has_exclusive_open_handle", lambda _path: False)
    recovered = pbi.apply_plan(workspace, "REQ-105", model_engine="manual")
    assert recovered["ok"] is True
    assert recovered["status"] == "draft"
    assert recovered["waiting_for_confirmation"] is True
    assert json.loads((folder / "item.json").read_text(encoding="utf-8"))["title"] == "复杂模型关系与指标重构"

    events = [json.loads(line) for line in
              (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()]
    env_events = [e["event"] for e in events if e.get("phase") == "env"]
    assert env_events == ["phase_started", "phase_failed", "phase_started", "phase_done"]


# ---------------------------------------------------------------------------
# 4. Qt TaskSession & Hub serialization: status priority, recovery, progress bar
# ---------------------------------------------------------------------------

def test_qt_session_env_failure_hides_plan_ready_and_recovers_cleanly(tmp_path):
    pytest.importorskip("PySide6")
    import pbi_capsule_qt as qt

    ws = tmp_path / "ws"
    item_dir = ws / "work-items" / "CHG-002"
    item_dir.mkdir(parents=True)
    (ws / "workspace.json").write_text(json.dumps({"pbip": "Demo.pbip"}), encoding="utf-8")
    (item_dir / "item.json").write_text(json.dumps({"id": "CHG-002", "title": "测试任务"}), encoding="utf-8")
    (item_dir / "decisions.json").write_text(json.dumps({"confirmed": [], "pending": []}), encoding="utf-8")
    # Even if spec.json on disk is "draft", env failure must NOT display awaiting_plan_confirmation
    (item_dir / "spec.json").write_text(json.dumps({"status": "draft"}), encoding="utf-8")

    sess = qt.TaskSession("ws::CHG-002", "CHG-002", workspace=str(ws))
    host = qt.WorkbenchHubWindow.__new__(qt.WorkbenchHubWindow)
    host.expanded_tasks = {"ws::CHG-002": True}
    host.selected_phases = {}
    host._manual_selected_phases = set()
    host._last_auto_phases = {}
    host.expanded_folders = {}
    host.expanded_steps = {}

    sess.apply_event({"event": "task_started", "title": "测试任务"})
    sess.apply_event({"event": "goal_planned", "goal": _sample_plan(item="CHG-002")})
    sess.apply_event({"event": "phase_started", "phase": "env"})
    sess.apply_event({"event": "phase_failed", "phase": "env", "reason": "目标文件被占用"})

    payload = host._serialize_session(sess)
    assert payload["status"] == "failed"
    assert payload["has_failed_phase"] is True
    assert payload["awaiting_plan_confirmation"] is False
    assert payload["selected_phase"] == "env"
    # Progress must sit inside the first slot (env, 0..20%), not jump ahead
    assert 0.06 <= payload["aqua"]["progress"] <= 0.15
    assert payload["aqua"]["theme"] == "amber"

    # Now env is resolved and re-run succeeds -> status recovers, old error clears, focus advances to plan
    sess.apply_event({"event": "phase_started", "phase": "env"})
    sess.apply_event({"event": "phase_done", "phase": "env", "detail": {"summary_lines": ["环境通过"]}})

    payload_after_env = host._serialize_session(sess)
    assert payload_after_env["status"] == "running"
    assert payload_after_env["has_failed_phase"] is False
    assert sess.phases["env"]["reason"] == ""
    assert payload_after_env["awaiting_plan_confirmation"] is True
    assert payload_after_env["selected_phase"] == "plan"
    # Progress bar now sits inside the plan slot (25%..50% of 4 core slots)
    assert 0.30 <= payload_after_env["aqua"]["progress"] <= 0.45

    # User confirms plan and model starts -> spec.json becomes in_progress, focus & progress jump to model
    (item_dir / "spec.json").write_text(json.dumps({"status": "in_progress"}), encoding="utf-8")
    sess.apply_event({"event": "phase_done", "phase": "plan"})
    sess.apply_event({"event": "phase_started", "phase": "model"})
    sess.apply_event({"event": "step_done", "step_id": "S001"})

    payload_model = host._serialize_session(sess)
    assert payload_model["awaiting_plan_confirmation"] is False
    assert payload_model["selected_phase"] == "model"
    # Without refresh, progress bar aligns cleanly with model slot (50%..75% of 4 core slots)
    assert 0.55 <= payload_model["aqua"]["progress"] <= 0.72
    assert payload_model["aqua"]["theme"] == "blue"


def test_qt_step_event_without_phase_started_activates_model_and_advances_progress():
    pytest.importorskip("PySide6")
    import pbi_capsule_qt as qt

    sess = qt.TaskSession("ws::CHG-003", "CHG-003")
    sess.apply_event({"event": "task_started", "title": "外部打点测试"})
    sess.apply_event({"event": "goal_planned", "goal": _sample_plan(item="CHG-003")})
    sess.apply_event({"event": "phase_done", "phase": "env"})
    # Agent directly marks step_done via `capsule --step S001 --status done`
    sess.apply_event({"event": "step_done", "step_id": "S001"})

    assert sess.phases["model"]["status"] == "running"
    prog, _lvl, _fish, theme = sess.compute_progress()
    # Model is slot 3 of 4 core slots -> 50%..75%
    assert 0.55 <= prog <= 0.72
    assert theme == "blue"


def test_qt_html_badge_priority_puts_failed_before_plan_confirmation():
    pytest.importorskip("PySide6")
    import pbi_capsule_qt as qt

    html = qt.HUB_HTML
    fail_idx = html.index("if (s.status === 'failed' || s.has_failed_phase)")
    plan_idx = html.index("else if (s.awaiting_plan_confirmation)")
    assert fail_idx < plan_idx
