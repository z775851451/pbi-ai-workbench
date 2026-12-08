
import argparse
import json
import os
import sys
import tempfile
import time
import secrets
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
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
    return (isinstance(ready, dict) and ready.get("ok") is True
            and ready.get("token") == payload["ready_token"]
            and ready.get("protocol") == 2 and ready.get("visible") is True
            and ready.get("item") == (payload.get("item") or "")
            and ready.get("spool") == (payload.get("spool") or ""))

from pbi_progress_model import (
    CORE_PHASE_ORDER, OPTIONAL_PHASE_ORDER, PHASE_TITLES, PHASE_ALIASES,
    PHASE_ORDER, KIND_LABELS, normalize_phase, normalize_phases,
    get_effective_phase_order,
)
ACTION_LABELS = {"add": "新增", "modify": "修改", "remove": "删除"}

def _read_json(path: Path, default=None):
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    return default

def _write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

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
    p.setBrush(QColor("#FEF3C7"))
    p.setPen(QPen(QColor(217, 119, 6, 80), 1))
    p.drawRoundedRect(1, 1, size - 2, size - 2, size * 0.25, size * 0.25)
    bars = [
        (0.20, 0.56, 0.16, 0.26, "#F59E0B"),
        (0.42, 0.36, 0.16, 0.46, "#D97706"),
        (0.64, 0.18, 0.16, 0.64, "#B45309"),
    ]
    p.setPen(Qt.PenStyle.NoPen)
    for rx, ry, rw, rh, col in bars:
        p.setBrush(QColor(col))
        p.drawRoundedRect(
            QRectF(rx * size, ry * size, rw * size, rh * size),
            size * 0.06,
            size * 0.06,
        )
    p.end()
    return QIcon(pm)

def _svg_like_icon(kind: str, color: str = "#64748B", size: int = 14) -> QIcon:
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    s = size / 16.0

    if kind == "folder":
        path = QPainterPath()
        path.moveTo(2 * s, 4.5 * s)
        path.lineTo(2 * s, 11.8 * s)
        path.lineTo(14 * s, 11.8 * s)
        path.lineTo(14 * s, 5.5 * s)
        path.lineTo(7.8 * s, 5.5 * s)
        path.lineTo(6.3 * s, 3.8 * s)
        path.lineTo(2.6 * s, 3.8 * s)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "archive":
        p.drawRoundedRect(QRectF(2 * s, 2.8 * s, 12 * s, 2.8 * s), 1 * s, 1 * s)
        p.drawRect(QRectF(3 * s, 5.6 * s, 10 * s, 7.2 * s))
        p.drawLine(QPointF(6.4 * s, 8.6 * s), QPointF(9.6 * s, 8.6 * s))
    elif kind == "restore":
        p.drawArc(QRectF(3.5 * s, 3.5 * s, 9 * s, 9 * s), 30 * 16, 260 * 16)
        p.drawLine(QPointF(3.5 * s, 3.5 * s), QPointF(3.5 * s, 7 * s))
        p.drawLine(QPointF(3.5 * s, 7 * s), QPointF(7 * s, 7 * s))
    elif kind == "close":
        p.drawLine(QPointF(4.5 * s, 4.5 * s), QPointF(11.5 * s, 11.5 * s))
        p.drawLine(QPointF(11.5 * s, 4.5 * s), QPointF(4.5 * s, 11.5 * s))
    elif kind == "chev_down":
        path = QPainterPath()
        path.moveTo(4 * s, 6 * s)
        path.lineTo(8 * s, 10 * s)
        path.lineTo(12 * s, 6 * s)
        p.drawPath(path)
    elif kind == "chev_up":
        path = QPainterPath()
        path.moveTo(4 * s, 10 * s)
        path.lineTo(8 * s, 6 * s)
        path.lineTo(12 * s, 10 * s)
        p.drawPath(path)
    elif kind == "chev_right":
        path = QPainterPath()
        path.moveTo(6 * s, 4 * s)
        path.lineTo(10 * s, 8 * s)
        path.lineTo(6 * s, 12 * s)
        p.drawPath(path)
    elif kind == "layers":
        for dy in (0, 3 * s, 6 * s):
            path = QPainterPath()
            if dy == 0:
                path.moveTo(8 * s, 2.2 * s)
                path.lineTo(2.2 * s, 5 * s)
                path.lineTo(8 * s, 7.8 * s)
                path.lineTo(13.8 * s, 5 * s)
                path.closeSubpath()
            else:
                path.moveTo(2.2 * s, 5 * s + dy)
                path.lineTo(8 * s, 7.8 * s + dy)
                path.lineTo(13.8 * s, 5 * s + dy)
            p.drawPath(path)
    elif kind == "check":
        path = QPainterPath()
        path.moveTo(3.5 * s, 8.5 * s)
        path.lineTo(6.6 * s, 11.5 * s)
        path.lineTo(12.5 * s, 5 * s)
        p.drawPath(path)

    p.end()
    return QIcon(pm)

def _icon_btn(icon_kind: str, tooltip: str = "", color: str = "#64748B", hover_red: bool = False) -> QPushButton:
    btn = QPushButton()
    btn.setIcon(_svg_like_icon(icon_kind, color, 14))
    btn.setIconSize(QSize(14, 14))
    btn.setFixedSize(24, 24)
    if tooltip:
        btn.setToolTip(tooltip)
    hover_bg = "rgba(220,38,38,24)" if hover_red else "rgba(15,23,42,14)"
    btn.setStyleSheet(
        f"QPushButton {{ border: none; border-radius: 6px; background: transparent; }}"
        f"QPushButton:hover {{ background-color: {hover_bg}; }}"
    )
    return btn

class PhaseIconWidget(QWidget):
    """Crisp QPainter vector icon for timeline nodes."""

    def __init__(self, status: str = "pending", parent=None):
        super().__init__(parent)
        self.status = status
        self.setFixedSize(16, 16)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.5, 1.5, 13, 13)
        st = self.status
        if st == "done":
            p.setBrush(QColor("#F0FDF4"))
            p.setPen(QPen(QColor("#16A34A"), 1.3))
            p.drawEllipse(r)
            path = QPainterPath()
            path.moveTo(4.8, 8.2)
            path.lineTo(7.0, 10.4)
            path.lineTo(11.2, 5.8)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        elif st == "running":
            p.setBrush(QColor("#EFF6FF"))
            p.setPen(QPen(QColor("#2563EB"), 1.3, Qt.PenStyle.DashLine))
            p.drawEllipse(r)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#2563EB"))
            p.drawEllipse(QRectF(5.8, 5.8, 4.4, 4.4))
        elif st in ("review", "manual"):
            p.setBrush(QColor("#FFFBEB"))
            p.setPen(QPen(QColor("#D97706"), 1.3))
            p.drawEllipse(r)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#D97706"))
            p.drawEllipse(QRectF(5.8, 5.8, 4.4, 4.4))
        elif st == "failed":
            p.setBrush(QColor("#FEF2F2"))
            p.setPen(QPen(QColor("#DC2626"), 1.3))
            p.drawEllipse(r)
            p.drawLine(QPointF(5.2, 5.2), QPointF(10.8, 10.8))
            p.drawLine(QPointF(10.8, 5.2), QPointF(5.2, 10.8))
        else:
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor("#CBD5E1"), 1.3))
            p.drawEllipse(QRectF(2, 2, 12, 12))
        p.end()

class TimelineNodeWidget(QWidget):
    """Wraps a timeline phase row + detail and draws a clean centered vertical rail."""

    def __init__(self, status: str, is_last: bool, parent=None):
        super().__init__(parent)
        self.status = status
        self.is_last = is_last
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(0, 0, 0, 8 if not is_last else 0)
        self.vbox.setSpacing(5)

    def paintEvent(self, _event):
        if self.is_last or self.height() <= 20:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rail_color = QColor(22, 163, 74, 72) if self.status == "done" else QColor(15, 23, 42, 24)
        p.setPen(QPen(rail_color, 1.2))
        p.drawLine(QPointF(8.0, 17.5), QPointF(8.0, float(self.height())))
        p.end()

class DaxZoomDialog(QDialog):
    """Wide code review dialog for long DAX or Before/After diff."""

    def __init__(self, title: str, desc: str, dax: str, old_dax: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"代码审查 · {title}")
        self.resize(780, 480)
        self.setStyleSheet(
            "QDialog { background: #F8FAFC; color: #0F172A; font-family: 'Microsoft YaHei UI', 'Segoe UI'; }"
            "QTextEdit { background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 10px; "
            "font-family: Consolas, 'Cascadia Code', monospace; font-size: 12px; color: #1E293B; }"
            "QPushButton { background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; padding: 5px 12px; font-size: 12px; }"
            "QPushButton:hover { background: #F1F5F9; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        head = QLabel(title)
        head.setStyleSheet("font-size: 15px; font-weight: 700; color: #0F172A;")
        layout.addWidget(head)

        if desc:
            dl = QLabel(desc)
            dl.setWordWrap(True)
            dl.setStyleSheet("font-size: 12px; color: #475569;")
            layout.addWidget(dl)

        formatted_new = _format_dax_display(dax)
        if old_dax:
            row = QHBoxLayout()
            row.setSpacing(10)
            left_box = QVBoxLayout()
            lbl_old = QLabel("改前 (Before)")
            lbl_old.setStyleSheet("font-size: 11px; font-weight: 600; color: #DC2626;")
            ed_old = QTextEdit()
            ed_old.setReadOnly(True)
            ed_old.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            ed_old.setPlainText(_format_dax_display(old_dax))
            left_box.addWidget(lbl_old)
            left_box.addWidget(ed_old)

            right_box = QVBoxLayout()
            lbl_new = QLabel("改后 (After)")
            lbl_new.setStyleSheet("font-size: 11px; font-weight: 600; color: #16A34A;")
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
        self.simulation_seen = False
        self.pending_receipts = []
        self.started_at = None
        self.last_event_ts = None
        self.elapsed = 0
        self.current_text = "准备中…"
        self.archived = False
        self.archived_at = ""
        self.hidden = False
        self.file_offset = 0
        self.visual_verified = False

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
        """Load legacy state without retaining a second mcp timeline node."""
        normalized = normalize_phases(raw_phases)
        for alias in PHASE_ALIASES:
            self.phases.pop(alias, None)
        for pid, saved in normalized.items():
            if not isinstance(saved, dict):
                continue
            phase = self._ensure_phase(pid)
            phase.update(saved)
            phase["id"] = pid
            phase["name"] = PHASE_TITLES.get(pid, saved.get("name") or pid)
            if "status" not in saved and "state" in saved:
                phase["status"] = {"fail": "failed"}.get(saved["state"], saved["state"])

    def apply_document(self, document):
        """Read event archives and legacy phase-state snapshots without rewriting them."""
        if not isinstance(document, dict):
            return
        self.restore_phases(document.get("phases") or {})
        for event in document.get("events") or []:
            self.apply_event(event)

    def _ensure_phase(self, phase):
        pid = normalize_phase(phase)
        return self.phases.setdefault(pid, {
            "id": pid, "name": PHASE_TITLES.get(pid, pid), "status": "pending",
            "time": "", "detail": {}, "reason": "",
        })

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
            dec = _read_json(item_dir / "decisions.json", {})
            self.pending_decisions = dec.get("pending") or []
            spec = _read_json(item_dir / "spec.json", {})
            self.visual_verified = bool(spec.get("visual_verified", False))

    @property
    def is_simulation(self) -> bool:
        # A later mode switch cannot turn simulated evidence into real acceptance.
        return self.task_mode == "simulation" or self.simulation_seen

    @property
    def task_mode_label(self) -> str:
        label = {"real": "真实执行", "simulation": "模拟执行", "repair": "修复执行"}[self.task_mode]
        return label + "（含模拟，非真实验收）" if self.simulation_seen and self.task_mode != "simulation" else label

    def poll_events(self) -> bool:
        """Apply complete JSONL records; file_offset is a UTF-8 byte offset."""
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
                    self.pending_receipts.append({
                        "file": str(ev["receipt_file"]), "token": ev["receipt_token"],
                        "consumed_offset": record_end, "item": self.item_id,
                        "spool": self.spool,
                    })
            self.file_offset = record_end
        return changed

    def _write_consumption_receipt(self, *, visible: bool) -> bool:
        """Called by the window only, after its widgets reflect consumed events."""
        written = False
        remaining = []
        for ack in self.pending_receipts:
            try:
                _write_json(Path(ack["file"]), {
                    "ok": True, "token": ack["token"], "protocol": 2,
                    "visible": bool(visible), "item": ack["item"], "spool": ack["spool"],
                    "consumed_offset": ack["consumed_offset"],
                    "updated_at": datetime.now().astimezone().isoformat(),
                    "task_mode": self.task_mode, "status": self.status,
                    "current_text": self.current_text,
                })
                written = True
                if not visible:
                    remaining.append(ack)
            except OSError:
                remaining.append(ack)
        self.pending_receipts = remaining
        return written

    def apply_event(self, ev: dict):
        ts = _parse_iso_ts(ev.get("time"))
        if ts is not None:
            if self.started_at is None:
                self.started_at = ts
            self.last_event_ts = ts
            if self.started_at is not None:
                self.elapsed = max(0, int(ts - self.started_at))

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
        if kind in {"phase_planned", "phase_started", "phase_progress",
                    "phase_done", "phase_failed", "phase_manual"} and phase:
            self._ensure_phase(phase)
        if kind == "goal_planned":
            for work_item in (ev.get("goal") or {}).get("work_items") or []:
                self.apply_event({"event": "work_item_planned", "work_item": work_item})
        elif kind == "work_item_planned":
            work_item = ev.get("work_item") or {}
            wid = work_item.get("id")
            wphase = normalize_phase(work_item.get("phase") or phase or "model")
            self.work_item_phases[wid] = wphase
            self._ensure_phase(wphase)
            for category in work_item.get("categories") or []:
                self.apply_event({"event": "category_planned", "category": {
                    **category, "work_item_id": wid, "phase": wphase}})
                for step in category.get("steps") or []:
                    self.apply_event({"event": "step_planned", "step": {
                        **step, "work_item_id": wid, "phase": wphase,
                        "category_id": category.get("id") or category.get("folder") or category.get("name"),
                    }})
            for step in work_item.get("steps") or []:
                self.apply_event({"event": "step_planned", "step": {
                    **step, "work_item_id": wid, "phase": wphase}})
        elif kind == "task_started":
            if ts is not None:
                self.started_at = ts
            elif self.started_at is None:
                self.started_at = time.time()
            if ev.get("title"):
                self.title = ev["title"]
            self.status = "running"
            self.current_text = "模拟任务已启动，非真实执行" if self.is_simulation else "任务已启动"
        elif kind == "task_resumed":
            self.status = "running"
            self.current_text = "已显式恢复任务"
        elif kind == "task_mode_changed":
            self.current_text = f"任务模式：{self.task_mode_label}"
            if self.is_simulation:
                self.current_text += "，非真实验收"
        elif kind in ("task_paused", "task_stopped"):
            self.status = "paused" if kind == "task_paused" else "cancelled"
            self.current_text = "任务已暂停，尚未完成" if kind == "task_paused" else "任务已停止，未完成验收"
            if ev.get("reason"):
                self.current_text += f"：{ev['reason']}"
        elif kind == "phase_started":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "running"
                self.phases[ph]["time"] = "进行中"
                self.current_text = f"{PHASE_TITLES.get(ph, ph)}中…"
        elif kind == "phase_progress" and phase:
            self.phases[phase]["status"] = "running"
            if ev.get("message"):
                self.current_text = str(ev["message"])
        elif kind == "phase_done":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "done"
                sec = ev.get("elapsed_seconds")
                simulated = self.is_simulation
                self.phases[ph]["time"] = "模拟完成" if simulated else (f"{sec:.1f}s" if isinstance(sec, (int, float)) else "已完成")
                self.phases[ph]["detail"] = detail
                self.current_text = f"{PHASE_TITLES.get(ph, ph)}{'模拟完成' if simulated else '已完成'}"
        elif kind == "phase_failed":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "failed"
                self.phases[ph]["reason"] = ev.get("reason") or "执行失败"
                self.phases[ph]["detail"] = ev.get("detail") or {}
                self.phases[ph]["time"] = "失败"
                self.status = "failed"
                self.current_text = self.phases[ph]["reason"]
        elif kind == "phase_manual":
            ph = phase
            if ph in self.phases:
                self.phases[ph]["status"] = "manual"
                self.phases[ph]["reason"] = ev.get("reason") or "待确认"
                self.phases[ph]["detail"] = ev.get("detail") or {}
                self.phases[ph]["time"] = "模拟待确认" if self.is_simulation else "待签收"
                self.current_text = "模拟执行待确认，非真实验收" if self.is_simulation else "待确认视觉渲染并签收"
        elif kind == "category_planned":
            cat = ev.get("category") or {}
            cid = str(cat.get("id") or cat.get("folder") or cat.get("name") or "default")
            cname = str(cat.get("folder") or cat.get("name") or cid)
            cphase = normalize_phase(cat.get("phase") or self.work_item_phases.get(cat.get("work_item_id")) or "model")
            self._ensure_phase(cphase)
            if cid not in self.categories:
                self.categories[cid] = {"id": cid, "name": cname, "steps": [], "phase": cphase}
        elif kind == "step_planned":
            st = ev.get("step") or {}
            sid = str(st.get("id") or st.get("name") or st.get("target") or "")
            cid = str(st.get("category_id") or st.get("folder") or "default")
            sphase = normalize_phase(st.get("phase") or self.work_item_phases.get(st.get("work_item_id")) or "model")
            self._ensure_phase(sphase)
            if cid not in self.categories:
                self.categories[cid] = {"id": cid, "name": str(st.get("folder") or cid), "steps": [], "phase": sphase}
            if sid and sid not in self.steps_by_id:
                entry = {
                    "id": sid,
                    "name": st.get("target") or st.get("name") or sid,
                    "action": st.get("action") or "add",
                    "kind": st.get("kind") or "measure",
                    "description": st.get("description") or "",
                    "dax": st.get("dax") or "",
                    "old_dax": st.get("old_dax") or st.get("oldDax") or "",
                    "status": "pending",
                    "detail": {},
                    "reason": "",
                }
                self.steps_by_id[sid] = entry
                self.categories[cid]["steps"].append(entry)
        elif kind in ("step_started", "step_done", "step_failed", "step_manual"):
            sid = str(ev.get("step_id") or "")
            entry = self.steps_by_id.get(sid)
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
                if kind == "step_done" and self.is_simulation:
                    state_text = "模拟完成"
                self.current_text = f"{entry['name']} {state_text}"
                if ev.get("reason"):
                    entry["reason"] = str(ev["reason"])
        elif kind == "task_finished":
            ok = bool(ev.get("ok", True))
            if self.started_at and self.last_event_ts:
                self.elapsed = max(self.elapsed, int(self.last_event_ts - self.started_at))
            if self.is_simulation:
                self.status = "simulated"
                self.current_text = "模拟完成，非真实验收"
            elif self.phases["visual"]["status"] == "manual" and not self.visual_verified:
                self.status = "running"
                self.current_text = "待确认视觉渲染并签收"
            elif ok and any(step["status"] != "done" for step in self.steps_by_id.values()):
                self.status = "review"
                self.current_text = "任务已结束，仍有步骤未完成或未验证"
            elif ok:
                self.status = "done"
                self.current_text = "全部步骤已完成"
            else:
                self.status = "failed"
                self.current_text = str(ev.get("reason") or "任务执行失败")

    def mark_visual_signed_off(self):
        if self.is_simulation:
            return False
        self.visual_verified = True
        self.phases["visual"]["status"] = "done"
        self.phases["visual"]["time"] = "已签收"
        self.status = "done"
        self.current_text = "已签收交付 (visual_verified = true)"
        if self.workspace and self.item_id:
            spec_path = Path(self.workspace) / "work-items" / self.item_id / "spec.json"
            spec = _read_json(spec_path, {})
            if isinstance(spec, dict):
                spec["visual_verified"] = True
                if spec.get("status") in ("in_progress", "confirmed", "draft"):
                    spec["status"] = "delivered"
                _write_json(spec_path, spec)
        return True

class WorkbenchHubWindow(QWidget):
    """Single-instance translucent multi-task review workbench."""

    def __init__(self, initial_payload: dict):
        super().__init__()
        self.setWindowTitle("PBI Workbench")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self.collapsed = False
        self.active_tab = "active"
        self.project_filter = "ALL"
        self.archive_query = ""
        self.drag_pos = None
        self.expanded_size = QSize(480, 580)
        self.scroll_area = None

        self.expanded_tasks = {}
        self.expanded_phases = {}
        self.expanded_folders = {}
        self.expanded_steps = {}

        self.sessions: dict[str, TaskSession] = {}
        self.session_order: list[str] = []
        self.ui_state = _read_json(HUB_STATE_FILE, {"archived": {}, "hidden": []})

        self._setup_tray()
        self._setup_ipc()
        self._init_ui()
        self.register_task(initial_payload)
        self._apply_window_geometry(initial=True)

        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self._on_tick)
        self.tick_timer.start(1000)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._on_poll)
        self.poll_timer.start(350)

    def _setup_tray(self):
        self.tray = QSystemTrayIcon(_create_brand_icon(32), self)
        self.tray.setToolTip("PBI Workbench · 点击恢复工作台")
        menu = QMenu()
        act_show = QAction("显示工作台", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_toggle = QAction("展开 / 收起", self)
        act_toggle.triggered.connect(self._toggle_collapse)
        act_quit = QAction("退出工作台", self)
        act_quit.triggered.connect(QApplication.quit)
        menu.addAction(act_show)
        menu.addAction(act_toggle)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._restore_from_tray()

    def _restore_from_tray(self):
        if any(sess.pending_receipts for sess in self.sessions.values()):
            self._rebuild_ui()
        self.show()
        self.raise_()
        self.activateWindow()
        for sess in self.sessions.values():
            sess._write_consumption_receipt(visible=self.isVisible())

    def _setup_ipc(self):
        self.server = QLocalServer(self)
        if not self.server.listen(HUB_SERVER_NAME):
            # Never unlink a name that may belong to a live hub (including a
            # concurrent launch). A failed readiness check is not permission
            # to replace its listener.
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
            self.register_task(payload)
            self._restore_from_tray()
            self._acknowledge_ready(payload)
        except (ValueError, OSError):
            # No receipt means the caller reports failure, never a false ready.
            pass

    def _acknowledge_ready(self, payload: dict) -> bool:
        """Receipt is emitted only for the requested session in a shown UI."""
        if not payload.get("ready_file") or not payload.get("ready_token"):
            return False
        QApplication.processEvents()
        item = payload.get("item") or payload.get("command") or "TASK"
        spool = payload.get("spool") or payload.get("replay") or ""
        workspace = payload.get("workspace") or ""
        matching = [
            sess for sess in self.sessions.values()
            if sess.item_id == item and _same_path(sess.spool, spool)
            and _same_path(sess.workspace, workspace)
        ]
        if not self.isVisible() or not matching:
            return False
        for sess in matching:
            sess._write_consumption_receipt(visible=True)
        _write_json(Path(payload["ready_file"]), {
            "ok": True,
            "token": payload["ready_token"],
            "protocol": 2,
            "visible": True,
            "item": payload.get("item") or "",
            "spool": payload.get("spool") or "",
            "consumed_offset": matching[0].file_offset,
            "updated_at": datetime.now().astimezone().isoformat(),
        })
        return True

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self.shell = QFrame(self)
        self.shell.setObjectName("HubShell")
        self.shell.setStyleSheet("""
            #HubShell {
                background-color: rgba(255, 255, 255, 245);
                border: 1px solid rgba(15, 23, 42, 28);
                border-radius: 14px;
            }
            QLabel, QPushButton, QLineEdit {
                font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
            }
            QLabel { color: #0F172A; border: none; }
        """)
        outer.addWidget(self.shell)

        self.shell_layout = QVBoxLayout(self.shell)
        self.shell_layout.setContentsMargins(0, 0, 0, 0)
        self.shell_layout.setSpacing(0)

    def _apply_window_geometry(self, initial: bool = False):
        if self.collapsed:
            live_cnt = len(self._live_sessions())
            h = 56 if live_cnt == 0 else (72 + live_cnt * 34)
            self.setMinimumSize(380, h)
            self.setMaximumSize(520, h)
            self.resize(412, h)
        else:
            self.setMinimumSize(420, 420)
            self.setMaximumSize(1000, 1400)
            self.resize(self.expanded_size)

        if initial:
            screen = QGuiApplication.primaryScreen()
            if screen:
                geo = screen.availableGeometry()
                self.move(geo.right() - self.width() - 20, geo.top() + 24)

    def _save_ui_state(self):
        _write_json(HUB_STATE_FILE, self.ui_state)

    def _live_sessions(self) -> list[TaskSession]:
        return [
            self.sessions[k]
            for k in self.session_order
            if not self.sessions[k].archived
            and not self.sessions[k].hidden
            and self.sessions[k].status in ("running", "review")
        ]

    def register_task(self, payload: dict):
        workspace = payload.get("workspace") or ""
        item_id = payload.get("item") or payload.get("command") or "TASK"
        spool = payload.get("spool") or ""
        replay = payload.get("replay") or ""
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
                data = _read_json(Path(replay), {})
                sess.apply_document(data)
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
            if spool:
                sess.spool = spool
                sess.file_offset = 0
                sess.pending_receipts.clear()
            sess.archived = False
            sess.status = "running"
            sess.started_at = time.time()
            sess.elapsed = 0
            self.session_order.remove(key)
            self.session_order.insert(0, key)
            sess.poll_events()

        self.expanded_tasks[key] = True
        self._scan_workspace_history(sess.workspace or workspace)
        self._rebuild_ui()
        sess._write_consumption_receipt(visible=self.isVisible())

    def _scan_workspace_history(self, workspace: str):
        if not workspace:
            return
        wi_root = Path(workspace) / "work-items"
        if not wi_root.is_dir():
            return
        for item_dir in sorted(wi_root.iterdir(), reverse=True):
            ev_file = item_dir / "task-events.json"
            if not ev_file.is_file():
                continue
            item_id = item_dir.name
            key = f"{Path(workspace).name}::{item_id}"
            if key in self.sessions or key in self.ui_state.get("hidden", []):
                continue
            sess = TaskSession(key, item_id, workspace=workspace)
            data = _read_json(ev_file, {})
            sess.apply_document(data)
            sess.archived = True
            sess.archived_at = self.ui_state.get("archived", {}).get(key, "历史记录")
            self.sessions[key] = sess
            self.session_order.append(key)

    def _on_poll(self):
        dirty = False
        for key in list(self.session_order):
            sess = self.sessions[key]
            if sess.poll_events() or sess.pending_receipts:
                dirty = True
        if dirty:
            self._rebuild_ui()
        for sess in self.sessions.values():
            sess._write_consumption_receipt(visible=self.isVisible())

    def _on_tick(self):
        changed = False
        for sess in self.sessions.values():
            if sess.status == "running" and sess.phases["visual"]["status"] != "manual":
                if sess.started_at is None:
                    sess.started_at = time.time()
                sess.elapsed = max(0, int(time.time() - sess.started_at))
                changed = True
        if changed and self.isVisible():
            for lbl in self.findChildren(QLabel):
                tid = lbl.property("timer_key")
                if tid and tid in self.sessions:
                    lbl.setText(_fmt_elapsed(self.sessions[tid].elapsed))

    def _toggle_collapse(self):
        if not self.collapsed:
            self.expanded_size = self.size()
        self.collapsed = not self.collapsed
        self._apply_window_geometry(initial=False)
        self._rebuild_ui()

    def _clear_layout(self, layout):
        while layout.count():
            child = layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
            elif child.layout():
                self._clear_layout(child.layout())

    def _rebuild_ui(self):
        saved_scroll = 0
        if self.scroll_area is not None:
            try:
                saved_scroll = self.scroll_area.verticalScrollBar().value()
            except RuntimeError:
                saved_scroll = 0
        self.scroll_area = None

        self._clear_layout(self.shell_layout)
        if self.collapsed:
            self._build_collapsed()
        else:
            self._build_expanded()
            if saved_scroll > 0:
                QTimer.singleShot(0, lambda v=saved_scroll: self._restore_scroll(v))

    def _restore_scroll(self, val: int):
        if self.scroll_area is not None:
            try:
                self.scroll_area.verticalScrollBar().setValue(val)
            except RuntimeError:
                pass

    def _build_collapsed(self):
        box = QVBoxLayout()
        box.setContentsMargins(12, 8, 10, 8)
        box.setSpacing(6)

        live = self._live_sessions()
        top = QHBoxLayout()
        top.setSpacing(8)
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(22, 22)
        icon_lbl.setPixmap(_create_brand_icon(22).pixmap(22, 22))
        top.addWidget(icon_lbl)

        if len(live) == 1:
            txt = f"{live[0].pbip_name.replace('.pbip', '')} · {live[0].title}"
        elif len(live) > 1:
            txt = f"{len(live)} 个任务活跃 / 待审查"
        else:
            active_n = sum(1 for k in self.session_order if not self.sessions[k].archived and not self.sessions[k].hidden)
            txt = f"PBI Workbench · {active_n} 项任务" if active_n else "PBI Workbench · 空闲"

        title_lbl = QLabel(txt)
        title_lbl.setStyleSheet("font-size: 12px; font-weight: 600;")
        top.addWidget(title_lbl, 1)

        btn_exp = _icon_btn("chev_down", "展开工作台")
        btn_exp.clicked.connect(self._toggle_collapse)
        btn_hide = _icon_btn("close", "最小化到托盘")
        btn_hide.clicked.connect(self.hide)
        top.addWidget(btn_exp)
        top.addWidget(btn_hide)
        box.addLayout(top)

        if live:
            sep = QFrame()
            sep.setFixedHeight(1)
            sep.setStyleSheet("background-color: rgba(15, 23, 42, 16);")
            box.addWidget(sep)
            for s in live:
                row_card = QFrame()
                row_card.setObjectName("CollapsedRow")
                row_card.setStyleSheet("#CollapsedRow { background-color: rgba(241, 245, 249, 210); border-radius: 7px; }")
                row = QHBoxLayout(row_card)
                row.setContentsMargins(8, 4, 8, 4)
                row.setSpacing(6)

                dot = QLabel("●")
                dot.setFixedSize(10, 14)
                dot.setStyleSheet(f"color: {'#D97706' if s.status == 'review' else '#2563EB'}; font-size: 8px;")
                m = QLabel(s.pbip_name.replace(".pbip", ""))
                m.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                m.setStyleSheet("background-color: rgba(15,23,42,14); border-radius: 4px; padding: 1px 5px; font-size: 10px; color: #475569;")
                t = QLabel(f"{s.title} · {s.task_mode_label}")
                t.setStyleSheet("font-size: 11.5px; font-weight: 500;")
                st_txt = QLabel(s.current_text)
                st_txt.setStyleSheet("font-size: 10.5px; color: #64748B;")
                tm = QLabel(_fmt_elapsed(s.elapsed))
                tm.setProperty("timer_key", s.key)
                tm.setStyleSheet("font-family: Consolas; font-size: 11px; color: #475569;")

                row.addWidget(dot)
                row.addWidget(m)
                row.addWidget(t, 1)
                row.addWidget(st_txt)
                row.addWidget(tm)
                box.addWidget(row_card)

        box.addStretch(1)
        self.shell_layout.addLayout(box)

    def _build_expanded(self):
        head = QFrame()
        head.setObjectName("HubHead")
        head.setStyleSheet("#HubHead { background: transparent; border-bottom: 1px solid rgba(15, 23, 42, 20); }")
        hl = QVBoxLayout(head)
        hl.setContentsMargins(14, 12, 12, 10)
        hl.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(22, 22)
        icon_lbl.setPixmap(_create_brand_icon(22).pixmap(22, 22))
        top.addWidget(icon_lbl)
        title = QLabel("PBI Workbench")
        title.setStyleSheet("font-size: 13px; font-weight: 700;")
        top.addWidget(title, 1)

        filter_txt = "全部项目" if self.project_filter == "ALL" else self.project_filter.replace(".pbip", "")
        proj_btn = QPushButton(f" {filter_txt} ▾")
        proj_btn.setIcon(_svg_like_icon("layers", "#475569", 13))
        proj_btn.setIconSize(QSize(13, 13))
        proj_btn.setStyleSheet(
            "QPushButton { background-color: rgba(255,255,255,240); border: 1px solid rgba(15,23,42,24); "
            "border-radius: 7px; padding: 4px 10px; font-size: 11.5px; font-weight: 500; color: #334155; }"
            "QPushButton:hover { background-color: #FFFFFF; border-color: rgba(15,23,42,45); }"
        )
        proj_btn.clicked.connect(lambda: self._open_project_menu(proj_btn))
        top.addWidget(proj_btn)

        btn_col = _icon_btn("chev_up", "收起为胶囊")
        btn_col.clicked.connect(self._toggle_collapse)
        btn_cls = _icon_btn("close", "最小化到托盘")
        btn_cls.clicked.connect(self.hide)
        top.addWidget(btn_col)
        top.addWidget(btn_cls)
        hl.addLayout(top)

        all_vis = [self.sessions[k] for k in self.session_order if not self.sessions[k].hidden]
        match = lambda s: self.project_filter == "ALL" or s.pbip_name == self.project_filter
        active_list = [s for s in all_vis if not s.archived and match(s)]
        arch_list = [s for s in all_vis if s.archived and match(s)]

        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(6)

        seg_box = QFrame()
        seg_box.setObjectName("SegBox")
        seg_box.setStyleSheet("#SegBox { background-color: rgba(15,23,42,14); border-radius: 8px; }")
        seg_l = QHBoxLayout(seg_box)
        seg_l.setContentsMargins(3, 3, 3, 3)
        seg_l.setSpacing(2)
        for tid, label, cnt in (("active", "进行中", len(active_list)), ("archive", "已归档", len(arch_list))):
            b = QPushButton(f"{label} {cnt}")
            is_act = self.active_tab == tid
            b.setStyleSheet(
                f"QPushButton {{ border: none; border-radius: 6px; padding: 4px 11px; font-size: 11.5px; "
                f"font-weight: {'600' if is_act else '500'}; "
                f"background-color: {'#FFFFFF' if is_act else 'transparent'}; "
                f"color: {'#0F172A' if is_act else '#64748B'}; }}"
            )
            b.clicked.connect(lambda _=False, t=tid: self._switch_tab(t))
            seg_l.addWidget(b)
        tabs_row.addWidget(seg_box)
        tabs_row.addStretch(1)

        if self.active_tab == "active" and any(s.status in ("done", "failed", "simulated", "cancelled") for s in active_list):
            ba = QPushButton("归档已完成")
            ba.setStyleSheet("QPushButton { border: none; color: #64748B; font-size: 11.5px; padding: 3px 6px; background: transparent; } QPushButton:hover { color: #0F172A; }")
            ba.clicked.connect(self._archive_all_finished)
            tabs_row.addWidget(ba)
        hl.addLayout(tabs_row)
        self.shell_layout.addWidget(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            "QScrollArea { background-color: rgba(248, 250, 252, 238); border: none; }"
            "QScrollBar:vertical { width: 6px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(15,23,42,36); border-radius: 3px; }"
        )
        self.scroll_area = scroll

        body = QWidget()
        body.setStyleSheet("background: transparent;")
        bl = QVBoxLayout(body)
        bl.setContentsMargins(12, 10, 12, 12)
        bl.setSpacing(10)

        if self.active_tab == "archive":
            search = QLineEdit(self.archive_query)
            search.setPlaceholderText("搜索历史任务编号或标题…")
            search.setStyleSheet(
                "QLineEdit { background-color: #FFFFFF; border: 1px solid rgba(15,23,42,24); "
                "border-radius: 7px; padding: 6px 10px; font-size: 12px; color: #0F172A; }"
            )
            search.textChanged.connect(self._on_search_changed)
            bl.addWidget(search)
            q = self.archive_query.strip().lower()
            target_list = [s for s in arch_list if not q or q in s.item_id.lower() or q in s.title.lower()]
        else:
            target_list = active_list

        if not target_list:
            empty = QLabel("当前筛选条件下暂无任务")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #94A3B8; font-size: 12px; padding: 36px;")
            bl.addWidget(empty)
        else:
            for sess in target_list:
                bl.addWidget(self._build_task_card(sess, is_archive=(self.active_tab == "archive")))

        bl.addStretch(1)
        scroll.setWidget(body)
        self.shell_layout.addWidget(scroll, 1)

        foot = QFrame()
        foot.setFixedHeight(18)
        foot.setStyleSheet("background-color: rgba(248, 250, 252, 238); border-bottom-left-radius: 14px; border-bottom-right-radius: 14px;")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(12, 0, 4, 2)
        hint = QLabel("拖拽右下角可调整大小 · Esc 收起至托盘")
        hint.setStyleSheet("font-size: 10px; color: #94A3B8;")
        fl.addWidget(hint, 1)
        fl.addWidget(QSizeGrip(self))
        self.shell_layout.addWidget(foot)

    def _build_task_card(self, sess: TaskSession, is_archive: bool) -> QWidget:
        card = QFrame()
        card.setObjectName("TaskCard")
        border_col = "rgba(37,99,235,85)" if sess.status == "running" else (
            "rgba(220,38,38,85)" if sess.status == "failed" else "rgba(15,23,42,22)"
        )
        card.setStyleSheet(
            f"#TaskCard {{ background-color: rgba(255,255,255,252); border: 1px solid {border_col}; border-radius: 11px; }}"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 10, 10)
        cl.setSpacing(7)

        top = QHBoxLayout()
        top.setSpacing(8)
        dot_color = {"running": "#2563EB", "review": "#D97706", "done": "#16A34A", "failed": "#DC2626"}.get(sess.status, "#64748B")
        dot = QLabel("●")
        dot.setFixedSize(10, 16)
        dot.setStyleSheet(f"color: {dot_color}; font-size: 8px;")
        top.addWidget(dot)

        info_col = QVBoxLayout()
        info_col.setSpacing(3)
        t_lbl = QLabel(sess.title)
        t_lbl.setStyleSheet("font-size: 13px; font-weight: 600; color: #0F172A;")

        sub_row = QHBoxLayout()
        sub_row.setSpacing(5)
        m_tag = QLabel(sess.pbip_name.replace(".pbip", ""))
        m_tag.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        m_tag.setStyleSheet("background-color: rgba(15,23,42,14); border-radius: 4px; padding: 1px 5px; font-size: 10.5px; color: #475569; font-weight: 500;")
        id_tag = QLabel(sess.item_id)
        id_tag.setStyleSheet("font-family: Consolas; font-size: 10.5px; color: #64748B;")
        st_lbl = QLabel(f"· {sess.current_text}")
        st_lbl.setStyleSheet("font-size: 11px; color: #64748B;")
        sub_row.addWidget(m_tag)
        mode_tag = QLabel(sess.task_mode_label)
        mode_tag.setObjectName("TaskModeLabel")
        mode_tag.setStyleSheet("background-color: rgba(245,158,11,22); border-radius: 4px; padding: 1px 5px; font-size: 10.5px; color: #92400E;")
        sub_row.addWidget(mode_tag)
        sub_row.addWidget(id_tag)
        sub_row.addWidget(st_lbl, 1)

        info_col.addWidget(t_lbl)
        info_col.addLayout(sub_row)
        top.addLayout(info_col, 1)

        tm = QLabel(_fmt_elapsed(sess.elapsed))
        tm.setProperty("timer_key", sess.key)
        tm.setStyleSheet("font-family: Consolas; font-size: 11px; color: #64748B;")
        top.addWidget(tm)

        dir_btn = _icon_btn("folder", f"左键：打开 PBIP 工程目录\n右键：打开 work-items/{sess.item_id}")
        dir_btn.clicked.connect(lambda _=False, s=sess: self._open_dir(s.project_dir))
        dir_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        dir_btn.customContextMenuRequested.connect(lambda _pos, s=sess: self._open_item_dir(s))
        top.addWidget(dir_btn)

        if is_archive:
            r_btn = _icon_btn("restore", "恢复到当前任务")
            r_btn.clicked.connect(lambda _=False, k=sess.key: self._restore_task(k))
            rm_btn = _icon_btn("close", "仅从显示层移除", color="#DC2626", hover_red=True)
            rm_btn.clicked.connect(lambda _=False, k=sess.key: self._hide_task(k))
            top.addWidget(r_btn)
            top.addWidget(rm_btn)
        elif sess.status != "running":
            a_btn = _icon_btn("archive", "归档此任务")
            a_btn.clicked.connect(lambda _=False, k=sess.key: self._archive_task(k))
            top.addWidget(a_btn)

        is_exp = bool(self.expanded_tasks.get(sess.key, False))
        exp_btn = _icon_btn("chev_up" if is_exp else "chev_down", "展开/收起详情")
        exp_btn.clicked.connect(lambda _=False, k=sess.key: self._toggle_map(self.expanded_tasks, k))
        top.addWidget(exp_btn)
        cl.addLayout(top)

        sess.restore_phases(sess.phases)
        phase_order = get_effective_phase_order(sess.phases)
        done_n = sum(1 for pid in phase_order if sess.phases[pid]["status"] == "done")
        pct = done_n / len(phase_order)
        track = QFrame()
        track.setFixedHeight(2)
        track.setStyleSheet("background-color: rgba(15,23,42,12); border-radius: 1px;")
        tl = QHBoxLayout(track)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)
        if pct > 0:
            fill = QFrame()
            fill.setFixedHeight(2)
            fill_col = {"done": "#16A34A", "failed": "#DC2626", "review": "#D97706"}.get(sess.status, "#2563EB")
            fill.setStyleSheet(f"background-color: {fill_col}; border-radius: 1px;")
            tl.addWidget(fill, int(pct * 100))
        if pct < 1:
            tl.addStretch(int((1 - pct) * 100))
        cl.addWidget(track)

        if is_exp:
            if sess.pending_decisions:
                dec_lbl = QLabel(f"待确认事项：共 {len(sess.pending_decisions)} 项（请在对话中确认）")
                dec_lbl.setWordWrap(True)
                dec_lbl.setStyleSheet("background-color: rgba(245,158,11,30); color: #92400E; border-radius: 6px; padding: 5px 8px; font-size: 11.5px;")
                cl.addWidget(dec_lbl)

            for idx, pid in enumerate(phase_order):
                ph = sess.phases[pid]
                pkey = f"{sess.key}:{pid}"
                node = TimelineNodeWidget(ph["status"], is_last=(idx == len(phase_order) - 1))

                prow = QHBoxLayout()
                prow.setSpacing(7)
                prow.addWidget(PhaseIconWidget(ph["status"]))
                pname = QLabel(ph["name"])
                pname.setStyleSheet(f"font-size: 12px; font-weight: 500; color: {'#94A3B8' if ph['status'] == 'pending' else '#0F172A'};")
                prow.addWidget(pname, 1)
                ptime = QLabel("模拟完成" if ph["status"] == "done" and (sess.is_simulation or (ph.get("detail") or {}).get("simulation")) else ph["time"])
                ptime.setStyleSheet("font-size: 11px; color: #64748B;")
                prow.addWidget(ptime)
                p_exp = _icon_btn("chev_down" if self.expanded_phases.get(pkey, pid == "model") else "chev_right")
                p_exp.setFixedSize(18, 18)
                p_exp.clicked.connect(lambda _=False, k=pkey: self._toggle_map(self.expanded_phases, k))
                prow.addWidget(p_exp)
                node.vbox.addLayout(prow)

                if self.expanded_phases.get(pkey, pid == "model"):
                    detail = ph.get("detail") or {}
                    sum_lines = detail.get("summary_lines") or []
                    if sum_lines:
                        sl = QLabel(" · ".join(str(x) for x in sum_lines))
                        sl.setWordWrap(True)
                        sl.setStyleSheet("margin-left: 22px; background-color: rgba(15,23,42,10); color: #475569; border-radius: 6px; padding: 5px 8px; font-size: 11px;")
                        node.vbox.addWidget(sl)
                    if ph["reason"]:
                        rl = QLabel(ph["reason"])
                        rl.setWordWrap(True)
                        rl.setStyleSheet("margin-left: 22px; background-color: rgba(220,38,38,20); color: #DC2626; border-radius: 6px; padding: 5px 8px; font-size: 11px;")
                        node.vbox.addWidget(rl)
                    if sess.categories:
                        self._render_categories(node.vbox, sess, phase=pid)
                    bpa_n = detail.get("bpa_violations")
                    if bpa_n:
                        bpa_lbl = QLabel(f"BPA: {bpa_n} 条格式建议")
                        bpa_lbl.setStyleSheet("margin-left: 22px; font-size: 10.5px; color: #94A3B8;")
                        node.vbox.addWidget(bpa_lbl)
                    if pid == "visual" and ph["status"] == "manual" and not sess.visual_verified and not sess.is_simulation:
                        sbtn = QPushButton(" 确认视觉无误并签收")
                        sbtn.setIcon(_svg_like_icon("check", "#15803D", 13))
                        sbtn.setIconSize(QSize(13, 13))
                        sbtn.setStyleSheet(
                            "QPushButton { margin-left: 22px; background-color: rgba(22,163,74,25); color: #15803D; "
                            "border: 1px solid rgba(22,163,74,75); border-radius: 7px; padding: 5px 10px; font-size: 11.5px; font-weight: 600; }"
                            "QPushButton:hover { background-color: rgba(22,163,74,45); }"
                        )
                        sbtn.clicked.connect(lambda _=False, s=sess: self._signoff_task(s))
                        node.vbox.addWidget(sbtn)

                cl.addWidget(node)

        return card

    def _render_categories(self, parent_layout, sess: TaskSession, phase="model"):
        for cid, cat in sess.categories.items():
            if normalize_phase(cat.get("phase") or "model") != phase:
                continue
            fkey = f"{sess.key}:{cid}"
            f_open = self.expanded_folders.get(fkey, True)

            fbox = QFrame()
            fbox.setObjectName("FolderBox")
            fbox.setStyleSheet("#FolderBox { margin-left: 22px; background-color: #FFFFFF; border: 1px solid rgba(15,23,42,20); border-radius: 8px; }")
            fl = QVBoxLayout(fbox)
            fl.setContentsMargins(0, 0, 0, 0)
            fl.setSpacing(0)

            fbtn = QPushButton(f"  {cat['name']} ({len(cat['steps'])})")
            fbtn.setIcon(_svg_like_icon("folder", "#475569", 13))
            fbtn.setIconSize(QSize(13, 13))
            fbtn.setStyleSheet(
                "QPushButton { text-align: left; border: none; background-color: #F8FAFC; "
                "border-top-left-radius: 8px; border-top-right-radius: 8px; "
                "padding: 6px 9px; font-size: 11.5px; font-weight: 600; color: #334155; }"
                "QPushButton:hover { background-color: #F1F5F9; }"
            )
            fbtn.clicked.connect(lambda _=False, k=fkey: self._toggle_map(self.expanded_folders, k))
            fl.addWidget(fbtn)

            if f_open:
                for st in cat["steps"]:
                    skey = f"{sess.key}:{st['id']}"
                    s_open = self.expanded_steps.get(skey, False)
                    act = ACTION_LABELS.get(st["action"], st["action"])
                    knd = KIND_LABELS.get(st["kind"], st["kind"])

                    row_frame = QFrame()
                    row_frame.setObjectName("MeasureRow")
                    row_frame.setStyleSheet("#MeasureRow { border-top: 1px solid rgba(15,23,42,14); background: #FFFFFF; }")
                    rl = QVBoxLayout(row_frame)
                    rl.setContentsMargins(8, 6, 8, 6)
                    rl.setSpacing(5)

                    top_r = QHBoxLayout()
                    top_r.setSpacing(6)

                    badge_styles = {
                        "add": ("rgba(22,163,74,26)", "#16A34A"),
                        "modify": ("rgba(37,99,235,24)", "#2563EB"),
                        "remove": ("rgba(220,38,38,24)", "#DC2626"),
                    }
                    b_bg, b_fg = badge_styles.get(st["action"], ("rgba(15,23,42,14)", "#475569"))
                    b_act = QLabel(act)
                    b_act.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                    b_act.setStyleSheet(f"background-color: {b_bg}; color: {b_fg}; border-radius: 4px; padding: 1px 5px; font-size: 10px; font-weight: 600;")
                    top_r.addWidget(b_act)

                    k_bg = "rgba(124,58,237,22)" if st["kind"] == "relationship" else "rgba(15,23,42,14)"
                    k_fg = "#7C3AED" if st["kind"] == "relationship" else "#475569"
                    b_knd = QLabel(knd)
                    b_knd.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                    b_knd.setStyleSheet(f"background-color: {k_bg}; color: {k_fg}; border-radius: 4px; padding: 1px 5px; font-size: 10px; font-weight: 500;")
                    top_r.addWidget(b_knd)

                    name_btn = QPushButton(st["name"])
                    name_btn.setStyleSheet(
                        "QPushButton { text-align: left; border: none; background: transparent; padding: 1px 2px; font-size: 11.5px; font-weight: 500; color: #0F172A; }"
                    )
                    name_btn.clicked.connect(lambda _=False, k=skey: self._toggle_map(self.expanded_steps, k))
                    top_r.addWidget(name_btn, 1)

                    state_text = {"pending": "待执行", "running": "执行中", "done": "已完成", "failed": "失败", "manual": "待确认"}.get(st["status"], st["status"])
                    if st["status"] == "done" and (sess.is_simulation or st.get("simulation")):
                        state_text = "模拟完成"
                    status_lbl = QLabel(state_text)
                    status_lbl.setStyleSheet("font-size: 10.5px; color: #64748B;")
                    top_r.addWidget(status_lbl)

                    chev_b = _icon_btn("chev_up" if s_open else "chev_down")
                    chev_b.setFixedSize(18, 18)
                    chev_b.clicked.connect(lambda _=False, k=skey: self._toggle_map(self.expanded_steps, k))
                    top_r.addWidget(chev_b)
                    rl.addLayout(top_r)

                    if s_open:
                        if st["description"]:
                            dl = QLabel(st["description"])
                            dl.setWordWrap(True)
                            dl.setStyleSheet("font-size: 11px; color: #475569; padding-top: 2px;")
                            rl.addWidget(dl)
                        formatted = _format_dax_display(st["dax"])
                        if formatted:
                            code = QTextEdit()
                            code.setReadOnly(True)
                            code.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
                            code.setPlainText(formatted)
                            code.setMaximumHeight(140)
                            code.setStyleSheet("font-family: Consolas; font-size: 11px; background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 5px; color: #334155;")
                            rl.addWidget(code)

                            tools_row = QHBoxLayout()
                            tools_row.addStretch(1)
                            c_btn = QPushButton("复制")
                            c_btn.setStyleSheet("QPushButton { border: 1px solid #CBD5E1; border-radius: 4px; padding: 2px 8px; font-size: 10.5px; background: #FFFFFF; color: #334155; }")
                            c_btn.clicked.connect(lambda _=False, txt=formatted: QApplication.clipboard().setText(txt))
                            z_btn = QPushButton("放大审查")
                            z_btn.setStyleSheet("QPushButton { border: 1px solid #CBD5E1; border-radius: 4px; padding: 2px 8px; font-size: 10.5px; background: #FFFFFF; color: #334155; }")
                            z_btn.clicked.connect(lambda _=False, item=st: DaxZoomDialog(item["name"], item["description"], item["dax"], item.get("old_dax", ""), self).exec())
                            tools_row.addWidget(c_btn)
                            tools_row.addWidget(z_btn)
                            rl.addLayout(tools_row)

                    fl.addWidget(row_frame)

            parent_layout.addWidget(fbox)

    def _open_project_menu(self, anchor_btn):
        menu = QMenu(self)
        counts = {}
        for k in self.session_order:
            s = self.sessions[k]
            if not s.hidden:
                counts[s.pbip_name] = counts.get(s.pbip_name, 0) + 1
        act_all = QAction(f"全部项目 ({sum(counts.values())})", self)
        act_all.triggered.connect(lambda: self._set_project_filter("ALL"))
        menu.addAction(act_all)
        menu.addSeparator()
        for pbip, cnt in sorted(counts.items()):
            act = QAction(f"{pbip} ({cnt})", self)
            act.triggered.connect(lambda _=False, p=pbip: self._set_project_filter(p))
            menu.addAction(act)
        menu.exec(anchor_btn.mapToGlobal(QPoint(0, anchor_btn.height())))

    def _set_project_filter(self, pbip: str):
        self.project_filter = pbip
        self._rebuild_ui()

    def _switch_tab(self, tab: str):
        self.active_tab = tab
        self._rebuild_ui()

    def _on_search_changed(self, text: str):
        self.archive_query = text
        self._rebuild_ui()

    def _toggle_map(self, mapping: dict, key: str):
        mapping[key] = not mapping.get(key, False)
        self._rebuild_ui()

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

    def _signoff_task(self, sess: TaskSession):
        sess.mark_visual_signed_off()
        self._rebuild_ui()

    def _archive_task(self, key: str):
        if key in self.sessions:
            stamp = datetime.now().strftime("%m-%d %H:%M")
            self.sessions[key].archived = True
            self.sessions[key].archived_at = stamp
            self.ui_state.setdefault("archived", {})[key] = stamp
            self._save_ui_state()
            self._rebuild_ui()

    def _archive_all_finished(self):
        stamp = datetime.now().strftime("%m-%d %H:%M")
        for s in self.sessions.values():
            if not s.archived and not s.hidden and s.status in ("done", "failed", "simulated", "cancelled"):
                if self.project_filter == "ALL" or s.pbip_name == self.project_filter:
                    s.archived = True
                    s.archived_at = stamp
                    self.ui_state.setdefault("archived", {})[s.key] = stamp
        self._save_ui_state()
        self._rebuild_ui()

    def _restore_task(self, key: str):
        if key in self.sessions:
            self.sessions[key].archived = False
            self.ui_state.get("archived", {}).pop(key, None)
            self.active_tab = "active"
            self._save_ui_state()
            self._rebuild_ui()

    def _hide_task(self, key: str):
        if key in self.sessions:
            self.sessions[key].hidden = True
            self.ui_state.setdefault("hidden", []).append(key)
            self._save_ui_state()
            self._rebuild_ui()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self.drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_pos)

    def mouseReleaseEvent(self, _event):
        self.drag_pos = None

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()

class CleanTooltipFilter(QObject):
    """Replace broken translucent-window native QToolTip on Windows with an opaque label."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tip = QLabel(
            None,
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.tip.setStyleSheet(
            "QLabel { background-color: #FFFFFF; color: #0F172A; "
            "border: 1px solid #CBD5E1; padding: 4px 8px; font-size: 11px; }"
        )
        self.tip.hide()

    def eventFilter(self, obj, event):
        et = event.type()
        if et == QEvent.Type.ToolTip:
            text = obj.toolTip() if hasattr(obj, "toolTip") else ""
            if text:
                self.tip.setText(text)
                self.tip.adjustSize()
                self.tip.move(QCursor.pos() + QPoint(12, 16))
                self.tip.show()
            else:
                self.tip.hide()
            return True
        if et in (QEvent.Type.Leave, QEvent.Type.MouseButtonPress, QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
            self.tip.hide()
        return super().eventFilter(obj, event)

def _try_forward_to_running_hub(payload: dict) -> bool:
    if QApplication.instance() is None:
        raise RuntimeError("QApplication must exist before connecting to the hub.")
    sock = QLocalSocket()
    sock.connectToServer(HUB_SERVER_NAME)
    if not sock.waitForConnected(250):
        sock.close()
        return False
    # Direct/older callers also need a receipt; never treat socket writes as
    # success. Keep their temporary receipt local rather than changing payload.
    receipt_dir = None
    request = dict(payload)
    if not request.get("ready_file") or not request.get("ready_token"):
        receipt_dir = tempfile.TemporaryDirectory(prefix="pbi-hub-ready-")
        request.update(ready_file=str(Path(receipt_dir.name) / "ready.json"),
                       ready_token=secrets.token_urlsafe(24))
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
    parser.add_argument("--ready-file", default="")
    parser.add_argument("--ready-token", default="")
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
        "ready_file": args.ready_file,
        "ready_token": args.ready_token,
    }

    app = QApplication.instance() or QApplication(sys.argv)
    if _try_forward_to_running_hub(payload):
        return 0

    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet("""
        QMenu {
            background-color: #FFFFFF;
            color: #0F172A;
            border: 1px solid #E2E8F0;
            border-radius: 8px;
            padding: 4px;
        }
        QMenu::item { padding: 5px 14px; border-radius: 5px; }
        QMenu::item:selected { background-color: #F1F5F9; }
    """)
    tip_filter = CleanTooltipFilter(app)
    app.installEventFilter(tip_filter)
    app.setQuitOnLastWindowClosed(False)
    win = WorkbenchHubWindow(payload)
    win.show()
    for sess in win.sessions.values():
        sess._write_consumption_receipt(visible=win.isVisible())
    win._acknowledge_ready(payload)
    return app.exec()

if __name__ == "__main__":
    sys.exit(main())
