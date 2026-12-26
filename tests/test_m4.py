"""M4 tests: Agent Gateway (programmatic, JSON-RPC stdio, HTTP+SSE, and CLI interop)."""
import json
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from core import gateway as core_gateway
import pbi_progress_model as pm
from conftest import build_workspace, pbi, write_csv

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_cli(*args, stdin_text=None):
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "pbi_workbench.py"), *(str(a) for a in args)],
        input=stdin_text,
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )


def _sample_plan(item="REC-401"):
    return {
        "version": 1,
        "item": item,
        "plan_ver": 1,
        "work_items": [
            {
                "id": "WI-01",
                "phase": "mcp",
                "title": "Sales measures",
                "categories": [
                    {
                        "id": "C01",
                        "root": "Sales",
                        "name": "Sales Base",
                        "steps": [
                            {
                                "id": "M001",
                                "name": "Sales[Total GMV]",
                                "action": "add",
                                "description": "Total sales GMV",
                            }
                        ],
                    }
                ],
            }
        ],
    }


def _make_gateway_env(tmp_path):
    workspace = build_workspace(tmp_path)
    actual = write_csv(tmp_path / "actual.csv", [["key", "Metric"], ["A", "100"]])
    baseline = write_csv(tmp_path / "baseline.csv", [["key", "Metric"], ["A", "100"]])
    return {
        "project": tmp_path / "project",
        "materials": tmp_path / "materials",
        "workspace": workspace,
        "actual": actual,
        "baseline": baseline,
    }


def _base_request(env, item="REC-401", **overrides):
    req = {
        "workspace": str(env["workspace"]),
        "item": item,
        "title": "Gateway task " + item,
        "plan": _sample_plan(item),
        "actual": str(env["actual"]),
        "baseline": str(env["baseline"]),
        "keys": ["key"],
        "metrics": ["Metric"],
        "tolerance": "0",
        "scope": "dev",
        "mcp_changes": {
            "1": [{"id": "M001", "target": "Sales[Total GMV]", "action": "add"}],
        },
        "row_counts": [
            {"table": "Sales", "source_rows": 100, "model_rows": 100},
            {"table": "DateTable", "source_rows": 365, "model_rows": 365},
        ],
        "evidence_gate": True,
        "actor": {"kind": "agent", "id": "codex"},
    }
    req.update(overrides)
    return req


# ---------------------------------------------------------------------------
# L3 Architecture & Request Validation
# ---------------------------------------------------------------------------

def test_m4_gateway_core_has_no_ui_dependencies():
    source = Path(core_gateway.__file__).read_text(encoding="utf-8")
    assert "AppKit" not in source
    assert "tkinter" not in source
    assert "PySide6" not in source


def test_validate_task_request_rejects_bad_plan_and_disallowed_agent(tmp_path):
    env = _make_gateway_env(tmp_path)
    bad_plan = {
        "version": 1,
        "item": "REC-401",
        "work_items": [{
            "id": "WI-01",
            "categories": [{"id": "C01", "steps": [{"id": "M1"}, {"id": "M1"}]}],
        }],
    }
    res = core_gateway.validate_task_request(_base_request(env, plan=bad_plan))
    assert res["ok"] is False
    assert any("duplicate step id" in err for err in res["errors"])

    mismatch_plan = _sample_plan("REC-999")
    res2 = core_gateway.validate_task_request(_base_request(env, item="REC-401", plan=mismatch_plan))
    assert res2["ok"] is False
    assert any("does not match" in err for err in res2["errors"])

    bad_actor = _base_request(env, actor={"kind": "agent", "id": "rogue-bot"})
    res3 = core_gateway.validate_task_request(bad_actor, enforce_allowed_agents=True)
    assert res3["ok"] is False
    assert any("agents.allowed" in err for err in res3["errors"])


# ---------------------------------------------------------------------------
# Programmatic AgentGateway: submit plan, stream events, retrieve M3 evidence
# ---------------------------------------------------------------------------

def test_gateway_submit_streams_events_and_recovers_from_disk_after_restart(tmp_path):
    env = _make_gateway_env(tmp_path)
    gw = pbi.create_agent_gateway(enforce_allowed_agents=True)

    streamed = []
    res = gw.submit_task(
        _base_request(env, item="REC-401"),
        on_event=lambda ev, seq: streamed.append((seq, ev)),
    )
    assert res["ok"] is True, res
    assert res["status"] == "succeeded"
    assert res["plan_written"] is True
    assert res["evidence"]["complete"] is True
    assert res["gate"]["passed"] is True
    assert res["events_count"] == len(streamed)

    # Streamed events reuse the exact existing event protocol and feed CapsuleModel cleanly
    names = [ev["event"] for _, ev in streamed]
    assert names[0] == "task_started"
    assert "goal_planned" in names
    assert "step_planned" in names
    assert "step_done" in names
    assert "evidence_collected" in names
    assert "gate_passed" in names
    assert names[-1] == "task_finished"

    model = pm.CapsuleModel()
    for _, ev in streamed:
        model.apply(ev)
    assert model.ok is True
    assert model.gate["passed"] is True
    row_ids = [r["id"] for r in model.rows()]
    assert len(row_ids) == len(set(row_ids))

    # A brand-new stateless AgentGateway instance recovers everything from disk
    fresh_gw = core_gateway.AgentGateway()
    result_doc = fresh_gw.get_result(env["workspace"], "REC-401")
    assert result_doc["ok"] is True
    assert result_doc["status"] == "succeeded"
    assert result_doc["task_id"] == res["task_id"]
    assert result_doc["plan_present"] is True
    assert result_doc["gate"]["passed"] is True

    # Incremental event polling with cursor and envelope wrapping
    ev_page1 = fresh_gw.get_events(env["workspace"], "REC-401", since_seq=0, envelope=True)
    assert ev_page1["ok"] is True
    assert ev_page1["events"][0]["schema"] == "pbi-workbench.event/v1"
    assert ev_page1["events"][0]["source"] == "gateway"
    assert ev_page1["events"][0]["type"] == "task_started"
    split = ev_page1["next_seq"] - 2
    ev_page2 = fresh_gw.get_events(env["workspace"], "REC-401", since_seq=split)
    assert len(ev_page2["events"]) == 2
    assert ev_page2["events"][-1]["event"] == "task_finished"

    # M3 evidence retrieval (full bundle + single kind + live gate re-verify)
    ev_bundle = fresh_gw.get_evidence(env["workspace"], "REC-401", verify_gate=True)
    assert ev_bundle["ok"] is True
    assert ev_bundle["manifest"]["complete"] is True
    assert ev_bundle["documents"]["row_count_reconcile"]["status"] == "pass"
    assert ev_bundle["gate"]["passed"] is True

    rc_only = fresh_gw.get_evidence(env["workspace"], "REC-401", kind="row_count_reconcile")
    assert rc_only["ok"] is True
    assert rc_only["document"]["summary"]["total_tables"] == 2

    listing = fresh_gw.list_tasks(env["workspace"])
    assert listing["count"] == 1
    assert listing["tasks"][0]["item"] == "REC-401"
    assert listing["tasks"][0]["gate_passed"] is True


def test_gateway_surfaces_m3_gate_failure_in_result_and_events(tmp_path):
    env = _make_gateway_env(tmp_path)
    gw = pbi.create_agent_gateway()
    streamed = []
    res = gw.submit_task(
        _base_request(
            env,
            item="REC-402",
            row_counts=[{"table": "Sales", "source_rows": 100, "model_rows": 80}],
        ),
        on_event=lambda ev, seq: streamed.append(ev),
    )
    assert res["ok"] is False
    assert res["status"] == "failed"
    assert res["gate"]["passed"] is False
    assert any("Sales" in r for r in res["gate"]["reasons"])
    assert any(ev.get("event") == "gate_failed" for ev in streamed)
    assert streamed[-1]["event"] == "task_finished" and streamed[-1]["ok"] is False

    stored = gw.get_result(env["workspace"], "REC-402")
    assert stored["ok"] is False
    assert stored["status"] == "failed"
    assert stored["gate"]["passed"] is False


def test_gateway_stage_only_and_async_execution(tmp_path):
    env = _make_gateway_env(tmp_path)
    gw = pbi.create_agent_gateway()

    # Stage-only writes plan.json without running yet
    staged = gw.submit_task(_base_request(env, item="REC-403", execute=False))
    assert staged["ok"] is True
    assert staged["status"] == "queued"
    assert staged["plan_written"] is True
    assert (env["workspace"] / "work-items" / "REC-403" / "plan.json").is_file()

    # Async execution streams live events to subscriber and finishes cleanly
    sub_q = gw.subscribe(env["workspace"], "REC-404")
    started = gw.submit_task(_base_request(env, item="REC-404", async_mode=True))
    assert started["ok"] is True
    assert started["async"] is True

    received = []
    while True:
        msg = sub_q.get(timeout=15)
        if msg is None:
            break
        received.append(msg["event"])
    gw.unsubscribe(env["workspace"], "REC-404", sub_q)

    final = gw.wait_task(started["task_id"], timeout=15)
    assert final["ok"] is True
    assert final["status"] == "succeeded"
    assert any(e.get("event") == "gate_passed" for e in received)
    assert received[-1]["event"] == "task_finished"


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 over stdio transport (subprocess)
# ---------------------------------------------------------------------------

def test_gateway_stdio_jsonrpc_lifecycle(tmp_path):
    env = _make_gateway_env(tmp_path)
    requests = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "gateway.ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "gateway.capabilities"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "task.submit",
                    "params": _base_request(env, item="REC-405")}),
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "task.events",
                    "params": {"workspace": str(env["workspace"]), "item": "REC-405", "since_seq": 0}}),
        json.dumps({"jsonrpc": "2.0", "id": 5, "method": "task.evidence",
                    "params": {"workspace": str(env["workspace"]), "item": "REC-405",
                               "kind": "row_count_reconcile"}}),
        json.dumps({"jsonrpc": "2.0", "id": 6, "method": "task.list",
                    "params": {"workspace": str(env["workspace"])}}),
        "{malformed json",
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "no.such.method"}),
    ]
    proc = _run_cli("gateway", "stdio", stdin_text="\n".join(requests) + "\n")
    assert proc.returncode == 0, proc.stderr

    messages = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    notifications = [m for m in messages if m.get("method") == "task.event"]
    responses = {m["id"]: m for m in messages if "id" in m and m["id"] is not None}
    parse_errors = [m for m in messages if m.get("id") is None and "error" in m]

    assert responses[1]["result"]["ok"] is True
    assert "task.submit" in responses[2]["result"]["methods"]
    assert responses[3]["result"]["ok"] is True
    assert responses[3]["result"]["gate"]["passed"] is True
    assert len(notifications) >= 5
    assert any(n["params"]["event"].get("event") == "gate_passed" for n in notifications)
    assert responses[4]["result"]["total_events"] >= 5
    assert responses[5]["result"]["document"]["status"] == "pass"
    assert responses[6]["result"]["count"] == 1
    assert len(parse_errors) == 1 and parse_errors[0]["error"]["code"] == -32700
    assert responses[7]["error"]["code"] == -32601


# ---------------------------------------------------------------------------
# Local HTTP + SSE transport
# ---------------------------------------------------------------------------

def _http_json(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_gateway_http_and_sse_endpoints(tmp_path):
    env = _make_gateway_env(tmp_path)
    gw = pbi.create_agent_gateway()
    server = core_gateway.create_http_server(gw, host="127.0.0.1", port=0)
    host, port = server.server_address
    base = f"http://{host}:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, health = _http_json(f"{base}/health")
        assert status == 200 and health["ok"] is True

        # Bad plan returns HTTP 400
        status, err = _http_json(f"{base}/v1/tasks", method="POST",
                                 body=_base_request(env, item="BAD-ID"))
        assert status == 400 and err["ok"] is False

        # Valid task with plan + M3 row counts returns HTTP 200
        status, submitted = _http_json(f"{base}/v1/tasks", method="POST",
                                       body=_base_request(env, item="REC-406"))
        assert status == 200 and submitted["ok"] is True
        assert submitted["gate"]["passed"] is True

        ws_q = urllib.parse.urlencode({"workspace": str(env["workspace"])})

        status, res_doc = _http_json(f"{base}/v1/tasks/REC-406?{ws_q}")
        assert status == 200 and res_doc["status"] == "succeeded"

        status, ev_doc = _http_json(f"{base}/v1/tasks/REC-406/events?{ws_q}&since=0")
        assert status == 200 and ev_doc["total_events"] >= 5

        # SSE stream endpoint returns text/event-stream frames
        with urllib.request.urlopen(f"{base}/v1/tasks/REC-406/events?{ws_q}&stream=1", timeout=15) as sse:
            assert "text/event-stream" in sse.headers.get("Content-Type", "")
            raw_sse = sse.read().decode("utf-8")
        assert "event: task_started" in raw_sse
        assert "event: gate_passed" in raw_sse
        assert "event: task_finished" in raw_sse

        status, evi = _http_json(f"{base}/v1/tasks/REC-406/evidence?{ws_q}&verify_gate=1")
        assert status == 200 and evi["gate"]["passed"] is True
        assert evi["documents"]["row_count_reconcile"]["status"] == "pass"

        # M3 gate failure returns HTTP 422 with structured gate failure report
        status, failed = _http_json(
            f"{base}/v1/tasks",
            method="POST",
            body=_base_request(env, item="REC-407", row_counts=None, evidence_gate=True),
        )
        assert status == 422 and failed["ok"] is False
        assert "row_count_reconcile" in failed["gate"]["missing_evidence"]

        # JSON-RPC over HTTP /v1/rpc
        status, rpc_res = _http_json(
            f"{base}/v1/rpc",
            method="POST",
            body={"jsonrpc": "2.0", "id": 9, "method": "task.list",
                  "params": {"workspace": str(env["workspace"])}},
        )
        assert status == 200 and rpc_res["result"]["count"] == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# CLI <-> Gateway Parallel Interoperability
# ---------------------------------------------------------------------------

def test_cli_and_gateway_coexist_and_interoperate_on_shared_workspace(tmp_path):
    env = _make_gateway_env(tmp_path)
    changes_file = tmp_path / "changes.json"
    changes_file.write_text(
        json.dumps({"1": [{"id": "M001", "target": "Sales[Total GMV]", "action": "add"}]}),
        encoding="utf-8",
    )
    rc_file = tmp_path / "rc.json"
    rc_file.write_text(
        json.dumps([{"table": "Sales", "source_rows": 100, "model_rows": 100}]),
        encoding="utf-8",
    )

    # 1) Run a task via the existing CLI `run` command
    cli_run = _run_cli(
        "run", env["project"], env["materials"], env["workspace"],
        "REC-410", "CLI run task",
        "--actual", env["actual"], "--baseline", env["baseline"],
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", changes_file,
        "--row-counts", rc_file, "--evidence-gate",
    )
    assert cli_run.returncode == 0, cli_run.stderr

    # 2) External agent inspects CLI-run task via `gateway result/events/evidence`
    gw_res = _run_cli("gateway", "result", env["workspace"], "REC-410")
    assert gw_res.returncode == 0, gw_res.stderr
    assert json.loads(gw_res.stdout)["status"] == "succeeded"

    gw_ev = _run_cli("gateway", "events", env["workspace"], "REC-410", "--jsonl")
    assert gw_ev.returncode == 0
    jsonl_events = [json.loads(line) for line in gw_ev.stdout.splitlines() if line.strip()]
    assert jsonl_events[-1]["event"] == "task_finished"

    gw_evi = _run_cli("gateway", "evidence", env["workspace"], "REC-410", "--verify-gate")
    assert gw_evi.returncode == 0
    assert json.loads(gw_evi.stdout)["gate"]["passed"] is True

    # 3) Submit a second task via `gateway submit --stream-events`
    req_file = tmp_path / "gw-req.json"
    req_file.write_text(json.dumps(_base_request(env, item="REC-411")), encoding="utf-8")
    gw_sub = _run_cli("gateway", "submit", req_file, "--stream-events")
    assert gw_sub.returncode == 0, gw_sub.stderr
    sub_out = json.loads(gw_sub.stdout)
    assert sub_out["ok"] is True and sub_out["gate"]["passed"] is True
    stderr_lines = [json.loads(line) for line in gw_sub.stderr.splitlines() if line.strip()]
    assert any(entry["event"].get("event") == "gate_passed" for entry in stderr_lines)

    # 4) Existing CLI commands (`validate`, `evidence show`) work seamlessly on gateway-created item
    val = _run_cli("validate", env["workspace"], "REC-411", "--progress", "off")
    assert val.returncode == 0, val.stderr
    assert json.loads(val.stdout)["ok"] is True

    evi_show = _run_cli("evidence", "show", env["workspace"], "REC-411")
    assert evi_show.returncode == 0
    assert json.loads(evi_show.stdout)["evidence"]["gate"]["passed"] is True

    # 5) `gateway list` sees both CLI and gateway tasks
    listed = _run_cli("gateway", "list", env["workspace"])
    assert listed.returncode == 0
    items = [t["item"] for t in json.loads(listed.stdout)["tasks"]]
    assert items == ["REC-410", "REC-411"]


def test_gateway_bootstraps_fresh_workspace_and_supports_v2_engine(tmp_path):
    import shutil
    from conftest import FIXTURES

    project = tmp_path / "fresh_project"
    materials = tmp_path / "fresh_materials"
    workspace = tmp_path / "fresh_workspace"
    project.mkdir()
    materials.mkdir()
    shutil.copytree(FIXTURES / "mini_pbip" / "Mini.Report", project / "Mini.Report")
    shutil.copytree(FIXTURES / "mini_pbip" / "Mini.SemanticModel", project / "Mini.SemanticModel")
    (project / "Mini.pbip").write_text(
        json.dumps({"artifacts": [{"report": {"path": "Mini.Report"}}]}, indent=2),
        encoding="utf-8",
    )
    actual = write_csv(tmp_path / "a.csv", [["key", "Metric"], ["A", "100"]])
    baseline = write_csv(tmp_path / "b.csv", [["key", "Metric"], ["A", "100"]])

    gw = pbi.create_agent_gateway()
    events = []
    res = gw.submit_task({
        "project": str(project),
        "materials": str(materials),
        "workspace": str(workspace),
        "item": "REC-420",
        "title": "Fresh workspace v2 gateway run",
        "plan": _sample_plan("REC-420"),
        "actual": str(actual),
        "baseline": str(baseline),
        "keys": ["key"],
        "metrics": ["Metric"],
        "scope": "dev",
        "engine": "v2",
        "mcp_changes": {"1": [{"id": "M001", "target": "Sales[Total GMV]", "action": "add"}]},
        "row_counts": [{"table": "Sales", "source_rows": 100, "model_rows": 100}],
        "evidence_gate": True,
    }, on_event=lambda ev, seq: events.append(ev))

    assert res["ok"] is True, res
    assert (workspace / "workspace.json").is_file()
    assert res["gate"]["passed"] is True
    stages = {e.get("stage") for e in events if e.get("stage")}
    assert {"scope", "plan", "accept"}.issubset(stages)


def test_gateway_http_live_sse_streams_inflight_async_task(tmp_path):
    env = _make_gateway_env(tmp_path)
    gw = pbi.create_agent_gateway()
    server = core_gateway.create_http_server(gw, host="127.0.0.1", port=0)
    host, port = server.server_address
    base = f"http://{host}:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, started = _http_json(
            f"{base}/v1/tasks",
            method="POST",
            body=_base_request(env, item="REC-421", async_mode=True),
        )
        assert status == 202 and started["async"] is True

        ws_q = urllib.parse.urlencode({"workspace": str(env["workspace"])})
        with urllib.request.urlopen(
            f"{base}/v1/tasks/REC-421/events?{ws_q}&stream=1", timeout=20,
        ) as sse:
            assert "text/event-stream" in sse.headers.get("Content-Type", "")
            raw_sse = sse.read().decode("utf-8")

        final = gw.wait_task(started["task_id"], timeout=15)
        assert final["ok"] is True
        assert "event: task_finished" in raw_sse
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_gateway_http_hardening_loopback_body_limit_and_negative_since(tmp_path):
    """M4 hardening: refuse remote bind by default, enforce body cap (413), clamp negative SSE since."""
    env = _make_gateway_env(tmp_path)
    gw = pbi.create_agent_gateway()

    # 1) Refuses non-loopback host unless allow_remote=True
    with pytest.raises(ValueError, match="non-loopback"):
        core_gateway.create_http_server(gw, host="0.0.0.0", port=0)

    # 2) Enforces max_body_bytes with HTTP 413 and clamps negative SSE since to 0
    assert gw.submit_task(_base_request(env, item="REC-430"))["ok"] is True
    server = core_gateway.create_http_server(gw, host="127.0.0.1", port=0, max_body_bytes=64)
    host, port = server.server_address
    base = f"http://{host}:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, err = _http_json(
            f"{base}/v1/tasks",
            method="POST",
            body={"workspace": str(env["workspace"]), "item": "REC-431", "padding": "x" * 200},
        )
        assert status == 413 and err["error"] == "payload_too_large"

        ws_q = urllib.parse.urlencode({"workspace": str(env["workspace"])})
        with urllib.request.urlopen(
            f"{base}/v1/tasks/REC-430/events?{ws_q}&since=-5&stream=1", timeout=15,
        ) as sse:
            raw_sse = sse.read().decode("utf-8")
        assert "id: 0\n" in raw_sse
        assert "id: -" not in raw_sse
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_gateway_rpc_param_validation_and_eof_persistence_order(tmp_path):
    """M4 hardening: reject non-dict params/type errors cleanly; persist terminal state before EOF sentinel."""
    env = _make_gateway_env(tmp_path)
    gw = pbi.create_agent_gateway()

    # Non-dict params (empty list) must return -32602 rather than silently coercing to {}
    resp_list = gw.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "task.list", "params": []})
    assert resp_list["error"]["code"] == -32602

    # Wrong parameter types must return -32602 instead of raising unhandled TypeError
    resp_type = gw.handle_rpc({
        "jsonrpc": "2.0", "id": 2, "method": "task.result",
        "params": {"workspace": 12345, "item": "REC-432"},
    })
    assert resp_type["error"]["code"] == -32602

    # Invalid max_rounds / round_inputs caught by validate_task_request
    bad_req = _base_request(env, item="REC-432", max_rounds=0, round_inputs={"bad": ""})
    val = core_gateway.validate_task_request(bad_req)
    assert val["ok"] is False
    assert any("max_rounds" in e for e in val["errors"])
    assert any("round_inputs" in e for e in val["errors"])

    # Terminal gateway-task.json MUST already be persisted when subscriber observes None EOF sentinel
    sub_q = gw.subscribe(env["workspace"], "REC-433")
    started = gw.submit_task(
        _base_request(env, item="REC-433", async_mode=True),
        on_event=lambda ev, seq: (_ for _ in ()).throw(RuntimeError("noisy callback")),
    )
    assert started["ok"] is True
    while True:
        msg = sub_q.get(timeout=15)
        if msg is None:
            break
    gw.unsubscribe(env["workspace"], "REC-433", sub_q)

    # Immediately after EOF (without wait_task), durable status and gate must already be on disk
    immediate = gw.get_result(env["workspace"], "REC-433")
    assert immediate["status"] == "succeeded"
    assert immediate["gate"]["passed"] is True
    gw.wait_task(started["task_id"], timeout=15)
    assert started["task_id"] not in gw._threads

