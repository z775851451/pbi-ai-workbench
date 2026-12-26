from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

HUB_SERVER_NAME = os.environ.get("PBI_WORKBENCH_HUB_NAME") or "pbi-workbench-hub-v2"
HUB_STATE_DIR = Path(os.environ.get("PBI_WORKBENCH_STATE_DIR") or (Path.home() / ".pbi-workbench"))
HUB_STATE_FILE = HUB_STATE_DIR / "hub-state.json"
HUB_READY_TIMEOUT = 5.0

def _same_path(left: str, right: str) -> bool:
    if not left or not right:
        return not left and not right
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(str(Path(right).resolve()))

def _ready_matches(payload: dict) -> bool:
    """Only a UI acknowledgement for this request counts as readiness."""
    if not payload.get("ready_file") or not payload.get("ready_token"):
        return False
    ready = _read_json(Path(payload["ready_file"]))
    if not (
        isinstance(ready, dict)
        and ready.get("ok") is True
        and ready.get("token") == payload["ready_token"]
        and ready.get("protocol") == 2
    ):
        return False
    if payload.get("standby"):
        return ready.get("standby") is True
    return (
        ready.get("visible") is True
        and ready.get("item") == (payload.get("item") or "")
        and ready.get("spool") == (payload.get("spool") or "")
    )

from pbi_progress_model import (
    CORE_PHASE_ORDER,
    COMPLEXITY_LEVELS,
    COMPLEXITY_LABELS,
    COMPLEXITY_PHASE_ORDERS,
    OPTIONAL_PHASE_ORDER,
    PHASE_TITLES,
    PHASE_ALIASES,
    PHASE_ORDER,
    KIND_LABELS,
    normalize_phase,
    normalize_phases,
    get_effective_phase_order,
    normalize_checklist_items,
    derive_checklist,
    GatewayEventFollower,
    load_replay_events,
    resolve_autoclose_seconds,
    unwrap_event,
)

ACTION_LABELS = {"add": "新增", "modify": "修改", "remove": "删除"}

INK, BODY, SUB = "#0F172A", "#334155", "#64748B"
GREEN, RED = "#047857", "#DC2626"
FONT_UI = "'Microsoft YaHei UI','Segoe UI',sans-serif"
FONT_MONO = "'Cascadia Code',Consolas,monospace"

def _read_json(path: Path, default=None):
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    return default

def _write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp.write_text(payload, encoding="utf-8")
    for attempt in range(5):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            time.sleep(0.02)

def _parse_iso_ts(value: str) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None

def _fmt_elapsed(seconds: int) -> str:
    sec = max(0, int(seconds))
    return f"{sec // 60:02d}:{sec % 60:02d}"

def _format_dax_display(dax: str) -> str:
    text = (dax or "").strip()
    if not text or "\n" in text or len(text) <= 72:
        return text
    out = []
    indent = 0
    in_s = False
    in_d = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'" and not in_d:
            in_s = not in_s
            out.append(ch)
        elif ch == '"' and not in_s:
            in_d = not in_d
            out.append(ch)
        elif not in_s and not in_d:
            if ch == "(":
                indent += 1
                out.append("(\n" + "    " * indent)
                while i + 1 < n and text[i + 1] == " ":
                    i += 1
            elif ch == ")":
                indent = max(0, indent - 1)
                out.append("\n" + "    " * indent + ")")
            elif ch == ",":
                out.append(",\n" + "    " * indent)
                while i + 1 < n and text[i + 1] == " ":
                    i += 1
            else:
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)

def _create_brand_icon(size: int = 32) -> QIcon:
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#FDE68A"))
    grad.setColorAt(1.0, QColor("#F59E0B"))
    p.setBrush(grad)
    p.setPen(QPen(QColor(255, 255, 255, 220), 1))
    p.drawRoundedRect(1, 1, size - 2, size - 2, size * 0.28, size * 0.28)
    bars = [
        (0.22, 0.56, 0.14, 0.24, QColor(255, 255, 255, 210)),
        (0.43, 0.38, 0.14, 0.42, QColor(255, 255, 255, 235)),
        (0.64, 0.22, 0.14, 0.58, QColor(255, 255, 255, 255)),
    ]
    p.setPen(Qt.PenStyle.NoPen)
    for rx, ry, rw, rh, col in bars:
        p.setBrush(col)
        p.drawRoundedRect(
            QRectF(rx * size, ry * size, rw * size, rh * size),
            size * 0.05,
            size * 0.05,
        )
    p.end()
    return QIcon(pm)

class DaxZoomDialog(QDialog):
    """Wide code review dialog for long DAX or Before/After diff."""

    def __init__(self, title: str, desc: str, dax: str, old_dax: str = "", parent=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle(f"代码审查 · {title}")
        self.resize(780, 480)
        self.setStyleSheet(
            f"QDialog {{ background: #F8FAFC; color: {INK}; font-family: {FONT_UI}; }}"
            f"QTextEdit {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 12px; padding: 12px; "
            f"font-family: {FONT_MONO}; font-size: 12px; color: {BODY}; }}"
            f"QPushButton {{ background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 8px; "
            f"padding: 5px 14px; font-size: 12px; color: {BODY}; }}"
            f"QPushButton:hover {{ background: #F1F5F9; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        head = QLabel(title)
        head.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {INK};")
        layout.addWidget(head)

        if desc:
            dl = QLabel(desc)
            dl.setWordWrap(True)
            dl.setStyleSheet(f"font-size: 11px; color: {BODY};")
            layout.addWidget(dl)

        formatted_new = _format_dax_display(dax)
        if old_dax:
            row = QHBoxLayout()
            row.setSpacing(10)
            left_box = QVBoxLayout()
            lbl_old = QLabel("改前 (Before)")
            lbl_old.setStyleSheet(f"font-size: 10px; font-weight: 600; color: {RED};")
            ed_old = QTextEdit()
            ed_old.setReadOnly(True)
            ed_old.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            ed_old.setPlainText(_format_dax_display(old_dax))
            left_box.addWidget(lbl_old)
            left_box.addWidget(ed_old)

            right_box = QVBoxLayout()
            lbl_new = QLabel("改后 (After)")
            lbl_new.setStyleSheet(f"font-size: 10px; font-weight: 600; color: {GREEN};")
            ed_new = QTextEdit()
            ed_new.setReadOnly(True)
            ed_new.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            ed_new.setPlainText(formatted_new)
            right_box.addWidget(lbl_new)
            right_box.addWidget(ed_new)

            row.addLayout(left_box)
            row.addLayout(right_box)
            layout.addLayout(row)
        else:
            ed = QTextEdit()
            ed.setReadOnly(True)
            ed.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            ed.setPlainText(formatted_new)
            layout.addWidget(ed)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        copy_btn = QPushButton("复制 DAX")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(formatted_new))
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(copy_btn)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

class TaskSession:
    """In-memory state of one work-item task."""

    def __init__(self, task_key: str, item_id: str, workspace: str = "", spool: str = "", title: str = ""):
        self.key = task_key
        self.item_id = item_id or task_key
        self.workspace = workspace
        self.spool = spool
        self.pbip_name = "未指定项目"
        self.project_dir = ""
        self.title = title or self.item_id
        self.status = "running"
        self.task_mode = "real"
        self.complexity = "complex"
        self.complexity_explicit = False
        self.complexity_notice = ""
        self.simulation_seen = False
        self.pending_receipts = []
        self.started_at = None
        self.last_event_ts = None
        self.active_elapsed = 0.0
        self.active_since = None
        self.is_replay = False
        self.finished = False
        self.finished_ok = None
        self.elapsed = 0
        self.current_text = "准备中…"
        self.archived = False
        self.archived_at = ""
        self.hidden = False
        self.file_offset = 0
        self.visual_verified = False
        self.spec_status = ""
        self.plan_confirmation_requested = None
        self.custom_checklist = []
        self.focus_text = ""

        self.phases = {
            pid: {"id": pid, "name": PHASE_TITLES[pid], "status": "pending", "time": "", "detail": {}, "reason": ""}
            for pid in PHASE_ORDER
        }
        self.categories = {}
        self.steps_by_id = {}
        self.work_item_phases = {}
        self.pending_decisions = []
        self._refresh_workspace_meta()

    def restore_phases(self, raw_phases):
        normalized = normalize_phases(raw_phases)
        for alias in PHASE_ALIASES:
            self.phases.pop(alias, None)
        for pid, saved in normalized.items():
            if not isinstance(saved, dict):
                continue
            phase = self._ensure_phase(
                pid,
                title=str(saved.get("name") or ""),
                after=str(saved.get("after") or (saved.get("detail") or {}).get("after") or ""),
            )
            phase.update(saved)
            phase["id"] = pid
            phase["name"] = PHASE_TITLES.get(pid, saved.get("name") or phase.get("name") or pid)
            if "status" not in saved and "state" in saved:
                phase["status"] = {"fail": "failed"}.get(saved["state"], saved["state"])

    def apply_document(self, document):
        if isinstance(document, dict) and document.get("phases"):
            self.restore_phases(document.get("phases") or {})
        for event in load_replay_events(document):
            self.apply_event(event)

    def _ensure_phase(self, phase, *, title: str = "", after: str = ""):
        pid = normalize_phase(phase)
        clean_title = title.strip()
        entry = self.phases.setdefault(
            pid,
            {
                "id": pid,
                "name": (clean_title if clean_title and pid not in PHASE_TITLES else PHASE_TITLES.get(pid, pid)),
                "status": "pending",
                "time": "",
                "detail": {},
                "reason": "",
            },
        )
        if clean_title and pid not in PHASE_TITLES:
            entry["name"] = clean_title
        if after and str(after).strip():
            entry["after"] = normalize_phase(str(after).strip())
        return entry

    def _apply_complexity(self, complexity: str, *, explicit: bool = True):
        if complexity not in COMPLEXITY_LEVELS:
            return
        self.complexity = complexity
        if explicit:
            self.complexity_explicit = True
        for pid in COMPLEXITY_PHASE_ORDERS.get(complexity, CORE_PHASE_ORDER):
            self._ensure_phase(pid)
        if complexity in ("light", "targeted"):
            plan_ph = self.phases.get("plan")
            if (
                plan_ph
                and plan_ph.get("status") == "pending"
                and not (plan_ph.get("detail") or {})
                and not self.plan_confirmation_requested
                and not self.pending_decisions
            ):
                self.phases.pop("plan", None)
        if complexity == "light":
            mod_ph = self.phases.get("model")
            if mod_ph and mod_ph.get("status") == "pending" and not (mod_ph.get("detail") or {}) and not self.steps_by_id:
                self.phases.pop("model", None)

    def _refresh_workspace_meta(self):
        if not self.workspace:
            return
        ws_path = Path(self.workspace).resolve()
        ws_cfg = _read_json(ws_path / "workspace.json", {})
        self.pbip_name = ws_cfg.get("pbip") or ws_path.name
        raw_proj = ws_cfg.get("project")
        if raw_proj:
            p = Path(raw_proj)
            if not p.is_absolute():
                p = (ws_path / p).resolve()
            self.project_dir = str(p)
        else:
            self.project_dir = str(ws_path)

        if self.item_id:
            item_dir = ws_path / "work-items" / self.item_id
            meta = _read_json(item_dir / "item.json", {})
            if meta.get("title"):
                self.title = meta["title"]
            meta_cx = meta.get("complexity")
            if not self.complexity_explicit and meta_cx in COMPLEXITY_LEVELS and meta_cx != self.complexity:
                self._apply_complexity(meta_cx, explicit=False)
            dec = _read_json(item_dir / "decisions.json", {})
            self.pending_decisions = dec.get("pending") or []
            spec = _read_json(item_dir / "spec.json", {})
            if isinstance(spec, dict):
                self.visual_verified = bool(spec.get("visual_verified", False))
                self.spec_status = str(spec.get("status") or "")

    @property
    def is_simulation(self) -> bool:
        return self.task_mode == "simulation" or self.simulation_seen

    
    def has_failed_phase(self) -> bool:
        return any(ph.get("status") == "failed" for ph in self.phases.values())

    def is_awaiting_plan_confirmation(self) -> bool:
        """True only when a valid plan is genuinely waiting for user confirmation."""
        if self.status in ("failed", "paused", "cancelled", "done", "simulated"):
            return False
        if self.has_failed_phase():
            return False
        plan_ph = self.phases.get("plan") or {}
        if plan_ph.get("status") == "done":
            return False
        if any(
            (self.phases.get(pid) or {}).get("status", "pending") != "pending"
            for pid in ("model", "report", "check", "visual")
        ):
            return False
        if any(st.get("status", "pending") != "pending" for st in self.steps_by_id.values()):
            return False
        if self.plan_confirmation_requested is False and not self.pending_decisions:
            return False
        has_plan_content = (
            bool(self.steps_by_id)
            or bool(self.pending_decisions)
            or bool((plan_ph.get("detail") or {}).get("summary_lines"))
        )
        return has_plan_content and (
            self.plan_confirmation_requested is True
            or bool(self.pending_decisions)
            or self.spec_status == "draft"
        )

    def is_timer_running(self) -> bool:
        """True only while actively working (not paused/failed/finished/awaiting confirmation)."""
        if self.finished or self.status != "running":
            return False
        if self.has_failed_phase():
            return False
        if self.is_awaiting_plan_confirmation():
            return False
        if any((ph.get("status") in ("manual", "review")) for ph in self.phases.values()):
            return False
        return True

    def is_actively_running(self) -> bool:
        """True only when a stage or step is actively running (not idle/awaiting/paused/finished)."""
        if self.status != "running":
            return False
        if self.has_failed_phase() or self.is_awaiting_plan_confirmation():
            return False
        if any((ph.get("status") == "running") for ph in self.phases.values()):
            return True
        if any((st.get("status") == "running") for st in self.steps_by_id.values()):
            return True
        return False

    def _settle_active_until(self, moment: float):
        if self.active_since is not None and moment >= self.active_since:
            self.active_elapsed += moment - self.active_since
            self.active_since = moment

    def _sync_timer(self, moment: float | None = None):
        ts = (
            moment
            if moment is not None
            else (
                self.last_event_ts
                if self.is_replay and self.last_event_ts is not None
                else time.time()
            )
        )
        if self.is_timer_running():
            if self.active_since is None:
                self.active_since = ts
        else:
            if self.active_since is not None:
                if ts >= self.active_since:
                    self.active_elapsed += ts - self.active_since
                self.active_since = None
        self.elapsed = self.current_elapsed(now_ts=ts)

    def current_elapsed(self, now_ts: float | None = None) -> int:
        if self.active_since is not None and self.is_timer_running():
            if self.is_replay:
                ref = self.last_event_ts if self.last_event_ts is not None else self.active_since
            else:
                ref = now_ts if now_ts is not None else time.time()
            return max(0, int(self.active_elapsed + max(0.0, ref - self.active_since)))
        return max(0, int(self.active_elapsed))

    def build_checklist(self) -> dict:
        info = derive_checklist(
            self.phases,
            self.categories,
            self.steps_by_id,
            custom_checklist=self.custom_checklist,
            awaiting_plan_confirmation=self.is_awaiting_plan_confirmation(),
            visual_verified=self.visual_verified,
        )
        info["focus_text"] = self.focus_text or self.current_text
        return info

    def compute_progress(self) -> tuple[float, float, int, str]:
        """Return (horizontal_progress, water_level, fish_count, theme).

        Aligns horizontal progress directly with the physical phase slot on the
        track so the water front always matches the actual current stage.
        黄色：暂停 / 报错 / 方案待确认 / 待视觉签收；其他全部为蓝色。
        """
        order = get_effective_phase_order(self.phases, complexity=self.complexity)
        n = max(1, len(order))
        awaiting_plan = self.is_awaiting_plan_confirmation()
        has_failed = self.has_failed_phase()
        needs_attention = (
            awaiting_plan
            or has_failed
            or (self.status in ("failed", "paused", "review"))
            or any(
                (self.phases.get(pid) or {}).get("status") in ("manual", "review", "failed")
                for pid in order
            )
        )

        if self.status == "done" and not has_failed:
            prog = 1.0
        else:
            failed_indices = [
                idx for idx, pid in enumerate(order)
                if (self.phases.get(pid) or {}).get("status") == "failed"
            ]
            if failed_indices:
                idx = failed_indices[0]
                prog = (idx + 0.45) / n
            else:
                active_indices = [
                    idx for idx, pid in enumerate(order)
                    if (self.phases.get(pid) or {}).get("status", "pending") != "pending"
                ]
                if not active_indices:
                    if awaiting_plan and "plan" in order:
                        prog = (order.index("plan") + 0.50) / n
                    else:
                        prog = min(0.10, 0.35 / n)
                else:
                    idx = active_indices[-1]
                    pid = order[idx]
                    st = (self.phases.get(pid) or {}).get("status", "pending")
                    if st == "done":
                        if awaiting_plan and "plan" in order and order.index("plan") > idx:
                            prog = (order.index("plan") + 0.55) / n
                        else:
                            prog = (idx + 1.0) / n
                    elif st == "running":
                        if pid == "model" and self.steps_by_id:
                            done_steps = sum(
                                1 for step in self.steps_by_id.values()
                                if step["status"] == "done"
                            )
                            frac = 0.18 + 0.77 * (done_steps / len(self.steps_by_id))
                            prog = (idx + frac) / n
                        else:
                            prog = (idx + 0.55) / n
                    elif st in ("manual", "review"):
                        prog = (idx + 0.75) / n
                    else:
                        prog = (idx + 0.50) / n

        prog = max(0.06, min(1.0, prog))
        level = 0.30 + 0.50 * prog
        if prog < 0.26:
            fish = 0
        elif prog < 0.45:
            fish = 1
        elif prog < 0.62:
            fish = 2
        elif prog < 0.80:
            fish = 3
        elif prog < 0.94:
            fish = 4
        else:
            fish = 5
        fish_cap = {"complex": 5, "targeted": 2, "light": 1}.get(self.complexity, 5)
        fish = min(fish, fish_cap)

        theme = "amber" if needs_attention else "blue"
        return prog, level, fish, theme


    def poll_events(self) -> bool:
        if not self.spool:
            return False
        try:
            with Path(self.spool).open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                if fh.tell() < self.file_offset:
                    self.file_offset = 0
                    self.pending_receipts.clear()
                fh.seek(self.file_offset)
                chunk = fh.read()
        except OSError:
            return False
        complete_end = chunk.rfind(b"\n") + 1
        if not complete_end:
            return False

        changed = False
        for line in chunk[:complete_end].split(b"\n")[:-1]:
            record = line + b"\n"
            record_end = self.file_offset + len(record)
            try:
                ev = json.loads(record.decode("utf-8"))
            except (ValueError, UnicodeError):
                self.file_offset = record_end
                continue
            if isinstance(ev, dict):
                self.apply_event(ev)
                changed = True
                if ev.get("receipt_file") and ev.get("receipt_token"):
                    self.pending_receipts.append(
                        {
                            "file": str(ev["receipt_file"]),
                            "token": ev["receipt_token"],
                            "consumed_offset": record_end,
                            "item": self.item_id,
                            "spool": self.spool,
                        }
                    )
            self.file_offset = record_end
        return changed

    def _write_consumption_receipt(self, *, visible: bool) -> bool:
        written = False
        remaining = []
        for ack in self.pending_receipts:
            try:
                _write_json(
                    Path(ack["file"]),
                    {
                        "ok": True,
                        "token": ack["token"],
                        "protocol": 2,
                        "visible": bool(visible),
                        "item": ack["item"],
                        "spool": ack["spool"],
                        "consumed_offset": ack["consumed_offset"],
                        "updated_at": datetime.now().astimezone().isoformat(),
                        "task_mode": self.task_mode,
                        "status": self.status,
                        "current_text": self.current_text,
                    },
                )
                written = True
                if not visible:
                    remaining.append(ack)
            except OSError:
                remaining.append(ack)
        self.pending_receipts = remaining
        return written

    def apply_event(self, ev: dict, *, _nested: bool = False):
        ev = unwrap_event(ev)
        if ev is None:
            return
        ts = _parse_iso_ts(ev.get("time"))
        if ts is not None:
            if self.started_at is None:
                self.started_at = ts
            self.last_event_ts = ts
            ev_ts = ts
        elif _nested or self.is_replay:
            ev_ts = self.last_event_ts if self.last_event_ts is not None else time.time()
        else:
            ev_ts = time.time()

        if not _nested and self.active_since is not None and self.is_timer_running():
            self._settle_active_until(ev_ts)

        if ev.get("item") and self.item_id in ("replay", "TASK", "agent-task"):
            self.item_id = str(ev["item"])
        if not self.workspace and ev.get("workspace"):
            self.workspace = str(ev["workspace"])
        if self.workspace and (self.pbip_name == "未指定项目" or not self.project_dir):
            self._refresh_workspace_meta()

        kind = ev.get("event")
        detail = ev.get("detail") or {}
        if ev.get("simulation") is True or detail.get("simulation") is True:
            self.simulation_seen = True
        if kind in ("task_started", "task_mode_changed"):
            mode = ev.get("task_mode")
            if mode in ("real", "simulation", "repair"):
                self.task_mode = mode
                if mode == "simulation":
                    self.simulation_seen = True
        phase = normalize_phase(ev.get("phase"))
        phase_title = ev.get("title") or (detail.get("phase_title") if isinstance(detail, dict) else "") or ""
        phase_after = ev.get("after") or (detail.get("after") if isinstance(detail, dict) else "") or ""
        if kind in {"phase_planned", "phase_started", "phase_progress", "phase_done", "phase_failed", "phase_manual"} and phase:
            self._ensure_phase(phase, title=str(phase_title), after=str(phase_after))
        if kind == "goal_planned":
            previous_steps = self.steps_by_id
            self.categories = {}
            self.steps_by_id = {}
            self.work_item_phases = {}
            for work_item in (ev.get("goal") or {}).get("work_items") or []:
                self.apply_event({"event": "work_item_planned", "work_item": work_item}, _nested=True)
            for sid, step in self.steps_by_id.items():
                previous = previous_steps.get(sid)
                if previous:
                    step["status"] = previous.get("status", "pending")
                    step["detail"] = previous.get("detail", {})
                    step["reason"] = previous.get("reason", "")
                    if "simulation" in previous:
                        step["simulation"] = previous["simulation"]
            self._refresh_workspace_meta()
        elif kind == "work_item_planned":
            work_item = ev.get("work_item") or {}
            wid = work_item.get("id")
            wphase = normalize_phase(work_item.get("phase") or phase or "model")
            self.work_item_phases[wid] = wphase
            self._ensure_phase(wphase)
            for category in work_item.get("categories") or []:
                cat_payload = {**category, "work_item_id": wid}
                cat_payload.setdefault("phase", wphase)
                self.apply_event({"event": "category_planned", "category": cat_payload}, _nested=True)
                for step in category.get("steps") or []:
                    step_payload = {
                        **step,
                        "work_item_id": wid,
                        "category_id": category.get("id") or category.get("folder") or category.get("name"),
                    }
                    step_payload.setdefault("phase", category.get("phase") or wphase)
                    self.apply_event({"event": "step_planned", "step": step_payload}, _nested=True)
            for step in work_item.get("steps") or []:
                step_payload = {**step, "work_item_id": wid}
                step_payload.setdefault("phase", wphase)
                self.apply_event({"event": "step_planned", "step": step_payload}, _nested=True)
        elif kind == "task_started":
            if ts is not None:
                self.started_at = ts
            elif self.started_at is None:
                self.started_at = time.time()
            if ev.get("title"):
                self.title = ev["title"]
            if ev.get("complexity") in COMPLEXITY_LEVELS:
                self._apply_complexity(ev["complexity"], explicit=True)
            self.finished = False
            self.finished_ok = None
            self.status = "running"
            self.current_text = "任务已启动"
        elif kind == "task_ready":
            if ev.get("message"):
                self.current_text = str(ev["message"])
        elif kind == "checklist_updated":
            self.custom_checklist = normalize_checklist_items(ev.get("steps") or [], max_items=6)
            if ev.get("focus"):
                self.focus_text = str(ev["focus"])
                self.current_text = self.focus_text
        elif kind == "focus_updated":
            if ev.get("focus") is not None:
                self.focus_text = str(ev["focus"])
                if self.focus_text:
                    self.current_text = self.focus_text
        elif kind == "task_resumed":
            self.finished = False
            self.finished_ok = None
            self.status = "running"
            self.current_text = "任务已恢复"
        elif kind == "task_mode_changed":
            pass
        elif kind == "task_complexity_changed":
            new_cx = ev.get("complexity")
            if new_cx in COMPLEXITY_LEVELS:
                self._apply_complexity(new_cx, explicit=True)
                reasons = [str(r) for r in (ev.get("reasons") or []) if r]
                lbl = COMPLEXITY_LABELS.get(new_cx, new_cx)
                self.complexity_notice = (
                    f"检测到{'、'.join(reasons[:2])}，已自动升档为{lbl}"
                    if reasons else f"已自动调整为{lbl}"
                )
        elif kind in ("task_paused", "task_stopped"):
            self.status = "paused" if kind == "task_paused" else "cancelled"
            self.current_text = "任务已暂停" if kind == "task_paused" else "任务已停止"
            if ev.get("reason"):
                self.current_text += f"：{ev['reason']}"
        elif kind == "phase_planned" and phase:
            ph_obj = self._ensure_phase(phase)
            if detail:
                ph_obj["detail"] = {**(ph_obj.get("detail") or {}), **detail}
            if phase == "plan":
                if "awaiting_confirmation" in detail:
                    self.plan_confirmation_requested = bool(detail["awaiting_confirmation"])
                self._refresh_workspace_meta()
        elif kind == "phase_started":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "running"
                self.phases[ph]["reason"] = ""
                self.phases[ph]["time"] = "进行中"
                if detail:
                    self.phases[ph]["detail"] = {**(self.phases[ph].get("detail") or {}), **detail}
                self.current_text = f"{self.phases[ph].get('name') or PHASE_TITLES.get(ph, ph)}中…"
                if ph in ("model", "report", "check", "visual"):
                    self.plan_confirmation_requested = False
                    if self.phases.get("plan", {}).get("status") == "pending":
                        self.phases["plan"]["status"] = "done"
                        self.phases["plan"]["time"] = "已确认"
                if self.status == "failed" and not self.has_failed_phase():
                    self.status = "running"
                self._refresh_workspace_meta()
        elif kind == "phase_progress" and phase:
            self.phases[phase]["status"] = "running"
            self.phases[phase]["reason"] = ""
            self.phases[phase]["detail"].update(detail)
            if self.status == "failed" and not self.has_failed_phase():
                self.status = "running"
            if ev.get("message"):
                self.current_text = str(ev["message"])
        elif kind == "phase_done":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "done"
                self.phases[ph]["reason"] = ""
                sec = ev.get("elapsed_seconds")
                self.phases[ph]["time"] = f"{sec:.1f}s" if isinstance(sec, (int, float)) else "已完成"
                merged_detail = dict(detail)
                if ev.get("reason") and not merged_detail.get("summary_lines"):
                    merged_detail["summary_lines"] = [str(ev["reason"])]
                self.phases[ph]["detail"] = merged_detail
                self.current_text = f"{self.phases[ph].get('name') or PHASE_TITLES.get(ph, ph)}已完成"
                if ph == "plan":
                    self.plan_confirmation_requested = False
                if self.status == "failed" and not self.has_failed_phase():
                    self.status = "running"
                self._refresh_workspace_meta()
        elif kind == "phase_failed":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "failed"
                self.phases[ph]["reason"] = ev.get("reason") or "执行失败"
                self.phases[ph]["detail"] = ev.get("detail") or {}
                self.phases[ph]["time"] = "失败"
                self.status = "failed"
                self.current_text = self.phases[ph]["reason"]
                self._refresh_workspace_meta()
        elif kind == "phase_manual":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "manual"
                self.phases[ph]["reason"] = ev.get("reason") or "待确认"
                self.phases[ph]["detail"] = ev.get("detail") or {}
                self.phases[ph]["time"] = "待签收"
                self.current_text = "待视觉确认"
        elif kind == "category_planned":
            cat = ev.get("category") or {}
            cid = str(cat.get("id") or cat.get("folder") or cat.get("name") or "default")
            cname = str(cat.get("folder") or cat.get("name") or cid)
            cphase = normalize_phase(cat.get("phase") or self.work_item_phases.get(cat.get("work_item_id")) or "model")
            exec_phase = normalize_phase(cat.get("execution_phase") or ("model" if cphase == "plan" else cphase))
            self._ensure_phase(cphase)
            if cid not in self.categories:
                self.categories[cid] = {
                    "id": cid, "name": cname, "steps": [],
                    "phase": cphase, "execution_phase": exec_phase,
                }
            else:
                self.categories[cid]["name"] = cname
                self.categories[cid]["phase"] = cphase
                self.categories[cid]["execution_phase"] = exec_phase
        elif kind == "step_planned":
            st = ev.get("step") or {}
            sid = str(st.get("id") or st.get("name") or st.get("target") or "")
            cid = str(st.get("category_id") or st.get("folder") or "default")
            sphase = normalize_phase(st.get("phase") or self.work_item_phases.get(st.get("work_item_id")) or "model")
            exec_phase = normalize_phase(
                st.get("execution_phase")
                or ("model" if sphase == "plan" else sphase)
            )
            self._ensure_phase(sphase)
            if cid not in self.categories:
                self.categories[cid] = {
                    "id": cid, "name": str(st.get("folder") or cid), "steps": [],
                    "phase": sphase, "execution_phase": exec_phase,
                }
            elif not self.categories[cid].get("execution_phase"):
                self.categories[cid]["execution_phase"] = exec_phase
            if sid:
                previous = self.steps_by_id.get(sid)
                entry = {
                    "id": sid,
                    "name": st.get("target") or st.get("name") or sid,
                    "action": st.get("action") or "add",
                    "kind": st.get("kind") or "measure",
                    "description": st.get("description") or "",
                    "dax": st.get("dax") or "",
                    "old_dax": st.get("old_dax") or st.get("oldDax") or "",
                    "amended": bool(st.get("amended", False)),
                    "execution_phase": exec_phase,
                    "status": previous.get("status", "pending") if previous else "pending",
                    "detail": previous.get("detail", {}) if previous else {},
                    "reason": previous.get("reason", "") if previous else "",
                }
                if previous and "simulation" in previous:
                    entry["simulation"] = previous["simulation"]
                self.steps_by_id[sid] = entry
                for category in self.categories.values():
                    category["steps"] = [step for step in category["steps"] if step["id"] != sid]
                self.categories[cid]["steps"].append(entry)
        elif kind in ("step_started", "step_done", "step_failed", "step_manual"):
            sid = str(ev.get("step_id") or "")
            entry = self.steps_by_id.get(sid)
            self.plan_confirmation_requested = False
            if self.phases.get("plan", {}).get("status") == "pending":
                self.phases["plan"]["status"] = "done"
                self.phases["plan"]["time"] = "已确认"
            if entry:
                mapping = {
                    "step_started": "running",
                    "step_done": "done",
                    "step_failed": "failed",
                    "step_manual": "manual",
                }
                entry["status"] = mapping[kind]
                entry["detail"] = detail
                entry["simulation"] = self.is_simulation
                state_text = {"running": "执行中", "done": "已完成", "failed": "失败", "manual": "待确认"}[entry["status"]]
                self.current_text = f"{entry['name']} {state_text}"
                if ev.get("reason"):
                    entry["reason"] = str(ev["reason"])
                elif kind in ("step_started", "step_done"):
                    entry["reason"] = ""
                exec_phase = normalize_phase(
                    ev.get("phase") or entry.get("execution_phase") or "model"
                )
                if exec_phase:
                    ph_obj = self._ensure_phase(exec_phase)
                    if ph_obj["status"] == "pending":
                        ph_obj["status"] = "running"
                        ph_obj["time"] = "进行中"
                if kind in ("step_started", "step_done") and self.status == "failed" and not self.has_failed_phase():
                    self.status = "running"
            self._refresh_workspace_meta()
        elif kind == "evidence_collected":
            self.evidence = ev.get("evidence")
        elif kind == "gate_passed":
            self.gate = ev.get("gate")
        elif kind == "gate_failed":
            self.gate = ev.get("gate")
            self.current_text = str(ev.get("reason") or "证据门禁校验未通过")
        elif kind == "task_finished":
            self.plan_confirmation_requested = False
            self._refresh_workspace_meta()
            ok = bool(ev.get("ok", True))
            self.finished = True
            self.finished_ok = ok
            check_missing = (
                ev.get("check_executed") is False
                and (self.phases.get("check") or {}).get("status", "pending") == "pending"
            )
            if self.is_simulation:
                self.status = "simulated"
                self.current_text = "任务已结束，未签收"
            elif self.phases.get("visual", {}).get("status") == "manual" and not self.visual_verified:
                self.status = "running"
                self.current_text = "待视觉签收"
            elif ok and any(step["status"] != "done" for step in self.steps_by_id.values()):
                self.status = "review"
                self.current_text = "任务已结束，仍有步骤未完成"
            elif ok and check_missing:
                self.status = "review"
                self.current_text = "任务已结束，缺少 check 核验证据"
            elif ok:
                self.status = "done"
                self.current_text = "全部步骤已完成"
            else:
                self.status = "failed"
                self.current_text = str(ev.get("reason") or "任务执行失败")

        if not _nested:
            self._sync_timer(ev_ts)

    def mark_visual_signed_off(self):
        if self.is_simulation:
            return False
        self.visual_verified = True
        if "visual" in self.phases:
            self.phases["visual"]["status"] = "done"
            self.phases["visual"]["time"] = "已签收"
        self.status = "done"
        self.current_text = "已签收交付"
        self._sync_timer(time.time())
        if self.workspace and self.item_id:
            spec_path = Path(self.workspace) / "work-items" / self.item_id / "spec.json"
            spec = _read_json(spec_path, {})
            if isinstance(spec, dict):
                spec["visual_verified"] = True
                if spec.get("status") in ("in_progress", "confirmed", "draft"):
                    spec["status"] = "delivered"
                _write_json(spec_path, spec)
        return True

# ================= 1:1 液态玻璃 HTML 前端模板（含浅色/深色双主题） =================
HUB_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<style>
  :root {
    --ink: #0F172A;
    --body: #334155;
    --sub: #64748B;
    --faint: #94A3B8;

    --card-bg: linear-gradient(160deg, rgba(255, 255, 255, 0.74) 0%, rgba(255, 255, 255, 0.44) 100%);
    --rim: rgba(255, 255, 255, 0.90);
    --rim-soft: rgba(255, 255, 255, 0.62);

    --shadow-shell:
      inset 0 1.5px 1px rgba(255, 255, 255, 0.95),
      inset 0 -1px 2px rgba(15, 23, 42, 0.06);
    --shadow-card:
      0 5px 16px rgba(15, 23, 42, 0.08),
      inset 0 1px 1px rgba(255, 255, 255, 0.92),
      inset 0 -1px 2px rgba(15, 23, 42, 0.035);
  }

  * { box-sizing: border-box; margin: 0; padding: 0; user-select: none; }
  html, body {
    width: 100%; height: 100%;
    background: transparent;
    overflow: hidden;
    font-family: -apple-system, 'SF Pro Display', 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
    color: var(--ink);
    -webkit-font-smoothing: antialiased;
  }
  .mono { font-family: 'Cascadia Code', Consolas, monospace; font-variant-numeric: tabular-nums; }

  /* 留出柔和投影边距 */
  .stage {
    width: 100%; height: 100%;
    padding: 10px 14px 18px 14px;
    display: flex; flex-direction: column;
  }
  body.edge-docked .stage {
    padding: 6px 8px 8px 8px;
    align-items: center;
  }

  .shell {
    width: 100%; height: 100%;
    background:
      radial-gradient(ellipse at 12% 8%, rgba(147, 197, 253, 0.01) 0%, transparent 52%),
      radial-gradient(ellipse at 86% 22%, rgba(253, 230, 138, 0.01) 0%, transparent 50%),
      radial-gradient(ellipse at 62% 100%, rgba(196, 181, 253, 0.01) 0%, transparent 56%),
      linear-gradient(135deg, rgba(250, 250, 250, 0.98) 0%, rgba(255, 253, 249, 0.95) 52%, rgba(251, 250, 253, 0.98) 100%);
    border: 1px solid var(--rim);
    box-shadow: var(--shadow-shell);
    border-radius: 24px;
    display: flex; flex-direction: column;
    overflow: hidden;
    position: relative;
  }
  .shell.collapsed-idle { border-radius: 999px; }
  .shell.collapsed-hud { border-radius: 22px; }
  .shell.capsule-unfold { animation: capsuleUnfold 0.22s cubic-bezier(0.16, 1, 0.3, 1); }
  .shell.edge-docked {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    border-radius: 0;
    overflow: visible;
    align-items: center;
    justify-content: center;
  }

  @keyframes capsuleUnfold {
    0% { opacity: 0.72; transform: scale(0.92); }
    100% { opacity: 1; transform: scale(1); }
  }
  @keyframes edgePopIn {
    0% { opacity: 0.65; transform: scale(0.86); }
    100% { opacity: 1; transform: scale(1); }
  }

  svg.ico {
    width: 13px; height: 13px;
    stroke: currentColor; fill: none;
    stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round;
    flex-shrink: 0;
  }

  .pbi-orb {
    width: 21px; height: 21px; border-radius: 7px;
    background: linear-gradient(145deg, #FDE68A, #F59E0B);
    box-shadow: inset 0 1px 1px rgba(255,255,255,0.88), 0 2px 5px rgba(217,119,6,0.28);
    display: flex; align-items: flex-end; justify-content: center; gap: 2px; padding: 4px;
    flex-shrink: 0;
  }
  .pbi-orb i { display: block; width: 2.3px; background: #FFF; border-radius: 1px; }
  .pbi-orb i:nth-child(1) { height: 5px; opacity: 0.8; }
  .pbi-orb i:nth-child(2) { height: 8px; opacity: 0.9; }
  .pbi-orb i:nth-child(3) { height: 11px; }

  /* 液态玻璃分段按钮 */
  .glass-seg {
    display: inline-flex; align-items: center; padding: 3px; border-radius: 999px;
    background: rgba(15, 23, 42, 0.055);
    box-shadow: inset 0 1px 2px rgba(15, 23, 42, 0.07), 0 1px 0 rgba(255, 255, 255, 0.65);
    gap: 2px;
  }
  .glass-seg-btn {
    border: none; background: transparent; padding: 4px 12px; border-radius: 999px;
    font-size: 11px; font-weight: 500; color: var(--sub); cursor: pointer;
    transition: all 0.2s cubic-bezier(0.16, 1, 0.3, 1);
  }
  .glass-seg-btn.active {
    background: linear-gradient(180deg, rgba(255, 255, 255, 0.98) 0%, rgba(255, 255, 255, 0.84) 100%);
    color: var(--ink); font-weight: 600;
    box-shadow: 0 2px 6px rgba(15, 23, 42, 0.08), inset 0 1px 0 #FFFFFF;
  }

  .glass-btn {
    border: 1px solid var(--rim);
    background: rgba(255, 255, 255, 0.65);
    box-shadow: 0 2px 6px rgba(15,23,42,0.05), inset 0 1px 0 rgba(255,255,255,0.92);
    border-radius: 999px; padding: 4px 10px;
    font-size: 11px; font-weight: 600; color: var(--body);
    cursor: pointer; display: inline-flex; align-items: center; gap: 4px;
    transition: all 0.16s; white-space: nowrap;
  }
  .glass-btn:hover { background: #FFFFFF; color: var(--ink); transform: translateY(-0.5px); }

  .ico-btn {
    width: 26px; height: 26px; border-radius: 50%; border: none;
    background: rgba(255, 255, 255, 0.38); color: var(--sub); cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center;
    transition: all 0.15s; flex-shrink: 0;
  }
  .ico-btn:hover { background: rgba(255, 255, 255, 0.88); color: var(--ink); }
  .ico-btn.danger:hover { background: #FEE2E2; color: #DC2626; }

  .theme-toggle {
    width: 26px; height: 26px; border-radius: 50%;
    border: 1px solid var(--rim);
    background: rgba(255, 255, 255, 0.65);
    box-shadow: 0 2px 6px rgba(15,23,42,0.05), inset 0 1px 0 rgba(255,255,255,0.92);
    color: var(--ink); cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center;
    transition: transform 0.25s cubic-bezier(0.16, 1, 0.3, 1); flex-shrink: 0;
  }
  .theme-toggle:hover { transform: rotate(18deg) scale(1.06); background: #FFFFFF; }

  .hub-tooltip {
    position: fixed;
    z-index: 1000;
    display: none;
    max-width: min(320px, calc(100vw - 24px));
    padding: 7px 10px;
    border: 1px solid rgba(255, 255, 255, 0.92);
    border-radius: 10px;
    background: linear-gradient(145deg, rgba(255, 255, 255, 0.97), rgba(241, 246, 255, 0.94));
    box-shadow: 0 6px 18px rgba(15, 23, 42, 0.16), inset 0 1px 0 #FFFFFF;
    color: var(--body);
    font-size: 11px;
    font-weight: 500;
    line-height: 1.45;
    white-space: normal;
    overflow-wrap: anywhere;
    pointer-events: none;
  }
  .hub-tooltip.visible { display: block; }

  .g-chip {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 2px 8px; border-radius: 999px;
    font-size: 10px; font-weight: 600;
    background: rgba(255, 255, 255, 0.62); border: 1px solid rgba(255, 255, 255, 0.8);
    color: var(--body); white-space: nowrap;
  }
  .g-chip.amber { background: rgba(254, 243, 199, 0.78); border-color: rgba(253, 230, 138, 0.95); color: #B45309; }
  .g-chip.blue  { background: rgba(219, 234, 254, 0.78); border-color: rgba(191, 219, 254, 0.95); color: #1D4ED8; }
  .g-chip.cyan  { background: rgba(14, 165, 233, 0.12); border-color: rgba(14, 165, 233, 0.28); color: #0369A1; }
  .g-chip.green { background: #D1FAE5; border-color: #A7F3D0; color: #047857; }
  .g-chip.red   { background: #FEE2E2; border-color: #FECACA; color: #DC2626; }
  .g-chip.purple{ background: #EDE9FE; border-color: #DDD6FE; color: #6D28D9; }
  .cx-dot { flex-shrink: 0; }

  /* Fluent 双色无框语义图标（复杂度 / 模式 / 状态 / 汇总） */
  .sys-ico {
    --c: #64748B;
    display: inline-flex; align-items: center; justify-content: center; gap: 3px;
    height: 20px; min-width: 20px;
    border-radius: 6px;
    color: var(--c);
    font-size: 11px; font-weight: 700;
    cursor: default; flex-shrink: 0;
    transition: background 0.14s ease, transform 0.14s ease;
  }
  .sys-ico.has-num {
    background: rgba(100, 116, 139, 0.11);
    border-radius: 999px;
    padding: 0 6px;
  }
  .sys-ico:hover { background: rgba(15, 23, 42, 0.06); transform: translateY(-0.5px); }
  .sys-ico svg {
    width: 15px; height: 15px;
    stroke: currentColor; fill: none;
    stroke-width: 1.65; stroke-linecap: round; stroke-linejoin: round;
    display: block;
  }
  .sys-ico .duo-fill { fill: currentColor; fill-opacity: 0.18; stroke: none; }
  .sys-ico.sm { height: 18px; min-width: 18px; }
  .sys-ico.sm svg { width: 14px; height: 14px; }
  .sys-ico.purple { --c: #7C3AED; }
  .sys-ico.cyan   { --c: #0284C7; }
  .sys-ico.slate  { --c: #64748B; }
  .sys-ico.green  { --c: #059669; }
  .sys-ico.amber  { --c: #D97706; }
  .sys-ico.blue   { --c: #2563EB; }
  .sys-ico.red    { --c: #DC2626; }
  .sys-ico.has-num.amber { background: rgba(245, 158, 11, 0.15); }
  .sys-ico.has-num.red   { background: rgba(239, 68, 68, 0.14); }
  .sys-ico.has-num.green { background: rgba(16, 185, 129, 0.14); }

  /* Power BI Desktop 风格模型对象复合图标（主图标置顶 + 右上角紧凑操作角标） */
  .pbi-obj {
    position: relative;
    display: inline-flex; align-items: center; justify-content: center;
    width: 24px; height: 24px; border-radius: 6px;
    color: var(--ink); cursor: default; flex-shrink: 0;
    transition: background 0.14s ease, transform 0.14s ease;
  }
  .pbi-obj:hover { background: rgba(15, 23, 42, 0.06); transform: translateY(-0.5px); }
  .pbi-obj .pbi-main {
    position: relative; z-index: 2;
    width: 17px; height: 17px;
    transform: translate(-1.5px, 1px);
    stroke: currentColor; fill: none;
    stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round;
    display: block;
    filter: drop-shadow(0 0 1px rgba(255, 255, 255, 0.92));
  }
  .pbi-sub {
    position: absolute; z-index: 1;
    right: 0; top: 0;
    width: 10.5px; height: 10.5px; border-radius: 999px;
    display: flex; align-items: center; justify-content: center;
    color: #FFFFFF;
  }
  .pbi-sub svg {
    width: 7px; height: 7px;
    stroke: #FFFFFF; fill: none;
    stroke-width: 2.3; stroke-linecap: round; stroke-linejoin: round;
    display: block;
  }
  .pbi-sub.add    { background: #107C10; }
  .pbi-sub.modify { background: #0078D4; }
  .pbi-sub.remove { background: #D13438; }
  .pbi-sup {
    position: absolute; z-index: 1;
    right: 0; bottom: 0;
    width: 8px; height: 8px; border-radius: 999px;
    background: #F59E0B;
    display: flex; align-items: center; justify-content: center;
  }
  .pbi-sup svg { width: 5.5px; height: 5.5px; fill: #FFFFFF; stroke: none; }

  /* 顶栏 */
  .gw-head {
    padding: 14px 16px 12px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.45);
    display: flex; flex-direction: column; gap: 9px;
    flex-shrink: 0;
  }
  .gw-top { display: flex; align-items: center; gap: 7px; cursor: grab; }
  .gw-top:active { cursor: grabbing; }
  .gw-title { font-size: 13px; font-weight: 700; flex: 1; letter-spacing: -0.2px; }
  .gw-subbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; }

  /* 主体滚动区 */
  .gw-body {
    flex: 1;
    overflow-y: auto;
    padding: 12px 14px;
    display: flex; flex-direction: column; gap: 11px;
  }
  .gw-body::-webkit-scrollbar { width: 5px; }
  .gw-body::-webkit-scrollbar-track { background: transparent; }
  .gw-body::-webkit-scrollbar-thumb { background: rgba(15, 23, 42, 0.16); border-radius: 99px; }

  .search-input {
    width: 100%;
    background: #FFFFFF;
    border: 1px solid rgba(15, 23, 42, 0.10);
    border-radius: 11px;
    padding: 7px 12px;
    font-size: 12px; color: var(--ink); outline: none;
    user-select: text;
    flex-shrink: 0;
  }
  .search-input:focus { border-color: #3B82F6; box-shadow: 0 0 0 3px rgba(59,130,246,0.12); }

  /* 任务卡片 */
  .glass-card {
    background: var(--card-bg);
    border: 1px solid var(--rim-soft);
    box-shadow: var(--shadow-card);
    border-radius: 18px;
    padding: 14px;
    display: flex; flex-direction: column; gap: 11px;
  }
  .gc-top { display: flex; align-items: center; gap: 9px; }
  .gc-info { flex: 1; min-width: 0; }
  .gc-title { font-size: 13px; font-weight: 700; color: var(--ink); line-height: 1.35; }
  .gc-time { min-width: 64px; font-size: 11px; font-weight: 600; color: var(--sub); line-height: 26px; text-align: right; white-space: nowrap; }
  .gc-meta { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 4px; }
  .gc-status { font-size: 11px; color: var(--sub); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: 1; min-width: 80px; }

  /* 生态水族箱阶段轨道 */
  .liquid-track {
    position: relative;
    display: flex;
    align-items: center;
    gap: 3px;
    padding: 6px 4px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.045);
    box-shadow: inset 0 1.5px 3px rgba(15, 23, 42, 0.07), 0 1px 0 rgba(255, 255, 255, 0.72);
    overflow: hidden;
  }
  .aqua-canvas {
    position: absolute;
    inset: 2px;
    width: calc(100% - 4px);
    height: calc(100% - 4px);
    border-radius: 999px;
    pointer-events: none;
    transform: translateZ(0);
    will-change: transform;
    z-index: 1;
  }
  .phase-btn {
    position: relative; z-index: 3;
    flex: 1; min-width: 0;
    border: none; background: transparent;
    padding: 6px; border-radius: 999px;
    font-size: 11px; font-weight: 500; color: var(--sub);
    cursor: pointer;
    display: flex; align-items: center; justify-content: center; gap: 3px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    transition: all 0.18s;
  }
  .phase-btn span { overflow: hidden; text-overflow: ellipsis; }
  .phase-btn:hover { color: var(--ink); }
  .phase-btn.done { color: #047857; font-weight: 600; }
  .phase-btn.attn { color: #B45309; font-weight: 600; }
  .phase-btn.fail { color: #DC2626; font-weight: 700; }
  .phase-btn.run  { color: #047857; font-weight: 600; }
  .phase-btn.selected {
    background: linear-gradient(180deg, rgba(255, 255, 255, 0.82) 0%, rgba(255, 255, 255, 0.58) 100%);
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.09), inset 0 1px 0.5px #FFFFFF;
    font-weight: 700;
  }

  /* 阶段详情面板 */
  .glass-alert {
    background: linear-gradient(135deg, rgba(254, 243, 199, 0.76), rgba(255, 251, 235, 0.58));
    border: 1px solid rgba(255, 255, 255, 0.88);
    box-shadow: 0 2px 7px rgba(146, 64, 14, 0.07), inset 0 1px 0 rgba(255, 255, 255, 0.9);
    border-radius: 12px; padding: 8px 11px;
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    font-size: 11px; font-weight: 600; color: #92400E;
  }
  .glass-alert.danger {
    background: linear-gradient(135deg, rgba(254, 226, 226, 0.86), rgba(254, 242, 242, 0.72));
    border-color: rgba(248, 113, 113, 0.45);
    box-shadow: 0 2px 7px rgba(185, 28, 28, 0.08), inset 0 1px 0 rgba(255, 255, 255, 0.85);
    color: #B91C1C;
  }
  .sub-glass {
    background: linear-gradient(155deg, rgba(255, 255, 255, 0.58), rgba(241, 245, 249, 0.36));
    border: 1px solid rgba(255, 255, 255, 0.82);
    box-shadow: inset 0 2px 7px rgba(15, 23, 42, 0.055), inset 0 1px 0 rgba(255, 255, 255, 0.96);
    border-radius: 12px; padding: 9px 11px;
    display: flex; flex-direction: column; gap: 7px;
  }
  .output-list {
    display: flex; flex-direction: column; gap: 5px;
  }
  .output-row {
    width: 100%; text-align: left; font-family: inherit;
    background: rgba(255, 255, 255, 0.78);
    border: 1px solid rgba(148, 163, 184, 0.24);
    border-radius: 9px; padding: 6px 8px;
    display: flex; align-items: center; gap: 8px;
    cursor: pointer; transition: all 0.14s ease;
  }
  .output-row:hover {
    background: #FFFFFF;
    border-color: rgba(37, 99, 235, 0.38);
    box-shadow: 0 2px 7px rgba(37, 99, 235, 0.10);
    transform: translateY(-0.5px);
  }
  .output-ext {
    min-width: 34px; padding: 2px 5px; border-radius: 6px;
    font-size: 9.5px; font-weight: 700; text-align: center;
    background: rgba(37, 99, 235, 0.10); color: #1D4ED8;
    flex-shrink: 0;
  }
  .output-meta {
    flex: 1; min-width: 0;
    display: flex; flex-direction: column; gap: 1px;
  }
  .output-name {
    font-size: 11px; font-weight: 600; color: var(--ink);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .output-purpose {
    font-size: 10px; color: var(--sub);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .output-src {
    font-size: 9.5px; padding: 1px 6px; border-radius: 999px;
    background: rgba(15, 23, 42, 0.05); color: var(--sub);
    white-space: nowrap; flex-shrink: 0;
  }
  .folder-box {
    background: linear-gradient(145deg, rgba(255, 255, 255, 0.76), rgba(248, 250, 252, 0.56));
    border: 1px solid rgba(255, 255, 255, 0.92);
    box-shadow: 0 2px 7px rgba(15, 23, 42, 0.07), inset 0 1px 0 #FFFFFF, inset 0 -1px 2px rgba(15, 23, 42, 0.035);
    border-radius: 11px; padding: 6px;
    display: flex; flex-direction: column; gap: 5px;
  }
  .folder-head {
    display: flex; align-items: center; gap: 6px;
    padding: 4px 6px; border-radius: 7px; cursor: pointer;
    font-size: 11px; font-weight: 600; color: var(--body);
  }
  .folder-head:hover { background: #F8FAFC; }

  .step-row {
    background: linear-gradient(145deg, rgba(255, 255, 255, 0.94), rgba(248, 250, 252, 0.76));
    border: 1px solid rgba(255, 255, 255, 0.98);
    box-shadow: 0 2px 6px rgba(15, 23, 42, 0.075), inset 0 1px 0 #FFFFFF;
    border-radius: 12px; padding: 8px 10px;
    display: flex; flex-direction: column; gap: 6px;
    transition: box-shadow 0.16s ease, transform 0.16s ease;
  }
  .step-row:hover { box-shadow: 0 4px 10px rgba(15, 23, 42, 0.10), inset 0 1px 0 #FFFFFF; }
  .step-top { display: flex; align-items: center; gap: 6px; cursor: pointer; }
  .step-name { font-size: 12px; font-weight: 600; flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .dax-glass {
    background: linear-gradient(155deg, rgba(248, 250, 252, 0.94), rgba(241, 245, 249, 0.82));
    border: 1px solid rgba(255, 255, 255, 0.92);
    box-shadow: inset 0 2px 5px rgba(15, 23, 42, 0.075), inset 0 1px 0 #FFFFFF;
    border-radius: 8px; padding: 8px 10px;
    font-size: 11px; color: var(--ink); line-height: 1.5;
    white-space: pre; overflow-x: auto; user-select: text;
    max-height: 140px;
  }

  /* 底部 */
  .gw-foot {
    padding: 5px 14px 8px;
    display: flex; justify-content: space-between; align-items: center;
    font-size: 10px; color: var(--sub);
    flex-shrink: 0;
  }
  .resize-grip {
    width: 14px; height: 14px; cursor: nwse-resize;
    display: inline-flex; align-items: flex-end; justify-content: flex-end;
    color: var(--faint);
  }

  /* 收起态（紧凑胶囊：关键信息 + 当前步骤 X/X + 海底微观进度条） */
  .idle-pill {
    width: 100%; height: 100%;
    padding: 0 10px 0 12px;
    display: flex; align-items: center; gap: 8px;
    cursor: grab;
  }
  .hud-wrap {
    padding: 10px;
    display: flex; flex-direction: column; gap: 7px;
    max-height: 100%;
    overflow-y: auto;
  }
  .hud-wrap.no-scroll { overflow-y: hidden; }
  .hud-wrap::-webkit-scrollbar { width: 4px; }
  .hud-wrap::-webkit-scrollbar-track { background: transparent; }
  .hud-wrap::-webkit-scrollbar-thumb { background: rgba(15, 23, 42, 0.14); border-radius: 99px; }
  .hud-head { display: flex; align-items: center; gap: 7px; padding: 2px 4px 2px; cursor: grab; flex-shrink: 0; }
  .gh-item {
    position: relative; overflow: hidden;
    background: linear-gradient(155deg, rgba(255, 255, 255, 0.72) 0%, rgba(255, 255, 255, 0.44) 100%);
    border: 1px solid rgba(255, 255, 255, 0.86);
    border-radius: 14px; padding: 10px 12px;
    box-shadow:
      0 5px 14px rgba(15, 23, 42, 0.07),
      inset 0 1px 0 rgba(255, 255, 255, 0.95),
      inset 0 -1px 2px rgba(15, 23, 42, 0.04);
    display: flex; flex-direction: column; gap: 6px;
    cursor: pointer; flex-shrink: 0;
    transition: box-shadow 0.18s ease, border-color 0.18s ease, transform 0.18s ease;
  }
  .gh-item:hover {
    border-color: rgba(255, 255, 255, 0.98);
    box-shadow:
      0 8px 18px rgba(15, 23, 42, 0.10),
      inset 0 1px 0 rgba(255, 255, 255, 0.98);
  }
  .gh-r1 {
    display: flex; align-items: center; gap: 6px;
    font-size: 12px; font-weight: 700; color: var(--ink);
    text-shadow: 0 1px 2px rgba(255, 255, 255, 0.65);
    position: relative; z-index: 3;
  }
  .gh-r2 {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    font-size: 11px; color: var(--body);
    text-shadow: 0 1px 2px rgba(255, 255, 255, 0.65);
    position: relative; z-index: 3;
  }
  .gh-step-count {
    padding: 1px 7px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.62);
    border: 1px solid rgba(255, 255, 255, 0.85);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.9);
    font-size: 10.5px; font-weight: 700; color: var(--ink);
    flex-shrink: 0;
  }
  .gh-step-ico { width: 14px; height: 14px; flex-shrink: 0; display: inline-flex; align-items: center; justify-content: center; }
  .gh-step-badge {
    font-size: 9.5px; font-weight: 700;
    padding: 1px 6px; border-radius: 999px;
    background: rgba(254, 243, 199, 0.90); color: #B45309;
    white-space: nowrap; flex-shrink: 0;
  }

  /* 侧边吸附态：3D 圆柱竖条进度（最多 2 根） */
  .edge-stack {
    display: flex; flex-direction: column; align-items: center; gap: 7px;
    animation: edgePopIn 0.20s cubic-bezier(0.16, 1, 0.3, 1);
  }
  .cyl-pill {
    position: relative;
    width: 16px; height: 60px;
    border-radius: 999px;
    overflow: hidden;
    cursor: grab;
    background: linear-gradient(
      90deg,
      rgba(255, 255, 255, 0.94) 0%,
      rgba(241, 245, 249, 0.74) 55%,
      rgba(226, 232, 240, 0.86) 100%
    );
    border: 1px solid rgba(255, 255, 255, 0.95);
    box-shadow:
      0 4px 10px rgba(15, 23, 42, 0.13),
      inset 0 1px 1.5px rgba(255, 255, 255, 0.98),
      inset -1.5px 0 3px rgba(15, 23, 42, 0.08);
    transition: transform 0.18s cubic-bezier(0.16, 1, 0.3, 1), box-shadow 0.18s ease;
  }
  .cyl-pill:hover {
    transform: scale(1.06);
    box-shadow:
      0 6px 13px rgba(15, 23, 42, 0.16),
      inset 0 1px 1.5px rgba(255, 255, 255, 1);
  }
  .cyl-pill:active { cursor: grabbing; transform: scale(0.98); }
  .cyl-pill.amber {
    box-shadow:
      0 4px 10px rgba(217, 119, 6, 0.16),
      inset 0 1px 1.5px rgba(255, 255, 255, 0.96),
      inset -1.5px 0 3px rgba(180, 83, 9, 0.10);
  }
  .cyl-pill::after {
    content: "";
    position: absolute; inset: 0; border-radius: 999px; pointer-events: none; z-index: 3;
    background:
      linear-gradient(
        90deg,
        rgba(255, 255, 255, 0.08) 0%,
        rgba(255, 255, 255, 0.62) 18%,
        rgba(255, 255, 255, 0.14) 36%,
        rgba(255, 255, 255, 0.0) 64%,
        rgba(15, 23, 42, 0.12) 100%
      ),
      radial-gradient(ellipse at 50% 4%, rgba(255, 255, 255, 0.72) 0%, transparent 45%);
  }
  .cyl-canvas {
    position: absolute; inset: 1px;
    width: calc(100% - 2px); height: calc(100% - 2px);
    border-radius: 999px; pointer-events: none; z-index: 1;
    transform: translateZ(0);
  }

  /* ================= 深色液态玻璃主题覆盖 ================= */
  body.dark {
    --ink: #F8FAFC;
    --body: #CBD5E1;
    --sub: #94A3B8;
    --faint: #64748B;
    --card-bg: linear-gradient(160deg, rgba(35, 43, 62, 0.94) 0%, rgba(25, 31, 46, 0.90) 100%);
    --rim: rgba(255, 255, 255, 0.14);
    --rim-soft: rgba(255, 255, 255, 0.09);
    --shadow-shell:
      inset 0 1.5px 1px rgba(255, 255, 255, 0.16),
      inset 0 -1px 2px rgba(0, 0, 0, 0.45);
    --shadow-card:
      0 4px 14px rgba(0, 0, 0, 0.25),
      inset 0 1px 0 rgba(255, 255, 255, 0.08);
  }
  body.dark .shell {
    background: linear-gradient(148deg, #1E2638 0%, #151B29 55%, #101520 100%);
    border-color: rgba(255, 255, 255, 0.14);
  }
  body.dark .gw-head { border-bottom-color: rgba(255, 255, 255, 0.07); }
  body.dark .gw-body::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.16); }
  body.dark .glass-seg {
    background: rgba(9, 13, 22, 0.55);
    box-shadow: inset 0 1.5px 3px rgba(0, 0, 0, 0.45), 0 1px 0 rgba(255, 255, 255, 0.06);
  }
  body.dark .glass-seg-btn.active {
    background: linear-gradient(180deg, #334155 0%, #242E42 100%);
    color: var(--ink);
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.18);
  }
  body.dark .glass-btn, body.dark .theme-toggle {
    border-color: rgba(255, 255, 255, 0.14);
    background: linear-gradient(180deg, rgba(51, 65, 85, 0.72), rgba(30, 41, 59, 0.72));
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.22), inset 0 1px 0 rgba(255, 255, 255, 0.12);
    color: var(--body);
  }
  body.dark .glass-btn:hover, body.dark .theme-toggle:hover { background: rgba(71, 85, 105, 0.90); color: var(--ink); }
  body.dark .ico-btn { background: rgba(255, 255, 255, 0.06); }
  body.dark .ico-btn:hover { background: rgba(255, 255, 255, 0.14); color: var(--ink); }
  body.dark .ico-btn.danger:hover { background: rgba(220, 38, 38, 0.24); color: #FCA5A5; }
  body.dark .g-chip { background: rgba(255, 255, 255, 0.08); border-color: rgba(255, 255, 255, 0.12); color: var(--body); }
  body.dark .g-chip.amber { background: rgba(245, 158, 11, 0.16); border-color: rgba(245, 158, 11, 0.34); color: #FBBF24; }
  body.dark .g-chip.blue  { background: rgba(59, 130, 246, 0.18); border-color: rgba(59, 130, 246, 0.36); color: #60A5FA; }
  body.dark .g-chip.cyan  { background: rgba(14, 165, 233, 0.18); border-color: rgba(56, 189, 248, 0.36); color: #38BDF8; }
  body.dark .g-chip.green { background: rgba(16, 185, 129, 0.16); border-color: rgba(16, 185, 129, 0.34); color: #34D399; }
  body.dark .g-chip.red   { background: rgba(239, 68, 68, 0.18); border-color: rgba(239, 68, 68, 0.34); color: #F87171; }
  body.dark .g-chip.purple{ background: rgba(139, 92, 246, 0.18); border-color: rgba(139, 92, 246, 0.34); color: #C4B5FD; }
  body.dark .sys-ico:hover { background: rgba(255, 255, 255, 0.08); }
  body.dark .sys-ico.purple { --c: #C4B5FD; }
  body.dark .sys-ico.cyan   { --c: #38BDF8; }
  body.dark .sys-ico.slate  { --c: #94A3B8; }
  body.dark .sys-ico.green  { --c: #34D399; }
  body.dark .sys-ico.amber  { --c: #FBBF24; }
  body.dark .sys-ico.blue   { --c: #60A5FA; }
  body.dark .sys-ico.red    { --c: #F87171; }
  body.dark .sys-ico.has-num.amber { background: rgba(245, 158, 11, 0.20); }
  body.dark .sys-ico.has-num.red   { background: rgba(239, 68, 68, 0.22); }
  body.dark .sys-ico.has-num.green { background: rgba(16, 185, 129, 0.20); }
  body.dark .pbi-obj:hover { background: rgba(255, 255, 255, 0.08); }
  body.dark .pbi-obj .pbi-main { filter: drop-shadow(0 0 1px rgba(15, 23, 42, 0.85)); }
  body.dark .search-input { background: rgba(9, 13, 22, 0.72); border-color: rgba(255, 255, 255, 0.12); color: var(--ink); }
  body.dark .liquid-track {
    background: rgba(8, 12, 20, 0.65);
    box-shadow: inset 0 2px 4px rgba(0, 0, 0, 0.45), 0 1px 0 rgba(255, 255, 255, 0.08);
  }
  body.dark .phase-btn.done, body.dark .phase-btn.run { color: #34D399; }
  body.dark .phase-btn.attn { color: #FBBF24; }
  body.dark .phase-btn.fail { color: #F87171; }
  body.dark .phase-btn.selected {
    background: linear-gradient(180deg, rgba(55, 69, 94, 0.88) 0%, rgba(38, 48, 68, 0.78) 100%);
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.22);
  }
  body.dark .glass-alert {
    background: linear-gradient(135deg, rgba(245, 158, 11, 0.16), rgba(217, 119, 6, 0.09));
    border-color: rgba(245, 158, 11, 0.30); color: #FCD34D; box-shadow: none;
  }
  body.dark .glass-alert.danger {
    background: linear-gradient(135deg, rgba(239, 68, 68, 0.20), rgba(185, 28, 28, 0.12));
    border-color: rgba(248, 113, 113, 0.38); color: #FCA5A5; box-shadow: none;
  }
  body.dark .sub-glass { background: rgba(12, 17, 28, 0.55); border-color: rgba(255, 255, 255, 0.07); box-shadow: none; }
  body.dark .output-row { background: rgba(24, 32, 48, 0.78); border-color: rgba(255, 255, 255, 0.10); }
  body.dark .output-row:hover { background: rgba(36, 48, 72, 0.92); border-color: rgba(96, 165, 250, 0.45); box-shadow: none; }
  body.dark .output-ext { background: rgba(59, 130, 246, 0.22); color: #93C5FD; }
  body.dark .output-src { background: rgba(255, 255, 255, 0.08); color: var(--sub); }
  body.dark .folder-box { background: rgba(20, 27, 42, 0.72); border-color: rgba(255, 255, 255, 0.08); box-shadow: none; }
  body.dark .folder-head:hover { background: rgba(255, 255, 255, 0.06); }
  body.dark .step-row { background: rgba(30, 38, 56, 0.78); border-color: rgba(255, 255, 255, 0.09); box-shadow: none; }
  body.dark .dax-glass { background: rgba(9, 13, 22, 0.78); border-color: rgba(255, 255, 255, 0.08); box-shadow: none; color: #E2E8F0; }
  body.dark .gh-item {
    background: linear-gradient(155deg, rgba(35, 44, 65, 0.84) 0%, rgba(24, 31, 47, 0.76) 100%);
    border-color: rgba(255, 255, 255, 0.14);
    box-shadow: 0 6px 16px rgba(0, 0, 0, 0.30), inset 0 1px 0 rgba(255, 255, 255, 0.12);
  }
  body.dark .gh-item:hover {
    border-color: rgba(255, 255, 255, 0.24);
    box-shadow: 0 8px 20px rgba(0, 0, 0, 0.38), inset 0 1px 0 rgba(255, 255, 255, 0.18);
  }
  body.dark .gh-r1, body.dark .gh-r2 { text-shadow: 0 1px 2px rgba(15, 23, 42, 0.55); }
  body.dark .gh-step-count {
    background: rgba(15, 23, 42, 0.58);
    border-color: rgba(255, 255, 255, 0.14);
    box-shadow: none;
    color: var(--ink);
  }
  body.dark .gh-step-badge { background: rgba(245, 158, 11, 0.18); color: #FBBF24; }
  body.dark .cyl-pill {
    background: linear-gradient(
      90deg,
      rgba(30, 41, 59, 0.88) 0%,
      rgba(15, 23, 42, 0.92) 58%,
      rgba(9, 13, 22, 0.96) 100%
    );
    border-color: rgba(255, 255, 255, 0.22);
    box-shadow:
      0 6px 16px rgba(0, 0, 0, 0.45),
      0 0 10px rgba(56, 189, 248, 0.18),
      inset 0 1.5px 2px rgba(255, 255, 255, 0.26),
      inset -2px 0 4px rgba(0, 0, 0, 0.42);
  }
  body.dark .cyl-pill:hover {
    border-color: rgba(255, 255, 255, 0.36);
    box-shadow:
      0 8px 20px rgba(0, 0, 0, 0.55),
      0 0 14px rgba(96, 165, 250, 0.28),
      inset 0 1.5px 2px rgba(255, 255, 255, 0.34);
  }
  body.dark .cyl-pill.amber {
    box-shadow:
      0 6px 16px rgba(0, 0, 0, 0.45),
      0 0 12px rgba(245, 158, 11, 0.24),
      inset 0 1.5px 2px rgba(255, 255, 255, 0.24);
  }
  body.dark .cyl-pill::after {
    background:
      linear-gradient(
        90deg,
        rgba(255, 255, 255, 0.04) 0%,
        rgba(255, 255, 255, 0.30) 18%,
        rgba(255, 255, 255, 0.06) 36%,
        rgba(255, 255, 255, 0.0) 64%,
        rgba(0, 0, 0, 0.36) 100%
      ),
      radial-gradient(ellipse at 50% 4%, rgba(255, 255, 255, 0.34) 0%, transparent 45%);
  }
  body.dark .hud-wrap::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.16); }
  body.dark .hub-tooltip {
    background: linear-gradient(145deg, rgba(30, 41, 59, 0.97), rgba(15, 23, 42, 0.96));
    border-color: rgba(255, 255, 255, 0.16); color: var(--ink);
    box-shadow: 0 8px 20px rgba(0, 0, 0, 0.45);
  }
  .task-switcher {
    display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px;
    padding: 6px 8px; border-radius: 12px;
    background: rgba(248, 250, 252, 0.72);
    border: 1px solid rgba(148, 163, 184, 0.24);
  }
  .task-pill {
    display: inline-flex; align-items: center; gap: 5px;
    max-width: 100%; padding: 4px 9px; border-radius: 999px;
    border: 1px solid rgba(148, 163, 184, 0.28);
    background: rgba(255, 255, 255, 0.78); color: var(--body);
    font-size: 11px; font-weight: 600; cursor: pointer;
    transition: border-color 0.16s ease, background 0.16s ease, box-shadow 0.16s ease;
  }
  .task-pill:hover {
    border-color: rgba(59, 130, 246, 0.45);
    background: rgba(255, 255, 255, 0.96);
  }
  .task-pill.active {
    border-color: rgba(37, 99, 235, 0.72);
    background: linear-gradient(135deg, rgba(219, 234, 254, 0.94), rgba(239, 246, 255, 0.92));
    color: #1D4ED8;
    box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.18);
  }
  .task-pill .tp-label {
    max-width: 150px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .task-pill .tp-time { font-size: 10px; opacity: 0.78; }
  .task-pill .tp-icon.done { color: #059669; }
  .task-pill .tp-icon.manual { color: #D97706; }
  .task-pill .tp-icon.fail { color: #DC2626; }
  .task-pill .tp-icon.run { color: #2563EB; }
  .task-pill .tp-icon.pending { color: #94A3B8; }
  .glass-card.selected {
    border-color: rgba(37, 99, 235, 0.56);
    box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.16), 0 8px 22px rgba(15, 23, 42, 0.08);
  }
  .gh-item.selected {
    border-color: rgba(37, 99, 235, 0.56);
    box-shadow: 0 0 0 1.5px rgba(59, 130, 246, 0.22);
  }
  body.dark .task-switcher {
    background: rgba(15, 23, 42, 0.58);
    border-color: rgba(255, 255, 255, 0.10);
  }
  body.dark .task-pill {
    background: rgba(30, 41, 59, 0.78);
    border-color: rgba(255, 255, 255, 0.12);
    color: var(--body);
  }
  body.dark .task-pill.active {
    border-color: rgba(96, 165, 250, 0.75);
    background: rgba(30, 58, 138, 0.55);
    color: #BFDBFE;
    box-shadow: 0 0 0 2px rgba(96, 165, 250, 0.22);
  }
  body.dark .glass-card.selected {
    border-color: rgba(96, 165, 250, 0.62);
    box-shadow: 0 0 0 2px rgba(96, 165, 250, 0.20), 0 10px 26px rgba(0, 0, 0, 0.36);
  }
</style>
</head>
<body>
  <div class="stage">
    <div class="shell" id="shell"></div>
  </div>

  <script src="qrc:///qtwebchannel/qwebchannel.js"></script>
  <script>
    let bridge = null;
    let lastState = null;
    const aquas = {};
    const cyls = {};
    const LIGHT_FISH = [
      { body: '249, 115, 22', fin: '253, 186, 116', belly: '255, 237, 213' },
      { body: '14, 165, 233', fin: '125, 211, 252', belly: '224, 242, 254' },
      { body: '168, 85, 247', fin: '244, 114, 182', belly: '250, 232, 255' },
      { body: '245, 158, 11', fin: '253, 224, 71',  belly: '254, 243, 199' },
      { body: '20, 184, 166', fin: '103, 232, 249', belly: '204, 251, 241' },
    ];
    const DARK_FISH = [
      { body: '251, 146, 60', fin: '254, 215, 170', belly: '255, 247, 237' },
      { body: '56, 189, 248', fin: '186, 230, 253', belly: '240, 249, 255' },
      { body: '192, 132, 252', fin: '249, 168, 212', belly: '253, 244, 255' },
      { body: '250, 204, 21', fin: '254, 240, 138', belly: '254, 252, 232' },
      { body: '45, 212, 191', fin: '165, 243, 252', belly: '240, 253, 250' },
    ];

    class LiquidAquarium {
      constructor(canvas, { progress, level, fishCount, theme }) {
        this.canvas = canvas;
        this.ctx = canvas.getContext('2d');
        this.targetProgress = progress;
        this.currProgress = progress;
        this.targetLevel = level;
        this.currLevel = level;
        this.fishCount = fishCount;
        this.theme = theme;
        this._lastT = 0;
        this._w = 0;
        this._h = 0;
        this._dirtySize = true;

        // 双层摇曳水草：layer 0 远景更细淡，layer 1 近景更立体
        this.seaweeds = [
          { xRatio: 0.06, heightRatio: 0.56, width: 2.3, phase: 0.2, speed: 1.2, layer: 0 },
          { xRatio: 0.13, heightRatio: 0.72, width: 3.1, phase: 1.1, speed: 1.5, layer: 1 },
          { xRatio: 0.22, heightRatio: 0.48, width: 2.2, phase: 2.0, speed: 1.8, layer: 0 },
          { xRatio: 0.33, heightRatio: 0.68, width: 3.3, phase: 2.7, speed: 1.3, layer: 1 },
          { xRatio: 0.45, heightRatio: 0.52, width: 2.4, phase: 0.8, speed: 1.6, layer: 0 },
          { xRatio: 0.57, heightRatio: 0.74, width: 3.4, phase: 3.4, speed: 1.4, layer: 1 },
          { xRatio: 0.68, heightRatio: 0.50, width: 2.4, phase: 1.9, speed: 1.9, layer: 0 },
          { xRatio: 0.79, heightRatio: 0.66, width: 3.0, phase: 4.1, speed: 1.5, layer: 1 },
          { xRatio: 0.90, heightRatio: 0.58, width: 2.6, phase: 2.9, speed: 1.7, layer: 0 },
        ];

        // 迷你海底珊瑚簇
        this.corals = [
          { xRatio: 0.17, scale: 0.92, tint: 'rose' },
          { xRatio: 0.50, scale: 0.82, tint: 'teal' },
          { xRatio: 0.75, scale: 0.96, tint: 'amber' },
        ];

        // 玻璃感上升气泡
        this.bubbles = [
          { xRatio: 0.12, yRatio: 0.85, r: 1.6, speed: 0.22, swayAmp: 2.4, swayFreq: 2.2, phase: 0.3 },
          { xRatio: 0.26, yRatio: 0.62, r: 1.1, speed: 0.18, swayAmp: 1.8, swayFreq: 2.8, phase: 1.7 },
          { xRatio: 0.38, yRatio: 0.92, r: 2.0, speed: 0.25, swayAmp: 2.6, swayFreq: 1.9, phase: 2.9 },
          { xRatio: 0.49, yRatio: 0.70, r: 1.3, speed: 0.20, swayAmp: 2.0, swayFreq: 2.5, phase: 0.9 },
          { xRatio: 0.61, yRatio: 0.88, r: 1.7, speed: 0.23, swayAmp: 2.2, swayFreq: 2.1, phase: 4.0 },
          { xRatio: 0.73, yRatio: 0.55, r: 1.0, speed: 0.17, swayAmp: 1.6, swayFreq: 3.1, phase: 2.3 },
          { xRatio: 0.84, yRatio: 0.78, r: 1.5, speed: 0.21, swayAmp: 2.1, swayFreq: 2.4, phase: 3.5 },
          { xRatio: 0.92, yRatio: 0.90, r: 1.2, speed: 0.19, swayAmp: 1.7, swayFreq: 2.7, phase: 1.1 },
        ];

        // 浮游微光粒子
        this.particles = [
          { xRatio: 0.15, yRatio: 0.42, r: 0.9, vx: 0.015, phase: 0.4 },
          { xRatio: 0.31, yRatio: 0.68, r: 1.1, vx: -0.012, phase: 1.8 },
          { xRatio: 0.46, yRatio: 0.38, r: 0.8, vx: 0.018, phase: 3.1 },
          { xRatio: 0.58, yRatio: 0.56, r: 1.0, vx: -0.014, phase: 2.4 },
          { xRatio: 0.71, yRatio: 0.44, r: 0.8, vx: 0.012, phase: 4.7 },
          { xRatio: 0.82, yRatio: 0.62, r: 1.1, vx: -0.016, phase: 0.9 },
          { xRatio: 0.24, yRatio: 0.52, r: 0.7, vx: 0.010, phase: 5.2 },
        ];

        // 带景深层次的热带小鱼
        this.fishes = [
          { size: 1.12, depth: 1.02, x: 0.24, vx:  0.40, phase: 0.0, finPhase: 0.2, amp: 0.14, freq: 1.6, alpha: 0.84, colorIdx: 0 },
          { size: 0.74, depth: 0.82, x: 0.62, vx: -0.52, phase: 1.8, finPhase: 1.5, amp: 0.18, freq: 2.3, alpha: 0.74, colorIdx: 1 },
          { size: 0.94, depth: 0.95, x: 0.42, vx:  0.34, phase: 3.1, finPhase: 2.8, amp: 0.12, freq: 1.9, alpha: 0.80, colorIdx: 2 },
          { size: 0.66, depth: 0.78, x: 0.78, vx: -0.58, phase: 4.5, finPhase: 0.9, amp: 0.20, freq: 2.6, alpha: 0.72, colorIdx: 3 },
          { size: 1.02, depth: 1.00, x: 0.18, vx:  0.46, phase: 2.2, finPhase: 3.6, amp: 0.15, freq: 1.7, alpha: 0.82, colorIdx: 4 },
        ];
      }
      bindCanvas(canvas) {
        if (this.canvas !== canvas) {
          this.canvas = canvas;
          this.ctx = canvas.getContext('2d');
        }
        this._dirtySize = true;
      }
      invalidateSize() {
        this._dirtySize = true;
      }
      setState(progress, level, fishCount, theme) {
        this.targetProgress = progress;
        this.targetLevel = level;
        this.fishCount = fishCount;
        this.theme = theme;
      }

      draw(t) {
        const canvas = this.canvas;
        if (!canvas || !canvas.isConnected) return;
        if (this._dirtySize || this._w <= 0 || this._h <= 0) {
          const rect = canvas.getBoundingClientRect();
          if (!rect.width || !rect.height) return;
          this._w = rect.width;
          this._h = rect.height;
          this._dirtySize = false;
        }
        const dpr = window.devicePixelRatio || 1;
        const w = this._w, h = this._h;
        if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
          canvas.width = Math.round(w * dpr);
          canvas.height = Math.round(h * dpr);
        }
        const dt = this._lastT ? Math.min(0.05, Math.max(0.001, t - this._lastT)) : 0.016;
        this._lastT = t;

        const ctx = this.ctx;
        ctx.save();
        ctx.scale(dpr, dpr);
        ctx.clearRect(0, 0, w, h);

        this.currProgress += (this.targetProgress - this.currProgress) * 0.06;
        this.currLevel += (this.targetLevel - this.currLevel) * 0.06;

        const maxX = w * this.currProgress;
        const baseY = h * (1 - this.currLevel);
        const isDark = document.body.classList.contains('dark');
        const isTall = h >= 44;

        // 纵向海洋水体渐变配色
        const waterPal = this.theme === 'amber'
          ? (isDark
              ? { backTop: 'rgba(245, 158, 11, 0.16)', backBot: 'rgba(180, 83, 9, 0.28)',
                  frontTop: 'rgba(251, 191, 36, 0.22)', frontBot: 'rgba(217, 119, 6, 0.34)',
                  shimmer: 'rgba(254, 243, 199, 0.52)', ray: '253, 230, 138' }
              : { backTop: 'rgba(251, 191, 36, 0.14)', backBot: 'rgba(217, 119, 6, 0.24)',
                  frontTop: 'rgba(252, 211, 77, 0.22)', frontBot: 'rgba(245, 158, 11, 0.30)',
                  shimmer: 'rgba(255, 255, 255, 0.72)', ray: '255, 251, 235' })
          : (isDark
              ? { backTop: 'rgba(56, 189, 248, 0.16)', backBot: 'rgba(29, 78, 216, 0.30)',
                  frontTop: 'rgba(96, 165, 250, 0.22)', frontBot: 'rgba(14, 116, 144, 0.34)',
                  shimmer: 'rgba(186, 230, 253, 0.48)', ray: '186, 230, 253' }
              : { backTop: 'rgba(56, 189, 248, 0.14)', backBot: 'rgba(37, 99, 235, 0.24)',
                  frontTop: 'rgba(125, 211, 252, 0.22)', frontBot: 'rgba(14, 165, 233, 0.29)',
                  shimmer: 'rgba(255, 255, 255, 0.76)', ray: '255, 255, 255' });

        // 1. 水域主层（双波浪 + 丁达尔光束 + 沙床 + 珊瑚 + 双层水草 + 气泡 + 微光）
        ctx.save();
        const limitX = Math.min(w, maxX + 14);
        const clipGrad = ctx.createLinearGradient(0, 0, limitX, 0);
        const fadeStart = Math.max(0, (maxX - 30) / Math.max(1, maxX + 14));
        clipGrad.addColorStop(0, 'rgba(0,0,0,1)');
        clipGrad.addColorStop(fadeStart, 'rgba(0,0,0,1)');
        clipGrad.addColorStop(1, 'rgba(0,0,0,0)');

        const backGrad = ctx.createLinearGradient(0, Math.max(0, baseY - 4), 0, h);
        backGrad.addColorStop(0, waterPal.backTop);
        backGrad.addColorStop(1, waterPal.backBot);
        this._drawWave(ctx, h, limitX, baseY - 1.2, t * 1.25, 2.0, 0.030, backGrad);

        // 远景水草
        this._drawSeaweeds(ctx, w, h, Math.min(w, maxX + 8), baseY, t, isDark, 0);

        // 前景渐变水体
        const frontGrad = ctx.createLinearGradient(0, Math.max(0, baseY - 2), 0, h);
        frontGrad.addColorStop(0, waterPal.frontTop);
        frontGrad.addColorStop(1, waterPal.frontBot);
        this._drawWave(ctx, h, limitX, baseY + 0.8, -t * 1.95, 2.4, 0.040, frontGrad);

        // 丁达尔阳光光束（裁切在水波内）
        if (isTall && maxX > 40) {
          this._drawLightRays(ctx, limitX, h, baseY, t, waterPal.ray, isDark);
        }

        // 海底柔和沙丘与卵石（高胶囊才绘制，窄轨道自动省略）
        if (isTall) {
          this._drawSeabed(ctx, limitX, h, isDark);
          this._drawCorals(ctx, w, h, Math.min(w, maxX + 6), baseY, t, isDark);
        }

        // 近景水草 + 浮游微光 + 上升气泡
        this._drawSeaweeds(ctx, w, h, Math.min(w, maxX + 8), baseY, t, isDark, 1);
        this._drawParticles(ctx, limitX, h, baseY, t, dt, isDark);
        this._drawBubbles(ctx, limitX, h, baseY, t, dt, isDark, isTall);

        // 液面晶莹高光折射线
        this._drawSurfaceShimmer(ctx, limitX, baseY + 0.8, -t * 1.95, 2.4, 0.040, waterPal.shimmer);

        ctx.globalCompositeOperation = 'destination-in';
        ctx.fillStyle = clipGrad;
        ctx.fillRect(0, 0, w, h);
        ctx.restore();

        // 2. 灵动热带小鱼（紧随水位并在水域安全区间游弋）
        const activeFishes = this.fishes.slice(0, this.fishCount);
        const safeLeft = 16, safeRight = Math.max(safeLeft + 24, maxX - 20);
        const waterTop = baseY + (isTall ? 8 : 4), waterBottom = h - (isTall ? 8 : 4);

        if (waterBottom > waterTop + 2 && maxX > 36) {
          const palette = isDark ? DARK_FISH : LIGHT_FISH;
          for (const f of activeFishes) {
            let px = f.x * w + f.vx * (dt * 24);
            if (px > safeRight) {
              px = safeRight;
              f.vx = -Math.abs(f.vx) * (0.9 + Math.random() * 0.2);
            } else if (px < safeLeft) {
              px = safeLeft;
              f.vx = Math.abs(f.vx) * (0.9 + Math.random() * 0.2);
            }
            f.x = px / w;

            const waveY = Math.sin(t * f.freq + f.phase);
            const dy = Math.cos(t * f.freq + f.phase) * f.freq * f.amp;
            const midY = (waterTop + waterBottom) * 0.5;
            const spanY = Math.max(2, (waterBottom - waterTop) * 0.42);
            const py = Math.max(waterTop, Math.min(waterBottom, midY + waveY * spanY));

            const angle = Math.atan2(dy * 5.5, Math.abs(f.vx) * 20);
            const tailWag = Math.sin(t * 9.5 + f.finPhase) * 2.5 * f.size;
            const fishCol = palette[f.colorIdx % palette.length];
            const alpha = isDark ? Math.min(0.92, f.alpha + 0.06) : f.alpha;

            this._drawFish(
              ctx, px, py,
              f.vx >= 0 ? 1 : -1,
              angle,
              f.size * (isTall ? 1.0 : 0.85) * f.depth,
              tailWag,
              fishCol,
              alpha
            );
          }
        }
        ctx.restore();
      }

      _drawLightRays(ctx, limitX, h, baseY, t, rgb, isDark) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(0, Math.max(0, baseY - 2), limitX, h);
        ctx.clip();
        const rays = [
          { xRatio: 0.18, width: 22, skew: 18, phase: 0.2 },
          { xRatio: 0.48, width: 28, skew: 22, phase: 1.9 },
          { xRatio: 0.76, width: 20, skew: 16, phase: 3.4 },
        ];
        for (const r of rays) {
          const rx = r.xRatio * limitX + Math.sin(t * 0.6 + r.phase) * 6;
          const op = (isDark ? 0.11 : 0.16) + Math.sin(t * 0.9 + r.phase) * 0.03;
          const grad = ctx.createLinearGradient(rx, baseY, rx + r.skew, h);
          grad.addColorStop(0, `rgba(${rgb}, ${op})`);
          grad.addColorStop(0.65, `rgba(${rgb}, ${op * 0.45})`);
          grad.addColorStop(1, `rgba(${rgb}, 0)`);
          ctx.fillStyle = grad;
          ctx.beginPath();
          ctx.moveTo(rx - r.width * 0.35, Math.max(0, baseY - 2));
          ctx.lineTo(rx + r.width * 0.35, Math.max(0, baseY - 2));
          ctx.lineTo(rx + r.skew + r.width * 0.75, h);
          ctx.lineTo(rx + r.skew - r.width * 0.45, h);
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();
      }

      _drawSeabed(ctx, limitX, h, isDark) {
        const grad = ctx.createLinearGradient(0, h - 10, 0, h);
        grad.addColorStop(0, isDark ? 'rgba(15, 23, 42, 0.04)' : 'rgba(203, 213, 225, 0.10)');
        grad.addColorStop(1, isDark ? 'rgba(15, 23, 42, 0.32)' : 'rgba(148, 163, 184, 0.24)');
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.moveTo(0, h);
        ctx.lineTo(0, h - 4.5);
        ctx.quadraticCurveTo(limitX * 0.28, h - 8.5, limitX * 0.56, h - 4.5);
        ctx.quadraticCurveTo(limitX * 0.80, h - 1.8, limitX, h - 6.0);
        ctx.lineTo(limitX, h);
        ctx.closePath();
        ctx.fill();

        // 2 颗圆润小卵石
        ctx.fillStyle = isDark ? 'rgba(148, 163, 184, 0.18)' : 'rgba(100, 116, 139, 0.16)';
        for (const [rx, rw, rh] of [[0.34, 4.5, 2.2], [0.69, 3.8, 1.9]]) {
          const sx = rx * limitX;
          ctx.beginPath();
          ctx.ellipse(sx, h - 1.5, rw, rh, 0, Math.PI, Math.PI * 2);
          ctx.fill();
        }
      }

      _drawCorals(ctx, w, h, maxX, baseY, t, isDark) {
        const depth = Math.max(0, h - baseY - 4);
        if (depth < 14) return;
        const tintMap = {
          rose:  isDark ? 'rgba(244, 114, 182, 0.36)' : 'rgba(236, 72, 153, 0.26)',
          teal:  isDark ? 'rgba(45, 212, 191, 0.34)'  : 'rgba(20, 184, 166, 0.25)',
          amber: isDark ? 'rgba(251, 191, 36, 0.34)'  : 'rgba(245, 158, 11, 0.24)',
        };
        for (const c of this.corals) {
          const cx = c.xRatio * w;
          if (cx > maxX) continue;
          const sway = Math.sin(t * 1.1 + c.xRatio * 10) * 0.8;
          const s = c.scale * Math.min(1.0, depth / 30);
          ctx.save();
          ctx.translate(cx, h - 1);
          ctx.strokeStyle = tintMap[c.tint];
          ctx.lineCap = 'round';
          ctx.lineWidth = 2.1 * s;
          ctx.beginPath();
          ctx.moveTo(0, 0);
          ctx.quadraticCurveTo(-1 * s, -6 * s, -2.5 * s + sway, -11 * s);
          ctx.moveTo(-0.8 * s, -4 * s);
          ctx.quadraticCurveTo(2.5 * s, -7 * s, 4.0 * s + sway, -10 * s);
          ctx.moveTo(-0.2 * s, -6.5 * s);
          ctx.quadraticCurveTo(0.8 * s, -9.5 * s, 0.6 * s + sway, -13 * s);
          ctx.stroke();
          ctx.restore();
        }
      }

      _drawSeaweeds(ctx, w, h, maxX, baseY, t, isDark, targetLayer) {
        const depth = Math.max(0, h - baseY - 3);
        if (depth < 6) return;
        for (const s of this.seaweeds) {
          if (s.layer !== targetLayer) continue;
          const sx = s.xRatio * w;
          if (sx > maxX) continue;
          const bh = depth * s.heightRatio;
          const sw1 = Math.sin(t * s.speed + s.phase) * 3.0;
          const sw2 = Math.sin(t * s.speed + s.phase - 0.9) * 4.8;
          const grad = ctx.createLinearGradient(sx, h, sx + sw2, h - bh);
          if (targetLayer === 0) {
            grad.addColorStop(0, isDark ? 'rgba(16, 185, 129, 0.14)' : 'rgba(13, 148, 136, 0.13)');
            grad.addColorStop(1, isDark ? 'rgba(52, 211, 153, 0.22)' : 'rgba(20, 184, 166, 0.20)');
          } else {
            grad.addColorStop(0, isDark ? 'rgba(5, 150, 105, 0.24)' : 'rgba(13, 148, 136, 0.22)');
            grad.addColorStop(1, isDark ? 'rgba(110, 231, 183, 0.38)' : 'rgba(16, 185, 129, 0.34)');
          }
          ctx.fillStyle = grad;
          ctx.beginPath();
          ctx.moveTo(sx - s.width * 0.5, h);
          ctx.bezierCurveTo(
            sx - s.width * 0.45 + sw1 * 0.5, h - bh * 0.35,
            sx - s.width * 0.25 + sw1 * 0.9, h - bh * 0.72,
            sx + sw2, h - bh
          );
          ctx.bezierCurveTo(
            sx + s.width * 0.35 + sw1 * 0.9, h - bh * 0.70,
            sx + s.width * 0.48 + sw1 * 0.5, h - bh * 0.34,
            sx + s.width * 0.5, h
          );
          ctx.closePath();
          ctx.fill();
        }
      }

      _drawBubbles(ctx, limitX, h, baseY, t, dt, isDark, isTall) {
        const span = Math.max(0, h - baseY - 4);
        if (span < 8 || limitX < 24) return;
        for (const b of this.bubbles) {
          b.yRatio -= b.speed * dt;
          const minYRatio = Math.max(0.08, (baseY + 4) / Math.max(1, h));
          if (b.yRatio < minYRatio) {
            b.yRatio = 0.94 + Math.random() * 0.04;
          }
          const bx = b.xRatio * limitX + Math.sin(t * b.swayFreq + b.phase) * b.swayAmp;
          const by = b.yRatio * h;
          if (by <= baseY + 2 || by >= h - 2 || bx < 6 || bx > limitX - 6) continue;
          const r = b.r * (isTall ? 1.0 : 0.72);

          ctx.save();
          ctx.beginPath();
          ctx.arc(bx, by, r, 0, Math.PI * 2);
          ctx.fillStyle = isDark ? 'rgba(186, 230, 253, 0.14)' : 'rgba(255, 255, 255, 0.32)';
          ctx.fill();
          ctx.lineWidth = 0.75;
          ctx.strokeStyle = isDark ? 'rgba(224, 242, 254, 0.42)' : 'rgba(255, 255, 255, 0.72)';
          ctx.stroke();

          // 左上角玻璃高光点
          ctx.beginPath();
          ctx.arc(bx - r * 0.35, by - r * 0.35, Math.max(0.35, r * 0.28), 0, Math.PI * 2);
          ctx.fillStyle = 'rgba(255, 255, 255, 0.85)';
          ctx.fill();
          ctx.restore();
        }
      }

      _drawParticles(ctx, limitX, h, baseY, t, dt, isDark) {
        if (h - baseY < 10 || limitX < 28) return;
        for (const p of this.particles) {
          p.xRatio += p.vx * dt;
          if (p.xRatio > 0.96) p.xRatio = 0.04;
          if (p.xRatio < 0.04) p.xRatio = 0.96;
          const px = p.xRatio * limitX;
          const py = baseY + (h - baseY) * (0.25 + 0.65 * p.yRatio) + Math.sin(t * 1.4 + p.phase) * 2.2;
          if (py <= baseY + 2 || py >= h - 2) continue;
          const twinkle = 0.28 + 0.26 * Math.sin(t * 2.4 + p.phase);
          ctx.fillStyle = isDark
            ? `rgba(186, 230, 253, ${twinkle})`
            : `rgba(255, 255, 255, ${Math.min(0.85, twinkle + 0.25)})`;
          ctx.beginPath();
          ctx.arc(px, py, p.r, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      _drawWave(ctx, h, limitX, baseY, phase, amp, freq, fillStyle) {
        ctx.beginPath();
        ctx.moveTo(0, h);
        for (let x = 0; x <= limitX; x += 3) {
          ctx.lineTo(x, baseY + Math.sin(x * freq + phase) * amp);
        }
        ctx.lineTo(limitX, h);
        ctx.closePath();
        ctx.fillStyle = fillStyle;
        ctx.fill();
      }

      _drawSurfaceShimmer(ctx, limitX, baseY, phase, amp, freq, strokeStyle) {
        if (limitX < 6) return;
        ctx.save();
        ctx.beginPath();
        for (let x = 0; x <= limitX; x += 3) {
          const y = baseY + Math.sin(x * freq + phase) * amp;
          if (x === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1.15;
        ctx.strokeStyle = strokeStyle;
        ctx.stroke();
        ctx.restore();
      }

      _drawFish(ctx, x, y, dir, pitch, scale, tailWag, fishCol, alpha) {
        ctx.save();
        ctx.translate(x, y);
        ctx.scale(dir * scale, scale);
        ctx.rotate(pitch);

        // 分叉柔光尾鳍 + 背鳍
        ctx.fillStyle = `rgba(${fishCol.fin}, ${Math.min(0.95, alpha * 0.82)})`;
        ctx.beginPath();
        ctx.moveTo(-3.2, 0);
        ctx.quadraticCurveTo(-5.8, -1.8 + tailWag * 0.35, -7.8, -3.2 + tailWag * 0.55);
        ctx.quadraticCurveTo(-5.9, tailWag * 0.18, -7.8, 3.2 + tailWag * 0.55);
        ctx.quadraticCurveTo(-5.8, 1.8 + tailWag * 0.35, -3.2, 0);
        ctx.closePath();
        ctx.fill();

        // 轻盈背鳍
        ctx.beginPath();
        ctx.moveTo(1.2, -2.5);
        ctx.quadraticCurveTo(-0.8, -4.4, -2.4, -2.0);
        ctx.closePath();
        ctx.fill();

        // 流线渐变鱼身
        const bodyGrad = ctx.createLinearGradient(6.2, -1.5, -4.2, 2.2);
        bodyGrad.addColorStop(0, `rgba(${fishCol.body}, ${alpha})`);
        bodyGrad.addColorStop(0.65, `rgba(${fishCol.fin}, ${alpha})`);
        bodyGrad.addColorStop(1, `rgba(${fishCol.belly}, ${Math.min(0.95, alpha * 0.92)})`);
        ctx.fillStyle = bodyGrad;
        ctx.beginPath();
        ctx.moveTo(6.2, 0);
        ctx.quadraticCurveTo(2.4, -3.4, -3.6, -1.2);
        ctx.quadraticCurveTo(-4.4, 0, -3.6, 1.2);
        ctx.quadraticCurveTo(2.4, 3.4, 6.2, 0);
        ctx.closePath();
        ctx.fill();

        // 柔光小眼睛
        ctx.fillStyle = 'rgba(255,255,255,0.92)';
        ctx.beginPath();
        ctx.arc(3.5, -0.65, 0.85, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = 'rgba(15,23,42,0.85)';
        ctx.beginPath();
        ctx.arc(3.75, -0.65, 0.42, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }

    class VerticalCylinderLiquid {
      constructor(canvas, { progress, theme, status }) {
        this.canvas = canvas;
        this.ctx = canvas.getContext('2d');
        this.targetProgress = progress;
        this.currProgress = progress;
        this.theme = theme;
        this.status = status || 'running';
        this._lastT = 0;
        this._w = 0;
        this._h = 0;
        this._dirtySize = true;
        this.bubbles = [
          { xRatio: 0.30, yRatio: 0.88, r: 0.95, speed: 0.24, phase: 0.4 },
          { xRatio: 0.64, yRatio: 0.62, r: 0.70, speed: 0.19, phase: 1.8 },
          { xRatio: 0.46, yRatio: 0.76, r: 0.80, speed: 0.22, phase: 3.1 },
        ];
      }
      bindCanvas(canvas) {
        if (this.canvas !== canvas) {
          this.canvas = canvas;
          this.ctx = canvas.getContext('2d');
        }
        this._dirtySize = true;
      }
      invalidateSize() {
        this._dirtySize = true;
      }
      setState(progress, theme, status) {
        this.targetProgress = progress;
        this.theme = theme;
        this.status = status || 'running';
      }
      draw(t) {
        const canvas = this.canvas;
        if (!canvas || !canvas.isConnected) return;
        if (this._dirtySize || this._w <= 0 || this._h <= 0) {
          const rect = canvas.getBoundingClientRect();
          if (!rect.width || !rect.height) return;
          this._w = rect.width;
          this._h = rect.height;
          this._dirtySize = false;
        }
        const dpr = window.devicePixelRatio || 1;
        const w = this._w, h = this._h;
        if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
          canvas.width = Math.round(w * dpr);
          canvas.height = Math.round(h * dpr);
        }
        const dt = this._lastT ? Math.min(0.05, Math.max(0.001, t - this._lastT)) : 0.016;
        this._lastT = t;

        this.currProgress += (this.targetProgress - this.currProgress) * 0.08;
        const fillRatio = this.status === 'done' ? 0.96 : Math.max(0.16, Math.min(0.95, this.currProgress));
        const baseY = h * (1 - fillRatio);
        const isDark = document.body.classList.contains('dark');

        const pal = this.theme === 'amber'
          ? (isDark
              ? { back: 'rgba(245, 158, 11, 0.34)', top: '#FCD34D', mid: '#F59E0B', bot: '#B45309',
                  rim: 'rgba(254, 243, 199, 0.78)', bub: 'rgba(254, 243, 199, 0.72)' }
              : { back: 'rgba(251, 191, 36, 0.32)', top: '#FDE68A', mid: '#FBBF24', bot: '#D97706',
                  rim: 'rgba(255, 255, 255, 0.88)', bub: 'rgba(255, 255, 255, 0.82)' })
          : (isDark
              ? { back: 'rgba(56, 189, 248, 0.32)', top: '#7DD3FC', mid: '#38BDF8', bot: '#1D4ED8',
                  rim: 'rgba(224, 242, 254, 0.78)', bub: 'rgba(224, 242, 254, 0.72)' }
              : { back: 'rgba(96, 165, 250, 0.28)', top: '#BAE6FD', mid: '#60A5FA', bot: '#2563EB',
                  rim: 'rgba(255, 255, 255, 0.92)', bub: 'rgba(255, 255, 255, 0.85)' });

        const ctx = this.ctx;
        ctx.save();
        ctx.scale(dpr, dpr);
        ctx.clearRect(0, 0, w, h);

        // 后层微透水波
        ctx.beginPath();
        ctx.moveTo(0, h);
        for (let x = 0; x <= w; x += 2) {
          ctx.lineTo(x, baseY - 0.8 + Math.sin(x * 0.26 + t * 1.8) * 1.0);
        }
        ctx.lineTo(w, h);
        ctx.closePath();
        ctx.fillStyle = pal.back;
        ctx.fill();

        // 前层立体纵向渐变液柱
        const vGrad = ctx.createLinearGradient(0, Math.max(0, baseY - 2), 0, h);
        vGrad.addColorStop(0, pal.top);
        vGrad.addColorStop(0.45, pal.mid);
        vGrad.addColorStop(1, pal.bot);

        ctx.beginPath();
        ctx.moveTo(0, h);
        for (let x = 0; x <= w; x += 2) {
          ctx.lineTo(x, baseY + 0.4 + Math.sin(x * 0.30 - t * 2.4) * 1.1);
        }
        ctx.lineTo(w, h);
        ctx.closePath();
        ctx.fillStyle = vGrad;
        ctx.fill();

        // 圆柱横向弧面暗边（加深立体感）
        const sideGrad = ctx.createLinearGradient(0, 0, w, 0);
        sideGrad.addColorStop(0, 'rgba(255,255,255,0.16)');
        sideGrad.addColorStop(0.32, 'rgba(255,255,255,0.0)');
        sideGrad.addColorStop(0.75, 'rgba(15,23,42,0.06)');
        sideGrad.addColorStop(1, 'rgba(15,23,42,0.18)');
        ctx.fillStyle = sideGrad;
        ctx.fillRect(0, baseY, w, h - baseY);

        // 晶莹弯月面液面高光线
        ctx.beginPath();
        for (let x = 0; x <= w; x += 2) {
          const y = baseY + 0.4 + Math.sin(x * 0.30 - t * 2.4) * 1.1;
          if (x === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.lineWidth = 1.0;
        ctx.strokeStyle = pal.rim;
        ctx.stroke();

        // 上升玻璃气泡
        const minY = Math.max(0.10, (baseY + 4) / Math.max(1, h));
        for (const b of this.bubbles) {
          b.yRatio -= b.speed * dt;
          if (b.yRatio < minY) b.yRatio = 0.92 + Math.random() * 0.05;
          const bx = b.xRatio * w + Math.sin(t * 2.6 + b.phase) * 0.7;
          const by = b.yRatio * h;
          if (by <= baseY + 3 || by >= h - 3) continue;
          ctx.beginPath();
          ctx.arc(bx, by, b.r, 0, Math.PI * 2);
          ctx.strokeStyle = pal.bub;
          ctx.lineWidth = 0.75;
          ctx.stroke();
          ctx.beginPath();
          ctx.arc(bx - b.r * 0.32, by - b.r * 0.32, Math.max(0.3, b.r * 0.28), 0, Math.PI * 2);
          ctx.fillStyle = '#FFFFFF';
          ctx.fill();
        }
        ctx.restore();
      }
    }

    function esc(s) {
      return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
    }

    function jsAttr(s) {
      return esc(
        String(s ?? '')
          .replace(/\\/g, '\\\\')
          .replace(/'/g, "\\'")
          .replace(/\r/g, '\\r')
          .replace(/\n/g, '\\n')
      );
    }

    function ico(kind, cls = '') {
      const paths = {
        chev_up: '<path d="M4 10l4-4 4 4"/>',
        chev_down: '<path d="M4 6l4 4 4-4"/>',
        close: '<path d="M4 4l8 8M12 4l-8 8"/>',
        folder: '<path d="M2 4.5v7.5h12V5.5H8L6.5 4H2.5z"/>',
        archive: '<path d="M3 4h10v2H3zM4 6h8v7H4zM6.5 9h3"/>',
        restore: '<path d="M12 8a4.5 4.5 0 1 1-1.3-3.2M12 3v3H9"/>',
        layers: '<path d="M8 2L2 5l6 3 6-3-6-3zM2 8l6 3 6-3M2 11l6 3 6-3"/>',
        copy: '<rect x="5" y="5" width="8" height="8" rx="1.5"/><path d="M3 11V3.5A1.5 1.5 0 0 1 4.5 2H11"/>',
        zoom: '<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5L14 14"/>',
        check: '<path d="M3.5 8.5l3 3 6-6.5"/>',
        sun: '<circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1"/>',
        moon: '<path d="M13.5 9.8A5.5 5.5 0 0 1 6.2 2.5a5.5 5.5 0 1 0 7.3 7.3z"/>',
      };
      return `<svg class="ico ${cls}" viewBox="0 0 16 16">${paths[kind] || ''}</svg>`;
    }

    const SYS_SVG = {
      cx_complex:  '<polygon class="duo-fill" points="8,2 14,5.2 8,8.4 2,5.2"/><path d="M8 2L2 5.2 8 8.4l6-3.2L8 2z"/><path d="M2 8.2l6 3.2 6-3.2"/><path d="M2 11.2L8 14.4l6-3.2"/>',
      cx_targeted: '<circle class="duo-fill" cx="8" cy="8" r="5.2"/><circle cx="8" cy="8" r="5.2"/><circle cx="8" cy="8" r="1.6" fill="currentColor" stroke="none"/><path d="M8 1.5v1.8M8 12.7v1.8M1.5 8h1.8M12.7 8h1.8"/>',
      cx_light:    '<path class="duo-fill" d="M9.2 1.8L3.4 9.2h4.2l-.8 5L12.6 6.8H8.4l.8-5z"/><path d="M9.2 1.8L3.4 9.2h4.2l-.8 5L12.6 6.8H8.4l.8-5z"/>',

      mode_real:   '<circle class="duo-fill" cx="8" cy="8" r="6"/><circle cx="8" cy="8" r="6"/><path d="M6.6 5.6L11 8l-4.4 2.4V5.6z" fill="currentColor" stroke="none"/>',
      mode_sim:    '<path class="duo-fill" d="M4.8 9.8h6.4l1.1 2.2a1.3 1.3 0 0 1-1.2 1.9H4.9a1.3 1.3 0 0 1-1.2-1.9l1.1-2.2z"/><path d="M6 2.2h4M6.8 2.2v3.6L3.7 12a1.3 1.3 0 0 0 1.2 1.9h6.2a1.3 1.3 0 0 0 1.2-1.9L9.2 5.8V2.2"/><path d="M5 10h6"/>',
      mode_repair: '<path class="duo-fill" d="M11.8 2.5a3.3 3.3 0 0 0-4.1 4.4L3 11.6a1.4 1.4 0 0 0 2 2l4.7-4.7a3.3 3.3 0 0 0 4.4-4.1l-2.1 2.1-2-2 1.8-2.4z"/><path d="M11.8 2.5a3.3 3.3 0 0 0-4.1 4.4L3 11.6a1.4 1.4 0 0 0 2 2l4.7-4.7a3.3 3.3 0 0 0 4.4-4.1l-2.1 2.1-2-2 1.8-2.4z"/>',

      st_plan_wait:'<path class="duo-fill" d="M3.5 2.2h6.2l3 3v8.6a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V3.2a1 1 0 0 1 1-1z"/><path d="M9.5 2.2H4a1.2 1.2 0 0 0-1.2 1.2v9.2A1.2 1.2 0 0 0 4 13.8h8a1.2 1.2 0 0 0 1.2-1.2V5.8L9.5 2.2z"/><path d="M9.5 2.2v3.6h3.7"/><path d="M6.4 8.2a1.6 1.6 0 1 1 2.2 1.4c-.4.2-.6.5-.6 1"/><circle cx="8" cy="12.1" r="0.6" fill="currentColor" stroke="none"/>',
      st_attn:     '<path class="duo-fill" d="M8 2.2a4.2 4.2 0 0 0-4.2 4.2v2.4L2.6 11h10.8l-1.2-2.2V6.4A4.2 4.2 0 0 0 8 2.2z"/><path d="M8 2.2a4.2 4.2 0 0 0-4.2 4.2v2.4L2.6 11h10.8l-1.2-2.2V6.4A4.2 4.2 0 0 0 8 2.2z"/><path d="M6.6 11a1.5 1.5 0 0 0 2.8 0"/>',
      st_paused:   '<circle class="duo-fill" cx="8" cy="8" r="6"/><circle cx="8" cy="8" r="6"/><path d="M6.4 5.6v4.8M9.6 5.6v4.8" stroke-width="1.9"/>',
      st_failed:   '<path class="duo-fill" d="M7.1 2.8L2 12a1.1 1.1 0 0 0 1 1.6h10a1.1 1.1 0 0 0 1-1.6L8.9 2.8a1.1 1.1 0 0 0-1.8 0z"/><path d="M7.1 2.8L2 12a1.1 1.1 0 0 0 1 1.6h10a1.1 1.1 0 0 0 1-1.6L8.9 2.8a1.1 1.1 0 0 0-1.8 0z"/><path d="M8 6.2v3"/><circle cx="8" cy="11.3" r="0.65" fill="currentColor" stroke="none"/>',
      st_stopped:  '<circle class="duo-fill" cx="8" cy="8" r="6"/><circle cx="8" cy="8" r="6"/><rect x="5.6" y="5.6" width="4.8" height="4.8" rx="1" fill="currentColor" stroke="none"/>',
      st_sim_done: '<path class="duo-fill" d="M4.8 9.6h6.4l1.1 2.4a1.3 1.3 0 0 1-1.2 1.9H4.9a1.3 1.3 0 0 1-1.2-1.9l1.1-2.4z"/><path d="M6 2.2h4M6.8 2.2v3.4L3.7 12a1.3 1.3 0 0 0 1.2 1.9h6.2a1.3 1.3 0 0 0 1.2-1.9L9.2 5.6V2.2"/><path d="M6 10.6l1.3 1.3 2.7-2.8"/>',
      st_done:     '<circle class="duo-fill" cx="8" cy="8" r="6"/><circle cx="8" cy="8" r="6"/><path d="M5.4 8.2l1.8 1.8 3.5-3.8"/>',
      st_signed:   '<path class="duo-fill" d="M8 1.8l5 2v4.1c0 3.2-2.1 5.3-5 6.3-2.9-1-5-3.1-5-6.3V3.8l5-2z"/><path d="M8 1.8l5 2v4.1c0 3.2-2.1 5.3-5 6.3-2.9-1-5-3.1-5-6.3V3.8l5-2z"/><path d="M5.5 8.1l1.7 1.7 3.4-3.6"/>',
      st_active:   '<circle class="duo-fill" cx="8" cy="8" r="5.6"/><circle cx="8" cy="8" r="5.6"/><circle cx="8" cy="8" r="2.2" fill="currentColor" stroke="none"/>',

      ss_confirmed:'<path d="M2.2 8.4l2.4 2.4 5-5.2M7.6 10.8l5.8-6"/>',
      ss_pending_q:'<circle class="duo-fill" cx="8" cy="8" r="5.8"/><circle cx="8" cy="8" r="5.8"/><path d="M6.4 6.5a1.6 1.6 0 1 1 2.2 1.4c-.4.2-.6.5-.6 1"/><circle cx="8" cy="11.3" r="0.6" fill="currentColor" stroke="none"/>',
      ss_waiting:  '<circle class="duo-fill" cx="8" cy="8" r="5.8"/><circle cx="8" cy="8" r="5.8"/><path d="M8 5v3.2l2.1 1.3"/>',
      ss_running:  '<circle class="duo-fill" cx="8" cy="8" r="5.8"/><path d="M8 2.2a5.8 5.8 0 1 1-4.9 2.7"/><circle cx="8" cy="8" r="2" fill="currentColor" stroke="none"/>',
      ss_done:     '<circle class="duo-fill" cx="8" cy="8" r="5.8"/><circle cx="8" cy="8" r="5.8"/><path d="M5.4 8.2l1.8 1.8 3.5-3.8"/>',
      ss_failed:   '<circle class="duo-fill" cx="8" cy="8" r="5.8"/><circle cx="8" cy="8" r="5.8"/><path d="M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4"/>',
      bpa_shield:  '<path class="duo-fill" d="M8 1.8l5 2v4.1c0 3.2-2.1 5.3-5 6.3-2.9-1-5-3.1-5-6.3V3.8l5-2z"/><path d="M8 1.8l5 2v4.1c0 3.2-2.1 5.3-5 6.3-2.9-1-5-3.1-5-6.3V3.8l5-2z"/><path d="M8 5.4v3"/><circle cx="8" cy="10.7" r="0.65" fill="currentColor" stroke="none"/>',
    };

    const PBI_SVG = {
      measure:           '<rect x="3" y="1.8" width="10" height="12.4" rx="2"/><rect x="4.8" y="3.6" width="6.4" height="2.3" rx="0.6"/><circle cx="6.1" cy="8.7" r="0.85" fill="currentColor" stroke="none"/><circle cx="9.9" cy="8.7" r="0.85" fill="currentColor" stroke="none"/><circle cx="6.1" cy="11.5" r="0.85" fill="currentColor" stroke="none"/><circle cx="9.9" cy="11.5" r="0.85" fill="currentColor" stroke="none"/>',
      calculation_group: '<rect x="2" y="1.6" width="9" height="11" rx="1.8"/><rect x="3.6" y="3.3" width="5.8" height="2" rx="0.5"/><circle cx="5.1" cy="7.6" r="0.8" fill="currentColor" stroke="none"/><circle cx="8" cy="7.6" r="0.8" fill="currentColor" stroke="none"/><circle cx="5.1" cy="10.2" r="0.8" fill="currentColor" stroke="none"/><circle cx="8" cy="10.2" r="0.8" fill="currentColor" stroke="none"/><path d="M13.2 4.6v7.8a2 2 0 0 1-2 2H5.2"/>',
      column:            '<rect x="4.8" y="2" width="6.4" height="12" rx="1.3"/><rect x="4.8" y="2" width="6.4" height="3.1" rx="1" fill="currentColor" opacity="0.24" stroke="none"/><path d="M4.8 5.1h6.4M4.8 8.1h6.4M4.8 11.1h6.4"/>',
      table:             '<rect x="2" y="2.2" width="12" height="11.6" rx="1.5"/><rect x="2" y="2.2" width="12" height="3.4" rx="1.2" fill="currentColor" opacity="0.22" stroke="none"/><path d="M2 5.6h12M2 9.6h12M6.2 5.6v8.2M10.2 5.6v8.2"/>',
      relationship:      '<rect x="1.8" y="2.2" width="4.6" height="4" rx="0.8"/><rect x="9.6" y="9.8" width="4.6" height="4" rx="0.8"/><path d="M6.4 4.2H9a1 1 0 0 1 1 1v3.4"/><path d="M8.4 7.3L10 8.9l1.6-1.6"/>',
      hierarchy:         '<rect x="2.2" y="2" width="4.4" height="2.7" rx="0.6"/><rect x="8.8" y="6.6" width="5" height="2.7" rx="0.6"/><rect x="8.8" y="11.3" width="5" height="2.7" rx="0.6"/><path d="M4.4 4.7v8h4.4M4.4 8h4.4"/>',
      partition:         '<ellipse cx="8" cy="3.8" rx="5.4" ry="1.8"/><path d="M2.6 3.8v8.4c0 1 2.4 1.8 5.4 1.8s5.4-.8 5.4-1.8V3.8"/><path d="M2.6 8c0 1 2.4 1.8 5.4 1.8s5.4-.8 5.4-1.8"/>',
      role:              '<circle cx="6.6" cy="5.2" r="2.3"/><path d="M2.2 13.4c.4-2.4 2.1-3.7 4.4-3.7 1 0 1.9.3 2.6.8"/><rect x="9.8" y="9.4" width="4.2" height="4" rx="0.8"/><path d="M10.8 9.4V8.3a1.1 1.1 0 0 1 2.2 0v1.1"/>',
      parameter:         '<path d="M2.2 5h11.6M2.2 11h11.6"/><circle cx="6" cy="5" r="1.7" fill="var(--card-bg)"/><circle cx="10.4" cy="11" r="1.7" fill="var(--card-bg)"/>',
      page:              '<path d="M3.8 2h5.4l3 3v9H3.8V2z"/><path d="M9.2 2v3h3"/>',
      visual:            '<path d="M3 13V8.4M8 13V4.2M13 13V6.4M2 13h12"/>',
      filter:            '<path d="M2.2 3h11.6l-4.4 5.2v4.6l-2.8-1.3V8.2L2.2 3z"/>',
      bookmark:          '<path d="M4 2.2h8v11.6L8 11l-4 2.8V2.2z"/>',
      _default:          '<rect x="3" y="3" width="10" height="10" rx="2"/><circle cx="8" cy="8" r="1.8" fill="currentColor" stroke="none"/>',
    };

    const PBI_KIND_ZH = {
      measure: '度量值', calculation_group: '计算组', column: '列', table: '表',
      relationship: '关系', hierarchy: '层级结构', partition: '分区', role: 'RLS 角色',
      parameter: '参数', page: '报表页', visual: '视觉对象', filter: '筛选器', bookmark: '书签',
    };

    const PBI_SUB_SVG = {
      add:    '<path d="M5 1.8v6.4M1.8 5h6.4"/>',
      modify: '<path d="M6.8 1.8l1.4 1.4-4.7 4.7-1.7.3.3-1.7 4.7-4.7z"/>',
      remove: '<path d="M2.4 2.4l5.2 5.2M7.6 2.4L2.4 7.6"/>',
      amend:  '<polygon points="5,1 6.1,3.7 9,4.2 6.8,6.1 7.4,9 5,7.5 2.6,9 3.2,6.1 1,4.2 3.9,3.7" fill="#FFFFFF" stroke="none"/>',
    };

    function sysIco(name, tone, tip, opts = {}) {
      const num = opts.num != null && opts.num !== '' ? String(opts.num) : '';
      const cls = ['sys-ico', tone || 'slate', opts.sm ? 'sm' : '', num ? 'has-num' : '', opts.extraCls || ''].filter(Boolean).join(' ');
      return `<span class="${cls}" aria-label="${esc(tip)}"><svg viewBox="0 0 16 16">${SYS_SVG[name] || ''}</svg>${num ? `<span>${esc(num)}</span>` : ''}</span>`;
    }

    function pbiObjIcon(kind, action, amended, kindLabel) {
      const mainPath = PBI_SVG[kind] || PBI_SVG._default;
      const actKey = ['add', 'modify', 'remove'].includes(action) ? action : 'modify';
      const actLbl = { add: '新增', modify: '修改', remove: '删除' }[action] || action || '变更';
      const zh = PBI_KIND_ZH[kind];
      const kindTxt = zh ? `${zh} (${kindLabel || kind})` : (kindLabel || kind || '模型对象');
      const tip = `${actLbl} · ${kindTxt}${amended ? ' · 执行中临时增补' : ''}`;
      const supHtml = amended
        ? `<span class="pbi-sup"><svg viewBox="0 0 10 10">${PBI_SUB_SVG.amend}</svg></span>`
        : '';
      return `<span class="pbi-obj" aria-label="${esc(tip)}"><svg class="pbi-main" viewBox="0 0 16 16">${mainPath}</svg><span class="pbi-sub ${actKey}"><svg viewBox="0 0 10 10">${PBI_SUB_SVG[actKey]}</svg></span>${supHtml}</span>`;
    }

    function mountAquas(list, prefix) {
      const nowSec = performance.now() * 0.001;
      for (const s of list) {
        const key = prefix + '::' + s.key;
        const canvas = document.querySelector(`canvas[data-aqua="${CSS.escape(key)}"]`);
        if (!canvas) continue;
        if (!aquas[key]) {
          aquas[key] = new LiquidAquarium(canvas, s.aqua);
        } else {
          aquas[key].bindCanvas(canvas);
          aquas[key].setState(s.aqua.progress, s.aqua.level, s.aqua.fishCount, s.aqua.theme);
        }
        aquas[key].draw(nowSec);
      }
      for (const k of Object.keys(aquas)) {
        if (!aquas[k].canvas || !aquas[k].canvas.isConnected) delete aquas[k];
      }
    }

    function mountCylinders(list) {
      const nowSec = performance.now() * 0.001;
      for (const s of list) {
        const key = 'cyl::' + s.key;
        const canvas = document.querySelector(`canvas[data-cyl="${CSS.escape(key)}"]`);
        if (!canvas) continue;
        if (!cyls[key]) {
          cyls[key] = new VerticalCylinderLiquid(canvas, { progress: s.aqua.progress, theme: s.aqua.theme, status: s.status });
        } else {
          cyls[key].bindCanvas(canvas);
          cyls[key].setState(s.aqua.progress, s.aqua.theme, s.status);
        }
        cyls[key].draw(nowSec);
      }
      for (const k of Object.keys(cyls)) {
        if (!cyls[k].canvas || !cyls[k].canvas.isConnected) delete cyls[k];
      }
    }

    function handleCardClick(e, key) {
      if (suppressNextClick) {
        suppressNextClick = false;
        return;
      }
      if (key && bridge && bridge.selectTask) {
        bridge.selectTask(key);
      }
      bridge && bridge.toggleCollapse();
    }

    function handleCylClick(e) {
      if (suppressNextClick) {
        suppressNextClick = false;
        return;
      }
      bridge && bridge.undockFromEdge();
    }

    function renderEdgeDocked(state) {
      const shell = document.getElementById('shell');
      shell.className = 'shell edge-docked';
      const items = (state.edge_sessions || []).slice(0, 2);
      const list = items.length ? items : [{
        key: 'idle',
        title: 'PBI Workbench · 就绪',
        status: 'running',
        checklist_done: 0,
        checklist_total: 0,
        active_step: { title: (state.unarchived_count ? `${state.unarchived_count} 项任务待归档` : '拖拽恢复胶囊') },
        aqua: { progress: 0.25, theme: 'blue' },
      }];

      const html = list.map(s => {
        const key = 'cyl::' + s.key;
        const toneCls = s.aqua && s.aqua.theme === 'amber' ? 'amber' : '';
        const stepTitle = s.active_step ? s.active_step.title : (s.focus_text || s.current_text || '');
        const countStr = s.checklist_total > 0 ? ` (${s.checklist_done}/${s.checklist_total})` : '';
        const tip = `${s.title} · ${stepTitle}${countStr}`;
        return `
          <div class="cyl-pill ${toneCls}" title="${esc(tip)}" aria-label="${esc(tip)}" onmousedown="startDrag(event)" onclick="handleCylClick(event)">
            <canvas class="cyl-canvas" data-cyl="${esc(key)}"></canvas>
          </div>`;
      }).join('');

      shell.innerHTML = `<div class="edge-stack">${html}</div>`;
      mountCylinders(list);
    }

    function stepIco(status) {
      if (status === 'done') {
        return `<svg class="gh-step-ico" viewBox="0 0 16 16" fill="none"><circle cx="8" cy="8" r="6.2" stroke="#059669" stroke-width="1.4" fill="rgba(16,185,129,0.12)"/><path d="M5.2 8.2l2 2 3.8-4.2" stroke="#059669" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
      }
      if (status === 'in_progress') {
        return `<svg class="gh-step-ico" viewBox="0 0 16 16" fill="none"><circle cx="8" cy="8" r="6.2" stroke="#2563EB" stroke-width="1.7" fill="rgba(37,99,235,0.10)"/><circle cx="8" cy="8" r="2.5" fill="#2563EB"/></svg>`;
      }
      if (status === 'failed') {
        return `<svg class="gh-step-ico" viewBox="0 0 16 16" fill="none"><circle cx="8" cy="8" r="6.2" stroke="#DC2626" stroke-width="1.5" fill="rgba(220,38,38,0.10)"/><path d="M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4" stroke="#DC2626" stroke-width="1.5" stroke-linecap="round"/></svg>`;
      }
      if (status === 'skipped') {
        return `<svg class="gh-step-ico" viewBox="0 0 16 16" fill="none"><circle cx="8" cy="8" r="6.2" stroke="#94A3B8" stroke-width="1.3"/><path d="M5.4 8h5.2" stroke="#94A3B8" stroke-width="1.4" stroke-linecap="round"/></svg>`;
      }
      return `<svg class="gh-step-ico" viewBox="0 0 16 16" fill="none"><circle cx="8" cy="8" r="6.2" stroke="#94A3B8" stroke-width="1.3" opacity="0.65"/></svg>`;
    }

    function renderCollapsed(state, unfold = false) {
      const shell = document.getElementById('shell');
      const live = state.collapsed_sessions || state.live_sessions || [];
      const animCls = unfold ? ' capsule-unfold' : '';
      if (live.length === 0) {
        shell.className = 'shell collapsed-idle' + animCls;
        const cnt = state.unarchived_count || 0;
        const txt = cnt ? `${cnt} 项任务待归档` : 'PBI Workbench · 就绪';
        const dotCol = cnt ? '#D97706' : '#059669';
        shell.innerHTML = `
          <div class="idle-pill" ondblclick="bridge.toggleCollapse()" onmousedown="startDrag(event)">
            <div class="pbi-orb"><i></i><i></i><i></i></div>
            <span style="font-size:12px;font-weight:600;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(txt)}</span>
            <span style="width:7px;height:7px;border-radius:50%;background:${dotCol};flex-shrink:0;"></span>
            <button class="ico-btn" onclick="event.stopPropagation();bridge.toggleCollapse()" aria-label="展开工作台">${ico('chev_down')}</button>
            <button class="ico-btn" onclick="event.stopPropagation();bridge.hideToTray()" aria-label="最小化到托盘">${ico('close')}</button>
          </div>`;
        return;
      }

      shell.className = 'shell collapsed-hud' + animCls;
      const failCnt = live.filter(s => s.status === 'failed' || s.has_failed_phase).length;
      const attnCnt = live.filter(s => s.needs_attention).length;
      const runningCnt = live.filter(s => s.status === 'running' && !s.has_failed_phase).length;
      const badge = failCnt
        ? sysIco('st_failed', 'red', `${failCnt} 项任务执行异常`, { num: failCnt })
        : (attnCnt
            ? sysIco('st_attn', 'amber', `${attnCnt} 项任务待处理`, { num: attnCnt })
            : (runningCnt
                ? sysIco('st_active', 'green', `${runningCnt} 项任务进行中`, { num: runningCnt })
                : sysIco('st_done', 'green', '全部任务已完成')));

      const rowsHtml = live.map(s => {
        const key = 'cap::' + s.key;
        const kEsc = esc(s.key);
        const kJs = jsAttr(s.key);
        const chkDone = s.checklist_done || 0;
        const chkTotal = s.checklist_total || 0;
        const stepFraction = chkTotal > 0 ? `${chkDone}/${chkTotal}` : `${Math.round(s.aqua.progress * 100)}%`;

        let rightTag = `<span class="mono" data-timer="${kEsc}" style="font-size:11px;color:var(--sub);">${esc(s.elapsed_str)}</span>`;
        if (s.status === 'failed' || s.has_failed_phase) {
          rightTag = sysIco('st_failed', 'red', '执行异常');
        } else if (s.status === 'paused') {
          rightTag = sysIco('st_paused', 'amber', '已暂停');
        } else if (s.awaiting_plan_confirmation) {
          rightTag = sysIco('st_plan_wait', 'amber', '待确认方案');
        } else if (s.has_manual) {
          rightTag = sysIco('st_attn', 'amber', '◌ 待人工确认');
        } else if (s.needs_attention) {
          rightTag = sysIco('st_attn', 'amber', '待处理');
        } else if (s.status === 'done') {
          rightTag = s.visual_verified
            ? sysIco('st_signed', 'green', '已签收交付')
            : sysIco('st_done', 'green', '已完成');
        } else if (s.status === 'simulated') {
          rightTag = sysIco('st_sim_done', 'amber', '模拟完成');
        }

        const archiveBtn = s.can_archive
          ? `<button class="ico-btn" style="width:20px;height:20px;" onclick="event.stopPropagation();bridge.archiveTask('${kEsc}')" aria-label="归档">${ico('archive')}</button>`
          : '';

        const active = s.active_step;
        const stepIcoHtml = active ? stepIco(active.status) : '';
        const stepTitle = active ? active.title : (s.focus_text || s.current_text);

        const cxCls = ['complex', 'targeted', 'light'].includes(s.complexity) ? s.complexity : 'complex';
        const cxIcoName = cxCls === 'targeted' ? 'cx_targeted' : (cxCls === 'light' ? 'cx_light' : 'cx_complex');
        const cxTone = cxCls === 'targeted' ? 'cyan' : (cxCls === 'light' ? 'slate' : 'purple');
        const cxBadge = sysIco(cxIcoName, cxTone, `任务复杂度：${s.complexity_label || '完整流'}`, { sm: true, extraCls: `cx-dot ${cxCls}` });

        return `
          <div class="gh-item${s.selected ? ' selected' : ''}" onclick="handleCardClick(event, '${kJs}')">
            <canvas class="aqua-canvas" data-aqua="${esc(key)}" style="inset:0;width:100%;height:100%;border-radius:14px;"></canvas>
            <div class="gh-r1">
              ${cxBadge}
              <span style="flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(s.title)}</span>
              ${rightTag}
              ${archiveBtn}
            </div>
            <div class="gh-r2">
              <span style="display:flex;align-items:center;gap:6px;min-width:0;flex:1;">
                ${stepIcoHtml}
                <span style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:600;color:var(--ink);">${esc(stepTitle)}</span>
              </span>
              <span class="gh-step-count mono">${esc(stepFraction)}</span>
            </div>
          </div>`;
      }).join('');

      const wrapCls = live.length <= 3 ? 'hud-wrap no-scroll' : 'hud-wrap';
      shell.innerHTML = `
        <div class="${wrapCls}" onmousedown="startDrag(event)" ondblclick="bridge.toggleCollapse()">
          <div class="hud-head">
            <div class="pbi-orb" style="width:18px;height:18px;"><i></i><i></i><i></i></div>
            <span style="font-size:12px;font-weight:700;flex:1;">PBI Workbench</span>
            ${badge}
            <button class="ico-btn" onclick="event.stopPropagation();bridge.toggleCollapse()" aria-label="展开工作台">${ico('chev_down')}</button>
            <button class="ico-btn" onclick="event.stopPropagation();bridge.hideToTray()" aria-label="最小化到托盘">${ico('close')}</button>
          </div>
          ${rowsHtml}
        </div>`;
      mountAquas(live, 'cap');
    }

    function renderCardHtml(s, isArchive) {
      const k = esc(s.key);
      let badgeHtml = '';
      if (s.status === 'failed' || s.has_failed_phase) {
        badgeHtml = sysIco('st_failed', 'red', '任务状态：执行异常');
      } else if (s.status === 'paused') {
        badgeHtml = sysIco('st_paused', 'amber', '任务状态：已暂停');
      } else if (s.status === 'cancelled') {
        badgeHtml = sysIco('st_stopped', 'red', '任务状态：已停止');
      } else if (s.status === 'simulated') {
        badgeHtml = sysIco('st_sim_done', 'amber', '任务状态：模拟完成');
      } else if (s.has_manual) {
        badgeHtml = sysIco('st_attn', 'amber', '任务状态：◌ 待人工确认');
      } else if (s.status === 'done') {
        badgeHtml = sysIco(
          s.visual_verified ? 'st_signed' : 'st_done',
          'green',
          '任务状态：' + (s.visual_verified ? '已签收交付' : '已完成')
        );
      } else if (s.awaiting_plan_confirmation) {
        badgeHtml = sysIco('st_plan_wait', 'amber', '任务状态：待确认方案');
      } else {
        const mInfo = {
          simulation: ['mode_sim', 'amber', '执行模式：模拟演练'],
          repair:     ['mode_repair', 'blue', '执行模式：修复执行'],
          real:       ['mode_real', 'green', '执行模式：真实执行'],
        }[s.task_mode] || ['mode_real', 'green', '执行模式：真实执行'];
        badgeHtml = sysIco(mInfo[0], mInfo[1], mInfo[2]);
      }
      const cxKey = ['complex', 'targeted', 'light'].includes(s.complexity) ? s.complexity : 'complex';
      const cxIcoName = cxKey === 'targeted' ? 'cx_targeted' : (cxKey === 'light' ? 'cx_light' : 'cx_complex');
      const cxTone = cxKey === 'targeted' ? 'cyan' : (cxKey === 'light' ? 'slate' : 'purple');
      const cxChipHtml = sysIco(cxIcoName, cxTone, `任务复杂度：${s.complexity_label || '完整流'}`);

      const actionsHtml = isArchive
        ? `<button class="ico-btn" onclick="bridge.restoreTask('${k}')" aria-label="恢复">${ico('restore')}</button>
           <button class="ico-btn danger" onclick="bridge.hideTask('${k}')" aria-label="移除">${ico('close')}</button>`
        : (s.can_archive ? `<button class="ico-btn" onclick="bridge.archiveTask('${k}')" aria-label="归档">${ico('archive')}</button>` : '');

      const trackBtns = s.phases.map(p => {
        const cls = ['phase-btn'];
        if (p.status === 'done') cls.push('done');
        else if (p.status === 'failed') cls.push('fail');
        else if (['manual', 'review'].includes(p.status)) cls.push('attn');
        else if (p.status === 'running') cls.push('run');
        if (s.expanded && p.id === s.selected_phase) cls.push('selected');
        let txt = p.title;
        if (p.id === 'model' && s.total_steps > 0 && (p.status === 'running' || p.status === 'done')) {
          txt = `${p.title} ${s.done_steps}/${s.total_steps}`;
        }
        if (p.status === 'done') txt = `✓ ${txt}`;
        else if (p.status === 'failed') txt = `✕ ${txt}`;
        else if (p.status === 'manual') txt = `◌ ${txt}`;
        return `<button class="${cls.join(' ')}" aria-label="${esc(p.title)}" onclick="bridge.selectPhase('${k}','${esc(p.id)}')"><span>${esc(txt)}</span></button>`;
      }).join('');

      let detailHtml = '';
      if (s.expanded && s.selected_phase) {
        const ph = s.phases.find(p => p.id === s.selected_phase);
        if (ph) {
          let alertHtml = '';
          if (s.status === 'failed' || s.has_failed_phase) {
            const failedPh = s.phases.find(p => p.status === 'failed');
            const failTitle = failedPh ? failedPh.title : '当前阶段';
            alertHtml = `
              <div class="glass-alert danger">
                <span>${esc(failTitle)} 检查或执行失败，请处理异常后再继续下一步</span>
                <button class="glass-btn" onclick="bridge.copyText('${esc(s.item_id)}')">复制编号</button>
              </div>`;
          } else if (s.status === 'paused') {
            alertHtml = `
              <div class="glass-alert">
                <span>任务已暂停，请回 Agent 对话确认恢复或停止</span>
                <button class="glass-btn" onclick="bridge.copyText('${esc(s.item_id)}')">复制编号</button>
              </div>`;
          } else if (s.awaiting_plan_confirmation) {
            const msg = s.pending_decisions_count > 0
              ? `方案有 ${s.pending_decisions_count} 项待确认，请回 Agent 对话确认或修改`
              : '方案已就绪，请回 Agent 对话确认执行或修改';
            alertHtml = `
              <div class="glass-alert">
                <span>${esc(msg)}</span>
                <button class="glass-btn" onclick="bridge.copyText('${esc(s.item_id)}')">复制编号</button>
              </div>`;
          } else if (s.complexity_notice) {
            alertHtml = `
              <div class="glass-alert" style="background:rgba(237,233,254,0.68);color:#5B21B6;border-color:rgba(139,92,246,0.28);">
                <span>${esc(s.complexity_notice)}</span>
              </div>`;
          }

          let inner = '';
          const stMap = { pending: '待执行', running: '进行中', done: '已完成', failed: '失败', manual: '待签收' };
          if (ph.time || ph.status !== 'pending') {
            inner += `
              <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
                <span style="font-weight:700;color:var(--ink);">${esc(ph.title)} · ${stMap[ph.status] || esc(ph.status)}</span>
                <span class="mono" style="font-size:10px;color:var(--sub);">${esc(ph.time)}</span>
              </div>`;
          }
          if (ph.summary_lines && ph.summary_lines.length) {
            inner += `<div style="font-size:11px;color:var(--body);">${esc(ph.summary_lines.join(' · '))}</div>`;
          }
          if (ph.id === 'env' && ph.docs && ph.docs.length) {
            inner += `<div style="display:flex;gap:6px;flex-wrap:wrap;">${ph.docs.map(d => `<span class="g-chip">${esc(d)}</span>`).join('')}</div>`;
          }
          if (ph.reason) {
            inner += `<div style="background:#FEE2E2;color:#DC2626;border-radius:8px;padding:6px 9px;font-size:11px;font-weight:600;">${esc(ph.reason)}</div>`;
          }
          if (ph.categories && ph.categories.length) {
            inner += ph.categories.map(cat => {
              const stepsHtml = cat.open ? cat.steps.map(st => {
                const stIcoMap = {
                  planned_confirmed: ['ss_confirmed', 'green', '步骤状态：方案已确认'],
                  planned_pending:   ['ss_pending_q', 'amber', '步骤状态：待确认'],
                  pending:           ['ss_waiting',   'slate', '步骤状态：待执行'],
                  running:           ['ss_running',   'blue',  '步骤状态：执行中'],
                  done:              ['ss_done',      'green', '步骤状态：已完成'],
                  failed:            ['ss_failed',    'red',   '步骤状态：执行失败'],
                  manual:            ['ss_pending_q', 'amber', '步骤状态：待确认'],
                };
                const stMeta = stIcoMap[st.status] || ['ss_waiting', 'slate', `步骤状态：${st.status}`];
                const stIcoHtml = sysIco(stMeta[0], stMeta[1], stMeta[2], { sm: true });
                let bodyHtml = '';
                if (st.open) {
                  if (st.description) bodyHtml += `<div style="font-size:11px;color:var(--body);user-select:text;">${esc(st.description)}</div>`;
                  if (st.dax_formatted) {
                    bodyHtml += `
                      <div class="dax-glass mono">${esc(st.dax_formatted)}</div>
                      <div style="display:flex;justify-content:flex-end;gap:6px;">
                        <button class="glass-btn" onclick="bridge.copyText(${JSON.stringify(st.dax_formatted)})">${ico('copy')} 复制 DAX</button>
                        <button class="glass-btn" onclick="bridge.openZoom('${k}','${esc(st.id)}')">${ico('zoom')} 放大审查</button>
                      </div>`;
                  }
                }
                return `
                  <div class="step-row">
                    <div class="step-top" onclick="bridge.toggleStep('${k}','${esc(st.id)}')">
                      ${pbiObjIcon(st.kind, st.action, st.amended, st.kind_label)}
                      <span class="step-name" aria-label="${esc(st.name)}">${esc(st.name)}</span>
                      ${stIcoHtml}
                      ${ico(st.open ? 'chev_up' : 'chev_down')}
                    </div>
                    ${bodyHtml}
                  </div>`;
              }).join('') : '';
              return `
                <div class="folder-box">
                  <div class="folder-head" onclick="bridge.toggleFolder('${k}','${esc(cat.id)}')">
                    ${ico('folder')} <span>${esc(cat.name)} · ${cat.steps.length}</span>
                  </div>
                  ${stepsHtml}
                </div>`;
            }).join('');
          }
          if (ph.bpa_violations) {
            inner += `<div>${sysIco('bpa_shield', 'amber', `BPA 检测到 ${ph.bpa_violations} 条格式建议`, { num: ph.bpa_violations })}</div>`;
          }
          if (ph.outputs && ph.outputs.length) {
            inner += `
              <div class="output-list">
                ${ph.outputs.map(out => `
                  <button type="button" class="output-row" data-task-key="${k}" data-output-path="${esc(out.path)}" aria-label="${esc(out.path)}" onclick="openOutputEl(this)">
                    <span class="output-ext mono">${esc(out.ext || 'FILE')}</span>
                    <div class="output-meta">
                      <span class="output-name">${esc(out.name)}</span>
                      <span class="output-purpose">${esc(out.purpose || '任务产出文件')}</span>
                    </div>
                    <span class="output-src">${esc(out.source || '产出')}</span>
                  </button>`).join('')}
              </div>`;
          }
          if (ph.id === 'visual' && ph.status === 'manual' && !s.visual_verified && !s.is_simulation) {
            inner += `
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
                <span style="font-size:11px;color:var(--body);">请核对 Power BI 视觉渲染效果后签收</span>
                <button class="glass-btn" style="background:#D1FAE5;color:#047857;border-color:#A7F3D0;" onclick="bridge.signoffTask('${k}')">${ico('check')} 确认视觉无误并签收</button>
              </div>`;
          }
          if (!inner) {
            inner = `<div style="font-size:11px;color:var(--sub);">等待进入「${esc(ph.title)}」阶段…</div>`;
          }
          detailHtml = `${alertHtml}<div class="sub-glass">${inner}</div>`;
        }
      }

      return `
        <div class="glass-card${s.selected ? ' selected' : ''}" data-task-key="${k}">
          <div class="gc-top">
            <div class="gc-info" style="cursor:pointer;" onclick="bridge.selectTask('${jsAttr(s.key)}')">
              <div class="gc-title" aria-label="${esc(s.title)}">${esc(s.title)}</div>
              <div class="gc-meta">
                <span class="g-chip">${esc(s.pbip_short)}</span>
                ${badgeHtml}
                ${cxChipHtml}
                <span class="mono" style="font-size:10px;color:var(--sub);">${esc(s.item_id)}</span>
                <span class="gc-status" aria-label="${esc(s.current_text)}">${esc(s.current_text)}</span>
              </div>
            </div>
            <span class="gc-time mono" data-timer="${k}">${esc(s.elapsed_str)}</span>
            <button class="ico-btn" onclick="bridge.openProjectDir('${k}')" oncontextmenu="event.preventDefault();bridge.openItemDir('${k}')" aria-label="左键打开工程 / 右键打开任务目录">${ico('folder')}</button>
            ${actionsHtml}
            <button class="ico-btn" onclick="bridge.toggleExpandTask('${k}')" aria-label="展开/收起">${ico(s.expanded ? 'chev_up' : 'chev_down')}</button>
          </div>
          <div class="liquid-track">
            <canvas class="aqua-canvas" data-aqua="card::${k}"></canvas>
            ${trackBtns}
          </div>
          ${detailHtml}
        </div>`;
    }

    function renderTaskSwitcherHtml(list, isArch) {
      if (isArch || !list || list.length <= 1) return '';
      const pills = list.map(s => {
        const k = esc(s.key);
        const kJs = jsAttr(s.key);
        let icon = '○';
        let tone = 'pending';
        if (s.status === 'failed' || s.has_failed_phase) {
          icon = '✗'; tone = 'fail';
        } else if (s.has_manual) {
          icon = '◌'; tone = 'manual';
        } else if (s.status === 'done') {
          icon = '✓'; tone = 'done';
        } else if (s.status === 'running') {
          icon = '◐'; tone = 'run';
        }
        const label = s.title || s.item_id || s.key;
        return `<button type="button" class="task-pill${s.selected ? ' active' : ''}" data-task-key="${k}" aria-label="${esc(label)}" onclick="bridge.selectTask('${kJs}')"><span class="tp-icon ${tone}">${icon}</span><span class="tp-label">${esc(label)}</span><span class="tp-time mono" data-timer="${k}">${esc(s.elapsed_str)}</span></button>`;
      }).join('');
      return `<div id="task-switcher" class="task-switcher">${pills}</div>`;
    }

    function footHintText(state) {
      let base = 'Esc 隐藏至托盘 · 点击任务列表或阶段轨道可切换详情';
      if (state.autoclose_remaining != null) {
        const sec = Math.max(0, Math.ceil(state.autoclose_remaining));
        base += ` · ${sec}s 后自动关闭`;
      }
      return base;
    }

    function renderExpanded(state) {
      const shell = document.getElementById('shell');
      shell.className = 'shell';
      const isArch = state.active_tab === 'archive';
      const list = isArch ? state.archive_list : state.active_list;
      const isDark = state.theme === 'dark';
      const switcherHtml = renderTaskSwitcherHtml(list, isArch);

      const bodyEl = document.getElementById('exp-list');
      const existingSearch = document.getElementById('arch-search');
      if (bodyEl && document.getElementById('exp-head')) {
        document.getElementById('proj-btn-txt').textContent = state.project_filter_label + ' ▾';
        document.getElementById('tab-active').textContent = `进行中 ${state.active_count}`;
        document.getElementById('tab-archive').textContent = `已归档 ${state.archive_count}`;
        document.getElementById('tab-active').className = 'glass-seg-btn' + (!isArch ? ' active' : '');
        document.getElementById('tab-archive').className = 'glass-seg-btn' + (isArch ? ' active' : '');
        const tBtn = document.getElementById('theme-toggle-btn');
        if (tBtn) tBtn.innerHTML = ico(isDark ? 'sun' : 'moon');
        const archBtn = document.getElementById('arch-all-btn');
        if (archBtn) archBtn.style.display = state.can_archive_all ? 'inline-flex' : 'none';
        const footHint = document.getElementById('gw-foot-hint');
        if (footHint) footHint.textContent = footHintText(state);

        const existingSwitcher = document.getElementById('task-switcher');
        if (switcherHtml) {
          if (existingSwitcher) {
            existingSwitcher.outerHTML = switcherHtml;
          } else {
            bodyEl.insertAdjacentHTML('beforebegin', switcherHtml);
          }
        } else if (existingSwitcher) {
          existingSwitcher.remove();
        }

        if (isArch && !existingSearch) {
          const inp = document.createElement('input');
          inp.id = 'arch-search';
          inp.className = 'search-input';
          inp.placeholder = '搜索历史任务编号或标题…';
          inp.value = state.archive_query || '';
          inp.oninput = (e) => bridge.setArchiveQuery(e.target.value);
          bodyEl.parentElement.insertBefore(inp, bodyEl);
        } else if (!isArch && existingSearch) {
          existingSearch.remove();
        }
        bodyEl.innerHTML = list.length
          ? list.map(s => renderCardHtml(s, isArch)).join('')
          : `<div style="text-align:center;color:var(--faint);font-size:12px;padding:36px;">当前筛选条件下暂无任务</div>`;
        mountAquas(list, 'card');
        return;
      }

      const cardsHtml = list.length
        ? list.map(s => renderCardHtml(s, isArch)).join('')
        : `<div style="text-align:center;color:var(--faint);font-size:12px;padding:36px;">当前筛选条件下暂无任务</div>`;

      shell.innerHTML = `
        <div class="gw-head" id="exp-head">
          <div class="gw-top" onmousedown="startDrag(event)">
            <div class="pbi-orb"><i></i><i></i><i></i></div>
            <span class="gw-title">PBI Workbench</span>
            <button class="glass-btn" onmousedown="event.stopPropagation()" onclick="openProjMenu(event)">
              ${ico('layers')} <span id="proj-btn-txt">${esc(state.project_filter_label)} ▾</span>
            </button>
            <button id="theme-toggle-btn" class="theme-toggle" onmousedown="event.stopPropagation()" onclick="bridge.toggleTheme()" aria-label="切换浅色 / 深色主题">${ico(isDark ? 'sun' : 'moon')}</button>
            <button class="ico-btn" onmousedown="event.stopPropagation()" onclick="bridge.restartHub()" aria-label="重启工作台">${ico('restore')}</button>
            <button class="ico-btn" onmousedown="event.stopPropagation()" onclick="bridge.toggleCollapse()" aria-label="收起为胶囊">${ico('chev_up')}</button>
            <button class="ico-btn" onmousedown="event.stopPropagation()" onclick="bridge.hideToTray()" aria-label="最小化到托盘">${ico('close')}</button>
          </div>
          <div class="gw-subbar">
            <div class="glass-seg">
              <button id="tab-active" class="glass-seg-btn ${!isArch ? 'active' : ''}" onclick="bridge.switchTab('active')">进行中 ${state.active_count}</button>
              <button id="tab-archive" class="glass-seg-btn ${isArch ? 'active' : ''}" onclick="bridge.switchTab('archive')">已归档 ${state.archive_count}</button>
            </div>
            <button id="arch-all-btn" class="glass-btn" style="display:${state.can_archive_all ? 'inline-flex' : 'none'};" onclick="bridge.archiveAllFinished()">${ico('archive')} 归档已完成</button>
          </div>
        </div>
        <div class="gw-body">
          ${isArch ? `<input id="arch-search" class="search-input" placeholder="搜索历史任务编号或标题…" value="${esc(state.archive_query)}" oninput="bridge.setArchiveQuery(this.value)">` : ''}
          ${switcherHtml}
          <div id="exp-list" style="display:flex;flex-direction:column;gap:11px;">${cardsHtml}</div>
        </div>
        <div class="gw-foot">
          <span id="gw-foot-hint">${esc(footHintText(state))}</span>
          <span class="resize-grip" onmousedown="startResize(event)">◢</span>
        </div>`;
      mountAquas(list, 'card');
    }

    let prevEdgeDocked = false;
    window.renderHubState = function(state) {
      lastState = state;
      const isEdge = Boolean(state.collapsed && (state.edge_dock === 'left' || state.edge_dock === 'right'));
      document.body.classList.toggle('dark', state.theme === 'dark');
      document.body.classList.toggle('edge-docked', isEdge);
      if (isEdge) {
        renderEdgeDocked(state);
      } else if (state.collapsed) {
        renderCollapsed(state, prevEdgeDocked);
      } else {
        renderExpanded(state);
      }
      prevEdgeDocked = isEdge;
    };

    window.updateTimers = function(timers) {
      for (const [k, str] of Object.entries(timers)) {
        document.querySelectorAll(`[data-timer="${CSS.escape(k)}"]`).forEach(el => {
          el.textContent = str;
        });
      }
    };

    const hubTooltip = document.createElement('div');
    hubTooltip.className = 'hub-tooltip';
    hubTooltip.setAttribute('role', 'tooltip');
    hubTooltip.setAttribute('aria-hidden', 'true');
    document.body.appendChild(hubTooltip);
    let tooltipTarget = null;
    let tooltipTimer = null;

    function hideHubTooltip() {
      clearTimeout(tooltipTimer);
      tooltipTarget = null;
      hubTooltip.classList.remove('visible');
      hubTooltip.setAttribute('aria-hidden', 'true');
    }

    function showHubTooltip(target) {
      if (document.body.classList.contains('edge-docked')) return;
      const text = target.getAttribute('aria-label');
      if (!text) return;
      if (tooltipTarget && tooltipTarget !== target) hideHubTooltip();
      clearTimeout(tooltipTimer);
      tooltipTarget = target;
      tooltipTimer = setTimeout(() => {
        if (tooltipTarget !== target || !target.isConnected) return;
        hubTooltip.textContent = text;
        hubTooltip.classList.add('visible');
        hubTooltip.setAttribute('aria-hidden', 'false');
        const targetRect = target.getBoundingClientRect();
        const tipRect = hubTooltip.getBoundingClientRect();
        const left = Math.max(8, Math.min(
          targetRect.left + (targetRect.width - tipRect.width) / 2,
          window.innerWidth - tipRect.width - 8
        ));
        const top = targetRect.top - tipRect.height - 8 >= 8
          ? targetRect.top - tipRect.height - 8
          : Math.min(targetRect.bottom + 8, window.innerHeight - tipRect.height - 8);
        hubTooltip.style.left = `${left}px`;
        hubTooltip.style.top = `${Math.max(8, top)}px`;
      }, 350);
    }

    document.addEventListener('mouseover', event => {
      const target = event.target.closest('[aria-label]');
      if (target && target !== tooltipTarget) showHubTooltip(target);
    });
    document.addEventListener('mouseout', event => {
      if (tooltipTarget && !tooltipTarget.contains(event.relatedTarget)) hideHubTooltip();
    });
    document.addEventListener('focusin', event => {
      const target = event.target.closest('[aria-label]');
      if (target) showHubTooltip(target);
    });
    document.addEventListener('focusout', hideHubTooltip);

    function openProjMenu(e) {
      const r = e.currentTarget.getBoundingClientRect();
      bridge.openProjectMenu(Math.round(window.screenX + r.left), Math.round(window.screenY + r.bottom + 4));
    }

    function openOutputEl(el) {
      if (!bridge || !el) return;
      bridge.openOutputFile(el.dataset.taskKey || '', el.dataset.outputPath || '');
    }

    let dragging = false, resizing = false, dragMoved = false, suppressNextClick = false;
    let dragStartScreen = null;
    let pendingDragMove = null, pendingResizeMove = null, pointerRaf = 0;
    function flushPointerMoves() {
      pointerRaf = 0;
      if (pendingDragMove && dragging && bridge) {
        bridge.dragMove(pendingDragMove.x, pendingDragMove.y);
        pendingDragMove = null;
      }
      if (pendingResizeMove && resizing && bridge) {
        bridge.resizeMove(pendingResizeMove.x, pendingResizeMove.y);
        pendingResizeMove = null;
      }
    }
    function startDrag(e) {
      if (e.button !== 0 || e.target.closest('button')) return;
      dragging = true;
      dragMoved = false;
      suppressNextClick = false;
      pendingDragMove = null;
      dragStartScreen = { x: e.screenX, y: e.screenY };
      bridge && bridge.dragStart(e.screenX, e.screenY);
    }
    function startResize(e) {
      if (e.button !== 0) return;
      e.stopPropagation();
      resizing = true;
      pendingResizeMove = null;
      bridge && bridge.resizeStart(e.screenX, e.screenY);
    }
    window.addEventListener('mousemove', e => {
      if (dragging && bridge) {
        if (!dragMoved && dragStartScreen && (Math.abs(e.screenX - dragStartScreen.x) + Math.abs(e.screenY - dragStartScreen.y)) >= 5) {
          dragMoved = true;
        }
        pendingDragMove = { x: e.screenX, y: e.screenY };
        if (!pointerRaf) pointerRaf = requestAnimationFrame(flushPointerMoves);
      }
      if (resizing && bridge) {
        pendingResizeMove = { x: e.screenX, y: e.screenY };
        if (!pointerRaf) pointerRaf = requestAnimationFrame(flushPointerMoves);
      }
    });
    window.addEventListener('mouseup', () => {
      if (pointerRaf) {
        cancelAnimationFrame(pointerRaf);
        flushPointerMoves();
      }
      if (dragging) {
        if (dragMoved) suppressNextClick = true;
        dragging = false;
        pendingDragMove = null;
        dragStartScreen = null;
        bridge && bridge.dragEnd();
      }
      if (resizing) {
        resizing = false;
        pendingResizeMove = null;
        bridge && bridge.resizeEnd();
      }
    });
    window.addEventListener('resize', () => {
      for (const aq of Object.values(aquas)) aq.invalidateSize();
      for (const cy of Object.values(cyls)) cy.invalidateSize();
    });
    window.addEventListener('keydown', e => {
      if (e.key === 'Escape' && bridge) bridge.hideToTray();
    });

    let lastAnimMs = 0;
    function animLoop(now) {
      if (!document.hidden && !dragging && !resizing && now - lastAnimMs >= 40) {
        lastAnimMs = now;
        const t = now * 0.001;
        for (const aq of Object.values(aquas)) aq.draw(t);
        for (const cy of Object.values(cyls)) cy.draw(t);
      }
      requestAnimationFrame(animLoop);
    }
    requestAnimationFrame(animLoop);

    new QWebChannel(qt.webChannelTransport, ch => {
      bridge = ch.objects.hubBridge;
      bridge.requestInitialState();
    });
  </script>
</body>
</html>
"""

class HubBridge(QObject):
    """QWebChannel bridge connecting HTML UI actions to WorkbenchHubWindow."""

    def __init__(self, win: "WorkbenchHubWindow"):
        super().__init__(win)
        self.win = win
        self._drag_origin = None
        self._win_origin = None
        self._resize_origin = None
        self._size_origin = None

    @Slot()
    def requestInitialState(self):
        self.win._push_state_to_web()

    @Slot()
    def toggleCollapse(self):
        self.win._toggle_collapse()

    @Slot()
    def undockFromEdge(self):
        self.win._undock_from_edge()

    @Slot()
    def toggleTheme(self):
        self.win._toggle_theme()

    @Slot()
    def hideToTray(self):
        self.win.hide()

    @Slot()
    def restartHub(self):
        self.win._restart_hub()

    @Slot(str)
    def switchTab(self, tab: str):
        self.win.active_tab = tab
        self.win._push_state_to_web()

    @Slot(str)
    def setArchiveQuery(self, text: str):
        self.win.archive_query = text
        self.win._push_state_to_web()

    @Slot(str)
    def toggleExpandTask(self, key: str):
        self.win.expanded_tasks[key] = not self.win.expanded_tasks.get(key, False)
        self.win._push_state_to_web()

    @Slot(str)
    def selectTask(self, key: str):
        self.win.select_task(key)

    @Slot(str, str)
    def selectPhase(self, key: str, pid: str):
        self.win.expanded_tasks[key] = True
        self.win.selected_phases[key] = pid
        sess = self.win.sessions.get(key)
        manual_keys = getattr(self.win, "_manual_selected_phases", None)
        if manual_keys is not None and sess is not None:
            order = get_effective_phase_order(sess.phases, complexity=sess.complexity)
            auto_pid = self.win._default_phase_for(sess, order)
            if pid == auto_pid:
                manual_keys.discard(key)
            else:
                manual_keys.add(key)
        self.win._push_state_to_web()

    @Slot(str, str)
    def toggleFolder(self, task_key: str, cid: str):
        fkey = f"{task_key}:{cid}"
        self.win.expanded_folders[fkey] = not self.win.expanded_folders.get(fkey, True)
        self.win._push_state_to_web()

    @Slot(str, str)
    def toggleStep(self, task_key: str, sid: str):
        skey = f"{task_key}:{sid}"
        self.win.expanded_steps[skey] = not self.win.expanded_steps.get(skey, False)
        self.win._push_state_to_web()

    @Slot(str)
    def openProjectDir(self, key: str):
        sess = self.win.sessions.get(key)
        if sess:
            self.win._open_dir(sess.project_dir)

    @Slot(str)
    def openItemDir(self, key: str):
        sess = self.win.sessions.get(key)
        if sess:
            self.win._open_item_dir(sess)

    @Slot(str, str)
    def openOutputFile(self, key: str, file_path: str):
        self.win._open_output_file(key, file_path)

    @Slot(str)
    def archiveTask(self, key: str):
        self.win._archive_task(key)

    @Slot()
    def archiveAllFinished(self):
        self.win._archive_all_finished()

    @Slot(str)
    def restoreTask(self, key: str):
        self.win._restore_task(key)

    @Slot(str)
    def hideTask(self, key: str):
        self.win._hide_task(key)

    @Slot(str)
    def signoffTask(self, key: str):
        sess = self.win.sessions.get(key)
        if sess:
            sess.mark_visual_signed_off()
            self.win._push_state_to_web()

    @Slot(str)
    def copyText(self, text: str):
        QApplication.clipboard().setText(text)

    @Slot(str, str)
    def openZoom(self, key: str, sid: str):
        sess = self.win.sessions.get(key)
        if sess and sid in sess.steps_by_id:
            self.win._open_zoom(sess.steps_by_id[sid])

    @Slot(int, int)
    def openProjectMenu(self, gx: int, gy: int):
        self.win._open_project_menu_at(QPoint(gx, gy))

    @Slot(int, int)
    def dragStart(self, sx: int, sy: int):
        self._drag_origin = QPoint(sx, sy)
        self._win_origin = self.win.pos()
        self._drag_moved = False

    @Slot(int, int)
    def dragMove(self, sx: int, sy: int):
        if self._drag_origin is None or self._win_origin is None:
            return
        delta = QPoint(sx, sy) - self._drag_origin
        if abs(delta.x()) + abs(delta.y()) >= 5:
            self._drag_moved = True
        if self.win.collapsed and self.win.edge_dock in ("left", "right"):
            pull = -delta.x() if self.win.edge_dock == "right" else delta.x()
            if pull >= 36:
                self.win._undock_during_drag(sx, sy)
                self._drag_origin = QPoint(sx, sy)
                self._win_origin = self.win.pos()
                return
            screen = self.win.screen() or QGuiApplication.primaryScreen()
            target = self._win_origin + QPoint(int(delta.x() * 0.35), delta.y())
            if screen:
                geo = screen.availableGeometry()
                max_y = max(geo.top(), geo.bottom() - self.win.height() + 1)
                target.setY(max(geo.top(), min(target.y(), max_y)))
            self.win.move(target)
            return
        self.win.move(self._win_origin + delta)

    @Slot()
    def dragEnd(self):
        moved = getattr(self, "_drag_moved", False)
        self._drag_origin = None
        self._win_origin = None
        self._drag_moved = False
        self.win._on_drag_finished(moved=moved)

    @Slot(int, int)
    def resizeStart(self, sx: int, sy: int):
        self._resize_origin = QPoint(sx, sy)
        self._size_origin = self.win.size()

    @Slot(int, int)
    def resizeMove(self, sx: int, sy: int):
        if self._resize_origin is not None and self._size_origin is not None and not self.win.collapsed:
            delta = QPoint(sx, sy) - self._resize_origin
            nw = max(440, min(1000, self._size_origin.width() + delta.x()))
            nh = max(420, min(1200, self._size_origin.height() + delta.y()))
            self.win.resize(nw, nh)
            self.win.expanded_size = self.win.size()
            self.win._last_geometry_sig = None

    @Slot()
    def resizeEnd(self):
        self._resize_origin = None
        self._size_origin = None

class WorkbenchHubWindow(QWidget):
    """Single-instance liquid-glass multi-task review workbench powered by QWebEngineView."""

    def __init__(self, initial_payload: dict, *, standby: bool = False, collapsed: bool = False, edge_dock: str | None = None):
        super().__init__()
        self.setWindowTitle("PBI Workbench")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self.collapsed = bool(collapsed)
        self.active_tab = "active"
        self.project_filter = "ALL"
        self.archive_query = ""
        self.expanded_size = QSize(620, 680)
        self._zoom_dialogs = []
        self._page_ready = False
        self._last_geometry_sig = None
        self._geom_anim = None

        self.expanded_tasks = {}
        self.selected_phases = {}
        self._manual_selected_phases: set[str] = set()
        self._last_auto_phases: dict[str, str] = {}
        self.expanded_folders = {}
        self.expanded_steps = {}
        self.selected_task_key: str | None = None
        self._is_standby = bool(standby)
        self._autoclose_seconds = resolve_autoclose_seconds()
        self._autoclose_deadline: float | None = None

        self.sessions: dict[str, TaskSession] = {}
        self.session_order: list[str] = []
        self.followers: list[GatewayEventFollower] = []
        self.ui_state = _read_json(HUB_STATE_FILE, {"archived": {}, "hidden": [], "theme": "light", "edge_dock": "none"})
        self.theme = self.ui_state.get("theme") if self.ui_state.get("theme") in ("light", "dark") else "light"
        dock_val = edge_dock if edge_dock in ("none", "left", "right") else self.ui_state.get("edge_dock", "none")
        self.edge_dock = dock_val if (dock_val in ("left", "right") and self.collapsed) else "none"

        self._setup_tray()
        self._setup_ipc()
        self._init_web_ui()
        self._scan_all_known_workspaces()
        has_task_payload = any(
            initial_payload.get(k) for k in ("workspace", "item", "spool", "replay", "follow", "command")
        )
        if not standby and has_task_payload:
            self.register_task(initial_payload)
        self._apply_window_geometry(initial=True)

        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self._on_tick)
        self.tick_timer.start(1000)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._on_poll)
        self.poll_timer.start(350)

    def _init_web_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.web = QWebEngineView(self)
        self.web.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.web.setStyleSheet("background: transparent;")
        self.web.page().setBackgroundColor(Qt.GlobalColor.transparent)
        self.web.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        self.channel = QWebChannel(self.web.page())
        self.bridge = HubBridge(self)
        self.channel.registerObject("hubBridge", self.bridge)
        self.web.page().setWebChannel(self.channel)
        self.web.loadFinished.connect(self._on_web_loaded)
        self.web.setHtml(HUB_HTML, QUrl("qrc:///"))
        lay.addWidget(self.web)

    def _on_web_loaded(self, ok: bool):
        self._page_ready = bool(ok)
        if ok:
            self._push_state_to_web()

    def _setup_tray(self):
        self.tray = QSystemTrayIcon(_create_brand_icon(32), self)
        self.tray.setToolTip("PBI Workbench · 点击恢复工作台")
        menu = QMenu()
        act_show = QAction("显示工作台", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_toggle = QAction("展开 / 收起", self)
        act_toggle.triggered.connect(self._toggle_collapse)
        act_restart = QAction("重启工作台", self)
        act_restart.triggered.connect(self._restart_hub)
        act_quit = QAction("退出工作台", self)
        act_quit.triggered.connect(QApplication.quit)
        menu.addAction(act_show)
        menu.addAction(act_toggle)
        menu.addAction(act_restart)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _restart_hub(self):
        self._save_ui_state()
        try:
            if hasattr(self, "server") and self.server:
                self.server.close()
            QLocalServer.removeServer(HUB_SERVER_NAME)
        except Exception:
            pass
        try:
            if hasattr(self, "tray") and self.tray:
                self.tray.hide()
        except Exception:
            pass

        raw_args = sys.argv[1:]
        filtered = []
        skip_next = False
        for arg in raw_args:
            if skip_next:
                skip_next = False
                continue
            if arg in ("--ready-file", "--ready-token"):
                skip_next = True
                continue
            if arg.startswith("--ready-file=") or arg.startswith("--ready-token="):
                continue
            if arg == "--collapsed":
                continue
            filtered.append(arg)
        if self.collapsed:
            filtered.append("--collapsed")

        if getattr(sys, "frozen", False):
            cmd = [sys.executable, *filtered]
        else:
            cmd = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), *filtered]

        popen_kw = {"close_fds": True}
        if os.name == "nt":
            popen_kw["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
        subprocess.Popen(cmd, **popen_kw)
        QApplication.quit()

    def _on_tray_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._restore_from_tray()

    def _restore_from_tray(self):
        if any(sess.pending_receipts for sess in self.sessions.values()):
            self._push_state_to_web()
        self.show()
        self.raise_()
        self.activateWindow()
        for sess in self.sessions.values():
            sess._write_consumption_receipt(visible=self.isVisible())

    def _setup_ipc(self):
        self.server = QLocalServer(self)
        if not self.server.listen(HUB_SERVER_NAME):
            raise RuntimeError(
                f"Cannot listen on {HUB_SERVER_NAME}: {self.server.errorString()}. "
                "An existing hub may still be running; it was not replaced."
            )
        self.server.newConnection.connect(self._on_ipc_connection)

    def _on_ipc_connection(self):
        sock = self.server.nextPendingConnection()
        if not sock:
            return
        if not sock.bytesAvailable():
            sock.waitForReadyRead(300)
        raw = bytes(sock.readAll()).decode("utf-8", errors="replace").strip()
        sock.disconnectFromServer()
        sock.deleteLater()
        if not raw:
            return
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                return
            if payload.get("standby"):
                if payload.get("ready_file") and payload.get("ready_token"):
                    _write_json(
                        Path(payload["ready_file"]),
                        {
                            "ok": True,
                            "standby": True,
                            "token": payload["ready_token"],
                            "protocol": 2,
                            "visible": self.isVisible(),
                            "updated_at": datetime.now().astimezone().isoformat(),
                        },
                    )
                return
            self.register_task(payload)
            self._restore_from_tray()
            self._acknowledge_ready(payload)
        except (ValueError, OSError):
            pass

    def _acknowledge_ready(self, payload: dict) -> bool:
        if not payload.get("ready_file") or not payload.get("ready_token"):
            return False
        QApplication.processEvents()
        item = payload.get("item") or payload.get("command") or "TASK"
        workspace = payload.get("workspace") or ""
        replay = payload.get("replay") or ""
        spool = payload.get("spool") or replay or ""
        if replay and not workspace:
            replay_path = Path(replay).resolve()
            if replay_path.parent.parent.name == "work-items":
                workspace = str(replay_path.parent.parent.parent)
                if item in ("replay", "TASK", "agent-task", ""):
                    item = replay_path.parent.name
        matching = [
            sess
            for sess in self.sessions.values()
            if sess.item_id == item
            and _same_path(sess.spool, spool)
            and _same_path(sess.workspace, workspace)
        ]
        if not self.isVisible() or not matching:
            return False
        for sess in matching:
            sess._write_consumption_receipt(visible=True)
        _write_json(
            Path(payload["ready_file"]),
            {
                "ok": True,
                "token": payload["ready_token"],
                "protocol": 2,
                "visible": True,
                "item": payload.get("item") or "",
                "spool": payload.get("spool") or "",
                "consumed_offset": matching[0].file_offset,
                "updated_at": datetime.now().astimezone().isoformat(),
            },
        )
        return True

    def _edge_sessions(self) -> list[TaskSession]:
        return self._collapsed_sessions()[:2]

    def _target_geometry_size(self) -> tuple[int, int, int, int, int, int]:
        if self.collapsed and self.edge_dock in ("left", "right"):
            count = max(1, min(2, len(self._edge_sessions())))
            w = 34
            h = 78 if count == 1 else 146
            return w, h, w, h, w, h
        if self.collapsed:
            shown = self._collapsed_sessions()
            if not shown:
                return 290, 66, 340, 66, 290, 66
            screen = self.screen() or QGuiApplication.primaryScreen()
            screen_max_h = int(screen.availableGeometry().height() * 0.75) if screen else 600
            screen_max_h = max(240, min(600, screen_max_h))
            w = 406
            h = min(screen_max_h, 86 + len(shown) * 74 + max(0, len(shown) - 1) * 7)
            return 380, min(h, 160), 460, screen_max_h, w, h
        w, h = self.expanded_size.width(), self.expanded_size.height()
        return 440, 420, 1100, 1400, w, h

    def _stop_geom_anim(self):
        anim = getattr(self, "_geom_anim", None)
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except Exception:
                pass
            self._geom_anim = None

    def _apply_window_geometry(self, initial: bool = False, animate: bool = False, force_reposition: bool = False):
        min_w, min_h, max_w, max_h, w, h = self._target_geometry_size()
        sig = (self.collapsed, self.edge_dock, min_w, min_h, max_w, max_h, w, h)
        resized = initial or getattr(self, "_last_geometry_sig", None) != sig
        if not resized and not force_reposition:
            return

        screen = self.screen() or QGuiApplication.primaryScreen()
        x: int | None = None
        y: int | None = None
        if screen:
            geo = screen.availableGeometry()
            if self.collapsed and self.edge_dock in ("left", "right"):
                max_y = max(geo.top(), geo.bottom() - h + 1)
                if initial:
                    y = geo.top() + max(20, (geo.height() - h) // 3)
                else:
                    y = max(geo.top(), min(self.y(), max_y))
                x = (geo.right() - w + 4) if self.edge_dock == "right" else (geo.left() - 4)
            elif initial:
                x = geo.right() - w - 12
                y = geo.top() + 16
            elif resized:
                if self.width() <= 60 and self.x() + self.width() >= geo.right() - 60:
                    x = geo.right() - w - 12
                else:
                    x = max(geo.left() + 8, min(self.x(), geo.right() - w - 8))
                y = max(geo.top() + 8, min(self.y(), max(geo.top() + 8, geo.bottom() - h - 8)))

        self._stop_geom_anim()
        self._last_geometry_sig = sig

        use_anim = (
            animate
            and not initial
            and self.isVisible()
            and QGuiApplication.platformName() != "offscreen"
            and x is not None
            and y is not None
        )
        if use_anim:
            start_rect = self.geometry()
            end_rect = QRect(x, y, w, h)
            self.setMinimumSize(1, 1)
            self.setMaximumSize(16777215, 16777215)
            anim = QPropertyAnimation(self, b"geometry", self)
            anim.setDuration(210)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(start_rect)
            anim.setEndValue(end_rect)

            def _finish_anim():
                if getattr(self, "_geom_anim", None) is anim:
                    self._geom_anim = None
                self.setMinimumSize(min_w, min_h)
                self.setMaximumSize(max_w, max_h)
                anim.deleteLater()

            anim.finished.connect(_finish_anim)
            self._geom_anim = anim
            anim.start()
        else:
            self.setMinimumSize(min_w, min_h)
            self.setMaximumSize(max_w, max_h)
            if resized:
                self.resize(w, h)
            if x is not None and y is not None:
                self.move(x, y)

    def _undock_from_edge(self):
        if self.edge_dock == "none":
            return
        self.edge_dock = "none"
        self.ui_state["edge_dock"] = "none"
        self._save_ui_state()
        self._apply_window_geometry(initial=False, animate=True)
        self._push_state_to_web()

    def _undock_during_drag(self, sx: int, sy: int):
        old_dock = self.edge_dock
        if old_dock == "none":
            return
        self._stop_geom_anim()
        self.edge_dock = "none"
        self.ui_state["edge_dock"] = "none"
        self._save_ui_state()

        min_w, min_h, max_w, max_h, w, h = self._target_geometry_size()
        self.setMinimumSize(min_w, min_h)
        self.setMaximumSize(max_w, max_h)
        self.resize(w, h)
        self._last_geometry_sig = (self.collapsed, self.edge_dock, min_w, min_h, max_w, max_h, w, h)

        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            if old_dock == "right":
                x = max(geo.left(), min(geo.right() - w - 6, sx - int(w * 0.82)))
            else:
                x = min(geo.right() - w, max(geo.left() + 6, sx - int(w * 0.18)))
            max_y = max(geo.top(), geo.bottom() - h + 1)
            y = max(geo.top(), min(sy - min(h // 2, 34), max_y))
            self.move(x, y)
        self._push_state_to_web()

    def _on_drag_finished(self, *, moved: bool = True):
        if not self.collapsed:
            return
        screen = self.screen() or QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        if self.edge_dock == "none":
            near_left = self.x() <= geo.left() + 24
            near_right = (self.x() + self.width()) >= geo.right() - 24
            new_dock = "left" if near_left else ("right" if near_right else "none")
            if new_dock != "none":
                self.edge_dock = new_dock
                self.ui_state["edge_dock"] = new_dock
                self._save_ui_state()
                self._apply_window_geometry(initial=False, animate=True)
                self._push_state_to_web()
        elif moved:
            self._apply_window_geometry(initial=False, animate=True, force_reposition=True)

    def _save_ui_state(self):
        _write_json(HUB_STATE_FILE, self.ui_state)

    def _live_sessions(self) -> list[TaskSession]:
        return [
            self.sessions[k]
            for k in self.session_order
            if not self.sessions[k].archived
            and not self.sessions[k].hidden
            and self.sessions[k].status in ("running", "review", "failed", "paused")
        ]

    def _collapsed_sessions(self) -> list[TaskSession]:
        live = self._live_sessions()
        if live:
            return live
        recent = [
            self.sessions[k]
            for k in self.session_order
            if not self.sessions[k].archived
            and not self.sessions[k].hidden
            and self.sessions[k].status in ("done", "simulated")
        ]
        return recent[:1]

    def select_task(self, key: str) -> bool:
        """Select and highlight the active task in the multi-task capsule view."""
        if not key:
            return False
        resolved = key if key in self.sessions else None
        if resolved is None:
            for cand_key, sess in self.sessions.items():
                if sess.item_id == key:
                    resolved = cand_key
                    break
        if resolved is None:
            return False
        sess = self.sessions[resolved]
        self.selected_task_key = resolved
        if sess.archived:
            self.active_tab = "archive"
        else:
            self.active_tab = "active"
            for other_key, other in self.sessions.items():
                if not other.archived and other_key != resolved:
                    self.expanded_tasks[other_key] = False
        self.expanded_tasks[resolved] = True
        self._push_state_to_web()
        return True

    def _refresh_autoclose(self, now_ts: float | None = None) -> bool:
        """Arm/evaluate post-success auto-close (default 30s; PBI_CAPSULE_AUTOCLOSE=0 stays resident)."""
        if getattr(self, "_is_standby", False) or getattr(self, "_autoclose_seconds", 0.0) <= 0:
            self._autoclose_deadline = None
            return False
        candidates = [
            s for s in self.sessions.values()
            if not s.archived and not s.hidden and not s.is_replay
        ]
        if not candidates:
            self._autoclose_deadline = None
            return False
        all_succeeded = all(
            s.finished
            and s.finished_ok is True
            and s.status != "failed"
            and not s.has_failed_phase()
            for s in candidates
        )
        if not all_succeeded:
            self._autoclose_deadline = None
            return False
        ref = time.time() if now_ts is None else float(now_ts)
        if self._autoclose_deadline is None:
            self._autoclose_deadline = ref + self._autoclose_seconds
        return ref >= self._autoclose_deadline

    def _autoclose_remaining(self, now_ts: float | None = None) -> float | None:
        deadline = getattr(self, "_autoclose_deadline", None)
        if deadline is None or getattr(self, "_autoclose_seconds", 0.0) <= 0:
            return None
        ref = time.time() if now_ts is None else float(now_ts)
        return max(0.0, deadline - ref)

    def _apply_followed_event(self, ev: dict) -> bool:
        ev = unwrap_event(ev)
        if ev is None:
            return False
        workspace = str(ev.get("workspace") or "")
        item_id = str(ev.get("item") or ev.get("task_id") or "TASK")
        key = f"{Path(workspace).name if workspace else 'gateway'}::{item_id}"
        sess = self.sessions.get(key)
        if sess is None:
            sess = TaskSession(key, item_id, workspace=workspace)
            self.sessions[key] = sess
            self.session_order.insert(0, key)
            self.expanded_tasks[key] = (self.selected_task_key is None)
            if self.selected_task_key is None:
                self.selected_task_key = key
        sess.apply_event(ev)
        return True

    def _drain_followers(self) -> bool:
        changed = False
        for follower in list(self.followers):
            ws_default = str(follower.spec.get("workspace") or "")
            discovered = (
                follower.snapshot_discovered_tasks()
                if hasattr(follower, "snapshot_discovered_tasks")
                else dict(getattr(follower, "discovered_tasks", {}) or {})
            )
            for item_id, info in discovered.items():
                ws = str((info or {}).get("workspace") or ws_default)
                key = f"{Path(ws).name if ws else 'gateway'}::{item_id}"
                if key not in self.sessions:
                    sess = TaskSession(key, str(item_id), workspace=ws, title=str((info or {}).get("title") or ""))
                    self.sessions[key] = sess
                    self.session_order.append(key)
                    if self.selected_task_key is None:
                        self.selected_task_key = key
                        self.expanded_tasks[key] = True
                    else:
                        self.expanded_tasks[key] = False
                    changed = True
            for ev in follower.drain():
                if self._apply_followed_event(ev):
                    changed = True
        if changed:
            self._refresh_autoclose()
        return changed

    def register_task(self, payload: dict):
        workspace = payload.get("workspace") or ""
        item_id = payload.get("item") or payload.get("command") or "TASK"
        spool = payload.get("spool") or ""
        replay = payload.get("replay") or ""
        follow = payload.get("follow") or ""
        if follow:
            follow_ws = workspace or None
            follow_item = payload.get("item") or None
            existing_follower = next(
                (
                    f for f in self.followers
                    if not getattr(f, "finished", False)
                    and f.spec.get("source") == str(follow).strip()
                    and f.spec.get("workspace") == follow_ws
                    and f.spec.get("item") == follow_item
                ),
                None,
            )
            if existing_follower is None:
                follower = GatewayEventFollower(
                    follow,
                    workspace=follow_ws,
                    item=follow_item,
                )
                self.followers.append(follower)
                follower.start()
            self._drain_followers()
            self._refresh_autoclose()
            self._push_state_to_web()
            return
        if replay and not spool:
            spool = replay
        if not workspace and replay:
            rp = Path(replay).resolve()
            if rp.parent.parent.name == "work-items":
                workspace = str(rp.parent.parent.parent)
                if item_id in ("replay", "TASK", "agent-task", ""):
                    item_id = rp.parent.name

        key = f"{Path(workspace).name if workspace else 'local'}::{item_id}"

        sess = self.sessions.get(key)
        if sess is None:
            sess = TaskSession(key, item_id, workspace=workspace, spool=spool)
            if replay and Path(replay).is_file():
                sess.is_replay = True
                replay_path = Path(replay)
                data = _read_json(replay_path, None)
                if isinstance(data, dict) and data.get("phases"):
                    sess.restore_phases(data.get("phases") or {})
                for ev in load_replay_events(replay_path):
                    sess.apply_event(ev)
                sess._sync_timer(sess.last_event_ts)
                if sess.workspace:
                    key = f"{Path(sess.workspace).name}::{sess.item_id}"
                    sess.key = key
            else:
                sess.poll_events()

            if key in self.ui_state.get("archived", {}):
                sess.archived = True
                sess.archived_at = self.ui_state["archived"][key]
            if key in self.ui_state.get("hidden", []):
                self.ui_state["hidden"].remove(key)
                self._save_ui_state()
            self.sessions[key] = sess
            self.session_order.insert(0, key)
        else:
            same_spool = bool(spool and sess.spool and _same_path(sess.spool, spool))
            if spool and not same_spool:
                sess.spool = spool
                sess.file_offset = 0
                sess.pending_receipts.clear()
                sess.is_replay = bool(replay)
                sess.started_at = time.time()
                sess.active_elapsed = 0.0
                sess.active_since = None
                sess.elapsed = 0
                sess.finished = False
                sess.finished_ok = None
            sess.archived = False
            if not same_spool:
                sess.status = "running"
            self.session_order.remove(key)
            self.session_order.insert(0, key)
            sess.poll_events()

        self.selected_task_key = key
        self.expanded_tasks[key] = True
        eff_ws = sess.workspace or workspace
        self._remember_workspace(eff_ws)
        self._scan_workspace_history(eff_ws)
        self._refresh_autoclose()
        self._push_state_to_web()
        sess._write_consumption_receipt(visible=self.isVisible())

    def _remember_workspace(self, workspace: str):
        if not workspace:
            return
        try:
            norm = str(Path(workspace).resolve())
        except OSError:
            norm = str(workspace)
        # Skip built-in demo_cases from polluting permanent project list
        if Path(norm).name.lower() == "demo_cases":
            return
        known = list(self.ui_state.get("workspaces") or [])
        if not any(_same_path(existing, norm) for existing in known):
            known.append(norm)
            self.ui_state["workspaces"] = known
            self._save_ui_state()

    def _scan_all_known_workspaces(self):
        candidates: list[str] = list(self.ui_state.get("workspaces") or [])
        # Auto-discover sibling projects under parent work root when running in normal (non-test) state dir
        if not os.environ.get("PBI_WORKBENCH_STATE_DIR"):
            try:
                work_root = Path(__file__).resolve().parent.parent
                if work_root.is_dir():
                    for child in work_root.iterdir():
                        if not child.is_dir() or child.name.startswith("."):
                            continue
                        for ws_cand in (child, child / "PBI AI Workbench"):
                            if (ws_cand / "work-items").is_dir() and ws_cand.name.lower() != "demo_cases":
                                ws_str = str(ws_cand.resolve())
                                if not any(_same_path(x, ws_str) for x in candidates):
                                    candidates.append(ws_str)
            except OSError:
                pass
        for ws in candidates:
            if Path(ws).is_dir():
                self._scan_workspace_history(ws)

    def _scan_workspace_history(self, workspace: str):
        if not workspace:
            return
        wi_root = Path(workspace) / "work-items"
        if not wi_root.is_dir():
            return
        ws_path = Path(workspace)
        for item_dir in sorted(wi_root.iterdir(), reverse=True):
            ev_file = item_dir / "task-events.json"
            if not ev_file.is_file():
                continue
            item_id = item_dir.name
            key = f"{ws_path.name}::{item_id}"
            existing = self.sessions.get(key)
            if existing is not None:
                if _same_path(existing.workspace, workspace):
                    continue
                key = f"{ws_path.parent.name}/{ws_path.name}::{item_id}"
                if key in self.sessions:
                    continue
            if key in self.ui_state.get("hidden", []):
                continue
            sess = TaskSession(key, item_id, workspace=workspace)
            sess.is_replay = True
            data = _read_json(ev_file, {})
            sess.apply_document(data)
            sess._sync_timer(sess.last_event_ts)
            sess.archived = True
            sess.archived_at = self.ui_state.get("archived", {}).get(key, "历史记录")
            self.sessions[key] = sess
            self.session_order.append(key)

    def _on_poll(self):
        dirty = self._drain_followers()
        for key in list(self.session_order):
            sess = self.sessions[key]
            if sess.poll_events() or sess.pending_receipts:
                dirty = True
        self._refresh_autoclose()
        if dirty:
            self._push_state_to_web()
        for sess in self.sessions.values():
            sess._write_consumption_receipt(visible=self.isVisible())

    def _on_tick(self):
        if self._refresh_autoclose():
            self.tick_timer.stop()
            self.poll_timer.stop()
            self.close()
            app = QApplication.instance()
            if app is not None:
                app.quit()
            return
        timers = {}
        for sess in self.sessions.values():
            if not sess.is_replay and sess.is_timer_running():
                sess.elapsed = sess.current_elapsed()
                timers[sess.key] = _fmt_elapsed(sess.elapsed)
        if timers and self.isVisible() and self._page_ready:
            self.web.page().runJavaScript(f"window.updateTimers({json.dumps(timers)})")
        elif self._autoclose_deadline is not None and self.isVisible() and self._page_ready:
            self._push_state_to_web()

    def _toggle_collapse(self):
        if not self.collapsed:
            self.expanded_size = self.size()
        self.collapsed = not self.collapsed
        if not self.collapsed and self.edge_dock != "none":
            self.edge_dock = "none"
            self.ui_state["edge_dock"] = "none"
            self._save_ui_state()
        self._apply_window_geometry(initial=False, animate=True)
        self._push_state_to_web()

    def _toggle_theme(self):
        self.theme = "dark" if self.theme == "light" else "light"
        self.ui_state["theme"] = self.theme
        self._save_ui_state()
        self._push_state_to_web()

    def _default_phase_for(self, sess: TaskSession, phase_order: list[str]) -> str:
        if not phase_order:
            return ""
        for pid in phase_order:
            if sess.phases.get(pid, {}).get("status") == "failed":
                return pid
        for pid in reversed(phase_order):
            if sess.phases.get(pid, {}).get("status") in ("running", "manual", "review"):
                return pid
        if sess.is_awaiting_plan_confirmation() and "plan" in phase_order:
            return "plan"
        done_indices = [
            idx for idx, pid in enumerate(phase_order)
            if sess.phases.get(pid, {}).get("status") == "done"
        ]
        if done_indices:
            next_idx = done_indices[-1] + 1
            if next_idx < len(phase_order):
                return phase_order[next_idx]
            return phase_order[-1]
        for pid in phase_order:
            if sess.phases.get(pid, {}).get("status") != "done":
                return pid
        return phase_order[-1]

    def _serialize_session(self, s: TaskSession) -> dict:
        s.restore_phases(s.phases)
        order = get_effective_phase_order(s.phases, complexity=s.complexity)
        prog, lvl, fish, theme = s.compute_progress()

        auto_pid = self._default_phase_for(s, order)
        manual_keys = getattr(self, "_manual_selected_phases", None)
        last_autos = getattr(self, "_last_auto_phases", None)
        prev_auto = last_autos.get(s.key) if last_autos is not None else None
        if last_autos is not None:
            last_autos[s.key] = auto_pid
        if manual_keys is not None and prev_auto is not None and auto_pid != prev_auto:
            manual_keys.discard(s.key)

        sel_pid = self.selected_phases.get(s.key)
        if sel_pid not in order or (manual_keys is not None and s.key not in manual_keys):
            sel_pid = auto_pid
            self.selected_phases[s.key] = sel_pid

        phases_out = []
        for pid in order:
            ph = s.phases[pid]
            detail = ph.get("detail") or {}
            cats_out = []
            for cid, cat in s.categories.items():
                cat_phase = normalize_phase(cat.get("phase") or "model")
                cat_exec_phase = normalize_phase(cat.get("execution_phase") or cat_phase)
                if pid == "plan":
                    matching_steps = [
                        st for st in cat["steps"]
                        if not st.get("amended", False)
                        and (
                            pid == cat_phase
                            or normalize_phase(st.get("execution_phase") or cat_exec_phase) == pid
                        )
                    ]
                    if not matching_steps:
                        continue
                else:
                    matching_steps = [
                        st for st in cat["steps"]
                        if pid == cat_phase or normalize_phase(st.get("execution_phase") or cat_exec_phase) == pid
                    ]
                    if pid != cat_phase and pid != cat_exec_phase and not matching_steps:
                        continue
                fkey = f"{s.key}:{cid}"
                plan_is_done = (s.phases.get("plan") or {}).get("status") == "done"
                steps_out = []
                for st in matching_steps:
                    skey = f"{s.key}:{st['id']}"
                    step_status = (
                        ("planned_confirmed" if plan_is_done else "planned_pending")
                        if pid == "plan"
                        else st["status"]
                    )
                    steps_out.append(
                        {
                            "id": st["id"],
                            "name": st["name"],
                            "action": st["action"],
                            "kind": st["kind"],
                            "kind_label": KIND_LABELS.get(st["kind"], st["kind"]),
                            "description": st["description"],
                            "dax_formatted": _format_dax_display(st["dax"]),
                            "amended": False if pid == "plan" else bool(st.get("amended", False)),
                            "status": step_status,
                            "open": bool(self.expanded_steps.get(skey, False)),
                        }
                    )
                cats_out.append(
                    {
                        "id": cid,
                        "name": cat["name"],
                        "open": bool(self.expanded_folders.get(fkey, True)),
                        "steps": steps_out,
                    }
                )
            phases_out.append(
                {
                    "id": pid,
                    "title": ph["name"],
                    "status": ph["status"],
                    "time": ph["time"],
                    "reason": ph["reason"],
                    "summary_lines": [str(x) for x in (detail.get("summary_lines") or [])],
                    "docs": [str(x) for x in (detail.get("docs") or [])[:4]],
                    "bpa_violations": detail.get("bpa_violations") or 0,
                    "outputs": list(detail.get("outputs") or []),
                    "categories": cats_out,
                }
            )

        done_steps = sum(1 for st in s.steps_by_id.values() if st["status"] == "done")
        has_failed_phase = s.has_failed_phase()
        has_manual = any(ph.get("status") == "manual" for ph in s.phases.values())
        awaiting_plan_confirmation = s.is_awaiting_plan_confirmation()
        checklist_info = s.build_checklist()
        return {
            "key": s.key,
            "item_id": s.item_id,
            "title": s.title,
            "pbip_short": s.pbip_name.replace(".pbip", ""),
            "status": s.status,
            "can_archive": (not s.is_actively_running()),
            "task_mode": s.task_mode,
            "complexity": s.complexity,
            "complexity_label": COMPLEXITY_LABELS.get(s.complexity, "完整流"),
            "complexity_notice": s.complexity_notice,
            "is_simulation": s.is_simulation,
            "visual_verified": s.visual_verified,
            "spec_status": s.spec_status,
            "pending_decisions_count": len(s.pending_decisions),
            "has_failed_phase": has_failed_phase,
            "has_manual": has_manual,
            "awaiting_plan_confirmation": awaiting_plan_confirmation,
            "needs_attention": (
                awaiting_plan_confirmation
                or has_failed_phase
                or has_manual
                or s.status in ("failed", "paused", "review")
            ),
            "current_text": s.current_text,
            "focus_text": checklist_info["focus_text"],
            "checklist": checklist_info["checklist"],
            "checklist_done": checklist_info["checklist_done"],
            "checklist_total": checklist_info["checklist_total"],
            "active_step": checklist_info["active_step"],
            "elapsed_str": _fmt_elapsed(s.elapsed),
            "timer_running": (not s.is_replay and s.is_timer_running()),
            "selected": (s.key == getattr(self, "selected_task_key", None)),
            "expanded": bool(self.expanded_tasks.get(s.key, False)),
            "selected_phase": sel_pid,
            "done_steps": done_steps,
            "total_steps": len(s.steps_by_id),
            "phases": phases_out,
            "aqua": {"progress": prog, "level": lvl, "fishCount": fish, "theme": theme},
        }

    def _push_state_to_web(self):
        self._apply_window_geometry(initial=False)
        if not self._page_ready:
            return

        all_vis = [self.sessions[k] for k in self.session_order if not self.sessions[k].hidden]
        match = lambda s: self.project_filter == "ALL" or s.pbip_name == self.project_filter
        active_list = [s for s in all_vis if not s.archived and match(s)]
        arch_list = [s for s in all_vis if s.archived and match(s)]
        q = self.archive_query.strip().lower()
        arch_filtered = [s for s in arch_list if not q or q in s.item_id.lower() or q in s.title.lower()]
        visible_keys = {s.key for s in (arch_filtered if self.active_tab == "archive" else active_list)}
        if self.selected_task_key not in visible_keys:
            fallback_list = arch_filtered if self.active_tab == "archive" else active_list
            self.selected_task_key = fallback_list[0].key if fallback_list else None
        live = self._live_sessions()
        collapsed_shown = self._collapsed_sessions()
        edge_shown = self._edge_sessions()

        state = {
            "theme": self.theme,
            "edge_dock": self.edge_dock,
            "collapsed": self.collapsed,
            "active_tab": self.active_tab,
            "selected_task_key": self.selected_task_key,
            "autoclose_remaining": self._autoclose_remaining(),
            "project_filter": self.project_filter,
            "project_filter_label": "全部项目" if self.project_filter == "ALL" else self.project_filter.replace(".pbip", ""),
            "archive_query": self.archive_query,
            "active_count": len(active_list),
            "archive_count": len(arch_list),
            "unarchived_count": sum(1 for s in all_vis if not s.archived),
            "can_archive_all": any(s.status in ("done", "failed", "simulated", "cancelled") for s in active_list),
            "live_sessions": [self._serialize_session(s) for s in live],
            "collapsed_sessions": [self._serialize_session(s) for s in collapsed_shown],
            "edge_sessions": [self._serialize_session(s) for s in edge_shown],
            "active_list": [self._serialize_session(s) for s in active_list],
            "archive_list": [self._serialize_session(s) for s in arch_filtered],
        }
        payload_js = json.dumps(state, ensure_ascii=False)
        self.web.page().runJavaScript(f"window.renderHubState({payload_js});")

    def _open_zoom(self, st: dict):
        dlg = DaxZoomDialog(st["name"], st["description"], st["dax"], st.get("old_dax", ""), self)
        self._zoom_dialogs.append(dlg)
        dlg.finished.connect(lambda _=0, d=dlg: self._zoom_dialogs.remove(d) if d in self._zoom_dialogs else None)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _open_project_menu_at(self, global_pos: QPoint):
        menu = QMenu(self)
        menu.setObjectName("projectFilterMenu")
        if self.theme == "dark":
            menu.setStyleSheet(
                """
                QMenu#projectFilterMenu {
                    background: #1E2638;
                    color: #F8FAFC;
                    border: 1px solid #334155;
                    border-radius: 12px;
                    padding: 7px;
                }
                QMenu#projectFilterMenu::item {
                    background: transparent;
                    padding: 8px 13px;
                    border-radius: 8px;
                    min-width: 190px;
                }
                QMenu#projectFilterMenu::item:selected {
                    background: #334155;
                    color: #FFFFFF;
                }
                QMenu#projectFilterMenu::separator {
                    height: 1px;
                    background: #334155;
                    margin: 5px 8px;
                }
                """
            )
        else:
            menu.setStyleSheet(
                """
                QMenu#projectFilterMenu {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                        stop:0 #FFFFFF,
                        stop:0.55 #FFFDF8,
                        stop:1 #FAF9FC);
                    color: #0F172A;
                    border: 1px solid #E8EAF0;
                    border-radius: 12px;
                    padding: 7px;
                }
                QMenu#projectFilterMenu::item {
                    background: transparent;
                    padding: 8px 13px;
                    border-radius: 8px;
                    min-width: 190px;
                }
                QMenu#projectFilterMenu::item:selected {
                    background: #EAF2FC;
                    color: #1E3A5F;
                }
                QMenu#projectFilterMenu::separator {
                    height: 1px;
                    background: #E2E5EA;
                    margin: 5px 8px;
                }
                """
            )
        counts = {}
        for k in self.session_order:
            s = self.sessions[k]
            if not s.hidden:
                counts[s.pbip_name] = counts.get(s.pbip_name, 0) + 1
        act_all = QAction(f"全部项目 ({sum(counts.values())})", self)
        act_all.setCheckable(True)
        act_all.setChecked(self.project_filter == "ALL")
        act_all.triggered.connect(lambda: self._set_project_filter("ALL"))
        menu.addAction(act_all)
        menu.addSeparator()
        for pbip, cnt in sorted(counts.items()):
            act = QAction(f"{pbip} ({cnt})", self)
            act.setCheckable(True)
            act.setChecked(self.project_filter == pbip)
            act.triggered.connect(lambda _=False, p=pbip: self._set_project_filter(p))
            menu.addAction(act)
        menu.exec(global_pos)

    def _set_project_filter(self, pbip: str):
        self.project_filter = pbip
        self._push_state_to_web()

    def _open_dir(self, folder_path: str):
        if folder_path and Path(folder_path).is_dir():
            if sys.platform == "win32":
                os.startfile(folder_path)
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(folder_path))

    def _open_item_dir(self, sess: TaskSession):
        if sess.workspace and sess.item_id:
            target = Path(sess.workspace) / "work-items" / sess.item_id
            if target.is_dir():
                self._open_dir(str(target))

    def _open_output_file(self, key: str, file_path: str) -> bool:
        sess = self.sessions.get(key)
        if not sess or not file_path:
            return False
        target = Path(file_path)
        if not target.is_file():
            return False
        try:
            resolved = os.path.normcase(str(target.resolve()))
        except OSError:
            return False

        allowed_paths = set()
        for ph in sess.phases.values():
            for out in (ph.get("detail") or {}).get("outputs") or []:
                p = out.get("path")
                if p:
                    try:
                        allowed_paths.add(os.path.normcase(str(Path(p).resolve())))
                    except OSError:
                        pass
        if resolved not in allowed_paths:
            return False

        if QGuiApplication.platformName() != "offscreen":
            if sys.platform == "win32":
                os.startfile(str(target))
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        return True

    def _archive_task(self, key: str):
        if key in self.sessions:
            stamp = datetime.now().strftime("%m-%d %H:%M")
            self.sessions[key].archived = True
            self.sessions[key].archived_at = stamp
            self.ui_state.setdefault("archived", {})[key] = stamp
            self._save_ui_state()
            self._push_state_to_web()

    def _archive_all_finished(self):
        stamp = datetime.now().strftime("%m-%d %H:%M")
        for s in self.sessions.values():
            if not s.archived and not s.hidden and s.status in ("done", "failed", "simulated", "cancelled"):
                if self.project_filter == "ALL" or s.pbip_name == self.project_filter:
                    s.archived = True
                    s.archived_at = stamp
                    self.ui_state.setdefault("archived", {})[s.key] = stamp
        self._save_ui_state()
        self._push_state_to_web()

    def _restore_task(self, key: str):
        if key in self.sessions:
            self.sessions[key].archived = False
            self.ui_state.get("archived", {}).pop(key, None)
            self.active_tab = "active"
            self._save_ui_state()
            self._push_state_to_web()

    def _hide_task(self, key: str):
        if key in self.sessions:
            self.sessions[key].hidden = True
            self.ui_state.setdefault("hidden", []).append(key)
            self._save_ui_state()
            self._push_state_to_web()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()

    def closeEvent(self, event):
        for follower in list(getattr(self, "followers", [])):
            follower.stop()
        super().closeEvent(event)

def _try_forward_to_running_hub(payload: dict) -> bool:
    if QApplication.instance() is None:
        raise RuntimeError("QApplication must exist before connecting to the hub.")
    sock = QLocalSocket()
    sock.connectToServer(HUB_SERVER_NAME)
    if not sock.waitForConnected(250):
        sock.close()
        return False
    receipt_dir = None
    request = dict(payload)
    if not request.get("ready_file") or not request.get("ready_token"):
        receipt_dir = tempfile.TemporaryDirectory(prefix="pbi-hub-ready-")
        request.update(
            ready_file=str(Path(receipt_dir.name) / "ready.json"),
            ready_token=secrets.token_urlsafe(24),
        )
    try:
        data = json.dumps(request, ensure_ascii=False).encode("utf-8")
        if sock.write(data) != len(data):
            raise RuntimeError("Existing hub accepted the connection but the task could not be sent.")
        sock.flush()
        deadline = time.monotonic() + HUB_READY_TIMEOUT
        while True:
            QApplication.processEvents()
            if _ready_matches(request):
                return True
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Existing hub accepted the task but did not acknowledge UI readiness "
                    f"within {HUB_READY_TIMEOUT:g}s. No duplicate hub was started; "
                    "the existing hub was not replaced."
                )
            time.sleep(0.01)
    finally:
        sock.disconnectFromServer()
        sock.close()
        if receipt_dir is not None:
            receipt_dir.cleanup()

def main():
    parser = argparse.ArgumentParser(description="Power BI Workbench Floating Hub")
    parser.add_argument("--control-id", default="")
    parser.add_argument("--command", default="agent-task")
    parser.add_argument("--workspace", default="")
    parser.add_argument("--item", default="")
    parser.add_argument("--spool", default="")
    parser.add_argument("--replay", default="")
    parser.add_argument("--follow", default="", help="Follow an M4 Agent Gateway event source (HTTP/SSE, stdio, file, workspace).")
    parser.add_argument("--ready-file", default="")
    parser.add_argument("--ready-token", default="")
    parser.add_argument("--standby", action="store_true")
    parser.add_argument("--collapsed", action="store_true", help="Start the floating hub in collapsed checklist mode.")
    parser.add_argument("--edge-dock", choices=("none", "left", "right"), default="", help="Optional initial edge dock override.")
    args, _ = parser.parse_known_args()
    if bool(args.ready_file) != bool(args.ready_token):
        parser.error("--ready-file and --ready-token must be supplied together")

    payload = {
        "control_id": args.control_id,
        "command": args.command,
        "workspace": args.workspace,
        "item": args.item,
        "spool": args.spool,
        "replay": args.replay,
        "follow": args.follow,
        "ready_file": args.ready_file,
        "ready_token": args.ready_token,
    }
    if args.standby:
        payload["standby"] = True

    app = QApplication.instance() or QApplication(sys.argv)
    if _try_forward_to_running_hub(payload):
        return 0

    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(
        """
        QMenu {
            background-color: #FFFFFF;
            color: #0F172A;
            border: 1px solid #E2E8F0;
            border-radius: 10px;
            padding: 4px;
        }
        QMenu::item { padding: 5px 14px; border-radius: 6px; }
        QMenu::item:selected { background-color: #F1F5F9; }
        QToolTip {
            background-color: #F8FAFC;
            color: #0F172A;
            border: 1px solid #CBD5E1;
            border-radius: 6px;
            padding: 5px 8px;
        }
        """
    )
    app.setQuitOnLastWindowClosed(False)
    edge_dock_arg = args.edge_dock or None
    if args.standby:
        win = WorkbenchHubWindow(payload, standby=True, collapsed=args.collapsed, edge_dock=edge_dock_arg)
        if args.ready_file and args.ready_token:
            _write_json(
                Path(args.ready_file),
                {
                    "ok": True,
                    "standby": True,
                    "token": args.ready_token,
                    "protocol": 2,
                    "visible": False,
                    "updated_at": datetime.now().astimezone().isoformat(),
                },
            )
        return app.exec()
    win = WorkbenchHubWindow(payload, collapsed=args.collapsed, edge_dock=edge_dock_arg)
    win.show()
    for sess in win.sessions.values():
        sess._write_consumption_receipt(visible=win.isVisible())
    win._acknowledge_ready(payload)
    return app.exec()

if __name__ == "__main__":
    sys.exit(main())
