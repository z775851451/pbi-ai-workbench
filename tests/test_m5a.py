"""M5a tests: unified capsule event sources (core/events, gateway replay, --follow)."""
import io
import json
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import events as core_events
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


def _sample_gateway_request(tmp_path, item="REC-501", workspace=None):
    ws = workspace or build_workspace(tmp_path)
    actual = write_csv(tmp_path / f"{item}_actual.csv", [["key", "Metric"], ["A", "100"]])
    baseline = write_csv(tmp_path / f"{item}_baseline.csv", [["key", "Metric"], ["A", "100"]])
    return ws, {
        "workspace": str(ws),
        "item": item,
        "title": f"M5a task {item}",
        "plan": {
            "version": 1,
            "item": item,
            "plan_ver": 1,
            "work_items": [{
                "id": "WI-01",
                "phase": "mcp",
                "title": "Measures",
                "categories": [{
                    "id": "C01",
                    "root": "Sales",
                    "name": "Sales Base",
                    "steps": [{"id": "M001", "name": "Sales[Total]", "action": "add"}],
                }],
            }],
        },
        "actual": str(actual),
        "baseline": str(baseline),
        "keys": ["key"],
        "metrics": ["Metric"],
        "scope": "dev",
        "mcp_changes": {"1": [{"id": "M001", "target": "Sales[Total]", "action": "add"}]},
        "row_counts": [{"table": "Sales", "source_rows": 100, "model_rows": 100}],
        "evidence_gate": True,
    }


# ---------------------------------------------------------------------------
# L3 core/events protocol unwrapping & multi-format replay loading
# ---------------------------------------------------------------------------

def test_unwrap_event_handles_raw_envelope_jsonrpc_and_stream_wrapper():
    raw = {"event": "phase_started", "phase": "model", "round": 1}
    assert core_events.unwrap_event(raw) == raw

    env = core_events.envelope("phase_done", event_id="TASK-1:2", seq=2, source="gateway")
    env["task_id"] = "TASK-1"
    env["payload"] = {"event": "phase_done", "phase": "model", "elapsed_seconds": 1.2}
    unwrapped_env = core_events.unwrap_event(env)
    assert unwrapped_env["event"] == "phase_done"
    assert unwrapped_env["phase"] == "model"
    assert unwrapped_env["task_id"] == "TASK-1"
    assert unwrapped_env["seq"] == 2
    assert unwrapped_env["source"] == "gateway"

    rpc_note = {
        "jsonrpc": "2.0",
        "method": "task.event",
        "params": {"item": "REC-501", "seq": 5, "event": env},
    }
    unwrapped_rpc = core_events.unwrap_event(rpc_note)
    assert unwrapped_rpc["event"] == "phase_done"
    assert unwrapped_rpc["item"] == "REC-501"
    assert unwrapped_rpc["task_id"] == "TASK-1"

    # Non-event JSON-RPC response is safely ignored
    rpc_resp = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    assert core_events.unwrap_event(rpc_resp) is None

    # CLI --stream-events wrapper
    cli_stream = {"seq": 7, "event": {"event": "gate_passed", "gate": {"passed": True}}}
    unwrapped_cli = core_events.unwrap_event(cli_stream)
    assert unwrapped_cli["event"] == "gate_passed"
    assert unwrapped_cli["seq"] == 7


def test_read_event_stream_handles_gateway_exports_jsonl_jsonrpc_and_sse(tmp_path):
    # 1) Gateway enveloped events JSON export
    gw_export = tmp_path / "gw-events.json"
    env1 = core_events.envelope("task_started", event_id="T1:0", seq=0, source="gateway")
    env1["task_id"] = "TASK-abc"
    env1["payload"] = {"event": "task_started", "title": "Gateway Export", "time": "2026-12-24T10:00:00+00:00"}
    env2 = core_events.envelope("task_finished", event_id="T1:1", seq=1, source="gateway")
    env2["task_id"] = "TASK-abc"
    env2["payload"] = {"event": "task_finished", "ok": True, "time": "2026-12-24T10:00:15+00:00"}
    gw_export.write_text(json.dumps({
        "ok": True, "item": "REC-510", "task_id": "TASK-abc",
        "events": [env1, env2],
    }), encoding="utf-8")

    events_json = pm.load_replay_events(gw_export)
    assert [e["event"] for e in events_json] == ["task_started", "task_finished"]
    assert all(e["item"] == "REC-510" and e["task_id"] == "TASK-abc" for e in events_json)

    # 2) JSON-RPC stdio log capture (notifications + responses mixed)
    stdio_log = tmp_path / "stdio.ndjson"
    stdio_log.write_text("\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}),
        json.dumps({"jsonrpc": "2.0", "method": "task.event",
                    "params": {"item": "REC-511", "seq": 0, "event": env1}}),
        json.dumps({"jsonrpc": "2.0", "method": "task.event",
                    "params": {"item": "REC-511", "seq": 1, "event": env2}}),
    ]) + "\n", encoding="utf-8")
    events_rpc = pm.load_replay_events(stdio_log)
    assert [e["event"] for e in events_rpc] == ["task_started", "task_finished"]
    assert events_rpc[0]["item"] == "REC-511"

    # 3) SSE capture file
    sse_file = tmp_path / "stream.sse"
    sse_file.write_text(
        ": comment\n"
        f"id: 0\nevent: task_started\ndata: {json.dumps(env1)}\n\n"
        f"id: 1\nevent: task_finished\ndata: {json.dumps(env2)}\n\n",
        encoding="utf-8",
    )
    events_sse = pm.load_replay_events(sse_file)
    assert [e["event"] for e in events_sse] == ["task_started", "task_finished"]
    assert events_sse[1]["seq"] == 1


def test_capsule_model_consumes_enveloped_gateway_replay_preserving_invariants(tmp_path):
    ws, req = _sample_gateway_request(tmp_path, item="REC-501")
    gw = pbi.create_agent_gateway()
    res = gw.submit_task(req)
    assert res["ok"] is True

    # Export events via gateway with core.events envelope enabled
    exported = gw.get_events(ws, "REC-501", since_seq=0, envelope=True)
    export_path = tmp_path / "gateway-replay.json"
    export_path.write_text(json.dumps(exported, ensure_ascii=False, indent=2), encoding="utf-8")

    model = pm.CapsuleModel()
    model.apply_many(pm.load_replay_events(export_path))

    assert model.item_id == "REC-501"
    assert model.task_id == res["task_id"]
    assert model.event_source == "gateway"
    assert model.finished is True
    assert model.ok is True
    assert model.gate["passed"] is True
    # Visual phase remains manual (◌), never green ✓
    visual_rows = [r for r in model.rows() if r["id"] == "phase:visual"]
    assert visual_rows and visual_rows[0]["icon"] == "◌" and visual_rows[0]["tone"] == "manual"
    # Elapsed frozen at task_finished
    frozen_elapsed = model.elapsed_seconds()
    assert model.finished_at is not None
    assert model.elapsed_seconds() == frozen_elapsed
    # Plan tree has no duplicate IDs / cycles
    row_ids = [r["id"] for r in model.rows()]
    assert len(row_ids) == len(set(row_ids))


# ---------------------------------------------------------------------------
# --follow <gateway source>: HTTP/SSE, HTTP hub, JSON-RPC stdio, JSONL/file
# ---------------------------------------------------------------------------

def test_parse_follow_source_classifies_all_gateway_transports(tmp_path):
    assert pm.parse_follow_source("stdio")["kind"] == "stdio"
    assert pm.parse_follow_source("-")["kind"] == "stdio"
    assert pm.parse_follow_source("stdio:python pbi_workbench.py gateway stdio")["kind"] == "stdio_cmd"

    sse = pm.parse_follow_source("http://127.0.0.1:8765/v1/tasks/REC-001/events?workspace=/tmp/ws")
    assert sse["kind"] == "http_sse" and sse["item"] == "REC-001" and sse["workspace"] == "/tmp/ws"

    hub = pm.parse_follow_source("http://127.0.0.1:8765", workspace="/tmp/ws")
    assert hub["kind"] == "http_hub" and hub["workspace"] == "/tmp/ws"

    single_from_base = pm.parse_follow_source("http://127.0.0.1:8765", workspace="/tmp/ws", item="REC-002")
    assert single_from_base["kind"] == "http_sse" and single_from_base["item"] == "REC-002"

    ws_dir = tmp_path / "ws"
    (ws_dir / "work-items").mkdir(parents=True)
    assert pm.parse_follow_source(ws_dir)["kind"] == "workspace"
    assert pm.parse_follow_source(tmp_path / "events.jsonl")["kind"] == "file"


def test_follower_streams_live_http_sse_into_capsule_model(tmp_path):
    ws, req = _sample_gateway_request(tmp_path, item="REC-502")
    gw = pbi.create_agent_gateway()
    server = core_gateway.create_http_server(gw, host="127.0.0.1", port=0)
    host, port = server.server_address
    base = f"http://{host}:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Submit async task, then attach GatewayEventFollower via live HTTP SSE
        started = gw.submit_task(dict(req, async_mode=True))
        assert started["ok"] is True

        ws_q = urllib.parse.urlencode({"workspace": str(ws)})
        sse_url = f"{base}/v1/tasks/REC-502/events?{ws_q}&stream=1"
        model = pm.CapsuleModel()
        follower = pm.GatewayEventFollower(sse_url, timeout=15.0)
        count = follower.follow_into_model(model, timeout=15.0)
        gw.wait_task(started["task_id"], timeout=15.0)

        assert count >= 6
        assert model.finished is True
        assert model.ok is True
        assert model.item_id == "REC-502"
        assert model.gate["passed"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_follower_polls_http_hub_multi_task_and_cursor_dedupes(tmp_path):
    ws, req1 = _sample_gateway_request(tmp_path, item="REC-503")
    _, req2 = _sample_gateway_request(tmp_path, item="REC-504", workspace=ws)
    gw = pbi.create_agent_gateway()
    assert gw.submit_task(req1)["ok"] is True
    assert gw.submit_task(req2)["ok"] is True

    server = core_gateway.create_http_server(gw, host="127.0.0.1", port=0)
    host, port = server.server_address
    base = f"http://{host}:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        follower = pm.GatewayEventFollower(base, workspace=str(ws))
        first_batch = follower.poll_once()
        seen_items = {ev.get("item") for ev in first_batch}
        assert seen_items == {"REC-503", "REC-504"}
        assert set(follower.discovered_tasks.keys()) == {"REC-503", "REC-504"}
        # Second poll with no new events returns empty (cursor deduplication)
        assert follower.poll_once() == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_follower_consumes_jsonrpc_stdio_stream_and_file_tail(tmp_path):
    # 1) JSON-RPC stdio stream
    env_done = core_events.envelope("phase_done", event_id="T:1", seq=1, source="gateway")
    env_done["payload"] = {"event": "phase_done", "phase": "model", "elapsed_seconds": 0.5}
    lines = "\n".join([
        json.dumps({"jsonrpc": "2.0", "method": "task.event", "params": {
            "item": "REC-505", "seq": 0,
            "event": {"event": "task_started", "title": "Stdio Follow", "time": "2026-12-24T12:00:00+00:00"},
        }}),
        json.dumps({"jsonrpc": "2.0", "method": "task.event", "params": {
            "item": "REC-505", "seq": 1, "event": env_done,
        }}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "result": {"ok": True}}),
        json.dumps({"jsonrpc": "2.0", "method": "task.event", "params": {
            "item": "REC-505", "seq": 2,
            "event": {"event": "task_finished", "ok": True, "time": "2026-12-24T12:00:10+00:00"},
        }}),
    ]) + "\n"
    model = pm.CapsuleModel()
    follower = pm.GatewayEventFollower("stdio", stdin_stream=io.StringIO(lines))
    assert follower.follow_into_model(model, timeout=5.0) == 3
    assert model.item_id == "REC-505"
    assert model.phases["model"]["state"] == "done"
    assert model.finished is True and model.elapsed() == "0:10"

    # 2) Incremental file tailing (partial line ignored until newline arrives)
    jsonl = tmp_path / "live.jsonl"
    jsonl.write_text(json.dumps({"event": "task_started", "item": "REC-506", "title": "Tail"}) + "\n", encoding="utf-8")
    tailer = pm.GatewayEventFollower(jsonl)
    batch1 = tailer.poll_once()
    assert len(batch1) == 1 and batch1[0]["event"] == "task_started"

    partial = json.dumps({"event": "task_finished", "ok": True})
    with jsonl.open("a", encoding="utf-8") as fh:
        fh.write(partial[:12])
    assert tailer.poll_once() == []
    with jsonl.open("a", encoding="utf-8") as fh:
        fh.write(partial[12:] + "\n")
    batch2 = tailer.poll_once()
    assert len(batch2) == 1 and batch2[0]["event"] == "task_finished"


def test_capsule_cli_follow_launch_dispatch(tmp_path, monkeypatch):
    # launch_capsule_follow passes --follow, --workspace, --item to Qt renderer
    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi.sys, "platform", "win32")
    monkeypatch.setattr(pbi.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(pbi, "_capsule_qt_runtime", lambda: tmp_path / "pythonw.exe")
    monkeypatch.setattr(pbi, "_capsule_renderer", lambda: (REPO_ROOT / "pbi_capsule_qt.py", "spool-qt"))
    calls = []
    monkeypatch.setattr(pbi.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))

    ok = pbi.launch_capsule_follow("http://127.0.0.1:8765", workspace=tmp_path, item="REC-507")
    assert ok is True
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[argv.index("--follow") + 1] == "http://127.0.0.1:8765"
    assert argv[argv.index("--item") + 1] == "REC-507"
    assert kwargs["creationflags"] & 0x08000000


def test_capsule_cli_follow_no_ui_and_enveloped_event_file(tmp_path):
    # CLI `capsule --follow` respects PBI_WORKBENCH_NO_UI cleanly
    proc = _run_cli("capsule", "--follow", "http://127.0.0.1:8765", "--item", "REC-507")
    assert proc.returncode == 1
    body = json.loads(proc.stdout)
    assert body == {"ok": False, "follow": "http://127.0.0.1:8765"}

    # `capsule --event-file` accepts core.events.envelope payloads
    ws = build_workspace(tmp_path)
    pbi.new_item(ws, "REC-508", "Env event file")
    folder = ws / "work-items" / "REC-508"
    spool = tmp_path / "env_spool.jsonl"
    spool.write_text("", encoding="utf-8")
    (folder / "capsule-session.json").write_text(json.dumps({"spool": str(spool)}), encoding="utf-8")
    (folder / "capsule-live.jsonl").write_text("", encoding="utf-8")
    env_ev = core_events.envelope("phase_done", event_id="E1", seq=0, source="gateway")
    env_ev["payload"] = {"event": "phase_done", "phase": "model"}
    ev_file = tmp_path / "env_ev.json"
    ev_file.write_text(json.dumps([env_ev]), encoding="utf-8")
    res = pbi._capsule_live_command(SimpleNamespace(workspace=ws, item="REC-508", event_file=ev_file))
    assert res["ok"] is True
    assert res["events_written"] == 1


def test_follower_partial_json_does_not_replay_and_split_sse_preserves_headers(tmp_path):
    """M5a hardening: corrupt mid-write JSON preserves cursor; split SSE frames keep id/event."""
    # 1) Mid-write corrupt JSON must NOT reset cursor or replay earlier events
    ev_json = tmp_path / "task-events.json"
    ev_json.write_text(json.dumps({
        "events": [{"event": "task_started", "item": "REC-520", "title": "Safe"}],
    }), encoding="utf-8")
    f_json = pm.GatewayEventFollower(ev_json)
    first = f_json.poll_once()
    assert [e["event"] for e in first] == ["task_started"]

    # Simulate partial/corrupt write
    ev_json.write_text('{"events": [{"event": "task_started"', encoding="utf-8")
    assert f_json.poll_once() == []

    # File recovers with a second event -> only the new event should be emitted
    ev_json.write_text(json.dumps({
        "events": [
            {"event": "task_started", "item": "REC-520", "title": "Safe"},
            {"event": "task_finished", "item": "REC-520", "ok": True},
        ],
    }), encoding="utf-8")
    second = f_json.poll_once()
    assert [e["event"] for e in second] == ["task_finished"]

    # 2) Incremental .sse file split mid-frame preserves id & event header
    sse_file = tmp_path / "live.sse"
    sse_file.write_text("id: 42\nevent: phase_done\n", encoding="utf-8")
    f_sse = pm.GatewayEventFollower(sse_file, item="REC-521")
    assert f_sse.poll_once() == []
    with sse_file.open("a", encoding="utf-8") as fh:
        fh.write('data: {"phase": "model"}\n\n')
    sse_batch = f_sse.poll_once()
    assert len(sse_batch) == 1
    assert sse_batch[0]["event"] == "phase_done"
    assert sse_batch[0]["seq"] == 42


def test_follower_stdio_cmd_reaps_subprocess_and_sse_reconnects(tmp_path, monkeypatch):
    """M5a hardening: stdio_cmd reaps child cleanly; SSE reconnects with cursor on transient error."""
    # 1) stdio_cmd subprocess finishes and is cleanly reaped
    emitter = tmp_path / "emit_events.py"
    emitter.write_text(
        'import json\n'
        'print(json.dumps({"event": "task_started", "item": "REC-522"}))\n'
        'print(json.dumps({"event": "task_finished", "item": "REC-522", "ok": True}))\n',
        encoding="utf-8",
    )
    follower = pm.GatewayEventFollower(f'stdio:"{sys.executable}" "{emitter}"')
    model = pm.CapsuleModel()
    count = follower.follow_into_model(model, timeout=5.0)
    assert count == 2
    assert model.finished is True and model.item_id == "REC-522"
    assert follower._proc is None

    # 2) HTTP SSE reconnects once on transient URLError and resumes from updated cursor
    seen_urls = []

    class _FakeResp:
        def __init__(self, chunks, fail_after=False):
            self._chunks = list(chunks)
            self._fail_after = fail_after

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def __iter__(self):
            for chunk in self._chunks:
                yield chunk.encode("utf-8")
            if self._fail_after:
                raise OSError("transient disconnect")

        def close(self):
            return None

    def _fake_urlopen(req, timeout=10.0):
        seen_urls.append(req.full_url)
        if len(seen_urls) == 1:
            return _FakeResp(
                ['id: 0\n', 'event: task_started\n', 'data: {"event":"task_started","item":"REC-523"}\n', '\n'],
                fail_after=True,
            )
        return _FakeResp(
            ['id: 1\n', 'event: task_finished\n', 'data: {"event":"task_finished","item":"REC-523","ok":true}\n', '\n'],
            fail_after=False,
        )

    monkeypatch.setattr(pm.urllib.request, "urlopen", _fake_urlopen)
    sse_follower = pm.GatewayEventFollower(
        "http://127.0.0.1:8765/v1/tasks/REC-523/events?workspace=/ws",
        poll_interval=0.05,
        max_reconnects=2,
    )
    m2 = pm.CapsuleModel()
    assert sse_follower.follow_into_model(m2, timeout=5.0) == 2
    assert m2.finished is True and m2.ok is True
    assert len(seen_urls) == 2
    assert "since=0" in seen_urls[0]
    assert "since=1" in seen_urls[1]
