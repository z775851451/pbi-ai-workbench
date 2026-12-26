"""Shared, UI-free progress model for the PBI Workbench capsule.

Both the CLI and the macOS capsule renderer import this module. It contains
only plain-Python state, event interpretation and control-file helpers so it
can be unit-tested without AppKit/a WindowServer.
"""

import hashlib
import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from core.events import (
    extract_events_from_text,
    parse_sse_lines,
    read_event_stream,
    unwrap_event,
)

CORE_PHASE_ORDER = ["env", "plan", "model", "check"]
COMPLEXITY_LEVELS = ("light", "targeted", "complex")
COMPLEXITY_LABELS = {
    "light": "轻量",
    "targeted": "定点流",
    "complex": "完整流",
}
COMPLEXITY_PHASE_ORDERS = {
    "light": ["env", "check"],
    "targeted": ["env", "model", "check"],
    "complex": ["env", "plan", "model", "check"],
}
OPTIONAL_PHASE_ORDER = {
    "spec": ("after", "env"),
    "refresh": ("after", "env"),
    "plan": ("after", "env"),
    "report": ("after", "model"),
    "visual": ("after", "check"),
    "output": ("after", "visual"),
}
PHASE_TITLES = {
    "env": "env",
    "spec": "spec",
    "refresh": "refresh",
    "plan": "plan",
    "model": "model",
    "report": "report",
    "check": "check",
    "visual": "visual",
    "output": "output",
}
PHASE_ALIASES = {"init": "env", "mcp": "model", "bpa": "model"}
PHASE_ORDER = CORE_PHASE_ORDER.copy()
# Kept for the older renderers; numbering is supplied by the visible timeline.
PHASE_LABELS = PHASE_TITLES.copy()
KIND_LABELS = {
    "measure": "measure", "column": "column", "calculation_group": "calculation_group",
    "relationship": "relationship", "table": "table", "partition": "partition",
    "role": "role", "parameter": "parameter", "hierarchy": "hierarchy",
    "page": "page", "visual": "visual", "filter": "filter", "bookmark": "bookmark",
}

ROW_H = 17
MAX_CHILDREN = 60
CONTROL_DIR = Path(os.environ.get(
    "PBI_WORKBENCH_STATE_DIR", Path.home() / ".pbi-workbench")) / "capsules"


def parse_event_time(value):
    """Event time -> epoch seconds. Returns None for missing/invalid values."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    except (ValueError, AttributeError, OverflowError):
        return None


def fmt_duration(seconds):
    seconds = int(max(0, seconds))
    return "{}:{:02d}".format(seconds // 60, seconds % 60)


def fmt_elapsed(seconds):
    if seconds is None:
        return ""
    return "{:.1f}s".format(seconds)


def basename(value):
    text = str(value).rstrip("/")
    return os.path.basename(text) or text


def merge_detail(old, new):
    merged = dict(old or {})
    merged.update(new or {})
    return merged


def normalize_phase(phase):
    """Return the shared phase name, leaving unknown names untouched."""
    return PHASE_ALIASES.get(phase, phase)


def normalize_phases(raw_phases):
    """Copy saved phase entries and merge aliases without losing real progress.

    A non-pending entry wins over a pending placeholder. Otherwise the newest
    timestamp wins when both entries have one; insertion order breaks ties and
    supplies the order for snapshots without timestamps. Both Qt's ``status``
    and the shared model's ``state`` dictionaries are accepted.
    """
    if isinstance(raw_phases, dict):
        entries = raw_phases.items()
    else:
        entries = ((entry.get("id") or entry.get("phase"), entry)
                   for entry in (raw_phases or []) if isinstance(entry, dict))
    normalized = {}

    def state(entry):
        return entry.get("status") or entry.get("state") or "pending"

    def timestamp(entry):
        for key in ("updated_at", "timestamp", "last_event_ts", "time"):
            value = entry.get(key)
            if isinstance(value, (int, float)):
                return value
            parsed = parse_event_time(value)
            if parsed is not None:
                return parsed
        return None

    for phase, raw_entry in entries:
        phase = normalize_phase(phase)
        if not phase or not isinstance(raw_entry, dict):
            continue
        entry = dict(raw_entry)
        for key in ("id", "phase"):
            if key in entry:
                entry[key] = phase
        if "name" in entry:
            entry["name"] = PHASE_TITLES.get(phase, entry["name"])
        old = normalized.get(phase)
        if old is None:
            normalized[phase] = entry
            continue
        old_active = state(old) != "pending"
        new_active = state(entry) != "pending"
        old_time, new_time = timestamp(old), timestamp(entry)
        take_new = new_active if old_active != new_active else (
            new_time >= old_time if old_time is not None and new_time is not None
            else True)
        other, winner = (old, entry) if take_new else (entry, old)
        merged = dict(other)
        merged.update(winner)
        if "detail" in other or "detail" in winner:
            merged["detail"] = merge_detail(other.get("detail"), winner.get("detail"))
        # Avoid inheriting a stale pending field when representations differ.
        if "state" in merged and "status" in merged:
            winning_state = state(winner)
            merged["state"] = {"failed": "fail"}.get(winning_state, winning_state)
            merged["status"] = {"fail": "failed"}.get(winning_state, winning_state)
        normalized[phase] = merged
    return normalized


def get_effective_phase_order(phases, *, complexity="complex"):
    """Core phases for complexity plus present optional phases; insert custom phases by anchor or append."""
    present = []
    after_map = {}
    if isinstance(phases, dict):
        items = phases.items()
    else:
        items = (
            ((entry.get("id") or entry.get("phase")), entry)
            if isinstance(entry, dict) else (entry, {})
            for entry in (phases or [])
        )
    for raw_phase, raw_entry in items:
        phase = normalize_phase(raw_phase)
        if not phase:
            continue
        if phase not in present:
            present.append(phase)
        if isinstance(raw_entry, dict) and phase not in after_map:
            raw_after = raw_entry.get("after") or (raw_entry.get("detail") or {}).get("after")
            if isinstance(raw_after, str) and raw_after.strip():
                after_map[phase] = normalize_phase(raw_after.strip())

    order = COMPLEXITY_PHASE_ORDERS.get(complexity, CORE_PHASE_ORDER).copy()
    for phase, (position, anchor) in OPTIONAL_PHASE_ORDER.items():
        if phase == "output" or phase in order:
            continue
        if phase in present:
            if anchor in order:
                index = order.index(anchor) + (position == "after")
                order.insert(index, phase)
            else:
                order.append(phase)

    anchor_offsets = {}
    for phase in present:
        if phase in order or phase == "output":
            continue
        anchor = after_map.get(phase)
        if anchor and anchor in order:
            base_idx = order.index(anchor)
            offset = anchor_offsets.get(anchor, 0) + 1
            order.insert(base_idx + offset, phase)
            anchor_offsets[anchor] = offset
        else:
            order.append(phase)
    if "output" in present and "output" not in order:
        order.append("output")
    return order


def _normalize_plan_phases(payload):
    """Copy nested plan data so legacy event/replay payloads stay unchanged."""
    if isinstance(payload, list):
        return [_normalize_plan_phases(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    return {
        key: normalize_phase(value) if key == "phase" else (
            normalize_phases(value) if key == "phases" and isinstance(value, dict)
            else _normalize_plan_phases(value))
        for key, value in payload.items()
    }


def init_children(detail):
    nodes = []
    for key, label in (
        ("workspace", "工作区"),
        ("project", "工程"),
        ("materials", "素材"),
        ("item", "Worker Item"),
    ):
        value = detail.get(key)
        if value:
            nodes.append({"id": key, "label": label, "value": basename(value)})
    return nodes


def refresh_children(detail):
    counters = detail.get("counters") or {}
    items = []
    for key, label in (
        ("discovered", "素材文件"),
        ("scanned", "本次扫描"),
        ("reused", "复用缓存"),
        ("processed", "新增索引"),
        ("removed", "已移除"),
    ):
        if key in counters:
            items.append({"id": key, "label": label, "value": str(counters[key])})
    nodes = []
    if items:
        nodes.append({
            "id": "index", "label": "索引扫描",
            "value": "{} 项".format(len(items)), "children": items,
        })
    breaks = detail.get("broken_references")
    if breaks is not None:
        nodes.append({
            "id": "broken", "label": "断链引用",
            "value": "{} 处".format(breaks),
            "tone": "fail" if breaks else "done",
        })
    return nodes


def model_children(detail):
    changes = detail.get("changes") or []
    if isinstance(changes, dict):  # malformed payload: dict instead of list
        changes = [
            value if isinstance(value, dict) else {"target": str(key)}
            for key, value in changes.items()
        ]
    if not isinstance(changes, list):
        changes = []
    actions = {"add": "新增", "modify": "修改", "remove": "删除"}
    items = []
    for index, change in enumerate(changes):
        action = actions.get(change.get("action"), change.get("action", "变更"))
        node = {
            "id": "change{}".format(index),
            "label": "{} · {}".format(action, change.get("target", "")),
            "tone": {"add": "done", "modify": "run", "remove": "fail"}.get(
                change.get("action"), "accent"),
        }
        note = change.get("description")
        if note:
            node["note"] = [str(note)]
        items.append(node)
    nodes = []
    if items:
        nodes.append({
            "id": "changes", "label": "模型变更清单",
            "value": "{} 项".format(len(items)), "children": items,
        })
    else:
        nodes.append({"id": "changes", "label": "模型变更清单", "value": "无变更"})
    if detail.get("round") is not None:
        nodes.append({
            "id": "round", "label": "执行轮次",
            "value": "第 {} 轮".format(detail["round"]),
        })
    return nodes


def check_children(detail):
    nodes = []
    keys = detail.get("keys") or []
    if keys:
        nodes.append({"id": "keys", "label": "键列", "value": "、".join(map(str, keys))})
    if detail.get("unique_keys_count") is not None:
        nodes.append({
            "id": "keys_count", "label": "主键行数",
            "value": str(detail["unique_keys_count"]),
        })
    counts = detail.get("counts") or {}
    if counts:
        nodes.append({
            "id": "verdict", "label": "判定分布",
            "value": "通过 {} · 超差 {}".format(
                counts.get("within_tolerance", 0),
                counts.get("over_tolerance", 0)),
            "tone": "fail" if counts.get("over_tolerance") else "done",
        })
    meta = []
    if detail.get("scope"):
        meta.append("口径：" + str(detail["scope"]))
    if detail.get("tolerance") is not None:
        meta.append("绝对容差 ±" + str(detail["tolerance"]))
    if detail.get("rel_tolerance"):
        meta.append("相对容差 " + str(detail["rel_tolerance"]))
    if meta:
        nodes.append({
            "id": "scope", "label": "核对口径",
            "value": "{} 项".format(len(meta)), "note": meta,
        })
    per_metric = detail.get("per_metric") or {}
    if per_metric:
        metric_items = []
        for metric, stats in per_metric.items():
            metric_items.append({
                "id": "metric:" + str(metric), "label": str(metric),
                "value": "通过 {} · 超差 {}".format(
                    stats.get("within_tolerance", 0),
                    stats.get("over_tolerance", 0)),
                "tone": "fail" if stats.get("over_tolerance") else "done",
                "note": [
                    "单边：实际 {} / 基准 {}".format(
                        stats.get("actual_only", 0), stats.get("baseline_only", 0)),
                    "净差额 {} · 绝对差额 {}".format(
                        stats.get("net_gap", "—"), stats.get("absolute_gap", "—")),
                ],
            })
        nodes.append({
            "id": "per_metric", "label": "分指标判定",
            "value": "{} 项".format(len(metric_items)), "children": metric_items,
        })
    if detail.get("totals_review_required"):
        warnings = detail.get("warnings") or [
            "汇总行已剔除，需复核 ignored_totals 样本"]
        nodes.append({
            "id": "totals_review", "label": "汇总行已剔除 · 需复核",
            "value": "!", "tone": "manual", "note": [str(w) for w in warnings],
        })
    rows = detail.get("rows") or []
    if rows:
        items = []
        for index, row in enumerate(rows[:MAX_CHILDREN]):
            verdict = "✓ 对" if row.get("ok") else "✗ 超差"
            metric = row.get("metric")
            label = "{}  {}".format(row.get("key", ""), verdict)
            if metric:
                label = "{} · {}".format(metric, label)
            items.append({
                "id": "gap{}".format(index), "label": label,
                "value": str(row.get("gap", "")),
                "tone": "done" if row.get("ok") else "fail",
                "note": ["基线 {}  →  修改后 {}".format(
                    row.get("baseline", ""), row.get("actual", ""))],
            })
        if len(rows) > MAX_CHILDREN:
            items.append({
                "id": "gapmore",
                "label": "… 其余 {} 行见 comparison.json".format(
                    len(rows) - MAX_CHILDREN), "tone": "muted",
            })
        nodes.append({
            "id": "gaps", "label": "Gap 明细",
            "value": "{} 行".format(len(rows)), "children": items,
        })
    if detail.get("net_gap") is not None:
        nodes.append({
            "id": "net", "label": "净差额 / 绝对差额",
            "value": "{} / {}".format(
                detail.get("net_gap"), detail.get("absolute_gap")),
        })
    elif len(per_metric) > 1:
        nodes.append({
            "id": "net", "label": "净差额 / 绝对差额",
            "value": "见分指标", "tone": "muted",
        })
    for key, label in (("comparison_path", "打开 comparison.json"),
                       ("run_path", "打开 run.json")):
        if detail.get(key):
            nodes.append({
                "id": key, "label": label, "value": "↗",
                "tone": "run", "open_path": str(detail[key]),
            })
    return nodes


def visual_children(detail):
    note = detail.get("note") or "视觉核验待人工确认"
    return [{
        "id": "verify", "label": "视觉核验", "value": "待人工确认",
        "note": [str(note)], "tone": "manual",
    }]


def gate_children(detail):
    """Render M3 evidence & gate verification checks inside a gate phase."""
    nodes = []
    gate = detail.get("gate") if isinstance(detail.get("gate"), dict) else detail
    checks = gate.get("checks") or []
    if checks:
        items = []
        for idx, chk in enumerate(checks[:MAX_CHILDREN]):
            if not isinstance(chk, dict):
                continue
            passed = bool(chk.get("passed"))
            node = {
                "id": "chk{}".format(idx),
                "label": str(chk.get("id") or chk.get("kind") or "check"),
                "value": "✓ 通过" if passed else ("✗ " + str(chk.get("status") or "fail")),
                "tone": "done" if passed else "fail",
            }
            if chk.get("reason"):
                node["note"] = [str(chk["reason"])]
            items.append(node)
        if items:
            failed = sum(1 for c in checks if isinstance(c, dict) and not c.get("passed"))
            nodes.append({
                "id": "gate_checks", "label": "证据门禁项",
                "value": "通过 {} · 失败 {}".format(len(items) - failed, failed),
                "tone": "fail" if failed else "done",
                "children": items,
            })
    missing = gate.get("missing_evidence") or []
    if missing:
        nodes.append({
            "id": "missing_evidence", "label": "缺失证据",
            "value": "、".join(map(str, missing)), "tone": "fail",
        })
    if gate.get("gate_report_path"):
        nodes.append({
            "id": "gate_report_path", "label": "门禁报告",
            "value": str(gate["gate_report_path"]), "tone": "accent",
        })
    return nodes


# Public compatibility name for older renderers and replay tooling.
mcp_children = model_children


PHASE_BUILDERS = {
    "init": init_children,
    "refresh": refresh_children,
    "model": model_children,
    "check": check_children,
    "visual": visual_children,
    "gate": gate_children,
}


class CapsuleModel:
    """Plain-Python state + rendering data. No PyObjC, no event loop."""

    def __init__(self):
        self.phases = {}
        self.phase_order = []
        self.history = {}
        self.round = 1
        self.started_at = time.time()
        self.finished_at = None
        self.finished = False
        self.ok = None
        self.expanded = set()
        self.events = queue.Queue()
        self.task_label = ""
        self.item_id = ""
        self.item_title = ""
        self.task_id = ""
        self.event_source = ""
        self.last_seq = None
        self.plan = None
        self.work_items = []
        self.categories = {}
        self.steps = {}
        self.step_states = {}
        self.step_details = {}
        self.evidence = None
        self.gate = None
        self._plan_auto_expanded = False
        self.dirty = True

    def _step_id(self, step):
        return str(step.get("id") or step.get("name") or step.get("target") or "")

    def _expand_root(self, category):
        root = category.get("root")
        if not root:
            return
        work_item_id = category.get("work_item_id")
        for work_item in self.work_items:
            if work_item.get("id") == work_item_id and work_item.get("phase"):
                self.expanded.add("phase:{}/wi:{}/root:{}".format(
                    work_item.get("phase"), work_item_id, root))
                return

    def _register_nested(self, work_item):
        """Register categories/steps nested inside a work_item_planned payload."""
        work_item_id = work_item.get("id")
        for category in work_item.get("categories") or []:
            payload = dict(category)
            payload["work_item_id"] = work_item_id
            key = (work_item_id, category.get("id"))
            self.categories[key] = {**self.categories.get(key, {}), **payload}
            self._expand_root(payload)
            for step in category.get("steps") or []:
                item = dict(step)
                item["work_item_id"] = work_item_id
                item["category_id"] = category.get("id")
                step_id = self._step_id(item)
                if step_id:
                    self.steps[step_id] = {**self.steps.get(step_id, {}), **item}
                    self.step_states.setdefault(step_id, "pending")
        for step in work_item.get("steps") or []:
            item = dict(step)
            item["work_item_id"] = work_item_id
            step_id = self._step_id(item)
            if step_id:
                self.steps[step_id] = {**self.steps.get(step_id, {}), **item}
                self.step_states.setdefault(step_id, "pending")

    def _touch_phase(self, phase):
        """Keep observed phases in shared order, without inventing core phases."""
        phase = normalize_phase(phase)
        if not phase:
            return
        present = {normalize_phase(name) for name in self.phase_order}
        present.add(phase)
        self.phase_order = [name for name in get_effective_phase_order(
            self.phase_order + [phase]) if name in present]
        self.phases.setdefault(phase, {"state": "pending"})

    def _touch_plan_phases(self, payload):
        if isinstance(payload, list):
            for item in payload:
                self._touch_plan_phases(item)
        elif isinstance(payload, dict):
            if payload.get("phase"):
                self._touch_phase(payload["phase"])
            for value in payload.values():
                if isinstance(value, (dict, list)):
                    self._touch_plan_phases(value)

    def _record(self, phase, event, state):
        if not phase:
            return
        round_number = event.get("round", self.round)
        key = (phase, round_number)
        entry = self.history.setdefault(
            key, {"phase": phase, "round": round_number, "state": "pending"})
        entry["state"] = state
        if event.get("elapsed_seconds") is not None:
            entry["elapsed"] = event["elapsed_seconds"]
        if event.get("reason"):
            entry["reason"] = event["reason"]
        if event.get("detail"):
            entry["detail"] = merge_detail(entry.get("detail"), event["detail"])

    def apply_many(self, events):
        """Apply an iterable of raw, enveloped, or gateway events in order."""
        for ev in events or ():
            self.apply(ev)
        return self

    def apply(self, event):
        unwrapped = unwrap_event(event)
        if unwrapped is None:
            return
        event = _normalize_plan_phases(unwrapped)
        if event.get("task_id"):
            self.task_id = str(event["task_id"])
        if event.get("source"):
            self.event_source = str(event["source"])
        if event.get("seq") is not None:
            self.last_seq = event["seq"]
        if event.get("item") and not self.item_id:
            self.item_id = str(event["item"])
        kind = event.get("event")
        phase = normalize_phase(event.get("phase"))
        event_time = parse_event_time(event.get("time"))
        if kind == "task_started":
            self.started_at = event_time or time.time()
            self.finished_at = None
            self.finished = False
            self.ok = None
            self.round = 1
            self.item_id = event.get("item") or self.item_id or ""
            self.item_title = event.get("title") or ""
            self.task_id = str(event.get("task_id") or self.task_id or "")
            self.plan = None
            self.work_items = []
            self.categories = {}
            self.steps = {}
            self.step_states = {}
            self.step_details = {}
            self.evidence = None
            self.gate = None
            self.task_label = "{} · {}".format(
                self.item_id, basename(event.get("workspace", "")))
        elif kind == "phase_planned":
            if phase:
                self._touch_phase(phase)
                entry = self.phases[phase]
                entry["detail"] = merge_detail(entry.get("detail"), event.get("detail"))
        elif kind == "goal_planned":
            old_states = self.step_states
            old_details = self.step_details
            self.plan = event.get("goal") or {}
            self.work_items = []
            self.categories = {}
            self.steps = {}
            self.step_states = {}
            self.step_details = {}
            self._touch_plan_phases(self.plan)
            for work_item in self.plan.get("work_items") or []:
                self.work_items.append(work_item)
                self._register_nested(work_item)
            for step_id in self.steps:
                self.step_states[step_id] = old_states.get(step_id, "pending")
                if step_id in old_details:
                    self.step_details[step_id] = old_details[step_id]
        elif kind == "work_item_planned":
            work_item = event.get("work_item") or {}
            phase = work_item.get("phase") or phase
            if phase:
                work_item["phase"] = phase
            work_item_id = work_item.get("id")
            existing_index = next(
                (index for index, existing in enumerate(self.work_items)
                 if existing.get("id") == work_item_id),
                None,
            )
            if existing_index is None:
                self.work_items.append(work_item)
            else:
                self.work_items[existing_index] = {
                    **self.work_items[existing_index], **work_item}
            self._touch_plan_phases(work_item)
            if phase:
                self._touch_phase(phase)
                if not self._plan_auto_expanded:
                    self.expanded.add(phase)
                    self._plan_auto_expanded = True
            self._register_nested(work_item)
        elif kind == "category_planned":
            category = event.get("category") or {}
            self._touch_plan_phases(category)
            key = (category.get("work_item_id"), category.get("id"))
            self.categories[key] = {**self.categories.get(key, {}), **category}
            self._expand_root(category)
        elif kind == "step_planned":
            step = event.get("step") or {}
            self._touch_plan_phases(step)
            step_id = self._step_id(step)
            if step_id:
                previous = self.steps.get(step_id, {})
                self.steps[step_id] = {**previous, **step}
                self.step_states.setdefault(step_id, "pending")
        elif kind in {"step_started", "step_done", "step_failed", "step_manual"}:
            step_id = event.get("step_id")
            if step_id:
                self.step_states[step_id] = {
                    "step_started": "running",
                    "step_done": "done",
                    "step_failed": "fail",
                    "step_manual": "manual",
                }[kind]
                detail = self.step_details.setdefault(step_id, {})
                detail.update(event.get("detail") or {})
                if event.get("reason"):
                    detail["reason"] = event["reason"]
        elif kind == "round_started":
            self.round = event.get("round", self.round)
        elif kind == "phase_progress" and phase:
            self._touch_phase(phase)
            entry = self.phases[phase]
            entry["state"] = "running"
            entry["detail"] = merge_detail(
                entry.get("detail"), event.get("detail"))
            self._record(phase, event, "running")
        elif kind in {"phase_started", "phase_done", "phase_failed", "phase_manual"}:
            self._touch_phase(phase)
            if kind == "phase_started":
                self.phases[phase] = {
                    "state": "running", "detail": event.get("detail")}
                state = "running"
                self.expanded.add(phase)
            else:
                state = {
                    "phase_done": "done",
                    "phase_failed": "fail",
                    "phase_manual": "manual",
                }[kind]
                entry = self.phases.setdefault(phase, {"state": state})
                entry["state"] = state
                entry["elapsed"] = event.get("elapsed_seconds")
                entry["detail"] = merge_detail(
                    entry.get("detail"), event.get("detail"))
                if event.get("reason"):
                    entry["reason"] = event["reason"]
                elif state == "done":
                    entry.pop("reason", None)
                if state == "fail":
                    self.expanded.add(phase)
                    self.expanded.add("phase:{}/rounds".format(phase))
            self._record(phase, event, state)
        elif kind == "evidence_collected":
            self.evidence = event.get("evidence")
        elif kind == "gate_passed":
            self.gate = event.get("gate")
        elif kind == "gate_failed":
            self.gate = event.get("gate")
        elif kind == "task_finished":
            self.finished = True
            self.ok = event.get("ok")
            self.finished_at = event_time or time.time()
        elif kind == "toggle_phase":
            self.toggle_phase(event.get("phase"))
        elif kind == "toggle_node":
            self.toggle_node(event.get("node"))
        self.dirty = True

    def toggle_phase(self, phase):
        phase = normalize_phase(phase)
        if not phase:
            return
        if phase in self.expanded:
            self.expanded.discard(phase)
        else:
            self.expanded.add(phase)
        self.dirty = True

    def toggle_node(self, node_id):
        if not node_id:
            return
        if node_id.startswith("phase:"):
            phase, separator, path = node_id[len("phase:"):].partition("/")
            phase = normalize_phase(phase)
            if not separator:
                self.toggle_phase(phase)
                return
            node_id = "phase:" + phase + separator + path
        else:
            node_id = normalize_phase(node_id)
        if node_id in self.expanded:
            self.expanded.discard(node_id)
        else:
            self.expanded.add(node_id)
        self.dirty = True

    def total_phases(self):
        return len(self.phase_order) or len(PHASE_ORDER)

    def task_title(self):
        if self.item_id and self.item_title:
            item = self.item_id
            title = self.item_title
            if title.startswith(item):
                return title
            return "{} · {}".format(item, title)
        return self.item_id or self.task_label or "pbi-workbench"

    def task_subtitle(self):
        if self.plan:
            return "计划已确认 · {} 个门类 · {} 个步骤".format(
                len(self.categories), len(self.steps))
        return self.task_label if self.task_label != self.task_title() else ""

    def _category_name(self, step):
        category_id = step.get("category_id")
        for category in self.categories.values():
            if category.get("id") == category_id:
                return category.get("name") or category.get("title") or category_id
        return ""

    def current_step_text(self):
        order = {"running": 0, "pending": 1}
        candidates = [
            (order.get(self.step_states.get(step_id), 2), step_id, step)
            for step_id, step in self.steps.items()
            if self.step_states.get(step_id) in order
        ]
        if not candidates:
            return ""
        _rank, step_id, step = sorted(candidates, key=lambda item: item[:2])[0]
        name = step.get("name") or step.get("target") or step_id
        category = self._category_name(step)
        if category:
            return "{}：{} · 所属门类：{}".format(
                "执行中" if self.step_states.get(step_id) == "running" else "下一步",
                name, category)
        return "{}：{}".format(
            "执行中" if self.step_states.get(step_id) == "running" else "下一步", name)

    def _step_node(self, step):
        step_id = self._step_id(step)
        state = self.step_states.get(step_id, "pending")
        symbol = {"done": "✓", "running": "◐", "fail": "✗",
                  "manual": "◌"}.get(state, "○")
        label = step.get("name") or step.get("target") or step_id
        notes = []
        if step.get("description"):
            notes.append(str(step["description"]))
        if step.get("source"):
            notes.append("依据：" + str(step["source"]))
        detail = self.step_details.get(step_id) or {}
        for key, title in (("operation", "当前操作"), ("note", "执行记录"),
                           ("reason", "原因"), ("result", "结果")):
            if detail.get(key) is not None:
                notes.append(title + "：" + str(detail[key]))
        return {
            "id": "step:" + step_id,
            "label": "{} {}".format(symbol, label),
            "value": {"pending": "等待", "running": "执行中", "done": "完成",
                      "fail": "失败", "manual": "待确认"}.get(state, state),
            "tone": {"done": "done", "fail": "fail", "running": "run",
                     "manual": "manual"}.get(state, "pending"),
            "note": notes,
        }

    def _plan_nodes_for(self, phase):
        phase = normalize_phase(phase)
        nodes = []
        for work_item in self.work_items:
            if normalize_phase(work_item.get("phase")) != phase:
                continue
            wid = work_item.get("id") or ""
            children = []
            roots = {}
            for category in self.categories.values():
                if category.get("work_item_id") != wid:
                    continue
                cid = category.get("id") or ""
                steps = [
                    step for step in self.steps.values()
                    if step.get("work_item_id") == wid
                    and step.get("category_id") == cid
                ]
                node = {
                    "id": "cat:" + cid,
                    "label": category.get("name") or category.get("title") or cid,
                    "value": "{} 项".format(len(steps)),
                    "children": [self._step_node(step) for step in steps],
                }
                root = category.get("root")
                if root:
                    roots.setdefault(str(root), []).append(node)
                else:
                    children.append(node)
            for root_name, root_nodes in roots.items():
                total = sum(int(str(n.get("value", "0")).rstrip(" 项") or 0)
                            for n in root_nodes)
                children.append({
                    "id": "root:" + root_name,
                    "label": root_name,
                    "value": "{} 项".format(total),
                    "children": root_nodes,
                })
            for step in self.steps.values():
                if step.get("work_item_id") == wid and not step.get("category_id"):
                    children.append(self._step_node(step))
            title = work_item.get("title") or ""
            nodes.append({
                "id": "wi:" + wid,
                "label": "{} {}".format(wid, title).strip(),
                "value": "{} 项".format(len(children)),
                "children": children,
            })
        return nodes

    def status_line(self):
        total = self.total_phases()
        if self.finished:
            done = sum(1 for p in self.phase_order
                       if self.phases.get(p, {}).get("state") == "done")
            manual = sum(1 for p in self.phase_order
                         if self.phases.get(p, {}).get("state") == "manual")
            if self.ok:
                text = "任务完成 ✓　{}/{} 阶段".format(done, total)
                if manual:
                    text += " · {} 项待人工确认".format(manual)
            else:
                text = "任务失败 — 详情见终端输出"
            failed = []
            for (phase, round_number), entry in self.history.items():
                if entry.get("state") == "fail":
                    failed.append("第{}轮 {}".format(
                        round_number, PHASE_LABELS.get(phase, phase).split(" · ")[0]))
            if failed:
                text += " · 曾失败：" + "、".join(sorted(set(failed))[:2])
            return text
        for phase in self.phase_order:
            entry = self.phases.get(phase)
            if entry and entry["state"] == "running":
                text = "{} 运行中".format(PHASE_LABELS.get(phase, phase))
                current = self.current_step_text() if self.plan else ""
                return "{} · {}".format(text, current) if current else text
        current = self.current_step_text() if self.plan else ""
        return "准备中… · {}".format(current) if current else "准备中…"

    def done_count(self):
        return sum(1 for p in self.phase_order
                   if self.phases.get(p, {}).get("state") in {"done", "fail", "manual"})

    def progress(self):
        return min(1.0, self.done_count() / float(self.total_phases()))

    def elapsed_seconds(self):
        end = self.finished_at or time.time()
        return max(0.0, end - self.started_at)

    def elapsed(self):
        return fmt_duration(self.elapsed_seconds())

    def elapsed_text(self):
        return ("耗时 " if self.finished else "") + self.elapsed()

    def summary_text(self):
        lines = [self.task_title(), self.task_subtitle(), self.status_line()]
        for row in self.rows():
            value = row.get("value") or ""
            label = row.get("label") or row.get("text", "")
            lines.append("{}{}{}".format("  " * row.get("level", 0), label,
                                         ("  " + value) if value else ""))
        return "\n".join(line for line in lines if line)

    def rows(self):
        rows = []
        for phase in self.phase_order:
            entry = self.phases.get(phase)
            if not entry:
                continue
            detail = entry.get("detail") or {}
            children = PHASE_BUILDERS.get(phase, lambda _d: [])(detail)
            plan_nodes = self._plan_nodes_for(phase)
            if plan_nodes:
                if phase in {"init", "refresh", "model"}:
                    children = plan_nodes
                else:
                    children = plan_nodes + children
            history_rounds = sorted(
                round_number for (name, round_number) in self.history
                if name == phase)
            if len(history_rounds) > 1:
                round_items = []
                for round_number in history_rounds:
                    record = self.history[(phase, round_number)]
                    state = record.get("state")
                    round_items.append({
                        "id": "round{}".format(round_number),
                        "label": "第 {} 轮".format(round_number),
                        "value": "{} · {}".format(
                            {"done": "✓", "fail": "✗", "manual": "◌"}.get(state, "○"),
                            fmt_elapsed(record.get("elapsed"))),
                        "tone": {"done": "done", "fail": "fail",
                                 "manual": "manual"}.get(state, "pending"),
                        "note": [str(record["reason"])] if record.get("reason") else [],
                    })
                children = [{
                    "id": "rounds", "label": "轮次记录",
                    "value": "{} 轮".format(len(round_items)),
                    "children": round_items,
                }] + children
            state = entry["state"]
            icon = {"done": "✓", "fail": "✗", "running": "◐",
                    "manual": "◌"}.get(state, "○")
            tone = {"done": "done", "fail": "fail", "running": "run",
                    "manual": "manual"}.get(state, "pending")
            expanded = phase in self.expanded
            rows.append({
                "kind": "row", "id": "phase:" + phase, "level": 0,
                "glyph": "▾" if expanded else ("▸" if children else "·"),
                "icon": icon, "label": PHASE_LABELS.get(phase, phase),
                "value": fmt_elapsed(entry.get("elapsed")),
                "tone": tone, "expandable": bool(children), "expanded": expanded,
            })
            if expanded:
                for node in children:
                    self._append_node(rows, node, 1, "phase:" + phase)
        return rows

    def _append_node(self, rows, node, level, prefix):
        node_id = prefix + "/" + node["id"]
        children = node.get("children") or []
        note = node.get("note") or []
        expandable = bool(children) or bool(note)
        expanded = node_id in self.expanded
        rows.append({
            "kind": "row", "id": node_id, "level": level,
            "glyph": "▾" if expanded else ("▸" if expandable else "·"),
            "icon": "", "label": node.get("label", ""),
            "value": node.get("value", ""),
            "tone": node.get("tone", "accent"),
            "expandable": expandable, "expanded": expanded,
            "open_path": node.get("open_path"),
        })
        if not expanded:
            return
        for child in children:
            self._append_node(rows, child, level + 1, node_id)
        for line in note:
            rows.append({
                "kind": "note", "id": node_id + "/note", "level": level + 1,
                "text": str(line), "tone": "muted",
            })

    def tree_height(self):
        return len(self.rows()) * ROW_H


def control_id_for(command, workspace=None, item=None, pid=None):
    seed = "|".join(str(part or "") for part in (command, workspace, item, pid))
    return re.sub(r"[^A-Za-z0-9_.-]", "_", command or "task") + "-" + \
        hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]


def control_paths(control_id):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", control_id)
    return CONTROL_DIR / (safe + ".jsonl"), CONTROL_DIR / (safe + ".json")


def prepare_control(control_id, meta):
    """Create the control channel and manifest; returns the control file path."""
    control_path, manifest_path = control_paths(control_id)
    CONTROL_DIR.mkdir(parents=True, exist_ok=True)
    control_path.touch(exist_ok=True)
    payload = dict(meta or {})
    for key in ("workspace", "item", "command"):
        payload.setdefault(key, None)
    payload.update({"id": control_id, "pid": os.getpid(),
                    "control": str(control_path), "created": time.time()})
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return control_path


def cleanup_control(control_id):
    _control, manifest_path = control_paths(control_id)
    try:
        manifest_path.unlink()
    except OSError:
        pass


def iter_controls():
    """Yield live control manifests (dead pids are skipped, not deleted)."""
    if not CONTROL_DIR.is_dir():
        return []
    found = []
    for path in sorted(CONTROL_DIR.glob("*.json")):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            pid = int(meta.get("pid", 0))
            if pid <= 0 or not _pid_alive(pid):
                continue
            found.append(meta)
        except (OSError, ValueError, TypeError):
            continue
    return found


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


CHECKLIST_STATUS_ALIASES = {
    "running": "in_progress",
    "active": "in_progress",
    "fail": "failed",
    "error": "failed",
    "manual": "in_progress",
    "review": "in_progress",
}
VALID_CHECKLIST_STATUSES = {"pending", "in_progress", "done", "failed", "skipped"}


def normalize_checklist_items(raw_items, *, max_items=6):
    """Normalize custom checklist items and clamp to at most ``max_items``."""
    if not isinstance(raw_items, list):
        return []
    cleaned = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        raw_status = str(entry.get("status") or "pending").strip()
        status = CHECKLIST_STATUS_ALIASES.get(raw_status, raw_status)
        if status not in VALID_CHECKLIST_STATUSES:
            status = "pending"
        item = {"title": title, "status": status}
        if entry.get("badge"):
            item["badge"] = str(entry["badge"]).strip()
        cleaned.append(item)
    if len(cleaned) <= max_items:
        return cleaned
    head = cleaned[: max_items - 1]
    tail = cleaned[max_items - 1 :]
    tail_done = sum(1 for entry in tail if entry["status"] == "done")
    tail_total = len(tail)
    tail_status = (
        "failed" if any(entry["status"] == "failed" for entry in tail)
        else "in_progress" if any(entry["status"] == "in_progress" for entry in tail)
        else "done" if tail_done == tail_total
        else "pending"
    )
    head.append({
        "title": f"其余 {tail_total} 项阶段任务 ({tail_done}/{tail_total})",
        "status": tail_status,
    })
    return head


def _pick_active_step(items):
    """Select the single most relevant step to display in the compact capsule."""
    if not items:
        return None
    for target_status in ("failed", "in_progress", "pending"):
        for entry in items:
            if entry.get("status") == target_status:
                return entry
    for entry in reversed(items):
        if entry.get("status") == "done":
            return entry
    return items[0]


def derive_checklist(
    phases,
    categories,
    steps_by_id,
    *,
    custom_checklist=None,
    awaiting_plan_confirmation=False,
    visual_verified=False,
):
    """Build 3-6 human-readable milestone items for the collapsed capsule."""
    custom = normalize_checklist_items(custom_checklist or [], max_items=6)
    if custom:
        done = sum(1 for entry in custom if entry["status"] == "done")
        return {
            "checklist": custom,
            "checklist_done": done,
            "checklist_total": len(custom),
            "active_step": _pick_active_step(custom),
        }

    def phase_status(pid):
        return (phases.get(pid) or {}).get("status", "pending")

    def map_phase_state(st):
        if st == "failed":
            return "failed"
        if st == "done":
            return "done"
        if st in ("running", "manual", "review"):
            return "in_progress"
        return "pending"

    def steps_state(step_list):
        if not step_list:
            return None
        statuses = [st.get("status", "pending") for st in step_list]
        if any(s == "failed" for s in statuses):
            return "failed"
        if all(s == "done" for s in statuses):
            return "done"
        if any(s in ("running", "manual", "done") for s in statuses):
            return "in_progress"
        return "pending"

    items = []

    env_st = phase_status("env")
    ref_st = phase_status("refresh")
    if "failed" in (env_st, ref_st):
        prep_state = "failed"
    elif "running" in (env_st, ref_st):
        prep_state = "in_progress"
    elif env_st == "done" and ref_st in ("done", "pending"):
        prep_state = "done"
    else:
        prep_state = map_phase_state(env_st)
    items.append({"title": "环境与索引准备", "status": prep_state})

    plan_st = phase_status("plan")
    if plan_st == "failed":
        plan_item = {"title": "确认方案与业务口径", "status": "failed"}
    elif awaiting_plan_confirmation:
        plan_item = {"title": "确认方案与业务口径", "status": "in_progress", "badge": "待确认"}
    elif plan_st == "done":
        plan_item = {"title": "确认方案与业务口径", "status": "done"}
    elif plan_st == "running":
        plan_item = {"title": "确认方案与业务口径", "status": "in_progress"}
    else:
        plan_item = {"title": "确认方案与业务口径", "status": "pending"}
    items.append(plan_item)

    exec_cats = []
    for cat in (categories or {}).values():
        c_exec = normalize_phase(cat.get("execution_phase") or cat.get("phase") or "model")
        if c_exec in ("model", "report"):
            exec_cats.append((c_exec, cat))

    model_st = phase_status("model")
    report_st = phase_status("report")

    if 1 <= len(exec_cats) <= 2:
        for c_exec, cat in exec_cats:
            c_steps = cat.get("steps") or []
            c_total = len(c_steps)
            c_done = sum(1 for st in c_steps if st.get("status") == "done")
            st_val = steps_state(c_steps) or map_phase_state(phase_status(c_exec))
            if phase_status(c_exec) == "failed":
                st_val = "failed"
            elif phase_status(c_exec) == "done" and st_val != "failed":
                st_val = "done"
            suffix = f" ({c_done}/{c_total})" if c_total > 0 else ""
            items.append({"title": f"{cat.get('name') or '执行模型变更'}{suffix}", "status": st_val})
    else:
        model_steps = [
            st for st in (steps_by_id or {}).values()
            if normalize_phase(st.get("execution_phase") or "model") == "model"
        ]
        m_total = len(model_steps)
        m_done = sum(1 for st in model_steps if st.get("status") == "done")
        m_state = steps_state(model_steps) or map_phase_state(model_st)
        if model_st == "failed":
            m_state = "failed"
        elif model_st == "done" and m_state != "failed":
            m_state = "done"
        elif model_st == "running" and m_state == "pending":
            m_state = "in_progress"
        suffix = f" ({m_done}/{m_total})" if m_total > 0 else ""
        items.append({"title": f"执行模型变更{suffix}", "status": m_state})

        has_report_phase = "report" in (phases or {}) or any(c_exec == "report" for c_exec, _ in exec_cats)
        if has_report_phase:
            report_steps = [
                st for st in (steps_by_id or {}).values()
                if normalize_phase(st.get("execution_phase") or "") == "report"
            ]
            r_state = steps_state(report_steps) or map_phase_state(report_st)
            if report_st == "failed":
                r_state = "failed"
            elif report_st == "done" and r_state != "failed":
                r_state = "done"
            items.append({"title": "报表视觉与结构变更", "status": r_state})

    check_st = phase_status("check")
    items.append({"title": "DAX 验证与数据对账", "status": map_phase_state(check_st)})

    if "visual" in (phases or {}):
        vis_st = phase_status("visual")
        if vis_st == "done" or visual_verified:
            items.append({"title": "Desktop 渲染核验与签收", "status": "done"})
        elif vis_st in ("manual", "review"):
            items.append({"title": "Desktop 渲染核验与签收", "status": "in_progress", "badge": "待签收"})
        else:
            items.append({"title": "Desktop 渲染核验与签收", "status": map_phase_state(vis_st)})

    items = normalize_checklist_items(items, max_items=6)
    done_cnt = sum(1 for entry in items if entry["status"] == "done")
    return {
        "checklist": items,
        "checklist_done": done_cnt,
        "checklist_total": len(items),
        "active_step": _pick_active_step(items),
    }


# ---------------------------------------------------------------------------
# M5a: Unified Capsule Event Sources (--replay gateway exports & --follow)
# ---------------------------------------------------------------------------

def load_replay_events(source):
    """Load normalized events from v1 task-events.json or any M4 gateway export.

    Accepts a file path (``.json``, ``.jsonl``, ``.ndjson``, ``.sse``), or an
    already-parsed ``dict``/``list`` (including ``gateway events`` JSON,
    JSON-RPC 2.0 ``task.events`` responses, enveloped event lists, and SSE
    captures).
    """
    return read_event_stream(source)


def parse_follow_source(source, *, workspace=None, item=None):
    """Classify a ``--follow <source>`` descriptor into a canonical spec dict."""
    if source is None:
        raise ValueError("follow source is required")
    raw = str(source).strip()
    if not raw:
        raise ValueError("follow source is empty")

    if raw in ("-", "stdio"):
        return {"kind": "stdio", "source": raw, "workspace": workspace, "item": item}
    if raw.startswith("stdio:"):
        cmd_text = raw[len("stdio:"):].strip()
        if not cmd_text:
            return {"kind": "stdio", "source": raw, "workspace": workspace, "item": item}
        return {
            "kind": "stdio_cmd",
            "source": raw,
            "command": shlex.split(cmd_text),
            "workspace": workspace,
            "item": item,
        }

    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme in ("http", "https"):
        query = urllib.parse.parse_qs(parsed.query)
        ws = (query.get("workspace") or [None])[0] or (str(workspace) if workspace else None)
        path_parts = [urllib.parse.unquote(p) for p in parsed.path.strip("/").split("/") if p]
        base = f"{parsed.scheme}://{parsed.netloc}"
        # Direct task events URL: /v1/tasks/<item>/events
        if (
            len(path_parts) >= 4
            and path_parts[0] == "v1"
            and path_parts[1] == "tasks"
            and path_parts[3] == "events"
        ):
            target_item = path_parts[2] or item
            return {
                "kind": "http_sse",
                "source": raw,
                "base_url": base,
                "events_url": raw,
                "workspace": ws,
                "item": target_item,
            }
        # Base gateway URL with explicit item -> follow single task SSE/events
        if item:
            params = {}
            if ws:
                params["workspace"] = ws
            qs = urllib.parse.urlencode(params)
            ev_url = f"{base}/v1/tasks/{urllib.parse.quote(str(item))}/events"
            if qs:
                ev_url = f"{ev_url}?{qs}"
            return {
                "kind": "http_sse",
                "source": raw,
                "base_url": base,
                "events_url": ev_url,
                "workspace": ws,
                "item": str(item),
            }
        # Base gateway URL without item -> multi-task hub follow
        return {
            "kind": "http_hub",
            "source": raw,
            "base_url": base,
            "workspace": ws,
            "item": None,
        }

    if parsed.scheme == "file":
        local_path = Path(urllib.parse.unquote(parsed.path))
    else:
        local_path = Path(raw)

    if local_path.is_dir() or (
        not local_path.suffix and (local_path / "work-items").is_dir()
    ):
        return {
            "kind": "workspace",
            "source": raw,
            "path": local_path,
            "workspace": str(local_path),
            "item": item,
        }
    return {
        "kind": "file",
        "source": raw,
        "path": local_path,
        "workspace": str(workspace) if workspace else None,
        "item": item,
    }


def _with_query_params(url, updates):
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    flat = {k: v[-1] for k, v in params.items() if v}
    for k, v in updates.items():
        if v is None:
            flat.pop(k, None)
        else:
            flat[k] = str(v)
    new_query = urllib.parse.urlencode(flat)
    return urllib.parse.urlunparse(parsed._replace(query=new_query))


class GatewayEventFollower:
    """UI-free live event consumer for M4 Agent Gateway (HTTP/SSE, stdio, file, workspace).

    Supports both deterministic synchronous ``poll_once()`` calls (for QTimer
    loops and unit tests) and background ``start()`` / ``stop()`` streaming.
    """

    def __init__(
        self,
        source,
        *,
        workspace=None,
        item=None,
        on_event=None,
        poll_interval=0.25,
        timeout=10.0,
        use_sse=True,
        stdin_stream=None,
        max_reconnects=3,
    ):
        self.spec = parse_follow_source(source, workspace=workspace, item=item)
        self.on_event = on_event
        self.poll_interval = max(0.05, float(poll_interval))
        self.timeout = float(timeout)
        self.use_sse = bool(use_sse)
        self._stdin_stream = stdin_stream
        self.max_reconnects = max(0, int(max_reconnects))

        self.events = queue.Queue()
        self.discovered_tasks = {}  # item -> summary dict from /v1/tasks
        self._lock = threading.Lock()
        self._cursor = 0
        self._cursors = {}  # item -> next_seq
        self._file_offset = 0
        self._sse_buf = []
        self._stop = threading.Event()
        self._thread = None
        self._proc = None
        self._active_resp = None
        self._done = False
        self.last_error = None

    def snapshot_discovered_tasks(self):
        """Return a thread-safe shallow snapshot of discovered gateway tasks."""
        with self._lock:
            return dict(self.discovered_tasks)

    @property
    def kind(self):
        return self.spec["kind"]

    @property
    def finished(self):
        return self._done

    def _emit(self, ev, *, default_item=None, default_workspace=None, default_task_id=None):
        norm = unwrap_event(ev)
        if norm is None:
            return None
        if default_item and not norm.get("item"):
            norm["item"] = default_item
        if default_workspace and not norm.get("workspace"):
            norm["workspace"] = default_workspace
        if default_task_id and not norm.get("task_id"):
            norm["task_id"] = default_task_id
        self.events.put(norm)
        if self.on_event is not None:
            try:
                self.on_event(norm)
            except Exception:
                pass
        return norm

    def _http_get_json(self, url):
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _poll_http_sse_once(self):
        url = _with_query_params(
            self.spec["events_url"],
            {"since": self._cursor, "stream": "0"},
        )
        data = self._http_get_json(url)
        if not isinstance(data, dict) or not data.get("ok"):
            return []
        raw_events = data.get("events") or []
        next_seq = data.get("next_seq")
        if isinstance(next_seq, int) and next_seq >= self._cursor:
            self._cursor = next_seq
        else:
            self._cursor += len(raw_events)
        emitted = []
        for raw in raw_events:
            norm = self._emit(
                raw,
                default_item=data.get("item") or self.spec.get("item"),
                default_workspace=self.spec.get("workspace"),
                default_task_id=data.get("task_id"),
            )
            if norm is not None:
                emitted.append(norm)
        return emitted

    def _poll_http_hub_once(self):
        base = self.spec["base_url"]
        ws = self.spec.get("workspace")
        if not ws:
            return []
        qs = urllib.parse.urlencode({"workspace": ws})
        listing = self._http_get_json(f"{base}/v1/tasks?{qs}")
        if not isinstance(listing, dict) or not listing.get("ok"):
            return []
        tasks_list = [
            task_info for task_info in (listing.get("tasks") or [])
            if isinstance(task_info, dict) and task_info.get("item")
        ]
        with self._lock:
            for task_info in tasks_list:
                self.discovered_tasks[task_info["item"]] = task_info
        emitted = []
        for task_info in tasks_list:
            item_id = task_info["item"]
            since = self._cursors.get(item_id, 0)
            ev_url = (
                f"{base}/v1/tasks/{urllib.parse.quote(str(item_id))}/events"
                f"?{urllib.parse.urlencode({'workspace': ws, 'since': since, 'stream': '0'})}"
            )
            data = self._http_get_json(ev_url)
            if not isinstance(data, dict) or not data.get("ok"):
                continue
            raw_events = data.get("events") or []
            next_seq = data.get("next_seq")
            if isinstance(next_seq, int) and next_seq >= since:
                self._cursors[item_id] = next_seq
            else:
                self._cursors[item_id] = since + len(raw_events)
            for raw in raw_events:
                norm = self._emit(
                    raw,
                    default_item=item_id,
                    default_workspace=ws,
                    default_task_id=data.get("task_id") or task_info.get("task_id"),
                )
                if norm is not None:
                    emitted.append(norm)
        return emitted

    def _read_json_events_safe(self, path):
        """Read a JSON event file without resetting cursors on partial/corrupt writes."""
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError:
            return None
        stripped = text.strip()
        if not stripped:
            return None
        if stripped[0] in ("{", "["):
            try:
                doc = json.loads(stripped)
            except ValueError:
                return None
            return read_event_stream(doc)
        return extract_events_from_text(text)

    def _poll_file_once(self):
        target = self.spec["path"]
        if not target.is_file():
            return []
        if target.suffix.lower() == ".json":
            all_events = self._read_json_events_safe(target)
            if all_events is None:
                return []
            if len(all_events) < self._cursor:
                self._cursor = 0
            new_events = all_events[self._cursor:]
            self._cursor = len(all_events)
            emitted = []
            for raw in new_events:
                norm = self._emit(
                    raw,
                    default_item=self.spec.get("item"),
                    default_workspace=self.spec.get("workspace"),
                )
                if norm is not None:
                    emitted.append(norm)
            return emitted

        with target.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() < self._file_offset:
                self._file_offset = 0
                self._sse_buf = []
            fh.seek(self._file_offset)
            chunk = fh.read()
        end = chunk.rfind(b"\n") + 1
        if not end:
            return []
        self._file_offset += end
        text = chunk[:end].decode("utf-8-sig", errors="replace")
        emitted = []
        is_sse_file = target.suffix.lower() == ".sse"
        for line in text.splitlines(keepends=True):
            if is_sse_file or line.startswith(("id:", "event:", "data:", ":")) or (
                self._sse_buf and not line.strip()
            ):
                self._sse_buf.append(line)
                if not line.strip():
                    for raw in parse_sse_lines(self._sse_buf):
                        norm = self._emit(
                            raw,
                            default_item=self.spec.get("item"),
                            default_workspace=self.spec.get("workspace"),
                        )
                        if norm is not None:
                            emitted.append(norm)
                    self._sse_buf = []
                continue
            chunk_line = line.strip()
            if not chunk_line:
                continue
            for raw in extract_events_from_text(chunk_line):
                norm = self._emit(
                    raw,
                    default_item=self.spec.get("item"),
                    default_workspace=self.spec.get("workspace"),
                )
                if norm is not None:
                    emitted.append(norm)
        return emitted

    def _poll_workspace_once(self):
        ws_path = self.spec["path"]
        wi_root = ws_path / "work-items"
        if not wi_root.is_dir():
            return []
        target_item = self.spec.get("item")
        item_dirs = [wi_root / target_item] if target_item else sorted(
            p for p in wi_root.iterdir() if p.is_dir()
        )
        emitted = []
        for item_dir in item_dirs:
            ev_file = item_dir / "task-events.json"
            if not ev_file.is_file():
                continue
            item_id = item_dir.name
            all_events = self._read_json_events_safe(ev_file)
            if all_events is None:
                continue
            since = self._cursors.get(item_id, 0)
            if len(all_events) < since:
                since = 0
            new_events = all_events[since:]
            self._cursors[item_id] = len(all_events)
            for raw in new_events:
                norm = self._emit(
                    raw,
                    default_item=item_id,
                    default_workspace=str(ws_path),
                )
                if norm is not None:
                    emitted.append(norm)
        return emitted

    def _poll_stdio_stream(self, stream):
        emitted = []
        sse_buf = []
        for line in stream:
            if self._stop.is_set():
                break
            if line.startswith(("id:", "event:", "data:", ":")) or (sse_buf and not line.strip()):
                sse_buf.append(line)
                if not line.strip():
                    for raw in parse_sse_lines(sse_buf):
                        norm = self._emit(
                            raw,
                            default_item=self.spec.get("item"),
                            default_workspace=self.spec.get("workspace"),
                        )
                        if norm is not None:
                            emitted.append(norm)
                    sse_buf = []
                continue
            chunk = line.strip()
            if not chunk:
                continue
            for raw in extract_events_from_text(chunk):
                norm = self._emit(
                    raw,
                    default_item=self.spec.get("item"),
                    default_workspace=self.spec.get("workspace"),
                )
                if norm is not None:
                    emitted.append(norm)
        if sse_buf:
            for raw in parse_sse_lines(sse_buf):
                norm = self._emit(
                    raw,
                    default_item=self.spec.get("item"),
                    default_workspace=self.spec.get("workspace"),
                )
                if norm is not None:
                    emitted.append(norm)
        self._done = True
        return emitted

    def _close_proc(self, *, terminate=False, timeout=1.0):
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if terminate and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=timeout)
            elif proc.poll() is None:
                proc.wait(timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

    def poll_once(self):
        """Synchronously pull newly available events from the configured source."""
        kind = self.kind
        try:
            if kind == "http_sse":
                return self._poll_http_sse_once()
            if kind == "http_hub":
                return self._poll_http_hub_once()
            if kind == "file":
                return self._poll_file_once()
            if kind == "workspace":
                return self._poll_workspace_once()
            if kind == "stdio":
                stream = self._stdin_stream if self._stdin_stream is not None else sys.stdin
                return self._poll_stdio_stream(stream)
            if kind == "stdio_cmd":
                if self._proc is None:
                    self._proc = subprocess.Popen(
                        self.spec["command"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        encoding="utf-8",
                    )
                try:
                    return self._poll_stdio_stream(self._proc.stdout)
                finally:
                    self._close_proc(terminate=self._stop.is_set())
        except (OSError, ValueError, urllib.error.URLError) as exc:
            self.last_error = str(exc)
        return []

    def _run_http_sse_stream(self):
        attempts = 0
        try:
            while not self._stop.is_set():
                url = _with_query_params(
                    self.spec["events_url"],
                    {"since": self._cursor, "stream": "1"},
                )
                req = urllib.request.Request(
                    url, headers={"Accept": "text/event-stream"}, method="GET"
                )
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                        with self._lock:
                            self._active_resp = resp
                        try:
                            frame_lines = []
                            for raw_bytes in resp:
                                if self._stop.is_set():
                                    break
                                line = raw_bytes.decode("utf-8", errors="replace")
                                frame_lines.append(line)
                                if not line.strip():
                                    for ev in parse_sse_lines(frame_lines):
                                        norm = self._emit(
                                            ev,
                                            default_item=self.spec.get("item"),
                                            default_workspace=self.spec.get("workspace"),
                                        )
                                        if norm is not None:
                                            seq = norm.get("seq")
                                            if isinstance(seq, int):
                                                self._cursor = max(self._cursor, seq + 1)
                                            else:
                                                self._cursor += 1
                                            if norm.get("event") == "task_finished":
                                                self._done = True
                                    frame_lines = []
                            if frame_lines:
                                for ev in parse_sse_lines(frame_lines):
                                    norm = self._emit(
                                        ev,
                                        default_item=self.spec.get("item"),
                                        default_workspace=self.spec.get("workspace"),
                                    )
                                    if norm is not None:
                                        seq = norm.get("seq")
                                        if isinstance(seq, int):
                                            self._cursor = max(self._cursor, seq + 1)
                                        else:
                                            self._cursor += 1
                                        if norm.get("event") == "task_finished":
                                            self._done = True
                        finally:
                            with self._lock:
                                if self._active_resp is resp:
                                    self._active_resp = None
                    # Clean server-closed EOF: stream finished normally.
                    break
                except urllib.error.HTTPError as exc:
                    self.last_error = str(exc)
                    if 400 <= getattr(exc, "code", 0) < 500:
                        break
                    attempts += 1
                except (OSError, ValueError, urllib.error.URLError) as exc:
                    self.last_error = str(exc)
                    attempts += 1

                if self._done or self._stop.is_set() or attempts > self.max_reconnects:
                    break
                backoff = min(2.0, self.poll_interval * (2 ** (attempts - 1)))
                self._stop.wait(backoff)
        finally:
            self._done = True

    def _worker(self):
        if self.kind == "http_sse" and self.use_sse:
            self._run_http_sse_stream()
            return
        if self.kind in ("stdio", "stdio_cmd"):
            self.poll_once()
            return
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.poll_interval)

    def start(self):
        """Start background event streaming thread."""
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._done = False
        self._thread = threading.Thread(
            target=self._worker,
            daemon=True,
            name="pbiwb-capsule-follow",
        )
        self._thread.start()
        return self

    def stop(self, timeout=2.0):
        """Stop background follower and release any child process or open socket cleanly."""
        self._stop.set()
        with self._lock:
            resp = self._active_resp
            self._active_resp = None
        if resp is not None:
            try:
                resp.close()
            except OSError:
                pass
        self._close_proc(terminate=True, timeout=min(1.0, float(timeout)))
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def drain(self):
        """Non-blocking drain of all currently queued events."""
        drained = []
        while True:
            try:
                drained.append(self.events.get_nowait())
            except queue.Empty:
                break
        return drained

    def follow_into_model(self, model, *, timeout=5.0):
        """Stream events from this source into ``model`` until completion or timeout."""
        self.start()
        deadline = time.monotonic() + float(timeout)
        count = 0
        try:
            while time.monotonic() < deadline:
                for ev in self.drain():
                    model.apply(ev)
                    count += 1
                if self._done and self.events.empty():
                    break
                if model.finished and self.events.empty():
                    break
                time.sleep(0.02)
            for ev in self.drain():
                model.apply(ev)
                count += 1
        finally:
            self.stop()
        return count


# ---------------------------------------------------------------------------
# M5b: Capsule v2 Multi-Task View & Auto-Close Policy (UI-free)
# ---------------------------------------------------------------------------

DEFAULT_AUTOCLOSE_SECONDS = 30.0


def resolve_autoclose_seconds(env=None, *, default=DEFAULT_AUTOCLOSE_SECONDS):
    """Parse ``PBI_CAPSULE_AUTOCLOSE`` (default 30s on success; ``0`` = persistent)."""
    mapping = os.environ if env is None else env
    raw = mapping.get("PBI_CAPSULE_AUTOCLOSE")
    if raw is None or not str(raw).strip():
        return float(default)
    text = str(raw).strip().lower()
    if text in ("0", "0.0", "false", "off", "no", "never"):
        return 0.0
    try:
        value = float(text)
    except ValueError:
        return float(default)
    return value if value > 0 else 0.0


def _task_key_for_event(event, fallback_key=None):
    if not isinstance(event, dict):
        return fallback_key or "default"
    item = str(event.get("item") or "").strip()
    task_id = str(event.get("task_id") or "").strip()
    workspace = str(event.get("workspace") or "").strip()
    if item and workspace:
        return f"{Path(workspace).name}::{item}"
    if item:
        return item
    if task_id:
        return task_id
    return fallback_key or "default"


class MultiTaskCapsuleModel:
    """UI-free Capsule v2 multi-task view model (M5b).

    Holds multiple tasks from an M4 Agent Gateway on one screen:
    - Maintains deterministic ``task_order`` and highlighted ``active_task_key``
    - Click-to-switch via ``select_task(key_or_item)`` / ``handle_row_click("task:<key>")``
    - Preserves capsule invariants per task:
      * ``phase_manual`` renders ``◌`` (tone ``manual``), never green ``✓``
      * ``task_finished`` freezes elapsed time
      * Success defaults to 30s auto-close (``PBI_CAPSULE_AUTOCLOSE=0`` stays resident)
    """

    def __init__(self, *, autoclose_seconds=None, env=None):
        self.tasks = {}          # key -> CapsuleModel
        self.task_order = []     # list[str]
        self.task_meta = {}      # key -> {"workspace": ..., "item": ..., "task_id": ...}
        self.active_task_key = None
        self.autoclose_seconds = (
            resolve_autoclose_seconds(env)
            if autoclose_seconds is None
            else max(0.0, float(autoclose_seconds))
        )
        self.autoclose_deadline = None
        self.dirty = True

    def _find_key(self, key_or_id):
        if not key_or_id:
            return None
        target = str(key_or_id)
        if target in self.tasks:
            return target
        for key in self.task_order:
            model = self.tasks[key]
            meta = self.task_meta.get(key) or {}
            if target in (model.item_id, model.task_id, meta.get("item"), meta.get("task_id")):
                return key
        return None

    def _ensure_task(self, key, *, item_id="", workspace="", task_id="", title=""):
        existing = key if key in self.tasks else None
        if existing is None and item_id:
            # Reuse an existing bare (workspace-less) task if workspace was learned later;
            # never merge distinct workspaces that happen to share an item_id.
            for cand_key in self.task_order:
                meta = self.task_meta.get(cand_key) or {}
                model = self.tasks[cand_key]
                if item_id not in (model.item_id, meta.get("item")):
                    continue
                cand_ws = str(meta.get("workspace") or "")
                if not cand_ws or (workspace and cand_ws == workspace) or not workspace:
                    existing = cand_key
                    break
        if existing is not None:
            meta = self.task_meta.setdefault(existing, {})
            if workspace and not meta.get("workspace"):
                meta["workspace"] = workspace
            if item_id and not meta.get("item"):
                meta["item"] = item_id
            if task_id and not meta.get("task_id"):
                meta["task_id"] = task_id
            model = self.tasks[existing]
            if item_id and not model.item_id:
                model.item_id = item_id
            if task_id and not model.task_id:
                model.task_id = task_id
            if title and not model.item_title:
                model.item_title = title
            return existing

        model = CapsuleModel()
        if item_id:
            model.item_id = item_id
        if task_id:
            model.task_id = task_id
        if title:
            model.item_title = title
        self.tasks[key] = model
        self.task_order.append(key)
        self.task_meta[key] = {
            "workspace": workspace,
            "item": item_id,
            "task_id": task_id,
        }
        if self.active_task_key is None:
            self.active_task_key = key
        return key

    def register_gateway_tasks(self, tasks_list, *, workspace=None):
        """Pre-register tasks discovered from ``GET /v1/tasks``."""
        ws_str = str(workspace) if workspace else ""
        keys = []
        for entry in tasks_list or ():
            if not isinstance(entry, dict):
                continue
            item_id = str(entry.get("item") or "").strip()
            task_id = str(entry.get("task_id") or "").strip()
            title = str(entry.get("title") or "").strip()
            if not item_id and not task_id:
                continue
            raw_key = f"{Path(ws_str).name}::{item_id}" if (ws_str and item_id) else (item_id or task_id)
            key = self._ensure_task(
                raw_key,
                item_id=item_id,
                workspace=ws_str,
                task_id=task_id,
                title=title,
            )
            keys.append(key)
        self.dirty = True
        return keys

    def select_task(self, key_or_id):
        """Switch the highlighted active task by key, item_id, or task_id."""
        resolved = self._find_key(key_or_id)
        if resolved is None:
            return False
        self.active_task_key = resolved
        self.dirty = True
        return True

    def active_model(self):
        if self.active_task_key and self.active_task_key in self.tasks:
            return self.tasks[self.active_task_key]
        if self.task_order:
            self.active_task_key = self.task_order[0]
            return self.tasks[self.active_task_key]
        return None

    def _update_autoclose(self, now_ts=None):
        if self.autoclose_seconds <= 0 or not self.task_order:
            self.autoclose_deadline = None
            return
        all_succeeded = all(
            self.tasks[k].finished
            and self.tasks[k].ok is True
            and not any(
                entry.get("state") == "fail"
                for entry in self.tasks[k].phases.values()
            )
            for k in self.task_order
        )
        if all_succeeded:
            if self.autoclose_deadline is None:
                ref = time.time() if now_ts is None else float(now_ts)
                self.autoclose_deadline = ref + self.autoclose_seconds
        else:
            self.autoclose_deadline = None

    def should_autoclose(self, now_ts=None):
        """Return True once the post-success auto-close countdown has elapsed."""
        if self.autoclose_seconds <= 0 or self.autoclose_deadline is None:
            return False
        ref = time.time() if now_ts is None else float(now_ts)
        return ref >= self.autoclose_deadline

    def autoclose_remaining(self, now_ts=None):
        """Return remaining seconds until auto-close, or None if not armed."""
        if self.autoclose_seconds <= 0 or self.autoclose_deadline is None:
            return None
        ref = time.time() if now_ts is None else float(now_ts)
        return max(0.0, self.autoclose_deadline - ref)

    def apply(self, event, *, task_key=None, now_ts=None):
        """Apply one raw, enveloped, or gateway event to its task model."""
        unwrapped = unwrap_event(event)
        if unwrapped is None:
            return None
        raw_key = task_key or _task_key_for_event(unwrapped, fallback_key=self.active_task_key)
        key = self._ensure_task(
            raw_key,
            item_id=str(unwrapped.get("item") or ""),
            workspace=str(unwrapped.get("workspace") or ""),
            task_id=str(unwrapped.get("task_id") or ""),
            title=str(unwrapped.get("title") or ""),
        )
        self.tasks[key].apply(unwrapped)
        self._update_autoclose(now_ts=now_ts)
        self.dirty = True
        return key

    def apply_many(self, events, *, now_ts=None):
        for ev in events or ():
            self.apply(ev, now_ts=now_ts)
        return self

    def follow(self, follower, *, timeout=5.0, stop_when_all_finished=True):
        """Drain a ``GatewayEventFollower`` into this multi-task model."""
        follower.start()
        deadline = time.monotonic() + float(timeout)
        count = 0
        try:
            while time.monotonic() < deadline:
                discovered = (
                    follower.snapshot_discovered_tasks()
                    if hasattr(follower, "snapshot_discovered_tasks")
                    else dict(getattr(follower, "discovered_tasks", {}) or {})
                )
                if discovered:
                    self.register_gateway_tasks(
                        list(discovered.values()),
                        workspace=follower.spec.get("workspace"),
                    )
                for ev in follower.drain():
                    self.apply(ev)
                    count += 1
                if follower.finished and follower.events.empty():
                    break
                if (
                    stop_when_all_finished
                    and self.task_order
                    and all(self.tasks[k].finished for k in self.task_order)
                    and follower.events.empty()
                ):
                    break
                time.sleep(0.02)
            for ev in follower.drain():
                self.apply(ev)
                count += 1
        finally:
            follower.stop()
        return count

    def _task_status_summary(self, model):
        has_manual = any(
            entry.get("state") == "manual" for entry in model.phases.values()
        )
        has_failed = any(
            entry.get("state") == "fail" for entry in model.phases.values()
        )
        has_running = any(
            entry.get("state") == "running" for entry in model.phases.values()
        )
        if (model.finished and model.ok is False) or has_failed:
            return "fail", "✗", "fail", has_manual
        # phase_manual MUST draw ◌ (manual tone) and NEVER green ✓
        if has_manual:
            return "manual", "◌", "manual", True
        if model.finished and model.ok is True:
            return "done", "✓", "done", False
        if has_running:
            return "running", "◐", "run", False
        return "pending", "○", "pending", False

    def task_list_items(self):
        """Return ordered multi-task list items for the same-screen switcher."""
        items = []
        for key in self.task_order:
            model = self.tasks[key]
            status, icon, tone, has_manual = self._task_status_summary(model)
            selected = key == self.active_task_key
            items.append({
                "key": key,
                "item_id": model.item_id,
                "task_id": model.task_id,
                "title": model.task_title(),
                "status": status,
                "icon": icon,
                "tone": tone,
                "selected": selected,
                "highlighted": selected,
                "finished": model.finished,
                "ok": model.ok,
                "has_manual": has_manual,
                "elapsed": model.elapsed(),
                "elapsed_text": model.elapsed_text(),
                "progress": model.progress(),
                "status_line": model.status_line(),
            })
        return items

    def rows(self, *, include_task_list=None):
        """Render cycle-free rows: multi-task switcher rows + active task detail rows."""
        show_list = (len(self.task_order) > 1) if include_task_list is None else bool(include_task_list)
        out = []
        if show_list:
            for item in self.task_list_items():
                out.append({
                    "kind": "task",
                    "id": "task:" + item["key"],
                    "task_key": item["key"],
                    "level": 0,
                    "glyph": "▶" if item["selected"] else "·",
                    "icon": item["icon"],
                    "label": item["title"],
                    "value": item["elapsed_text"],
                    "tone": item["tone"],
                    "selected": item["selected"],
                    "highlighted": item["highlighted"],
                    "expandable": False,
                    "expanded": False,
                })
        active = self.active_model()
        if active is not None:
            out.extend(active.rows())
        return out

    def handle_row_click(self, row_id):
        """Handle click on either a task switcher row (``task:<key>``) or an active phase/node row."""
        if not row_id:
            return False
        if row_id.startswith("task:"):
            return self.select_task(row_id[len("task:"):])
        active = self.active_model()
        if active is None:
            return False
        active.toggle_node(row_id)
        self.dirty = True
        return True


