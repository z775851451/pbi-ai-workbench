"""M3 tests: structured evidence collection, row-count reconciliation, and gates."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from core import events as core_events
from core import evidence as core_evidence
from core import gates as core_gates
import pbi_progress_model as pm
from conftest import build_workspace, pbi, write_csv

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "pbi_workbench.py"), *(str(a) for a in args)],
        capture_output=True, text=True, cwd=str(REPO_ROOT),
    )


def _setup_run_inputs(tmp_path):
    workspace = build_workspace(tmp_path)
    actual = write_csv(tmp_path / "actual.csv", [["key", "Metric"], ["A", "100"]])
    baseline = write_csv(tmp_path / "baseline.csv", [["key", "Metric"], ["A", "100"]])
    failing_actual = write_csv(tmp_path / "failing.csv", [["key", "Metric"], ["A", "140"]])
    changes = tmp_path / "changes.json"
    changes.write_text(
        json.dumps({"1": [{"id": "M001", "target": "Sales[Total]", "action": "add"}]}),
        encoding="utf-8",
    )
    return {
        "project": tmp_path / "project",
        "materials": tmp_path / "materials",
        "workspace": workspace,
        "actual": actual,
        "baseline": baseline,
        "failing_actual": failing_actual,
        "changes": changes,
    }


# ---------------------------------------------------------------------------
# L3 Core Architecture Invariants
# ---------------------------------------------------------------------------

def test_m3_core_modules_have_no_ui_dependencies():
    for module in (core_evidence, core_gates):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "AppKit" not in source
        assert "tkinter" not in source
        assert "PySide6" not in source


def test_m3_event_types_registered_in_core_envelope():
    for kind in ("evidence_collected", "gate_passed", "gate_failed"):
        env = core_events.envelope(kind, event_id="evt-m3", seq=1)
        assert env["type"] == kind


# ---------------------------------------------------------------------------
# Row-count reconciliation (source table vs model table)
# ---------------------------------------------------------------------------

def test_row_count_reconcile_pass_and_tolerance():
    doc = core_evidence.reconcile_row_counts([
        {"table": "Sales", "source_table": "dwd_sales", "model_table": "Sales",
         "source_rows": 1000, "model_rows": 1000},
        {"table": "DateTable", "source_rows": 365, "model_rows": 366, "tolerance": 1},
    ], item="REC-001", run_id="RUN-abc")
    assert doc["schema"] == core_evidence.ROW_COUNT_SCHEMA
    assert doc["status"] == "pass"
    assert doc["summary"] == {
        "total_tables": 2,
        "passed_tables": 2,
        "failed_tables": 0,
        "error_tables": 0,
        "total_source_rows": 1365,
        "total_model_rows": 1366,
        "total_abs_diff": 1,
    }
    assert doc["tables"][0]["diff"] == 0
    assert doc["tables"][0]["source_table"] == "dwd_sales"
    assert doc["tables"][1]["status"] == "pass"


def test_row_count_reconcile_detects_mismatch_and_invalid_entries():
    doc = core_evidence.reconcile_row_counts([
        {"table": "Sales", "source_rows": 1000, "model_rows": 980},
        {"table": "BadTable", "source_rows": -5, "model_rows": 10},
        {"table": "NullTable", "source_rows": None, "model_rows": 10},
    ])
    assert doc["status"] == "fail"
    assert doc["summary"]["failed_tables"] == 1
    assert doc["summary"]["error_tables"] == 2
    assert "Sales" in doc["tables"][0]["reason"]
    assert doc["tables"][0]["diff"] == -20
    assert doc["tables"][0]["diff_ratio"] == 0.02
    assert doc["tables"][1]["status"] == "error"
    assert doc["tables"][2]["status"] == "error"


def test_load_row_count_records_from_csv_and_dict_formats(tmp_path):
    csv_path = write_csv(tmp_path / "rc.csv", [
        ["table", "source_table", "model_table", "source_rows", "model_rows", "tolerance"],
        ["Sales", "ods_sales", "Sales", "500", "500", "0"],
        ["DateTable", "dim_date", "DateTable", "365", "365", "0"],
    ])
    from_csv = core_evidence.reconcile_row_counts(csv_path)
    assert from_csv["status"] == "pass"
    assert from_csv["summary"]["total_tables"] == 2

    from_map = core_evidence.reconcile_row_counts({
        "Sales": {"source_rows": "1,200", "model_rows": 1200},
    })
    assert from_map["status"] == "pass"
    assert from_map["tables"][0]["source_rows"] == 1200

    empty = core_evidence.reconcile_row_counts([])
    assert empty["status"] == "missing"


# ---------------------------------------------------------------------------
# Redaction, collection, integrity, and gate evaluation
# ---------------------------------------------------------------------------

def test_redact_payload_masks_keys_and_regex_patterns():
    payload = {
        "server": "localhost:1234",
        "api_token": "secret-123",
        "note": "owner email is alice@example.com",
        "nested": [{"password": "pw", "ok": True}],
    }
    redacted = core_evidence.redact_payload(
        payload, ["key:api_token", "key:password", r"[\w.+-]+@[\w.-]+"],
    )
    assert redacted["api_token"] == "[REDACTED]"
    assert redacted["nested"][0]["password"] == "[REDACTED]"
    assert redacted["note"] == "owner email is [REDACTED]"
    assert redacted["server"] == "localhost:1234"


def test_collect_and_gate_pass_then_detect_tampering_and_missing(tmp_path):
    folder = tmp_path / "item"
    folder.mkdir()

    manifest = core_evidence.collect_evidence(
        folder,
        "REC-100",
        query_results=[{"name": "Sales check", "status": "ok", "rows": [{"k": "A", "v": 1}]}],
        refresh_result={"discovered": 1, "scanned": 1, "reused": 0, "processed": 1, "removed": 0},
        row_counts=[{"table": "Sales", "source_rows": 100, "model_rows": 100}],
    )
    assert manifest["complete"] is True
    assert set(manifest["present_kinds"]) == set(core_evidence.EVIDENCE_KINDS)
    assert (folder / "evidence" / "query-results.json").is_file()
    assert (folder / "evidence" / "refresh-log.json").is_file()
    assert (folder / "evidence" / "row-count-reconcile.json").is_file()
    assert (folder / "evidence" / "manifest.json").is_file()

    report = core_gates.evaluate_evidence_gate(folder, item="REC-100")
    assert report["passed"] is True
    assert report["status"] == "pass"
    assert (folder / "evidence" / "gate-report.json").is_file()

    # Tampering with an evidence file triggers SHA-256 integrity failure
    rc_file = folder / "evidence" / "row-count-reconcile.json"
    tampered = json.loads(rc_file.read_text(encoding="utf-8"))
    tampered["note"] = "edited after manifest"
    rc_file.write_text(json.dumps(tampered), encoding="utf-8")
    tamper_report = core_gates.evaluate_evidence_gate(folder, item="REC-100")
    assert tamper_report["passed"] is False
    assert "evidence:row_count_reconcile" in tamper_report["failed_checks"]
    assert any("integrity mismatch" in r for r in tamper_report["reasons"])

    # Re-collecting without row_counts removes stale file so missing is honestly reported
    manifest2 = core_evidence.collect_evidence(
        folder,
        "REC-100",
        query_results=[{"name": "Sales check", "status": "ok", "rows": [{"k": "A", "v": 1}]}],
        refresh_result={"discovered": 1, "scanned": 1, "reused": 0, "processed": 1, "removed": 0},
    )
    assert manifest2["complete"] is False
    assert "row_count_reconcile" in manifest2["missing_kinds"]
    assert not rc_file.exists()

    missing_report = core_gates.evaluate_evidence_gate(folder, item="REC-100")
    assert missing_report["passed"] is False
    assert "row_count_reconcile" in missing_report["missing_evidence"]


def test_gate_fails_when_manifest_missing(tmp_path):
    folder = tmp_path / "empty-item"
    folder.mkdir()
    report = core_gates.evaluate_evidence_gate(folder, item="REC-404")
    assert report["passed"] is False
    assert "evidence:manifest" in report["failed_checks"]
    assert set(report["missing_evidence"]) == set(core_gates.DEFAULT_REQUIRED_EVIDENCE)


# ---------------------------------------------------------------------------
# End-to-end run_task & CLI integration (v1 compatibility + M3 gate behavior)
# ---------------------------------------------------------------------------

def test_v1_run_auto_persists_evidence_without_breaking_v1_output(tmp_path):
    env = _setup_run_inputs(tmp_path)
    proc = _run_cli(
        "run", env["project"], env["materials"], env["workspace"],
        "REC-301", "V1 compat run",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", env["changes"],
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    # v1 stdout contract stays strictly unchanged (no extra top-level keys)
    assert sorted(out.keys()) == ["check", "ok", "rounds"]
    assert out["ok"] is True

    # Evidence files are still automatically persisted on disk for human review
    ev_dir = env["workspace"] / "work-items" / "REC-301" / "evidence"
    assert (ev_dir / "manifest.json").is_file()
    assert (ev_dir / "query-results.json").is_file()
    assert (ev_dir / "refresh-log.json").is_file()


def test_run_with_evidence_gate_fails_explicitly_when_row_counts_missing(tmp_path):
    env = _setup_run_inputs(tmp_path)
    proc = _run_cli(
        "run", env["project"], env["materials"], env["workspace"],
        "REC-302", "Strict gate missing row counts",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", env["changes"],
        "--evidence-gate",
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["ok"] is False
    assert out["reason"] == "evidence_gate_failed"
    assert "row_count_reconcile" in out["gate"]["missing_evidence"]

    events_doc = json.loads(
        (env["workspace"] / "work-items" / "REC-302" / "task-events.json").read_text(encoding="utf-8")
    )
    assert events_doc["failure"] and "evidence_gate_failed" in events_doc["failure"]
    event_names = [e["event"] for e in events_doc["events"]]
    assert "evidence_collected" in event_names
    assert "gate_failed" in event_names
    assert any(e["event"] == "phase_failed" and e.get("phase") == "gate" for e in events_doc["events"])
    finished = [e for e in events_doc["events"] if e["event"] == "task_finished"]
    assert len(finished) == 1 and finished[0]["ok"] is False


def test_run_with_matching_row_counts_passes_gate_and_persists_all_evidence(tmp_path):
    env = _setup_run_inputs(tmp_path)
    rc_file = tmp_path / "row-counts.json"
    rc_file.write_text(json.dumps([
        {"table": "Sales", "source_rows": 1200, "model_rows": 1200},
        {"table": "DateTable", "source_rows": 365, "model_rows": 365},
    ]), encoding="utf-8")
    refresh_file = tmp_path / "dataset-refresh.json"
    refresh_file.write_text(json.dumps([
        {"target": "Sales", "status": "completed", "rows_loaded": 1200},
    ]), encoding="utf-8")

    proc = _run_cli(
        "run", env["project"], env["materials"], env["workspace"],
        "REC-303", "Full M3 run",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", env["changes"],
        "--row-counts", rc_file, "--refresh-log", refresh_file,
        "--evidence-gate",
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["ok"] is True
    assert out["evidence"]["complete"] is True
    assert out["gate"]["passed"] is True

    ev_dir = env["workspace"] / "work-items" / "REC-303" / "evidence"
    for fname in ("manifest.json", "query-results.json", "refresh-log.json",
                  "row-count-reconcile.json", "gate-report.json"):
        assert (ev_dir / fname).is_file()

    rc_doc = json.loads((ev_dir / "row-count-reconcile.json").read_text(encoding="utf-8"))
    assert rc_doc["status"] == "pass"
    assert rc_doc["summary"]["total_tables"] == 2

    rl_doc = json.loads((ev_dir / "refresh-log.json").read_text(encoding="utf-8"))
    assert rl_doc["status"] == "ok"
    assert rl_doc["summary"]["total"] == 2  # workspace_refresh + dataset_refresh

    events_doc = json.loads(
        (env["workspace"] / "work-items" / "REC-303" / "task-events.json").read_text(encoding="utf-8")
    )
    event_names = [e["event"] for e in events_doc["events"]]
    assert "evidence_collected" in event_names
    assert "gate_passed" in event_names
    assert "gate_failed" not in event_names
    assert events_doc["failure"] is None

    # delivery_manifest surfaces the persisted M3 evidence paths
    import pbi_task_runtime as task_runtime
    delivery = task_runtime.delivery_manifest(env["workspace"] / "work-items" / "REC-303", "REC-303")
    assert "evidence/manifest.json" in delivery["evidence"]
    assert "evidence/gate-report.json" in delivery["evidence"]


def test_run_fails_gate_on_row_count_mismatch(tmp_path):
    env = _setup_run_inputs(tmp_path)
    rc_csv = write_csv(tmp_path / "mismatch.csv", [
        ["table", "source_rows", "model_rows"],
        ["Sales", "1000", "950"],
    ])
    proc = _run_cli(
        "run", env["project"], env["materials"], env["workspace"],
        "REC-304", "Row count mismatch",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", env["changes"],
        "--row-counts", rc_csv,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["ok"] is False
    assert out["reason"] == "evidence_gate_failed"
    assert "evidence:row_count_reconcile" in out["gate"]["failed_checks"]
    assert any("Sales" in r and "-50" in r for r in out["gate"]["reasons"])

    events_doc = json.loads(
        (env["workspace"] / "work-items" / "REC-304" / "task-events.json").read_text(encoding="utf-8")
    )
    gate_failed = [e for e in events_doc["events"] if e["event"] == "gate_failed"]
    assert len(gate_failed) == 1
    assert "Sales" in gate_failed[0]["reason"]


def test_run_fails_gate_on_failed_dataset_refresh_log(tmp_path):
    env = _setup_run_inputs(tmp_path)
    rc_file = tmp_path / "rc.json"
    rc_file.write_text(json.dumps([{"table": "Sales", "source_rows": 10, "model_rows": 10}]), encoding="utf-8")
    bad_refresh = tmp_path / "bad-refresh.json"
    bad_refresh.write_text(json.dumps([
        {"target": "Sales", "status": "failed", "error": "Gateway timeout"},
    ]), encoding="utf-8")

    proc = _run_cli(
        "run", env["project"], env["materials"], env["workspace"],
        "REC-305", "Failed refresh log",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", env["changes"],
        "--row-counts", rc_file, "--refresh-log", bad_refresh,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["ok"] is False
    assert "evidence:refresh_log" in out["gate"]["failed_checks"]


def test_run_v2_respects_workbench_yaml_required_evidence(tmp_path):
    env = _setup_run_inputs(tmp_path)
    (env["workspace"] / "workbench.yaml").write_text(
        "schema: pbi-workbench/project/v1\n"
        "gate:\n"
        "  require_evidence: true\n"
        "  required_evidence: [query_results, refresh_log, row_count_reconcile]\n",
        encoding="utf-8",
    )
    proc = _run_cli(
        "--engine", "v2",
        "run", env["project"], env["materials"], env["workspace"],
        "REC-306", "V2 config gate",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", env["changes"],
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["reason"] == "evidence_gate_failed"
    assert "row_count_reconcile" in out["gate"]["missing_evidence"]


def test_run_max_rounds_failed_reconcile_still_collects_evidence_and_fails_gate(tmp_path):
    env = _setup_run_inputs(tmp_path)
    rc_file = tmp_path / "rc.json"
    rc_file.write_text(json.dumps([{"table": "Sales", "source_rows": 10, "model_rows": 10}]), encoding="utf-8")
    proc = _run_cli(
        "run", env["project"], env["materials"], env["workspace"],
        "REC-307", "Max rounds fail",
        "--actual", env["failing_actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--max-rounds", "1", "--progress", "off",
        "--mcp-changes", env["changes"], "--row-counts", rc_file,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["ok"] is False
    assert out["reason"] == "max_rounds_reached"
    assert out["gate"]["passed"] is False
    assert "gate:reconcile" in out["gate"]["failed_checks"]


def test_evidence_cli_collect_check_and_show(tmp_path):
    env = _setup_run_inputs(tmp_path)
    pbi.new_item(env["workspace"], "REC-308", "CLI evidence test")

    # Initially check fails because no evidence has been collected
    chk_fail = _run_cli("evidence", "check", env["workspace"], "REC-308", "--record-events")
    assert chk_fail.returncode == 1
    assert json.loads(chk_fail.stdout)["ok"] is False

    # Collect all three evidence files
    q_file = tmp_path / "queries.json"
    q_file.write_text(json.dumps([{"name": "GMV Check", "status": "ok", "rows": [{"GMV": 100}]}]), encoding="utf-8")
    r_file = tmp_path / "refresh.json"
    r_file.write_text(json.dumps([{"target": "Sales", "status": "ok"}]), encoding="utf-8")
    rc_file = tmp_path / "rc.json"
    rc_file.write_text(json.dumps([{"table": "Sales", "source_rows": 50, "model_rows": 50}]), encoding="utf-8")

    col = _run_cli(
        "evidence", "collect", env["workspace"], "REC-308",
        "--query-results", q_file, "--refresh-log", r_file, "--row-counts", rc_file,
    )
    assert col.returncode == 0, col.stderr
    assert json.loads(col.stdout)["evidence"]["complete"] is True

    chk_ok = _run_cli("evidence", "check", env["workspace"], "REC-308", "--record-events")
    assert chk_ok.returncode == 0, chk_ok.stderr
    assert json.loads(chk_ok.stdout)["gate"]["passed"] is True

    shown = _run_cli("evidence", "show", env["workspace"], "REC-308")
    assert shown.returncode == 0
    bundle = json.loads(shown.stdout)["evidence"]
    assert bundle["manifest"]["complete"] is True
    assert bundle["documents"]["row_count_reconcile"]["status"] == "pass"
    assert bundle["gate"]["passed"] is True


def test_capsule_model_renders_m3_gate_failure_without_cycles():
    model = pm.CapsuleModel()
    gate_report = {
        "passed": False,
        "status": "fail",
        "missing_evidence": ["row_count_reconcile"],
        "gate_report_path": "evidence/gate-report.json",
        "checks": [
            {"id": "evidence:query_results", "passed": True, "status": "pass", "reason": None},
            {"id": "evidence:row_count_reconcile", "passed": False, "status": "missing",
             "reason": "missing required evidence: row_count_reconcile"},
        ],
    }
    model.apply({"event": "task_started", "item": "REC-309", "title": "Gate UI", "workspace": "ws"})
    model.apply({"event": "evidence_collected", "evidence": {"complete": False}})
    model.apply({"event": "phase_started", "phase": "gate", "round": 1, "detail": {}})
    model.apply({"event": "phase_failed", "phase": "gate", "round": 1,
                 "reason": "evidence_gate_failed", "detail": {"gate": gate_report}})
    model.apply({"event": "gate_failed", "reason": "evidence_gate_failed", "gate": gate_report})
    model.apply({"event": "task_finished", "ok": False, "reason": "evidence_gate_failed"})

    assert model.evidence == {"complete": False}
    assert model.gate["passed"] is False
    assert model.ok is False
    rows = model.rows()
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "rows must not contain duplicate IDs or cycles"
    assert "phase:gate" in ids
    assert any("missing_evidence" in row_id for row_id in ids)


def test_gate_blocks_path_traversal_missing_sha_and_forged_summary(tmp_path):
    """M3 hardening: reject traversal kinds, stripped manifest sha256, and forged summaries."""
    ws_file = tmp_path / "outside.json"
    ws_file.write_text(json.dumps({"status": "ok"}), encoding="utf-8")

    folder = tmp_path / "item"
    folder.mkdir()
    core_evidence.collect_evidence(
        folder,
        "REC-399",
        query_results=[{"name": "Q1", "status": "ok", "rows": [{"a": 1}]}],
        refresh_result={"discovered": 1, "scanned": 1, "reused": 0, "processed": 1, "removed": 0},
        row_counts=[{"table": "Sales", "source_rows": 10, "model_rows": 10}],
    )

    # 1) Path traversal in required_kinds must fail cleanly without reading outside files
    trav = core_gates.evaluate_evidence_gate(
        folder, item="REC-399", required_kinds=["../../outside"], persist=False,
    )
    assert trav["passed"] is False
    assert any("invalid evidence kind" in r for r in trav["reasons"])

    # 2) Stripping sha256 from manifest must NOT bypass integrity check
    manifest_path = folder / "evidence" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["artifacts"]["row_count_reconcile"]["sha256"] = None
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    no_sha = core_gates.evaluate_evidence_gate(folder, item="REC-399", persist=False)
    assert no_sha["passed"] is False
    assert any("lacks sha256" in r for r in no_sha["reasons"])

    # 3) Forged top-level status=pass with failing table entry must be caught
    rc_path = folder / "evidence" / "row-count-reconcile.json"
    forged_rc = {
        "schema": core_evidence.ROW_COUNT_SCHEMA,
        "status": "pass",
        "summary": {"total_tables": 1, "passed_tables": 1, "failed_tables": 0, "error_tables": 0},
        "tables": [{"table": "Sales", "status": "fail", "reason": "forged mismatch"}],
    }
    rc_path.write_text(json.dumps(forged_rc), encoding="utf-8")
    manifest["artifacts"]["row_count_reconcile"]["sha256"] = core_evidence.sha256_file(rc_path)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    forged = core_gates.evaluate_evidence_gate(folder, item="REC-399", persist=False)
    assert forged["passed"] is False
    assert any("forged mismatch" in r for r in forged["reasons"])


def test_evidence_handles_bool_nan_invalid_counters_and_empty_csv(tmp_path):
    """M3 hardening: defensive parsing for bool/nan row_count, non-dict counters, empty CSV, bad regex."""
    empty_csv = write_csv(tmp_path / "empty_queries.csv", [["ColA", "ColB"]])
    q_doc = core_evidence.build_query_results_evidence(
        item="REC-398",
        extra_queries=empty_csv,
    )
    assert q_doc["queries"][0]["status"] == "empty"
    assert q_doc["queries"][0]["columns"] == ["ColA", "ColB"]

    q_weird = core_evidence.build_query_results_evidence(
        item="REC-398",
        extra_queries=[
            {"name": "bool_rc", "status": "ok", "row_count": True},
            {"name": "nan_rc", "status": "ok", "row_count": float("nan")},
            {"name": "str_rc", "status": "ok", "row_count": "1,250"},
        ],
    )
    assert [q["row_count"] for q in q_weird["queries"]] == [0, 0, 1250]

    r_doc = core_evidence.build_refresh_log_evidence(
        item="REC-398",
        extra_logs=[{"target": "Sales", "status": "ok", "counters": "not-a-dict"}],
    )
    assert r_doc["status"] == "ok"
    assert "counters" not in r_doc["entries"][0]

    with pytest.raises(ValueError, match="Invalid redaction regex"):
        core_evidence.redact_payload({"a": "b"}, ["[unclosed"])
