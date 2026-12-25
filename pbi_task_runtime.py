"""Task execution policy and non-blocking cross-process writer locks.

This governs Workbench's executor, not tools launched outside Workbench.
A stop blocks subsequent operations; it never kills an in-flight model save.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path

from core.fs import atomic_write, read_json
from pbi_progress_model import normalize_phase

TASK_MODES = ("real", "simulation", "repair")
TERMINAL_STATES = {"stopped", "finished", "simulated"}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def load_state(folder):
    file = Path(folder) / "execution.json"
    if not file.exists():
        return {"version": 1, "task_mode": "real", "state": "active", "revision": 0}
    state = read_json(file)
    if state.get("task_mode") not in TASK_MODES:
        raise ValueError("Invalid task mode in execution.json; model work is blocked.")
    if state.get("state") not in {"active", "paused", *TERMINAL_STATES}:
        raise ValueError("Invalid task state in execution.json; model work is blocked.")
    return state


def update_state(folder, *, task_mode=None, state=None, reason=None,
                 expected_revision=None, visible_required=None):
    # Short OS lock plus revision checking prevents an older pending start from
    # overwriting a newer stop/pause/mode instruction after UI readiness returns.
    with _file_lock(Path(folder) / ".execution.lock"):
        current = load_state(folder)
        if expected_revision is not None and current["revision"] != expected_revision:
            raise ValueError("Task changed while this command was pending; newer instruction wins.")
        if current["state"] in TERMINAL_STATES and state not in (None, current["state"]):
            raise ValueError("Terminal task cannot be reopened by an older command.")
        if task_mode is not None:
            if task_mode not in TASK_MODES:
                raise ValueError("Unknown task mode.")
            current["task_mode"] = task_mode
        if state is not None:
            if state not in {"active", "paused", *TERMINAL_STATES}:
                raise ValueError("Unknown task state.")
            current["state"] = state
        if visible_required is not None:
            current["visible_required"] = bool(visible_required)
        current["revision"] += 1
        current["updated_at"] = timestamp()
        if reason is not None:
            current["reason"] = reason
        atomic_write(Path(folder) / "execution.json", current)
        return current


def assert_model_write_allowed(folder):
    state = load_state(folder)
    if state["task_mode"] != "real" or state["state"] != "active":
        raise ValueError(
            f"Model write blocked: task_mode={state['task_mode']}, state={state['state']}. "
            "Simulation, tool repair, paused and completed tasks cannot execute model changes."
        )
    return state


@contextmanager
def _file_lock(file):
    file.parent.mkdir(parents=True, exist_ok=True)
    stream = file.open("a+b")
    locked = False
    try:
        if stream.seek(0, 2) == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise ValueError("Another Workbench writer owns this lock; concurrent writes are blocked.") from exc
        yield
    finally:
        if locked:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


@contextmanager
def model_writer_lock(cfg):
    """Lock one target PBIP across workspaces and tasks. Never remove lock files.

    OS locks are released on process exit. Persistent empty files are harmless,
    unlike pid-file deletion which can unlink another process's active lock.
    """
    target = (Path(cfg["project"]) / cfg.get("pbip", "")).resolve()
    key = hashlib.sha256(os.path.normcase(str(target)).encode("utf-8")).hexdigest()
    root = Path(os.environ.get("PBI_WORKBENCH_STATE_DIR", Path.home() / ".pbi-workbench"))
    directory = root / "model-locks"
    with _file_lock(directory / (key + ".lock")):
        yield


def delivery_manifest(folder, item):
    """One derived report. Recorded completion is never proof of acceptance."""
    folder = Path(folder)
    events_file = folder / "task-events.json"
    events = read_json(events_file).get("events", []) if events_file.exists() else []
    steps = {}
    phases = {}
    model_runs = []
    amended_steps = {}
    for event in events:
        kind = event.get("event", "")
        detail = event.get("detail") or {}
        if kind == "step_planned":
            planned_step = event.get("step") or {}
            if planned_step.get("amended") and planned_step.get("id"):
                amended_steps[planned_step["id"]] = planned_step
        if kind in {"step_done", "step_failed", "step_manual", "step_started"}:
            steps[event.get("step_id")] = {
                "id": event.get("step_id"), "status": kind.removeprefix("step_"),
                "simulation": bool(event.get("simulation") or detail.get("simulation")),
                "note": detail.get("note") or event.get("reason", ""),
            }
        if kind in {"phase_done", "phase_manual", "phase_failed"}:
            phases[normalize_phase(event.get("phase"))] = {
                "status": kind.removeprefix("phase_"),
                "simulation": bool(event.get("simulation") or detail.get("simulation")),
                "reason": event.get("reason", ""),
            }
        if detail.get("model_result"):
            model_runs.append(detail["model_result"])
            for entry in detail["model_result"].get("items", []):
                if entry.get("id"):
                    steps[entry["id"]] = {
                        "id": entry["id"], "status": "done" if entry.get("status") == "success" else "failed",
                        "simulation": False,
                        "note": "真实执行器返回结果；可能在停止指令前已启动，未据此声明验收通过",
                    }
    spec_path = folder / "spec.json"
    spec = read_json(spec_path) if spec_path.exists() else {}
    planned = {s.get("id"): s for s in spec.get("model_changes", []) if s.get("id")}
    plan_path = folder / "plan.json"
    if plan_path.exists():
        for work_item in read_json(plan_path).get("work_items", []):
            groups = [*work_item.get("categories", []), {"steps": work_item.get("steps", [])}]
            for group in groups:
                planned.update({s["id"]: s for s in group.get("steps", []) if s.get("id")})
    planned.update(amended_steps)
    uncompleted = sorted(sid for sid in planned if steps.get(sid, {}).get("status") != "done")
    return {
        "version": 1, "item": item, "generated_at": timestamp(),
        "execution": load_state(folder),
        "recorded_actual_steps": [s for s in steps.values() if s["status"] == "done" and not s["simulation"]],
        "simulated_steps": [s for s in steps.values() if s["simulation"]],
        "uncompleted_steps": uncompleted, "phases": phases,
        "visual_verified": bool(spec.get("visual_verified", False)),
        "acceptance": "not_verified_by_manifest",
        "model_runs": model_runs,
        "evidence": [
            str(p.relative_to(folder))
            for p in (
                events_file,
                spec_path,
                folder / "model-snapshot",
                folder / "evidence" / "manifest.json",
                folder / "evidence" / "gate-report.json",
            )
            if p.exists()
        ],
        "limitations": ["Completion records do not independently verify model, data or rendered output.",
                        "Workbench guards do not intercept MCP or independently launched TE2 scripts."],
    }


def save_manifest(folder, item):
    result = delivery_manifest(folder, item)
    atomic_write(Path(folder) / "delivery.json", result)
    return result
