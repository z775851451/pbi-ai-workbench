"""Windows capsule renderer (tkinter).

Companion to ``pbi_capsule.py`` (macOS / PyObjC). Both consume the same
``pbi_progress_model.CapsuleModel`` and the same control channel; only the
rendering and the IPC transport differ:

  * macOS: inherited pipe fd (``--read-fd``) streams events from the CLI.
  * Windows: fd inheritance is unreliable, so the CLI appends events to a
    spool JSONL file (``--spool``) which this process tails.

The capsule is a detached process: the CLI exits immediately after emitting
events; the window stays on screen until closed by the user.
"""
import argparse
import json
import os
import sys
import tempfile
import threading
import time
import tkinter as tk

from pbi_progress_model import (
    CapsuleModel, ROW_H, cleanup_control, control_paths, prepare_control,
)

WIDTH = 340
HEIGHT = 460
HEADER_H = 100
FOOTER_H = 10
BG = "#fcfcfe"
FG = "#1f212b"
MUTED = "#707585"
TONE = {
    "done": "#218542",
    "fail": "#c23645",
    "run": "#2666d1",
    "manual": "#b87a14",
    "pending": "#9196a6",
    "accent": "#474c5c",
}
FONT = ("Consolas", 10) if sys.platform == "win32" else ("Menlo", 10)


def _tail(path, model, stop):
    """Poll a JSONL spool (or control file) and enqueue new events."""
    offset = 0
    while not stop.is_set():
        try:
            with open(path, "r", encoding="utf-8-sig") as stream:
                stream.seek(offset)
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    # A writer may still be appending this JSON event. Retry
                    # the whole line on the next poll rather than losing it.
                    if not line.endswith("\n"):
                        break
                    offset = stream.tell()
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        model.events.put(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        stop.wait(0.15)


class CapsuleWindow:
    """tkinter shell around the shared CapsuleModel."""

    def __init__(self, model, control_id="", debug=False):
        self.model = model
        self.control_id = control_id
        self.debug = debug
        self.stop = threading.Event()
        self.root = tk.Tk()
        self.root.title("PBI Workbench")
        self.root.geometry("%dx%d" % (WIDTH, HEIGHT))
        self.root.configure(bg=BG)
        self.root.attributes("-topmost", True)
        self.root.overrideredirect(True)
        self._drag_offset = None
        self._place()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _place(self):
        try:
            self.root.update_idletasks()
            w = self.root.winfo_width() or WIDTH
            h = self.root.winfo_height() or HEIGHT
            sw = self.root.winfo_screenwidth()
            x = max(0, sw - w - 16)
            self.root.geometry("+%d+%d" % (x, 24))
        except tk.TclError:
            pass

    def _build(self):
        self.chrome = tk.Frame(self.root, bg=BG)
        self.chrome.pack(fill="x", padx=10, pady=(4, 0))
        self.grip = tk.Label(
            self.chrome, text="⠿", bg=BG, fg=MUTED,
            font=("Segoe UI", 10), anchor="w", cursor="fleur")
        self.grip.pack(side="left", fill="x", expand=True)
        self.close_button = tk.Button(
            self.chrome, text="×", command=lambda: self.close(),
            bg=BG, fg=MUTED, activebackground="#e8eaf0",
            activeforeground=FG, font=("Segoe UI", 12),
            bd=0, highlightthickness=0, padx=4, pady=0, cursor="hand2")
        self.close_button.pack(side="right")
        self.header = tk.Label(
            self.root, text="", bg=BG, fg=FG, font=("Segoe UI", 11, "bold"),
            anchor="w", justify="left", wraplength=WIDTH - 24)
        self.header.pack(fill="x", padx=12, pady=(10, 0))
        self.status = tk.Label(
            self.root, text="", bg=BG, fg=MUTED, font=FONT, anchor="w")
        self.status.pack(fill="x", padx=12, pady=(4, 0))
        self.progress = tk.Label(
            self.root, text="", bg=BG, fg=TONE["accent"], font=FONT, anchor="w")
        self.progress.pack(fill="x", padx=12, pady=(2, 6))
        self.tree_frame = tk.Frame(self.root, bg=BG)
        self.tree_frame.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(
            self.tree_frame, bg=BG, highlightthickness=0, bd=0,
            width=WIDTH - 8)
        self.scrollbar = tk.Scrollbar(
            self.tree_frame, orient="vertical", command=self.canvas.yview,
            width=8)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.content = tk.Frame(self.canvas, bg=BG)
        self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.footer = tk.Label(
            self.root, text="Esc 关闭 · Ctrl+C 复制", bg=BG, fg=MUTED,
            font=("Segoe UI", 8), anchor="w")
        self.footer.pack(fill="x", padx=12, pady=(0, 6))
        self.root.bind("<Escape>", lambda _e: self.close())
        self.root.bind("<Control-c>", lambda _e: self._copy_summary())
        for widget in (self.chrome, self.grip, self.header, self.status):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._drag)
            widget.bind("<ButtonRelease-1>", self._end_drag)

    def _start_drag(self, event):
        self._drag_offset = (
            event.x_root - self.root.winfo_x(),
            event.y_root - self.root.winfo_y())

    def _drag(self, event):
        if self._drag_offset is not None:
            dx, dy = self._drag_offset
            self.root.geometry("%+d%+d" % (
                event.x_root - dx, event.y_root - dy))

    def _end_drag(self, _event):
        self._drag_offset = None

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_row_click(self, event):
        """Mirror pbi_capsule.handle_tree_click: phase rows use bare names."""
        widget = event.widget
        row_id = getattr(widget, "_row_id", None)
        if not row_id or not getattr(widget, "_expandable", False):
            return
        if row_id.startswith("phase:") and getattr(widget, "_row_level", 0) == 0:
            phase = row_id.split(":", 1)[1]
            if phase in self.model.expanded:
                self.model.expanded.discard(phase)
            else:
                self.model.expanded.add(phase)
        elif row_id in self.model.expanded:
            self.model.expanded.discard(row_id)
        else:
            self.model.expanded.add(row_id)
        self.model.dirty = True
        self.rebuild()

    def _toggle(self, row_id):
        """Programmatic toggle (control channel arrives via model.apply)."""
        if row_id.startswith("phase:"):
            row_id = row_id.split(":", 1)[1]
        if row_id in self.model.expanded:
            self.model.expanded.discard(row_id)
        else:
            self.model.expanded.add(row_id)
        self.model.dirty = True
        self.rebuild()

    def _copy_summary(self):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.model.summary_text())
        except tk.TclError:
            pass

    def _drain_events(self):
        changed = False
        while True:
            try:
                event = self.model.events.get_nowait()
            except Exception:
                break
            self.model.apply(event)
            changed = True
        if changed:
            self.model.dirty = True

    def rebuild(self):
        for child in list(self.content.winfo_children()):
            child.destroy()
        rows = self.model.rows()
        for index, row in enumerate(rows):
            if row.get("kind") == "note":
                label = tk.Label(
                    self.content, text="    " + row.get("text", ""), bg=BG,
                    fg=MUTED, font=FONT, anchor="w", justify="left")
            else:
                level = row.get("level", 0)
                indent = "  " * level
                glyph = row.get("glyph", "")
                icon = row.get("icon", "")
                label_text = "%s%s %s %s" % (
                    indent, glyph, icon, row.get("label", ""))
                value = row.get("value") or ""
                if value:
                    label_text += "  " + value
                label = tk.Label(
                    self.content, text=label_text, bg=BG,
                    fg=TONE.get(row.get("tone"), FG), font=FONT,
                    anchor="w", justify="left", cursor="hand2"
                    if row.get("expandable") else "arrow")
                label._row_id = row.get("id")
                label._row_level = level
                label._expandable = bool(row.get("expandable"))
                label.bind("<Button-1>", self._on_row_click)
            label.pack(fill="x", anchor="w", padx=6, pady=0)
        self.content.update_idletasks()
        content_h = max(1, len(rows) * ROW_H)
        self.canvas.configure(scrollregion=(0, 0, WIDTH - 20, content_h))
        height = min(560 - HEADER_H - FOOTER_H, content_h)
        if self.root.winfo_height() != height + HEADER_H + FOOTER_H:
            self.root.geometry("%dx%d" % (WIDTH, height + HEADER_H + FOOTER_H))

    def tick(self):
        # A bad event or a Tk teardown race must never kill the UI loop.
        try:
            self._drain_events()
            if self.model.dirty:
                self.rebuild()
                self.header.configure(
                    text="%s · %s" % (self.model.item_id, self.model.item_title)
                    if self.model.item_id else "PBI Workbench")
                self.status.configure(text=self.model.status_line())
                self.progress.configure(
                    text="%d/%d · %s" % (
                        self.model.done_count(), self.model.total_phases(),
                        self.model.elapsed_text()))
                self.model.dirty = False
                if self.debug:
                    sys.stderr.write("capsule tick rows=%d\n" % len(self.model.rows()))
            # Time must continue updating between events, including while an
            # external MCP call is running.
            self.progress.configure(text="%d/%d · %s" % (
                self.model.done_count(), self.model.total_phases(),
                self.model.elapsed_text()))
        except Exception as exc:
            sys.stderr.write("capsule tick error: %s\n" % exc)
        try:
            self.root.after(150, self.tick)
        except tk.TclError:
            pass

    def close(self, *_args):
        self.stop.set()
        if self.control_id:
            cleanup_control(self.control_id)
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spool", default=None,
                        help="JSONL file streaming events from the CLI")
    parser.add_argument("--replay", default=None)
    parser.add_argument("--control-id", default=None)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--item", default=None)
    parser.add_argument("--command", default="task")
    parser.add_argument("--self-test", action="store_true",
                        help="Drain spool once and print summary without a GUI")
    args = parser.parse_args()
    if not args.spool and not args.replay and not args.self_test:
        parser.error("one of --spool, --replay or --self-test is required")

    model = CapsuleModel()
    replay_events = []
    if args.replay:
        try:
            with open(args.replay, "r", encoding="utf-8-sig") as stream:
                payload = json.load(stream)
            replay_events = list(payload.get("events", []))
            for event in replay_events:
                model.events.put(event)
        except (OSError, ValueError, AttributeError):
            pass

    control_path = None
    if args.control_id:
        control_path = prepare_control(args.control_id, {
            "workspace": args.workspace, "item": args.item,
            "command": args.command,
        })

    stop = threading.Event()
    watchers = []
    if args.spool:
        watchers.append(threading.Thread(
            target=_tail, args=(args.spool, model, stop), daemon=True))
    if control_path:
        watchers.append(threading.Thread(
            target=_tail, args=(control_path, model, stop), daemon=True))

    if args.self_test:
        # Non-GUI verification path used by CI / remote Windows agents.
        # Read the spool/replay source directly; no watcher timing dependency.
        for event in replay_events:
            model.apply(event)
        for source in (args.spool, control_path):
            if not source:
                continue
            try:
                with open(source, "r", encoding="utf-8-sig") as stream:
                    for line in stream:
                        line = line.strip()
                        if line:
                            try:
                                model.apply(json.loads(line))
                            except (ValueError, TypeError):
                                continue
            except OSError:
                pass
        print(model.summary_text())
        return 0

    window = CapsuleWindow(
        model, control_id=args.control_id or "",
        debug=bool(os.environ.get("PBI_CAPSULE_DEBUG")))
    original_close = window.close

    def close_with_watchers(*a, **kw):
        stop.set()
        return original_close(*a, **kw)
    window.close = close_with_watchers
    for watcher in watchers:
        watcher.start()
    window.tick()
    window.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
