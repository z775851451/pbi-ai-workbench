"""Render real Qt widgets with synthetic events for README illustrations.

Run from the repository root with its PySide6-enabled interpreter.
No Desktop, TE2, dscmd, MCP, business files or production hub are accessed.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    with tempfile.TemporaryDirectory(prefix="pbiwb-readme-") as temp:
        root = Path(temp)
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["PBI_WORKBENCH_STATE_DIR"] = str(root / "state")
        os.environ["PBI_WORKBENCH_HUB_NAME"] = "pbiwb-docs-" + uuid.uuid4().hex
        os.environ["PBI_WORKBENCH_NO_UI"] = "1"
        from PySide6.QtCore import QCoreApplication, QEvent, Qt
        from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QLabel, QPushButton
        import pbi_capsule_qt as capsule

        app = QApplication.instance() or QApplication([])
        font_file = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "msyh.ttc"
        font_id = QFontDatabase.addApplicationFont(str(font_file))
        if font_id < 0:
            raise RuntimeError(f"Could not load the Windows Chinese UI font: {font_file}")

        app.setStyle("Fusion")
        app.setFont(QFont("Microsoft YaHei UI", 9))
        capsule.WorkbenchHubWindow._setup_tray = lambda self: None
        capsule.WorkbenchHubWindow._setup_ipc = lambda self: None
        workspace = root / "Demo Workspace"
        workspace.mkdir()
        (workspace / "workspace.json").write_text(json.dumps({"pbip": "Sample.pbip"}), encoding="utf-8")
        spool = root / "events.jsonl"
        spool.write_bytes(b"")
        window = capsule.WorkbenchHubWindow({"workspace": str(workspace), "item": "REQ-990", "spool": str(spool)})
        window.tick_timer.stop()
        window.poll_timer.stop()
        window.resize(820, 1060)
        window.show()
        app.processEvents()
        session = window.sessions[window.session_order[0]]
        output = ROOT / "docs" / "images"
        output.mkdir(parents=True, exist_ok=True)

        def append(*events):
            with spool.open("ab") as stream:
                for event in events:
                    event.setdefault("time", "2026-01-01T09:00:00+00:00")
                    stream.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
            window._on_poll()
            app.processEvents()

        def save(widget, name):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            widget.ensurePolished()
            app.processEvents()
            image = QImage(widget.size() * 2, QImage.Format.Format_ARGB32_Premultiplied)
            image.setDevicePixelRatio(2)
            image.fill(QColor("#FFFFFF"))
            painter = QPainter(image)
            widget.render(painter, widget.rect().topLeft())
            painter.end()
            assert image.save(str(output / name))

        append({"event": "task_started", "task_mode": "simulation", "title": "隔离演示：新增销售额与份额"},
               {"event": "work_item_planned", "work_item": {
                   "id": "WI-MODEL", "phase": "model", "categories": [
                       {"id": "sales", "folder": "Sales / Amount", "steps": [
                           {"id": "M01", "name": "Sales[Demo Sales Amount]", "kind": "measure", "action": "add",
                            "description": "把模拟销售额加起来。", "dax": "SUM ( 'Sales'[Amount] )"}]},
                       {"id": "share", "folder": "Sales / Share", "steps": [
                           {"id": "M02", "name": "Sales[Demo Share Value1 Show]", "kind": "measure", "action": "modify",
                            "description": "算当前区域占所有区域的比例。", "dax": "DIVIDE ( [Demo Sales Amount], CALCULATE ( [Demo Sales Amount], REMOVEFILTERS ( 'Sales'[Region] ) ) )"}]}]}},
               {"event": "phase_done", "phase": "init", "detail": {"simulation": True}},
               {"event": "phase_done", "phase": "refresh", "detail": {"simulation": True}},
               {"event": "phase_started", "phase": "model"},
               {"event": "step_done", "step_id": "M01", "detail": {"simulation": True}},
               {"event": "step_started", "step_id": "M02"})
        window.expanded_tasks[session.key] = True
        window.expanded_steps[f"{session.key}:M01"] = True
        window._rebuild_ui()
        assert any(label.text() == "模拟执行" for label in window.findChildren(QLabel))
        save(window, "workbench-expanded.png")

        # Drive actual controls rather than rendering a hand-drawn mockup.
        collapse = next(button for button in window.findChildren(QPushButton) if button.toolTip() == "收起为胶囊")
        QTest.mouseClick(collapse, Qt.MouseButton.LeftButton)
        assert window.collapsed
        save(window, "workbench-collapsed.png")
        expand = next(button for button in window.findChildren(QPushButton) if button.toolTip() == "展开工作台")
        QTest.mouseClick(expand, Qt.MouseButton.LeftButton)
        assert not window.collapsed

        dialog = capsule.DaxZoomDialog("隔离演示：Demo Share Value1 Show", "合成代码的改前/改后审查，不是业务模型验证。",
                                      "DIVIDE ( [Demo Sales Amount], CALCULATE ( [Demo Sales Amount], REMOVEFILTERS ( 'Sales'[Region] ) ) )",
                                      "DIVIDE ( [Demo Sales Amount], [Demo Sales Amount] )", window)
        dialog.resize(1000, 480)
        dialog.show()
        save(dialog, "dax-review.png")
        dialog.close()
        app.processEvents()

        append({"event": "step_done", "step_id": "M02", "detail": {"simulation": True}},
               *[{"event": "phase_done", "phase": phase, "detail": {"simulation": True}}
                 for phase in ("model", "check", "visual")],
               {"event": "task_finished", "ok": True, "simulation": True})
        window.close()
        app.processEvents()
        window = capsule.WorkbenchHubWindow({"workspace": str(workspace), "item": "REQ-990", "spool": str(spool)})
        window.tick_timer.stop()
        window.poll_timer.stop()
        window.resize(820, 1060)
        window.show()
        window._on_poll()
        app.processEvents()
        session = window.sessions[window.session_order[0]]
        assert session.status == "simulated"
        assert not session.visual_verified
        assert not any("签收" in button.text() for button in window.findChildren(QPushButton))
        save(window, "simulation-complete.png")
        window.close()
        print(json.dumps({"images": sorted(p.name for p in output.glob("*.png")),
                          "source": "actual Qt widgets driven with synthetic events",
                          "business_model_access": False}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
