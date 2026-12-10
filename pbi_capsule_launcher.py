"""Small Windows launcher for replaying saved PBI Workbench capsule events."""

import argparse
import json
from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from pbi_capsule_qt import CapsuleWindow
from pbi_progress_model import CapsuleModel


def main():
    parser = argparse.ArgumentParser(description="打开已保存的 Workbench 胶囊记录。")
    parser.add_argument("--replay", type=Path, help="task-events.json 文件路径")
    args = parser.parse_args()

    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)

    start_dir = Path.home()
    work_dir = start_dir / "OneDrive - L'Oréal" / "Documents" / "工作目录"
    if work_dir.is_dir():
        start_dir = work_dir

    events_path = str(args.replay) if args.replay else ""
    if not events_path:
        events_path, _ = QFileDialog.getOpenFileName(
            None,
            "打开 Workbench 胶囊记录",
            str(start_dir),
            "任务事件文件 (task-events.json);;JSON 文件 (*.json);;所有文件 (*.*)",
        )
        if not events_path:
            return 0

    try:
        with open(events_path, encoding="utf-8-sig") as stream:
            data = json.load(stream)
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            raise ValueError("文件格式无效：找不到 events 数组。")
        events = data["events"]
        if not all(isinstance(event, dict) for event in events):
            raise ValueError("文件格式无效：events 必须只包含对象。")
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        QMessageBox.critical(None, "无法打开胶囊记录", str(exc))
        return 1

    model = CapsuleModel()
    for event in events:
        model.apply(event)

    window = CapsuleWindow(
        model,
        replay_path=events_path,
        initial_events=events,
    )
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
