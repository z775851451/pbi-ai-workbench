"""M4 Agent Gateway: standard programmatic, JSON-RPC stdio, and HTTP/SSE access layer.

Allows external programs and AI agents to drive PBI Workbench without coupling
to CLI subprocess output parsing or UI internals:
- Submit tasks with validated plan trees (``core.plan.validate_plan``)
- Receive live and persisted event streams reusing the existing event protocol
- Retrieve unified execution results and M3 evidence / gate reports
- Coexist cleanly with the CLI (disk remains the single source of truth)

Pure stdlib + L3 core only; never imports UI libraries or parses PBIP files.
"""
import hashlib
import json
import queue
import re
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .config import load_workspace_config
from .events import EVENT_TYPES, envelope as wrap_envelope, read_events
from .evidence import EVIDENCE_KINDS, load_evidence_bundle
from .fs import atomic_write, read_json
from .gates import evaluate_evidence_gate
from .plan import plan_document, validate_plan
from .schema import SCHEMA_VERSION
from .workbench import load_workbench_config

GATEWAY_PROTOCOL = "pbi-workbench.gateway/v1"
GATEWAY_TASK_SCHEMA = "pbi-workbench.gateway.task/v1"
GATEWAY_TASK_FILENAME = "gateway-task.json"

MAX_HTTP_BODY_BYTES = 10 * 1024 * 1024  # 10 MiB safety cap for local HTTP requests
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_SAFE_EVIDENCE_KIND_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ITEM_ID_RE = re.compile(r"^(REQ|CHG|BUG|REC)-[0-9]{3,}$")


class _PayloadTooLargeError(ValueError):
    """Raised when an HTTP request body exceeds the configured byte limit."""


class _BadContentLengthError(ValueError):
    """Raised when an HTTP Content-Length header is negative or non-integer."""


def _is_loopback_host(host):
    if not isinstance(host, str):
        return False
    norm = host.strip().lower().strip("[]")
    if norm in LOOPBACK_HOSTS:
        return True
    if norm.startswith("127."):
        parts = norm.split(".")
        return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)
    return False

GATEWAY_METHODS = (
    "gateway.ping",
    "gateway.capabilities",
    "task.submit",
    "task.status",
    "task.result",
    "task.events",
    "task.evidence",
    "task.list",
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _plan_hash(plan_doc):
    raw = json.dumps(plan_doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def normalize_plan_for_item(item, plan):
    """Return a schema-versioned copy of a submitted plan tree bound to ``item``."""
    if not isinstance(plan, dict):
        raise ValueError("plan must be a JSON object")
    doc = dict(plan)
    doc.setdefault("schema_version", SCHEMA_VERSION)
    doc.setdefault("version", 1)
    doc.setdefault("plan_ver", 1)
    doc["item"] = item
    doc.setdefault("work_items", [])
    return doc


def format_event(event, *, seq, task_id=None, actor=None, use_envelope=False):
    """Return either the raw v1/M3 event or a core.events envelope."""
    payload = dict(event) if isinstance(event, dict) else {"raw": event}
    if not use_envelope:
        return payload
    kind = payload.get("event") or "unknown"
    event_id = "%s:%d" % (task_id or "evt", seq)
    if kind in EVENT_TYPES:
        env = wrap_envelope(
            kind,
            event_id=event_id,
            seq=seq,
            actor=actor or {"kind": "agent", "id": "external"},
            source="gateway",
        )
    else:
        env = {
            "schema": "pbi-workbench.event/v1",
            "event_id": event_id,
            "seq": seq,
            "actor": actor or {"kind": "agent", "id": "external"},
            "source": "gateway",
            "type": kind,
        }
    env["task_id"] = task_id
    env["payload"] = payload
    return env


def validate_task_request(request, *, enforce_allowed_agents=False):
    """Validate an external agent task submission payload before execution."""
    errors = []
    if not isinstance(request, dict):
        return {"ok": False, "errors": ["request must be a JSON object"]}

    workspace = request.get("workspace")
    if not isinstance(workspace, (str, Path)) or not str(workspace).strip():
        errors.append("workspace is required")

    item = request.get("item")
    if not isinstance(item, str) or not ITEM_ID_RE.fullmatch(item):
        errors.append("item must match (REQ|CHG|BUG|REC)-[0-9]{3,}")

    title = request.get("title")
    if title is not None and (not isinstance(title, str) or not title.strip()):
        errors.append("title must be a non-empty string when provided")

    plan = request.get("plan")
    if plan is not None:
        report = validate_plan(plan)
        if not report["ok"]:
            errors.extend("plan: %s" % err for err in report["errors"])
        elif isinstance(plan, dict) and plan.get("item") and item and plan["item"] != item:
            errors.append("plan.item (%s) does not match request item (%s)" % (plan["item"], item))

    engine = request.get("engine", "v1")
    if engine not in ("v1", "v2"):
        errors.append("engine must be 'v1' or 'v2'")

    execute = request.get("execute", True)
    if not isinstance(execute, bool):
        errors.append("execute must be a boolean")

    if "max_rounds" in request and request["max_rounds"] is not None:
        mr = request["max_rounds"]
        if isinstance(mr, bool) or not isinstance(mr, int) or mr < 1:
            errors.append("max_rounds must be a positive integer")

    if "round_inputs" in request and request["round_inputs"] is not None:
        ri = request["round_inputs"]
        if not isinstance(ri, dict):
            errors.append("round_inputs must be an object mapping round number to path")
        else:
            for rk, rv in ri.items():
                try:
                    rk_int = int(rk)
                    if isinstance(rk, bool) or rk_int < 1:
                        raise ValueError
                except (TypeError, ValueError):
                    errors.append("round_inputs key %r must be a positive integer" % (rk,))
                if not isinstance(rv, (str, Path)) or not str(rv).strip():
                    errors.append("round_inputs[%r] must be a non-empty path" % (rk,))

    req_ev = request.get("required_evidence")
    if req_ev is not None:
        if not isinstance(req_ev, list) or not all(
            isinstance(k, str) and _SAFE_EVIDENCE_KIND_RE.fullmatch(k) for k in req_ev
        ):
            errors.append("required_evidence must be a list of valid evidence kind names")

    if execute and isinstance(workspace, (str, Path)) and str(workspace).strip():
        ws_path = Path(workspace)
        has_workspace_cfg = (ws_path / "workspace.json").is_file()
        if not has_workspace_cfg:
            if not isinstance(request.get("project"), (str, Path)) or not str(request.get("project")).strip():
                errors.append("project is required when workspace is not yet initialized")
            if not isinstance(request.get("materials"), (str, Path)) or not str(request.get("materials")).strip():
                errors.append("materials is required when workspace is not yet initialized")
        for field in ("actual", "baseline", "scope"):
            val = request.get(field)
            if not isinstance(val, (str, Path)) or not str(val).strip():
                errors.append("%s is required when execute=true" % field)
        keys = request.get("keys")
        metrics = request.get("metrics")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
            errors.append("keys must be a non-empty list when execute=true")
        if not isinstance(metrics, list) or not metrics or not all(isinstance(m, str) and m.strip() for m in metrics):
            errors.append("metrics must be a non-empty list when execute=true")

    actor = request.get("actor")
    if actor is not None:
        if not isinstance(actor, dict) or not actor.get("id"):
            errors.append("actor must be an object with an 'id' field")
        elif enforce_allowed_agents and workspace and isinstance(workspace, (str, Path)):
            try:
                wb_cfg = load_workbench_config(workspace)
                allowed = ((wb_cfg.get("agents") or {}).get("allowed")) or []
                if allowed and actor["id"] not in allowed:
                    errors.append("actor %r is not in agents.allowed %r" % (actor["id"], allowed))
            except (OSError, ValueError) as exc:
                errors.append("workbench config error: %s" % exc)

    return {"ok": not errors, "errors": errors}


class AgentGateway:
    """Standard external-agent facade over PBI Workbench (L3, UI-free).

    Disk is the single source of truth: tasks, plans, events, runs, and M3
    evidence are persisted under ``<workspace>/work-items/<item>/`` so CLI
    commands and external agents stay fully interoperable.
    """

    def __init__(self, *, runner=None, bootstrapper=None, enforce_allowed_agents=False):
        self._runner = runner
        self._bootstrapper = bootstrapper
        self._enforce_allowed_agents = bool(enforce_allowed_agents)
        self._lock = threading.Lock()
        self._subscribers = {}  # (resolved_ws, item) -> list[Queue]
        self._threads = {}      # task_id -> Thread
        self._task_index = {}   # task_id -> (workspace_path, item)

    def _item_folder(self, workspace, item):
        if not isinstance(item, str) or not ITEM_ID_RE.fullmatch(item):
            raise ValueError("Invalid work item ID: %r" % (item,))
        return Path(workspace) / "work-items" / item

    def _sub_key(self, workspace, item):
        return (str(Path(workspace).resolve()), str(item))

    def subscribe(self, workspace, item):
        """Subscribe to live events for an in-flight task. Returns a Queue."""
        key = self._sub_key(workspace, item)
        q = queue.Queue()
        with self._lock:
            self._subscribers.setdefault(key, []).append(q)
        return q

    def unsubscribe(self, workspace, item, q):
        key = self._sub_key(workspace, item)
        with self._lock:
            listeners = self._subscribers.get(key)
            if listeners and q in listeners:
                listeners.remove(q)
            if listeners == []:
                self._subscribers.pop(key, None)

    def _broadcast(self, workspace, item, payload):
        key = self._sub_key(workspace, item)
        with self._lock:
            listeners = list(self._subscribers.get(key) or [])
        for q in listeners:
            try:
                q.put_nowait(payload)
            except Exception:
                pass

    def _resolve_project_and_materials(self, request):
        workspace = Path(request["workspace"])
        project = request.get("project")
        materials = request.get("materials")
        pbip = request.get("pbip")
        if (workspace / "workspace.json").is_file():
            cfg = load_workspace_config(workspace)
            project = project or cfg.get("project")
            materials = materials or cfg.get("materials")
            pbip = pbip or cfg.get("pbip")
        return (
            Path(project) if project else None,
            Path(materials) if materials else None,
            pbip,
        )

    def _build_task_spec(self, request, task_id, plan_doc):
        workspace = Path(request["workspace"])
        project, materials, pbip = self._resolve_project_and_materials(request)
        item = request["item"]
        title = request.get("title") or (
            plan_doc.get("title") if isinstance(plan_doc, dict) else None
        ) or item
        return {
            "task_id": task_id,
            "workspace": workspace,
            "project": project,
            "materials": materials,
            "pbip": pbip,
            "item": item,
            "title": title,
            "plan": plan_doc,
            "actual": Path(request["actual"]) if request.get("actual") else None,
            "baseline": Path(request["baseline"]) if request.get("baseline") else None,
            "keys": list(request.get("keys") or []),
            "metrics": list(request.get("metrics") or []),
            "tolerance": str(request.get("tolerance", "0")),
            "rel_tolerance": request.get("rel_tolerance"),
            "scope": request.get("scope") or "",
            "max_rounds": int(request.get("max_rounds", 3)),
            "mcp_changes": request.get("mcp_changes"),
            "round_inputs": {
                int(k): Path(v)
                for k, v in (request.get("round_inputs") or {}).items()
            } if request.get("round_inputs") else None,
            "ignore_totals": bool(request.get("ignore_totals", False)),
            "blank_key_as": request.get("blank_key_as"),
            "clean_numeric": bool(request.get("clean_numeric", False)),
            "row_counts": request.get("row_counts"),
            "query_results": request.get("query_results"),
            "refresh_log": request.get("refresh_log"),
            "evidence_gate": request.get("evidence_gate"),
            "required_evidence": request.get("required_evidence"),
            "engine": request.get("engine", "v1"),
            "actor": request.get("actor") or {"kind": "agent", "id": "external"},
        }

    def _write_task_record(self, folder, record):
        atomic_write(folder / GATEWAY_TASK_FILENAME, record)

    def _execute_task(self, spec, record, *, on_event=None, use_envelope=False):
        folder = self._item_folder(spec["workspace"], spec["item"])
        record = dict(record)
        record["status"] = "running"
        record["started_at"] = _now()
        self._write_task_record(folder, record)

        emitted = []

        def _handle_event(raw_event):
            seq = len(emitted)
            emitted.append(raw_event)
            formatted = format_event(
                raw_event,
                seq=seq,
                task_id=spec["task_id"],
                actor=spec["actor"],
                use_envelope=use_envelope,
            )
            self._broadcast(spec["workspace"], spec["item"], {
                "seq": seq,
                "task_id": spec["task_id"],
                "event": formatted,
            })
            if on_event is not None:
                try:
                    on_event(formatted, seq)
                except Exception:
                    pass

        bundle = {"manifest": None, "gate": None}
        try:
            try:
                if self._runner is None:
                    raise RuntimeError("No task runner configured on AgentGateway.")
                run_result = self._runner(spec, _handle_event)
                if not isinstance(run_result, dict):
                    run_result = {"ok": bool(run_result)}
                ok = bool(run_result.get("ok"))
                record["status"] = "succeeded" if ok else "failed"
                record["finished_at"] = _now()
                record["result"] = run_result
                record["error"] = None if ok else (
                    run_result.get("detail") or run_result.get("reason") or "task_failed"
                )
            except Exception as exc:
                run_result = {"ok": False, "reason": str(exc)}
                record["status"] = "failed"
                record["finished_at"] = _now()
                record["result"] = run_result
                record["error"] = str(exc)

            # Persist terminal status + M3 evidence/gate BEFORE broadcasting EOF sentinel,
            # so subscribers calling get_result() immediately after EOF see durable state.
            bundle = load_evidence_bundle(folder)
            record["events_count"] = len(emitted) or len(self._read_disk_events(folder))
            record["evidence_manifest"] = bundle["manifest"]
            record["gate"] = bundle["gate"]
            self._write_task_record(folder, record)
        finally:
            self._broadcast(spec["workspace"], spec["item"], None)
            with self._lock:
                self._threads.pop(spec["task_id"], None)

        return {
            "ok": record["status"] == "succeeded",
            "task_id": spec["task_id"],
            "item": spec["item"],
            "workspace": str(spec["workspace"]),
            "status": record["status"],
            "plan_written": bool(record.get("plan_hash")),
            "result": record["result"],
            "events_count": record["events_count"],
            "evidence": bundle["manifest"],
            "gate": bundle["gate"],
            "error": record["error"],
        }

    def _read_disk_events(self, folder):
        events_path = Path(folder) / "task-events.json"
        if not events_path.is_file():
            return []
        try:
            return read_events(read_json(events_path))
        except (OSError, ValueError):
            return []

    def submit_task(self, request, *, on_event=None):
        """Validate, stage plan.json, and execute (or queue) a task."""
        validation = validate_task_request(
            request, enforce_allowed_agents=self._enforce_allowed_agents,
        )
        if not validation["ok"]:
            return {
                "ok": False,
                "error": "invalid_request",
                "errors": validation["errors"],
            }

        task_id = "TASK-" + uuid.uuid4().hex[:12]
        item = request["item"]
        plan_doc = normalize_plan_for_item(item, request["plan"]) if request.get("plan") is not None else None
        spec = self._build_task_spec(request, task_id, plan_doc)
        workspace = spec["workspace"]
        folder = self._item_folder(workspace, item)

        if self._bootstrapper is not None:
            try:
                self._bootstrapper(spec)
            except (OSError, ValueError) as exc:
                return {
                    "ok": False,
                    "task_id": task_id,
                    "item": item,
                    "error": "bootstrap_failed",
                    "detail": str(exc),
                }
        else:
            folder.mkdir(parents=True, exist_ok=True)
            if not (folder / "item.json").is_file():
                atomic_write(folder / "item.json", {
                    "schema_version": SCHEMA_VERSION,
                    "id": item,
                    "title": spec["title"],
                    "status": "draft",
                    "created": _now(),
                })

        plan_hash = None
        plan_path = None
        if plan_doc is not None:
            target_plan = folder / "plan.json"
            atomic_write(target_plan, plan_doc)
            plan_hash = _plan_hash(plan_doc)
            plan_path = str(target_plan)

        record = {
            "schema": GATEWAY_TASK_SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "task_id": task_id,
            "item": item,
            "title": spec["title"],
            "workspace": str(workspace),
            "engine": spec["engine"],
            "actor": spec["actor"],
            "status": "queued",
            "submitted_at": _now(),
            "started_at": None,
            "finished_at": None,
            "plan_hash": plan_hash,
            "plan_path": plan_path,
            "events_count": 0,
            "result": None,
            "evidence_manifest": None,
            "gate": None,
            "error": None,
        }
        self._write_task_record(folder, record)
        with self._lock:
            self._task_index[task_id] = (workspace, item)

        execute = request.get("execute", True)
        if not execute:
            return {
                "ok": True,
                "task_id": task_id,
                "item": item,
                "workspace": str(workspace),
                "status": "queued",
                "plan_written": plan_doc is not None,
                "plan_hash": plan_hash,
                "plan_path": plan_path,
                "task_path": str(folder / GATEWAY_TASK_FILENAME),
            }

        use_envelope = bool(request.get("envelope", False))
        async_mode = bool(request.get("async", request.get("async_mode", False)))
        if async_mode:
            worker = threading.Thread(
                target=self._execute_task,
                args=(spec, record),
                kwargs={"on_event": on_event, "use_envelope": use_envelope},
                daemon=True,
                name="pbiwb-gw-%s" % task_id,
            )
            with self._lock:
                self._threads[task_id] = worker
            worker.start()
            return {
                "ok": True,
                "task_id": task_id,
                "item": item,
                "workspace": str(workspace),
                "status": "running",
                "async": True,
                "plan_written": plan_doc is not None,
                "plan_hash": plan_hash,
            }

        return self._execute_task(spec, record, on_event=on_event, use_envelope=use_envelope)

    def wait_task(self, task_id, timeout=30.0):
        """Wait for an async task thread to finish and return its persisted result."""
        with self._lock:
            thread = self._threads.get(task_id)
            target = self._task_index.get(task_id)
        if thread is not None:
            thread.join(timeout=timeout)
        if target is None:
            return {"ok": False, "error": "task_not_found", "task_id": task_id}
        workspace, item = target
        return self.get_result(workspace, item)

    def get_events(self, workspace, item, *, since_seq=0, envelope=False):
        """Read persisted task-events.json starting from ``since_seq``."""
        folder = self._item_folder(workspace, item)
        if not folder.is_dir():
            return {"ok": False, "error": "item_not_found", "item": item}
        events_path = folder / "task-events.json"
        raw_doc = {}
        if events_path.is_file():
            try:
                raw_doc = read_json(events_path)
            except (OSError, ValueError):
                raw_doc = {}
        all_events = read_events(raw_doc)
        start = max(0, int(since_seq or 0))

        gw_record = self._load_task_record(folder)
        task_id = gw_record.get("task_id") if isinstance(gw_record, dict) else None
        actor = gw_record.get("actor") if isinstance(gw_record, dict) else None

        sliced = [
            format_event(ev, seq=idx, task_id=task_id, actor=actor, use_envelope=envelope)
            for idx, ev in enumerate(all_events[start:], start=start)
        ]
        return {
            "ok": True,
            "item": item,
            "task_id": task_id,
            "since_seq": start,
            "next_seq": len(all_events),
            "total_events": len(all_events),
            "failure": raw_doc.get("failure") if isinstance(raw_doc, dict) else None,
            "events": sliced,
        }

    def _load_task_record(self, folder):
        path = Path(folder) / GATEWAY_TASK_FILENAME
        if not path.is_file():
            return None
        try:
            doc = read_json(path)
            return doc if isinstance(doc, dict) else None
        except (OSError, ValueError):
            return None

    def get_result(self, workspace, item):
        """Return unified task status, execution result, and M3 evidence/gate summary."""
        folder = self._item_folder(workspace, item)
        if not folder.is_dir() or not (folder / "item.json").is_file():
            return {"ok": False, "error": "item_not_found", "item": item}

        item_meta = read_json(folder / "item.json")
        gw_record = self._load_task_record(folder)
        events_path = folder / "task-events.json"
        events_doc = {}
        if events_path.is_file():
            try:
                events_doc = read_json(events_path)
            except (OSError, ValueError):
                events_doc = {}
        events = read_events(events_doc)

        # Latest reconcile run.json if present (works for CLI-run tasks too)
        latest_run = None
        runs_dir = folder / "runs"
        if runs_dir.is_dir():
            run_dirs = sorted(
                (p for p in runs_dir.iterdir() if p.is_dir() and (p / "run.json").is_file()),
                key=lambda p: p.stat().st_mtime,
            )
            if run_dirs:
                try:
                    latest_run = {
                        "run": str(run_dirs[-1]),
                        "summary": read_json(run_dirs[-1] / "run.json"),
                    }
                except (OSError, ValueError):
                    latest_run = None

        bundle = load_evidence_bundle(folder)

        if gw_record:
            status = gw_record.get("status", "unknown")
            task_id = gw_record.get("task_id")
            result_payload = gw_record.get("result")
            error = gw_record.get("error")
        else:
            task_id = None
            finished = [e for e in events if e.get("event") == "task_finished"]
            if finished:
                last = finished[-1]
                status = "succeeded" if last.get("ok") else "failed"
                error = None if last.get("ok") else (last.get("reason") or events_doc.get("failure"))
            elif events:
                status = "running"
                error = None
            else:
                status = "created"
                error = None
            result_payload = {"ok": status == "succeeded", "check": latest_run} if latest_run else None

        return {
            "ok": status in ("succeeded", "queued", "running", "created") and error is None,
            "item": item,
            "title": item_meta.get("title"),
            "workspace": str(workspace),
            "task_id": task_id,
            "status": status,
            "plan_present": (folder / "plan.json").is_file(),
            "events_count": len(events),
            "failure": events_doc.get("failure") if isinstance(events_doc, dict) else None,
            "error": error,
            "result": result_payload,
            "latest_reconcile": latest_run,
            "evidence": bundle["manifest"],
            "gate": bundle["gate"],
        }

    get_status = get_result

    def get_evidence(self, workspace, item, *, kind=None, verify_gate=False, required_kinds=None):
        """Retrieve M3 evidence bundle (or a single evidence kind) and gate status."""
        folder = self._item_folder(workspace, item)
        if not folder.is_dir() or not (folder / "item.json").is_file():
            return {"ok": False, "error": "item_not_found", "item": item}

        bundle = load_evidence_bundle(folder)
        gate_report = bundle["gate"]
        if verify_gate:
            gate_report = evaluate_evidence_gate(
                folder, item=item, required_kinds=required_kinds, persist=False,
            )

        if kind is not None:
            if kind not in EVIDENCE_KINDS:
                return {
                    "ok": False,
                    "error": "unknown_evidence_kind",
                    "item": item,
                    "allowed_kinds": list(EVIDENCE_KINDS),
                }
            artifact = ((bundle["manifest"] or {}).get("artifacts") or {}).get(kind)
            doc = bundle["documents"].get(kind)
            return {
                "ok": doc is not None,
                "item": item,
                "kind": kind,
                "artifact": artifact,
                "document": doc,
                "gate": gate_report,
            }

        return {
            "ok": bundle["manifest"] is not None,
            "item": item,
            "manifest": bundle["manifest"],
            "documents": bundle["documents"],
            "gate": gate_report,
        }

    def list_tasks(self, workspace):
        """List all work items in a workspace (CLI and gateway tasks alike)."""
        ws = Path(workspace)
        root = ws / "work-items"
        tasks = []
        if root.is_dir():
            for child in sorted(root.iterdir()):
                if not child.is_dir() or not (child / "item.json").is_file():
                    continue
                if not ITEM_ID_RE.fullmatch(child.name):
                    continue
                summary = self.get_result(ws, child.name)
                tasks.append({
                    "item": child.name,
                    "title": summary.get("title"),
                    "task_id": summary.get("task_id"),
                    "status": summary.get("status"),
                    "plan_present": summary.get("plan_present"),
                    "events_count": summary.get("events_count"),
                    "evidence_complete": bool((summary.get("evidence") or {}).get("complete")),
                    "gate_passed": (summary.get("gate") or {}).get("passed"),
                })
        return {"ok": True, "workspace": str(ws), "count": len(tasks), "tasks": tasks}

    # ------------------------------------------------------------------
    # JSON-RPC 2.0 / NDJSON stdio transport
    # ------------------------------------------------------------------

    def handle_rpc(self, request, *, on_event=None):
        """Dispatch one JSON-RPC 2.0 request and return a JSON-RPC 2.0 response."""
        req_id = request.get("id") if isinstance(request, dict) else None
        if not isinstance(request, dict) or not isinstance(request.get("method"), str):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
        method = request["method"]
        raw_params = request.get("params")
        params = {} if raw_params is None else raw_params
        if not isinstance(params, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "params must be an object"},
            }

        try:
            if method == "gateway.ping":
                result = {"ok": True, "protocol": GATEWAY_PROTOCOL, "time": _now()}
            elif method == "gateway.capabilities":
                result = {
                    "ok": True,
                    "protocol": GATEWAY_PROTOCOL,
                    "methods": list(GATEWAY_METHODS),
                    "evidence_kinds": list(EVIDENCE_KINDS),
                    "event_types": list(EVENT_TYPES),
                }
            elif method == "task.submit":
                result = self.submit_task(params, on_event=on_event)
            elif method in ("task.status", "task.result"):
                result = self.get_result(params["workspace"], params["item"])
            elif method == "task.events":
                result = self.get_events(
                    params["workspace"],
                    params["item"],
                    since_seq=params.get("since_seq", 0),
                    envelope=bool(params.get("envelope", False)),
                )
            elif method == "task.evidence":
                result = self.get_evidence(
                    params["workspace"],
                    params["item"],
                    kind=params.get("kind"),
                    verify_gate=bool(params.get("verify_gate", False)),
                    required_kinds=params.get("required_kinds"),
                )
            elif method == "task.list":
                result = self.list_tasks(params["workspace"])
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": "Method not found: %s" % method},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Missing required parameter: %s" % exc},
            }
        except TypeError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid parameter type: %s" % exc},
            }
        except (OSError, ValueError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc)},
            }

    def serve_stdio(self, stdin, stdout):
        """Serve NDJSON JSON-RPC requests over stdin/stdout with live event notifications."""
        write_lock = threading.Lock()
        broken = threading.Event()

        def _write_line(obj):
            if broken.is_set():
                return
            line = json.dumps(obj, ensure_ascii=False) + "\n"
            with write_lock:
                try:
                    stdout.write(line)
                    stdout.flush()
                except (BrokenPipeError, ValueError, OSError):
                    broken.set()

        for raw_line in stdin:
            if broken.is_set():
                break
            text = raw_line.strip()
            if not text:
                continue
            try:
                req = json.loads(text)
            except ValueError as exc:
                _write_line({
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: %s" % exc},
                })
                continue

            item = (req.get("params") or {}).get("item") if isinstance(req, dict) and isinstance(req.get("params"), dict) else None

            def _emit_notification(event_payload, seq):
                _write_line({
                    "jsonrpc": "2.0",
                    "method": "task.event",
                    "params": {"item": item, "seq": seq, "event": event_payload},
                })

            response = self.handle_rpc(req, on_event=_emit_notification)
            _write_line(response)


# ---------------------------------------------------------------------------
# Stdlib local HTTP + SSE transport (loopback-only by default)
# ---------------------------------------------------------------------------

def create_http_server(
    gateway,
    host="127.0.0.1",
    port=0,
    *,
    max_body_bytes=MAX_HTTP_BODY_BYTES,
    allow_remote=False,
):
    """Create a ThreadingHTTPServer exposing the M4 Agent Gateway over HTTP + SSE."""
    if not allow_remote and not _is_loopback_host(host):
        raise ValueError(
            "Refusing to bind unauthenticated gateway to non-loopback host %r "
            "(pass allow_remote=True to override)" % (host,)
        )
    body_limit = max(1, int(max_body_bytes))

    class GatewayHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002 - stdlib signature
            return

        def _send_json(self, status_code, payload):
            body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

        def _read_json_body(self):
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not str(raw_len).strip():
                length = 0
            else:
                try:
                    length = int(str(raw_len).strip())
                except ValueError as exc:
                    raise _BadContentLengthError("Invalid Content-Length header") from exc
            if length < 0:
                raise _BadContentLengthError("Content-Length must be non-negative")
            if length > body_limit:
                raise _PayloadTooLargeError(
                    "Request body exceeds limit (%d > %d bytes)" % (length, body_limit)
                )
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)

            if path == "/health":
                self._send_json(200, {
                    "ok": True,
                    "protocol": GATEWAY_PROTOCOL,
                    "methods": list(GATEWAY_METHODS),
                    "evidence_kinds": list(EVIDENCE_KINDS),
                })
                return

            workspace = (query.get("workspace") or [None])[0]
            if path == "/v1/tasks":
                if not workspace:
                    self._send_json(400, {"ok": False, "error": "workspace query param is required"})
                    return
                self._send_json(200, gateway.list_tasks(workspace))
                return

            parts = [unquote(p) for p in path.lstrip("/").split("/")]
            if len(parts) >= 3 and parts[0] == "v1" and parts[1] == "tasks":
                item = parts[2]
                if not workspace:
                    self._send_json(400, {"ok": False, "error": "workspace query param is required"})
                    return
                try:
                    if len(parts) == 3:
                        res = gateway.get_result(workspace, item)
                        code = 404 if res.get("error") == "item_not_found" else 200
                        self._send_json(code, res)
                        return

                    if len(parts) == 4 and parts[3] == "events":
                        since_seq = max(0, int((query.get("since") or ["0"])[0]))
                        use_env = (query.get("envelope") or ["0"])[0] in ("1", "true", "yes")
                        stream_sse = (query.get("stream") or ["0"])[0] in ("1", "true", "yes")
                        if not stream_sse:
                            res = gateway.get_events(
                                workspace, item, since_seq=since_seq, envelope=use_env,
                            )
                            code = 404 if res.get("error") == "item_not_found" else 200
                            self._send_json(code, res)
                            return
                        self._handle_sse_events(workspace, item, since_seq, use_env)
                        return

                    if len(parts) == 4 and parts[3] == "evidence":
                        kind = (query.get("kind") or [None])[0]
                        verify = (query.get("verify_gate") or ["0"])[0] in ("1", "true", "yes")
                        res = gateway.get_evidence(workspace, item, kind=kind, verify_gate=verify)
                        code = 404 if res.get("error") == "item_not_found" else (
                            400 if res.get("error") == "unknown_evidence_kind" else 200
                        )
                        self._send_json(code, res)
                        return
                except (ValueError, TypeError) as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return

            self._send_json(404, {"ok": False, "error": "not_found"})

        def _handle_sse_events(self, workspace, item, since_seq, use_env):
            sub_q = gateway.subscribe(workspace, item)
            try:
                start_seq = max(0, int(since_seq or 0))
                snapshot = gateway.get_events(
                    workspace, item, since_seq=start_seq, envelope=use_env,
                )
                if not snapshot.get("ok"):
                    self._send_json(404, snapshot)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                def _write_sse_frame(seq_id, event_name, payload):
                    safe_event = str(event_name or "message").replace("\r", "").replace("\n", "")
                    frame = "id: %d\nevent: %s\ndata: %s\n\n" % (
                        seq_id, safe_event, json.dumps(payload, ensure_ascii=False),
                    )
                    self.wfile.write(frame.encode("utf-8"))
                    self.wfile.flush()

                base_seq = int(snapshot.get("since_seq", start_seq))
                last_seq = base_seq - 1
                finished = False
                for idx, ev in enumerate(snapshot["events"], start=base_seq):
                    kind = ev.get("type") if use_env else ev.get("event", "message")
                    _write_sse_frame(idx, kind, ev)
                    last_seq = idx
                    if kind == "task_finished":
                        finished = True

                # If the task is queued or running, forward live events until completion.
                if not finished:
                    status = gateway.get_result(workspace, item).get("status")
                    while status in ("queued", "running"):
                        try:
                            msg = sub_q.get(timeout=5.0)
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            status = gateway.get_result(workspace, item).get("status")
                            continue
                        if msg is None:
                            break
                        seq = msg["seq"]
                        if seq <= last_seq:
                            continue
                        ev = msg["event"]
                        if use_env and "payload" not in ev:
                            ev = format_event(ev, seq=seq, task_id=msg.get("task_id"), use_envelope=True)
                        kind = ev.get("type") if use_env else ev.get("event", "message")
                        _write_sse_frame(seq, kind, ev)
                        last_seq = seq
                        if kind == "task_finished":
                            break
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            finally:
                gateway.unsubscribe(workspace, item, sub_q)

        def do_POST(self):  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            try:
                body = self._read_json_body()
            except _PayloadTooLargeError as exc:
                self._send_json(413, {"ok": False, "error": "payload_too_large", "detail": str(exc)})
                return
            except _BadContentLengthError as exc:
                self._send_json(400, {"ok": False, "error": "invalid_content_length", "detail": str(exc)})
                return
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": "invalid_json", "detail": str(exc)})
                return

            if path == "/v1/rpc":
                resp = gateway.handle_rpc(body)
                self._send_json(200, resp)
                return

            if path == "/v1/tasks":
                res = gateway.submit_task(body)
                if res.get("error") == "invalid_request":
                    code = 400
                elif res.get("status") in ("queued", "running"):
                    code = 202
                elif res.get("ok"):
                    code = 200
                else:
                    code = 422
                self._send_json(code, res)
                return

            self._send_json(404, {"ok": False, "error": "not_found"})

    return ThreadingHTTPServer((host, int(port)), GatewayHTTPHandler)
