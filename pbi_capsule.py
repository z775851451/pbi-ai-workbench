"""Standalone macOS capsule renderer for PBI Workbench task progress.

Run as a separate process so the CLI can exit immediately while the capsule
stays on screen. It reads JSON task events from a pipe (or replays a saved
task-events.json) and renders them in a borderless, draggable, translucent
card pinned to the right edge.

    python pbi_capsule.py --read-fd 3
    python pbi_capsule.py --replay <workspace>/work-items/<item>/task-events.json

Every phase row is a tree node: clicking it expands one level of detail. The
capsule stays until x / Esc; set PBI_CAPSULE_AUTOCLOSE to a positive number to
opt into auto-close (default 0 = manual close, so total time stays readable).
"""

import argparse
import json
import os
import queue
import tempfile
import threading
import time
import warnings

import AppKit
import Foundation
import objc

from pbi_progress_model import (
    CapsuleModel, PHASE_LABELS, PHASE_ORDER,
    prepare_control, cleanup_control,
)

warnings.filterwarnings("ignore", category=objc.ObjCPointerWarning)

WIDTH = 340
PAD = 14
ROW_H = 17
HEADER_H = 100
FOOTER_H = 10
MAX_HEIGHT = 560

CARD_BG = (0.988, 0.988, 0.996, 0.93)
CARD_BORDER = (0.78, 0.80, 0.86, 0.85)
COMMAND_FLAG = getattr(AppKit, "NSEventModifierFlagCommand", 1 << 18)

TONES = {
    "title": (0.12, 0.13, 0.17),
    "sub": (0.44, 0.46, 0.52),
    "muted": (0.55, 0.57, 0.63),
    "done": (0.13, 0.52, 0.26),
    "fail": (0.76, 0.21, 0.27),
    "run": (0.15, 0.40, 0.82),
    "manual": (0.72, 0.48, 0.08),
    "pending": (0.57, 0.59, 0.65),
    "accent": (0.28, 0.30, 0.36),
    "value": (0.40, 0.42, 0.48),
}


def nscolor(rgb, alpha=1.0):
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(
        rgb[0], rgb[1], rgb[2], alpha)


def attributed(text, size, tone):
    attributes = {
        AppKit.NSFontAttributeName:
            AppKit.NSFont.fontWithName_size_("Menlo", size),
        AppKit.NSForegroundColorAttributeName:
            nscolor(TONES.get(tone, TONES["accent"])),
    }
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(
        text, attributes)


def measure(text, size):
    return attributed(text, size, "accent").size()


def draw_text(text, x, y, size, tone):
    if not text:
        return
    attributed(text, size, tone).drawAtPoint_(Foundation.NSMakePoint(x, y))


def row_at(rows, point, view_height):
    """Hit-test a click against the flat row list; returns the row or None."""
    index = int((view_height - point.y) // ROW_H)
    if 0 <= index < len(rows):
        return rows[index]
    return None


def handle_tree_click(tree, event):
    """Open linked artifacts, or expand / collapse the clicked tree node."""
    point = tree.convertPoint_fromView_(event.locationInWindow(), None)
    row = row_at(tree.rows, point, tree.bounds().size.height)
    if row is None or row.get("kind") != "row":
        return
    path = row.get("open_path")
    if path:
        if os.path.exists(path):
            AppKit.NSWorkspace.sharedWorkspace().openURL_(
                Foundation.NSURL.fileURLWithPath_(path))
        return
    if not row.get("expandable"):
        return
    model = getattr(tree, "model", None)
    if model is not None:
        if row["id"].startswith("phase:") and row.get("level", 0) == 0:
            model.toggle_phase(row["id"].split(":", 1)[1])
        else:
            model.toggle_node(row["id"])
    handler = getattr(tree, "on_toggle", None)
    if handler is not None:
        handler(tree)


class CapsulePanel(AppKit.NSWindow):
    """Borderless transparent panel that accepts the first mouse click."""

    def acceptsFirstMouse_(self, event):
        return True

    def canBecomeKeyWindow(self):
        return True


class CapsuleView(AppKit.NSView):
    """Card background: light translucent surface with a hairline border."""

    def acceptsFirstMouse_(self, event):
        return True

    def acceptsFirstResponder(self):
        return True

    def keyDown_(self, event):
        code = event.keyCode()
        chars = event.charactersIgnoringModifiers() or ""
        command = bool(event.modifierFlags() & COMMAND_FLAG)
        if code == 53:  # Escape
            controller = getattr(self, "controller", None)
            if controller is not None:
                controller._terminate()
            else:
                AppKit.NSApp.terminate_(None)
        elif command and chars.lower() == "c":
            controller = getattr(self, "controller", None)
            if controller is not None:
                controller.copySummary_(None)
        # Unhandled keys are intentionally ignored: this is a non-activating
        # accessory panel, not a text editor.


class ClickView(AppKit.NSView):
    """Transparent click target (no bezel, no chrome)."""

    def mouseUp_(self, event):
        handler = getattr(self, "handler", None)
        if handler is not None:
            handler(self)


class DragHandleView(ClickView):
    """Grip strip that lets the user drag the whole capsule around."""

    def mouseDown_(self, event):
        self.drag_event = event

    def mouseDragged_(self, event):
        window = self.window()
        if window is not None:
            window.performWindowDragWithEvent_(event)

    def mouseUp_(self, event):
        self.drag_event = None

    def drawRect_(self, rect):
        AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(
            0.62, 0.64, 0.70, 1).set()
        for row in range(3):
            AppKit.NSRectFill(Foundation.NSMakeRect(2, 4 + row * 4, 10, 1.2))


class TreeView(AppKit.NSView):
    """Custom-drawn tree: phase rows and their expandable children."""

    def setRows_model_(self, rows, model):
        self.rows = rows
        self.model = model
        self.setNeedsDisplay_(True)

    def mouseUp_(self, event):
        handle_tree_click(self, event)

    def drawRect_(self, rect):
        AppKit.NSColor.clearColor().set()
        AppKit.NSRectFill(rect)
        height = self.bounds().size.height
        width = self.bounds().size.width
        for index, row in enumerate(self.rows):
            top = height - index * ROW_H
            baseline = top - ROW_H + 3
            x = PAD + row.get("level", 0) * 13
            glyph = row.get("glyph")
            if glyph:
                draw_text(glyph, x, baseline, 9, "muted")
                x += 11
            icon = row.get("icon")
            if icon:
                draw_text(icon, x, baseline, 10, row.get("tone", "accent"))
                x += 12
            if row.get("kind") == "note":
                draw_text(row.get("text", ""), x + 2, baseline, 9, "muted")
                continue
            value = row.get("value") or ""
            if value:
                size = measure(value, 9)
                draw_text(
                    value, width - PAD - size.width, baseline, 9, "value")
            draw_text(row.get("label", ""), x, baseline, 10,
                      row.get("tone", "accent"))


class CapsuleController(Foundation.NSObject):
    """Thin ObjC shell: only real selectors live here."""

    def initWithModel_(self, model):
        self = objc.super(CapsuleController, self).init()
        if self is None:
            return None
        self.model = model
        self.auto_close_scheduled = False
        self.control_id = ""
        return self

    def _terminate(self):
        if self.control_id:
            cleanup_control(self.control_id)
        AppKit.NSApp.terminate_(None)

    def tick_(self, timer):
        controller = self
        while True:
            try:
                event = controller.model.events.get_nowait()
            except queue.Empty:
                break
            controller.model.apply(event)
        if controller.model.dirty:
            controller.model.dirty = False
            try:
                rebuild(controller)
            except Exception:
                import traceback
                traceback.print_exc()  # a bad payload must not kill the UI loop
        controller.elapsed_label.setStringValue_(controller.model.elapsed_text())
        model = controller.model
        if (model.finished and model.ok and model.finished_at
                and not controller.auto_close_scheduled):
            delay = float(os.environ.get("PBI_CAPSULE_AUTOCLOSE", "0") or 0)
            if delay > 0:
                controller.auto_close_scheduled = True
                AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                    delay, controller, "autoClose:", None, False)

    def autoClose_(self, timer):
        self._terminate()

    def copySummary_(self, sender):
        pasteboard = AppKit.NSPasteboard.generalPasteboard()
        pasteboard.clearContents()
        pasteboard.setString_forType_(
            self.model.summary_text(), AppKit.NSPasteboardTypeString)

    def nodeToggled_(self, sender):
        self.model.dirty = False
        rebuild(self)

    def closeClicked_(self, sender):
        self._terminate()


def make_label(view, x, y, w, h, text, size, tone, align=0):
    field = AppKit.NSTextField.labelWithString_(text)
    field.setFrame_(Foundation.NSMakeRect(x, y, w, h))
    field.setTextColor_(nscolor(TONES.get(tone, TONES["accent"])))
    field.setFont_(AppKit.NSFont.fontWithName_size_("Menlo", size))
    field.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
    field.setIgnoreHitTest_(True)
    if align:
        field.setAlignment_(align)
    view.addSubview_(field)
    return field


def build_ui(controller):
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    controller.app = app

    screen = AppKit.NSScreen.mainScreen().visibleFrame()
    x = screen.origin.x + screen.size.width - WIDTH - 12
    top = screen.origin.y + screen.size.height - 12
    panel = CapsulePanel.alloc().initWithContentRect_styleMask_backing_defer_(
        Foundation.NSMakeRect(x, top - 320, WIDTH, 320),
        AppKit.NSWindowStyleMaskBorderless
        | AppKit.NSWindowStyleMaskNonactivatingPanel,
        AppKit.NSBackingStoreBuffered, False,
    )
    panel.setLevel_(AppKit.NSFloatingWindowLevel)
    panel.setCollectionBehavior_(
        AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
        | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(AppKit.NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setMovableByWindowBackground_(True)
    controller.panel = panel

    view = CapsuleView.alloc().initWithFrame_(
        Foundation.NSMakeRect(0, 0, WIDTH, 320))
    view.controller = controller
    view.setWantsLayer_(True)
    layer = view.layer()
    layer.setBackgroundColor_(nscolor(CARD_BG).CGColor())
    layer.setCornerRadius_(12.0)
    layer.setBorderWidth_(1.0)
    layer.setBorderColor_(nscolor(CARD_BORDER).CGColor())
    panel.setContentView_(view)
    panel.makeFirstResponder_(view)
    controller.view = view

    grip = DragHandleView.alloc().initWithFrame_(
        Foundation.NSMakeRect(PAD, 0, WIDTH - 56, 18))
    view.addSubview_(grip)
    controller.grip = grip

    controller.title = make_label(
        view, 34, 0, 240, 18, "pbi-workbench", 12, "title")
    controller.subtitle = make_label(view, 34, 0, 240, 13, "", 9, "sub")
    controller.round_label = make_label(view, PAD, 0, 160, 14, "", 9, "sub")
    controller.elapsed_label = make_label(
        view, 180, 0, WIDTH - 194, 14, "0:00", 9, "muted", align=2)
    controller.status = make_label(view, PAD, 0, WIDTH - 28, 16, "", 10, "accent")
    controller.close_label = make_label(
        view, WIDTH - 31, 0, 16, 16, "✕", 11, "muted", align=2)

    controller.bar_track = AppKit.CALayer.alloc().init()
    controller.bar_track.setBackgroundColor_(
        nscolor((0.87, 0.88, 0.92, 1.0)).CGColor())
    controller.bar_track.setCornerRadius_(3.0)
    view.layer().addSublayer_(controller.bar_track)
    controller.bar_fill = AppKit.CALayer.alloc().init()
    controller.bar_fill.setBackgroundColor_(
        nscolor((0.20, 0.46, 0.88, 1.0)).CGColor())
    controller.bar_fill.setCornerRadius_(3.0)
    view.layer().addSublayer_(controller.bar_fill)

    controller.separator = AppKit.CALayer.alloc().init()
    controller.separator.setBackgroundColor_(
        nscolor((0.84, 0.85, 0.89, 1.0)).CGColor())
    view.layer().addSublayer_(controller.separator)

    close_btn = ClickView.alloc().initWithFrame_(
        Foundation.NSMakeRect(WIDTH - 32, 0, 18, 18))
    close_btn.handler = controller.closeClicked_
    view.addSubview_(close_btn)
    controller.close_btn = close_btn

    scroll = AppKit.NSScrollView.alloc().initWithFrame_(
        Foundation.NSMakeRect(0, 0, WIDTH, 100))
    scroll.setHasVerticalScroller_(True)
    scroll.setHasHorizontalScroller_(False)
    scroll.setDrawsBackground_(False)
    scroll.setBorderType_(0)
    tree = TreeView.alloc().initWithFrame_(
        Foundation.NSMakeRect(0, 0, WIDTH, 100))
    tree.on_toggle = controller.nodeToggled_
    scroll.setDocumentView_(tree)
    view.addSubview_(scroll)
    controller.scroll = scroll
    controller.tree = tree


def rebuild(controller):
    """Re-render tree + header. Called only when the model changed."""
    model = controller.model
    rows = model.rows()
    controller.tree.setRows_model_(rows, model)
    controller.title.setStringValue_(model.task_title())
    controller.subtitle.setStringValue_(model.task_subtitle())
    controller.round_label.setStringValue_("第 {} 轮".format(model.round))
    controller.status.setStringValue_(model.status_line())
    if model.finished and model.ok:
        tone = "done"
        bar = (0.15, 0.52, 0.26, 1.0)
    elif model.finished:
        tone = "fail"
        bar = (0.76, 0.21, 0.27, 1.0)
    else:
        tone = "accent"
        bar = (0.20, 0.46, 0.88, 1.0)
    controller.status.setTextColor_(nscolor(TONES[tone]))
    controller.bar_fill.setBackgroundColor_(nscolor(bar).CGColor())
    layout(controller)


def layout(controller):
    model = controller.model
    content_h = model.tree_height()
    visible_h = min(content_h, MAX_HEIGHT - HEADER_H - FOOTER_H)
    height = HEADER_H + visible_h + FOOTER_H
    frame = controller.panel.frame()
    top = frame.origin.y + frame.size.height
    if abs(frame.size.height - height) > 0.5:
        controller.panel.setFrame_display_(
            Foundation.NSMakeRect(frame.origin.x, top - height, WIDTH, height),
            True)
    controller.view.setFrame_(Foundation.NSMakeRect(0, 0, WIDTH, height))

    controller.title.setFrame_(Foundation.NSMakeRect(34, height - 30, 240, 18))
    controller.subtitle.setFrame_(Foundation.NSMakeRect(34, height - 45, 240, 13))
    controller.grip.setFrame_(
        Foundation.NSMakeRect(PAD, height - 31, WIDTH - 56, 18))
    controller.close_btn.setFrame_(
        Foundation.NSMakeRect(WIDTH - 32, height - 30, 18, 18))
    controller.close_label.setFrame_(
        Foundation.NSMakeRect(WIDTH - 31, height - 30, 16, 16))
    controller.round_label.setFrame_(
        Foundation.NSMakeRect(PAD, height - 62, 160, 14))
    controller.elapsed_label.setFrame_(
        Foundation.NSMakeRect(180, height - 62, WIDTH - 194, 14))

    bar_y = height - 71
    controller.bar_track.setFrame_(
        Foundation.NSMakeRect(PAD, bar_y, WIDTH - 28, 5))
    fill_w = max(0.0, (WIDTH - 28) * model.progress())
    controller.bar_fill.setFrame_(Foundation.NSMakeRect(PAD, bar_y, fill_w, 5))

    controller.status.setFrame_(
        Foundation.NSMakeRect(PAD, height - 90, WIDTH - 28, 16))
    controller.separator.setFrame_(
        Foundation.NSMakeRect(PAD, height - HEADER_H, WIDTH - 28, 1))

    controller.scroll.setFrame_(Foundation.NSMakeRect(0, 2, WIDTH, visible_h))
    controller.tree.setFrame_(
        Foundation.NSMakeRect(0, 0, WIDTH, max(1, content_h)))


def tail_control(control_path, events):
    """Watch the command channel for toggle_phase events from the CLI."""
    offset = 0
    while True:
        try:
            with open(control_path, "r", encoding="utf-8") as stream:
                stream.seek(offset)
                for line in stream:
                    offset = stream.tell()
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        events.put(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        time.sleep(0.2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--read-fd", type=int, default=None)
    parser.add_argument("--replay", default=None)
    parser.add_argument("--control-id", default=None)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--item", default=None)
    parser.add_argument("--command", default="task")
    args = parser.parse_args()
    if args.read_fd is None and not args.replay:
        parser.error("one of --read-fd or --replay is required")

    model = CapsuleModel()
    controller = CapsuleController.alloc().initWithModel_(model)
    controller.control_id = args.control_id or ""
    build_ui(controller)
    rebuild(controller)
    controller.panel.orderFrontRegardless()

    if args.replay:
        try:
            with open(args.replay, "r", encoding="utf-8-sig") as stream:
                payload = json.load(stream)
            for event in payload.get("events", []):
                model.events.put(event)
        except (OSError, ValueError, AttributeError):
            pass
    if args.control_id:
        control_path = prepare_control(args.control_id, {
            "workspace": args.workspace, "item": args.item,
            "command": args.command,
        })
        threading.Thread(
            target=tail_control, args=(control_path, model.events),
            daemon=True).start()
    if args.read_fd is not None:
        def reader():
            with os.fdopen(args.read_fd, "r") as stream:
                for line in stream:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        model.events.put(json.loads(line))
                    except ValueError:
                        continue
        threading.Thread(target=reader, daemon=True).start()

    if os.environ.get("PBI_CAPSULE_DEBUG"):
        target = os.path.join(
            tempfile.gettempdir(), "capsule_position_{}.txt".format(os.getpid()))
        with open(target, "w") as handle:
            handle.write(repr((controller.panel.frame(),
                               controller.panel.isVisible(),
                               controller.panel.level())))
        print("capsule frame:", controller.panel.frame(),
              "visible:", controller.panel.isVisible(),
              "level:", controller.panel.level(), flush=True)

    timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
        0.15, controller, "tick:", None, True)
    AppKit.NSRunLoop.currentRunLoop().addTimer_forMode_(
        timer, AppKit.NSRunLoopCommonModes)
    AppKit.NSApp.run()


if __name__ == "__main__":
    main()
