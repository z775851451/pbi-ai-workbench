import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import pbi


def _plan(item="REQ-001"):
    return {
        "item": item,
        "title": "新增净销售额度量",
        "status": "draft",
        "filters_and_scope": ["2026 Q1"],
        "visuals": [{"id": "sales-trend"}],
        "acceptance_checks": ["reconcile passes"],
        "decisions": {
            "confirmed": [{"topic": "currency", "value": "local"}],
            "pending": [{"topic": "returns", "question": "Include returns?"}],
        },
        "work_items": [{
            "id": "WI-001",
            "categories": [{
                "id": "CAT-001",
                "name": "Sales Base",
                "folder": "Sales\\Sales Base",
                "steps": [{
                    "id": "M001",
                    "action": "add",
                    "name": "Sales[Net Sales]",
                    "dax": "SUM(Sales[Amount])",
                    "description": "Net sales amount",
                }],
            }],
        }],
    }


@pytest.fixture()
def work_item(workspace):
    pbi.new_item(workspace, "REQ-001", "Initial title")
    folder = workspace / "work-items" / "REQ-001"
    (folder / "plan.json").write_text(
        json.dumps(_plan(), ensure_ascii=False), encoding="utf-8")
    return folder


def test_apply_plan_generates_contracts_and_updates_title(workspace, work_item):
    result = pbi.apply_plan(workspace, "REQ-001", model_engine="manual")

    assert result["ok"] is True
    spec = json.loads((work_item / "spec.json").read_text(encoding="utf-8"))
    decisions = json.loads((work_item / "decisions.json").read_text(encoding="utf-8"))
    metadata = json.loads((work_item / "item.json").read_text(encoding="utf-8"))
    assert spec["filters_and_scope"] == ["2026 Q1"]
    assert spec["model_changes"] == [{
        "id": "M001",
        "action": "add",
        "name": "Sales[Net Sales]",
        "target": "Sales[Net Sales]",
        "dax": "SUM(Sales[Amount])",
        "description": "Net sales amount",
        "folder": "Sales\\Sales Base",
    }]
    assert decisions == _plan()["decisions"]
    assert metadata["title"] == "新增净销售额度量"
    assert pbi.validate_item(workspace, "REQ-001")["ok"]


def test_apply_plan_rejects_invalid_plan_without_overwriting_contracts(workspace, work_item):
    spec_path = work_item / "spec.json"
    original = spec_path.read_text(encoding="utf-8")
    plan = _plan()
    plan["decisions"]["pending"] = ["plain string"]
    (work_item / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    result = pbi.apply_plan(workspace, "REQ-001")

    assert result["ok"] is False
    assert any("must be an object" in error for error in result["errors"])
    assert spec_path.read_text(encoding="utf-8") == original


def test_apply_plan_force_requires_capsule_start(workspace, work_item):
    with pytest.raises(ValueError, match="requires --start-capsule"):
        pbi.apply_plan(workspace, "REQ-001", force=True)


def test_apply_plan_auto_uses_te2_and_records_result_in_capsule(
        workspace, work_item, monkeypatch):
    spool = workspace / "capsule-spool.jsonl"
    spool.write_text("", encoding="utf-8")
    (work_item / "capsule-live.jsonl").write_text(
        json.dumps({"event": "task_started", "item": "REQ-001"}) + "\n"
        + json.dumps({"event": "phase_started", "phase": "mcp",
                      "time": pbi.now()}) + "\n",
        encoding="utf-8",
    )
    (work_item / "capsule-session.json").write_text(
        json.dumps({"spool": str(spool)}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(pbi.pbi_local_tools, "find_te2_executable",
                        lambda _cfg: Path("TabularEditor.exe"))

    def apply_with_te2(cfg, work_dir, changes, live, bpa_rules):
        latest = json.loads((work_item / "capsule-live.jsonl").read_text(
            encoding="utf-8").splitlines()[-1])
        assert (latest["event"], latest["phase"]) == ("phase_started", "model")
        calls.append((cfg, work_dir, changes, live, bpa_rules))
        return {
            "ok": True, "engine": "te2", "applied_count": 1,
            "bpa_violations": 0, "items": [{"status": "success"}],
        }

    monkeypatch.setattr(pbi.pbi_local_tools, "apply_plan_with_te2", apply_with_te2)
    rules_path = workspace / "rules.json"
    rules_path.write_text("{}", encoding="utf-8")
    result = pbi.apply_plan(
        workspace, "REQ-001", model_engine="auto", live=True,
        bpa_rules=rules_path,
    )

    assert result["ok"] is True
    assert result["model_engine"] == "te2"
    assert result["model_result"]["applied_count"] == 1
    assert result["capsule_event"]["events_written"] == 1
    assert calls[0][1] == work_item
    assert calls[0][3:] == (True, str(rules_path))
    events = [json.loads(line) for line in
              (work_item / "capsule-live.jsonl").read_text(
                  encoding="utf-8").splitlines()]
    assert events[-1]["event"] == "phase_done"
    assert events[-1]["detail"]["model_result"]["engine"] == "te2"
    assert [event["phase"] for event in events[-2:]] == ["model", "model"]
    assert "elapsed_seconds" in events[-1]


def test_apply_plan_manual_does_not_invoke_te2(workspace, work_item, monkeypatch):
    monkeypatch.setattr(
        pbi.pbi_local_tools, "apply_plan_with_te2",
        lambda *_args, **_kwargs: pytest.fail("TE2 must not run in manual mode"),
    )

    result = pbi.apply_plan(workspace, "REQ-001", model_engine="manual")

    assert result["ok"] is True
    assert result["model_engine"] == "manual"


def test_local_tool_subcommands_route_to_helpers(workspace, monkeypatch):
    seen = []
    monkeypatch.setattr(pbi.pbi_local_tools, "probe_values",
                        lambda cfg, columns, limit, server: (
                            seen.append(("probe", cfg, columns, limit, server))
                            or {"ok": True, "columns": []}
                        ))
    monkeypatch.setattr(pbi.pbi_local_tools, "run_dscmd_query",
                        lambda cfg, query, server, timeout: (
                            seen.append(("dax", cfg, query, server, timeout))
                            or {"ok": True, "rows": []}
                        ))

    probe_result = pbi._execute_command(SimpleNamespace(
        command="probe-values", workspace=workspace,
        columns=["'Sales'[Region]"], limit=12, server="localhost:1234"))
    dax_result = pbi._execute_command(SimpleNamespace(
        command="run-dax", workspace=workspace, query="EVALUATE ROW(\"x\", 1)",
        server="localhost:1234", timeout=45))

    assert probe_result["ok"] and dax_result["ok"]
    assert seen[0][0] == "probe"
    assert seen[0][2:] == (["'Sales'[Region]"], 12, "localhost:1234")
    assert seen[1][0] == "dax"
    assert seen[1][2:] == ("EVALUATE ROW(\"x\", 1)", "localhost:1234", 45)


def test_apply_plan_and_local_tool_cli_options_are_registered():
    proc = subprocess.run(
        [        sys.executable, "-X", "utf8", pbi.__file__, "--help"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "probe-values" in proc.stdout
    assert "run-dax" in proc.stdout

    apply_help = subprocess.run(
        [        sys.executable, "-X", "utf8", pbi.__file__, "apply-plan", "--help"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert apply_help.returncode == 0
    assert "--model-engine" in apply_help.stdout
    assert "--live" in apply_help.stdout
    assert "--bpa-rules" in apply_help.stdout


def _live_session(workspace, item="REQ-001"):
    pbi.new_item(workspace, item, "Live task")
    folder = workspace / "work-items" / item
    spool = workspace / "capsule-spool.jsonl"
    spool.write_text("", encoding="utf-8")
    (folder / "capsule-live.jsonl").write_text(
        json.dumps({"event": "task_started", "item": item}) + "\n"
        + json.dumps({"event": "phase_started", "phase": "mcp",
                      "time": pbi.now()}) + "\n",
        encoding="utf-8")
    (folder / "capsule-session.json").write_text(
        json.dumps({"spool": str(spool)}), encoding="utf-8")
    return folder, spool


def test_capsule_step_phase_and_finish_write_without_event_file(workspace):
    folder, spool = _live_session(workspace)
    common = {"workspace": workspace, "item": "REQ-001", "live_start": False,
              "event_file": None, "force": False}

    step_result = pbi._capsule_live_command(SimpleNamespace(
        **common, step="M001", status="done", phase=None,
        phase_status=None, finish=False))
    phase_result = pbi._capsule_live_command(SimpleNamespace(
        **common, step=None, status=None, phase="visual",
        phase_status="manual", finish=False, reason="visual_verified=false"))
    finish_result = pbi._capsule_live_command(SimpleNamespace(
        **common, step=None, status=None, phase=None,
        phase_status=None, finish=True))

    assert step_result["ok"] and phase_result["ok"] and finish_result["ok"]
    events = [json.loads(line) for line in
              (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [event["event"] for event in events[-3:]] == [
        "step_done", "phase_manual", "task_finished"]
    assert events[-2]["reason"] == "visual_verified=false"
    assert len(spool.read_text(encoding="utf-8").splitlines()) == 3
    assert json.loads((folder / "task-events.json").read_text(
        encoding="utf-8"))["events"][-1]["event"] == "task_finished"


def test_capsule_batches_repeated_step_ids_in_one_cli_call(workspace):
    folder, _spool = _live_session(workspace)
    proc = subprocess.run(
        [
            sys.executable, pbi.__file__, "capsule",
            "--workspace", str(workspace), "--item", "REQ-001",
            "--step", "M001", "--step", "M002", "--status", "done",
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["events_written"] == 2
    events = [json.loads(line) for line in
              (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [event["step_id"] for event in events[-2:]] == ["M001", "M002"]


def test_force_archives_stale_session_before_start(workspace, monkeypatch):
    folder, _spool = _live_session(workspace)
    (folder / "task-events.json").write_text('{"events":[]}', encoding="utf-8")
    writer_path = workspace / "new-spool.jsonl"

    class Writer:
        path = writer_path

        def __init__(self):
            self.lines = []

        def write(self, text):
            self.lines.append(text)

        def flush(self):
            pass

    class Capsule:
        def __init__(self):
            self.writer = Writer()

        def close(self):
            pass

    monkeypatch.setattr(pbi, "_matching_agent_capsules", lambda *_: [])
    monkeypatch.setattr(pbi, "start_capsule_process", lambda *_: Capsule())
    monkeypatch.setattr(pbi, "_emit_plan", lambda *_: None)
    args = SimpleNamespace(
        workspace=workspace, item="REQ-001", live_start=True, force=True,
        event_file=None, step=None, status=None, phase=None,
        phase_status=None, reason=None, finish=False,
    )

    result = pbi._capsule_live_command(args)

    assert result["ok"]
    archives = list((folder / "capsule-archive").iterdir())
    assert len(archives) == 1
    assert {path.name for path in archives[0].iterdir()} == {
        "capsule-live.jsonl", "capsule-session.json", "task-events.json"}
    assert (folder / "capsule-live.jsonl").is_file()


def test_reconcile_auto_reports_to_active_capsule(workspace, monkeypatch):
    folder, _spool = _live_session(workspace)
    args = SimpleNamespace(
        command="reconcile", workspace=workspace, item="REQ-001",
        actual=Path("actual.csv"), baseline=Path("baseline.csv"),
        key=["Month"], metric=["Sales"], tolerance="0", scope="test",
        ignore_totals=False, rel_tolerance=None, blank_key_as=None,
        clean_numeric=False,
    )
    run_dir = workspace / "runs" / "REC-001"
    run_dir.mkdir(parents=True)
    monkeypatch.setattr(pbi, "reconcile", lambda *a, **k: {
        "run": str(run_dir),
        "summary": {
            "status": "pass", "per_metric": {}, "counts": {},
            "keys": ["Month"], "metrics": ["Sales"], "unique_keys_count": 1,
        },
    })

    result = pbi._execute_command(args)

    assert result["summary"]["status"] == "pass"
    events = [json.loads(line) for line in
              (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [event["event"] for event in events[-2:]] == ["phase_started", "phase_done"]
    assert events[-1]["phase"] == "check"
    assert events[-1]["detail"]["status"] == "pass"


@pytest.mark.parametrize("command", ["refresh", "diff-inventory"])
def test_refresh_and_diff_auto_report_to_capsule(workspace, monkeypatch, command):
    folder, _spool = _live_session(workspace)
    if command == "refresh":
        args = SimpleNamespace(
            command="refresh", workspace=workspace, item="REQ-001", status=False)
        monkeypatch.setattr(pbi, "refresh", lambda *a, **k: {
            "discovered": 3, "scanned": 3, "reused": 2, "processed": 1})
        monkeypatch.setattr(pbi, "_count_broken_references", lambda *_: 0)
    else:
        args = SimpleNamespace(
            command="diff-inventory", workspace=workspace, item="REQ-001",
            baseline=None)
        monkeypatch.setattr(pbi, "run_diff_inventory", lambda *a, **k: {
            "no_new_breaks": False,
            "added": [{"field": "Sales[Missing]"}],
            "resolved": [],
            "baseline": "baseline.json",
            "current": "inventory.json",
        })

    pbi._execute_command(args)

    events = [json.loads(line) for line in
              (folder / "capsule-live.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [event["event"] for event in events[-2:]] == [
        "phase_started", "phase_done" if command == "refresh" else "phase_failed"]
    assert events[-1]["phase"] == (
        "refresh" if command == "refresh" else "check")
