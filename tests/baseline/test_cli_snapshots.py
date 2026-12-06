"""M0 baseline freeze: v1 CLI outputs, exit codes and JSON shapes.

Every test here records the *current* v1 behaviour.  Generated with
``PBIWB_RECORD_SNAPSHOTS=1`` and committed as golden files.  M1 must keep them
byte-identical after normalisation.
"""
import json
import shutil

import pytest

from helpers import assert_snapshot, invoke, make_project, normalize, write_csv


@pytest.fixture()
def cli_env(tmp_path):
    """A built workspace plus the extra inputs some commands need."""
    import pbi_workbench as pbi

    project, materials = make_project(tmp_path)
    workspace = tmp_path / "workspace"
    pbi.init(project, materials, workspace, "Mini.pbip")
    invoke(["new", workspace, "REC-001", "Baseline item", "--progress", "off"])
    actual = write_csv(tmp_path / "actual.csv", [["key", "Metric"], ["A", "100"]])
    baseline = write_csv(tmp_path / "baseline.csv", [["key", "Metric"], ["A", "100"]])
    failing = write_csv(tmp_path / "failing.csv", [["key", "Metric"], ["A", "130"]])
    inventory = workspace / "index" / "powerbi" / "inventory.json"
    baseline_inventory = workspace / "index" / "powerbi" / "inventory.baseline.json"
    shutil.copyfile(inventory, baseline_inventory)
    return {
        "tmp": tmp_path,
        "workspace": workspace,
        "actual": actual,
        "baseline": baseline,
        "failing": failing,
        "baseline_inventory": baseline_inventory,
        "paths": [tmp_path, workspace, actual, baseline, failing, baseline_inventory],
    }


def _result(rc, stdout, stderr, paths):
    return {
        "exit_code": rc,
        "stdout": normalize(stdout, paths),
        "stderr": normalize(stderr, paths),
    }


def _item(workspace, item_id="REC-001"):
    return workspace / "work-items" / item_id


# --------------------------------------------------------------------------
# init
# --------------------------------------------------------------------------
def test_snapshot_init(tmp_path):
    project, materials = make_project(tmp_path)
    workspace = tmp_path / "workspace"
    rc, out, err = invoke(["init", project, materials, workspace])
    assert_snapshot("init_ok", _result(rc, out, err, [tmp_path, workspace]))
    written = json.loads((workspace / "workspace.json").read_text(encoding="utf-8"))
    assert written["schema_version"] == 1
    assert written["version"] == 1
    assert written["pbip"] == "Mini.pbip"


def test_snapshot_init_rejects_nonempty_workspace(tmp_path):
    project, materials = make_project(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "stale.txt").write_text("x", encoding="utf-8")
    rc, out, err = invoke(["init", project, materials, workspace])
    assert_snapshot("init_nonempty", _result(rc, out, err, [tmp_path, workspace]))
    assert rc == 2


# --------------------------------------------------------------------------
# refresh
# --------------------------------------------------------------------------
def test_snapshot_refresh_full(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke(["refresh", ws, "--progress", "off"])
    assert_snapshot("refresh_full", _result(rc, out, err, cli_env["paths"]))
    assert rc == 0


def test_snapshot_refresh_status(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke(["refresh", ws, "--status", "--progress", "off"])
    assert_snapshot("refresh_status", _result(rc, out, err, cli_env["paths"]))
    assert rc == 0


# --------------------------------------------------------------------------
# new / validate / context
# --------------------------------------------------------------------------
def test_snapshot_new(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke(["new", ws, "REC-002", "Second item", "--progress", "off"])
    assert_snapshot("new_ok", _result(rc, out, err, cli_env["paths"]))
    assert rc == 0
    written = json.loads((_item(ws, "REC-002") / "item.json").read_text(encoding="utf-8"))
    assert written["schema_version"] == 1
    assert written["status"] == "draft"
    assert written["title"] == "Second item"


def test_snapshot_new_duplicate(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke(["new", ws, "REC-001", "Duplicate", "--progress", "off"])
    assert_snapshot("new_duplicate", _result(rc, out, err, cli_env["paths"]))
    assert rc == 2


def test_snapshot_validate(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke(["validate", ws, "REC-001", "--progress", "off"])
    assert_snapshot("validate_ok", _result(rc, out, err, cli_env["paths"]))
    assert rc == 0


def test_snapshot_validate_broken_spec(cli_env):
    ws = cli_env["workspace"]
    (_item(ws) / "spec.json").write_text("{not json", encoding="utf-8")
    rc, out, err = invoke(["validate", ws, "REC-001", "--progress", "off"])
    assert_snapshot("validate_broken", _result(rc, out, err, cli_env["paths"]))
    assert rc == 1


def test_snapshot_context(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke(["context", ws, "REC-001", "Sales", "--progress", "off"])
    assert_snapshot("context_ok", _result(rc, out, err, cli_env["paths"]))
    assert rc == 0


# --------------------------------------------------------------------------
# diff-inventory
# --------------------------------------------------------------------------
def test_snapshot_diff_inventory(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke(["diff-inventory", ws, "--progress", "off"])
    assert_snapshot("diff_inventory_ok", _result(rc, out, err, cli_env["paths"]))
    assert rc == 0


def test_snapshot_diff_inventory_missing_baseline(cli_env):
    ws = cli_env["workspace"]
    rc, out, err = invoke([
        "diff-inventory", ws, "--baseline", cli_env["tmp"] / "absent.json",
        "--progress", "off",
    ])
    assert_snapshot("diff_inventory_missing", _result(rc, out, err, cli_env["paths"]))
    assert rc == 2


# --------------------------------------------------------------------------
# reconcile: pass / fail / not_comparable / error
# --------------------------------------------------------------------------
def _reconcile(env, actual, expect_rc):
    ws = env["workspace"]
    rc, out, err = invoke([
        "reconcile", ws, "REC-001", actual, env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off",
    ])
    assert rc == expect_rc
    return _result(rc, out, err, env["paths"])


def test_snapshot_reconcile_pass(cli_env):
    assert_snapshot("reconcile_pass", _reconcile(cli_env, cli_env["actual"], 0))


def test_snapshot_reconcile_fail(cli_env):
    assert_snapshot("reconcile_fail", _reconcile(cli_env, cli_env["failing"], 1))


def test_snapshot_reconcile_not_comparable(cli_env):
    bad = write_csv(cli_env["tmp"] / "bad.csv", [["key"], ["A"]])
    cli_env["paths"].append(bad)
    assert_snapshot("reconcile_not_comparable", _reconcile(cli_env, bad, 2))


def test_snapshot_reconcile_error(cli_env):
    missing = cli_env["tmp"] / "missing.csv"
    assert_snapshot("reconcile_error", _reconcile(cli_env, missing, 3))


# --------------------------------------------------------------------------
# capsule
# --------------------------------------------------------------------------
def test_snapshot_capsule_no_phase():
    rc, out, err = invoke(["capsule"])
    assert_snapshot("capsule_no_phase", _result(rc, out, err, []))
    assert rc == 1


def test_snapshot_capsule_no_active():
    rc, out, err = invoke(["capsule", "mcp"])
    assert_snapshot("capsule_no_active", _result(rc, out, err, []))
    assert rc == 1


# --------------------------------------------------------------------------
# run: missing changes / full pass with plan + visual_manual
# --------------------------------------------------------------------------
def _run_args(env, changes=None):
    ws = env["workspace"]
    args = [
        "run", env["tmp"] / "project", env["tmp"] / "materials", ws,
        "REC-003", "Planned run",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off",
    ]
    if changes is not None:
        args += ["--mcp-changes", changes]
    return args


def test_snapshot_run_missing_changes(cli_env):
    rc, out, err = invoke(_run_args(cli_env))
    assert_snapshot("run_missing_changes", _result(rc, out, err, cli_env["paths"]))
    assert rc == 1


def test_snapshot_run_planned(cli_env):
    ws = cli_env["workspace"]
    changes = cli_env["tmp"] / "changes.json"
    changes.write_text(json.dumps({
        "1": [{"id": "M001", "target": "Sales[Total GMV]", "action": "add"}]
    }), encoding="utf-8")
    cli_env["paths"].append(changes)

    # first run bootstraps the work item; then attach a plan and re-run
    invoke(_run_args(cli_env, changes))
    item = _item(ws, "REC-003")
    (item / "plan.json").write_text(json.dumps({
        "version": 1, "item": "REC-003", "plan_ver": 1,
        "work_items": [{
            "id": "WI-01", "phase": "mcp", "title": "Sales base",
            "categories": [{
                "id": "C01", "root": "Sales", "name": "Sales Base",
                "steps": [{"id": "M001", "name": "Sales[Total GMV]", "action": "add"}],
            }],
        }],
    }, indent=2), encoding="utf-8")

    rc, out, err = invoke(_run_args(cli_env, changes))
    assert_snapshot("run_planned", _result(rc, out, err, cli_env["paths"]))
    assert rc == 0

    events = json.loads((item / "task-events.json").read_text(encoding="utf-8"))
    assert_snapshot("run_events_top_level", {
        "top_keys": sorted(events),
        "version": events["version"],
        "event_sequence": [e["event"] for e in events["events"]],
        "manual_phases": [e["phase"] for e in events["events"]
                          if e["event"] == "phase_manual"],
        "task_finished_ok": [e["ok"] for e in events["events"]
                             if e["event"] == "task_finished"],
    })
