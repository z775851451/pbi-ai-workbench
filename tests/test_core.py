"""M1 core-layer tests. No existing assertions are touched."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import core
from core import config as core_config
from core import events as core_events
from core import fs as core_fs
from core import plan as core_plan
from core import schema as core_schema

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_core_has_no_ui_dependencies():
    """L3 must not pull AppKit/tkinter/PySide6 into the shared model."""
    for path in sorted((REPO_ROOT / "core").glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert "AppKit" not in source, path.name
        assert "tkinter" not in source, path.name
        assert "PySide6" not in source, path.name


def test_core_modules_import_without_gui():
    script = (
        "import sys; sys.path.insert(0, %r); "
        "import core, pbi_progress_model; "
        "print(core.SCHEMA_VERSION)" % str(REPO_ROOT)
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True,
        cwd=str(REPO_ROOT),
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "1"


def test_atomic_write_is_byte_identical(tmp_path):
    target = tmp_path / "nested" / "doc.json"
    data = {"note": "中文", "n": 1, "values": [1, 2]}
    core_fs.atomic_write(target, data)
    expected = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    assert target.read_text(encoding="utf-8") == expected
    assert not list(target.parent.glob(".*.tmp"))


def test_atomic_write_text_keeps_trailing_newline(tmp_path):
    target = tmp_path / "note.md"
    core_fs.atomic_write(target, "hello\n")
    assert target.read_text(encoding="utf-8") == "hello\n"


def test_read_json_tolerates_bom(tmp_path):
    target = tmp_path / "doc.json"
    target.write_text('\ufeff{"a": 1}', encoding="utf-8")
    assert core_fs.read_json(target) == {"a": 1}


def test_schema_placeholders_are_permissive():
    assert core_schema.is_supported(None)
    assert core_schema.is_supported(core_schema.SCHEMA_VERSION)
    assert set(core_schema.DOCUMENT_KINDS) == {
        "workspace.json", "item.json", "plan.json", "task-events.json",
    }


def test_events_reader_accepts_legacy_and_new_documents():
    events = [{"event": "task_started", "title": "x"}]
    legacy = {"version": 1, "events": events}
    with_schema = {"schema_version": 1, "version": 1, "events": events}
    assert core_events.read_events(legacy) == events
    assert core_events.read_events(with_schema) == events
    assert core_events.read_events({}) == []
    assert core_events.read_events(None) == []


def test_fold_events_is_left_fold():
    events = [{"n": 1}, {"n": 2}, {"n": 3}]
    total = core_events.fold_events(events, lambda state, e: state + e["n"], 0)
    assert total == 6


def test_envelope_is_isolated_from_v1_payload():
    env = core_events.envelope("task_started", event_id="evt-1", seq=1)
    assert env["type"] == "task_started"
    assert env["schema"] == "pbi-workbench.event/v1"
    with pytest.raises(ValueError):
        core_events.envelope("not_a_real_event")


def test_plan_loader_accepts_legacy_and_schema_documents(tmp_path):
    folder = tmp_path / "item"
    folder.mkdir()
    assert core_plan.load_plan(folder) == {}
    legacy = {"version": 1, "item": "REC-001", "work_items": []}
    (folder / "plan.json").write_text(json.dumps(legacy), encoding="utf-8")
    assert core_plan.load_plan(folder) == legacy
    versioned = dict(legacy, schema_version=1)
    (folder / "plan.json").write_text(json.dumps(versioned), encoding="utf-8")
    assert core_plan.load_plan(folder) == versioned
    (folder / "plan.json").write_text("{broken", encoding="utf-8")
    assert core_plan.load_plan(folder) == {}


def test_plan_document_carries_placeholder():
    doc = core_plan.plan_document("REC-001")
    assert doc["schema_version"] == 1
    assert doc["item"] == "REC-001"
    assert doc["work_items"] == []


def test_validate_plan_detects_duplicate_ids():
    doc = core_plan.plan_document("REC-001", work_items=[
        {"id": "WI-01", "categories": [
            {"id": "C01", "steps": [{"id": "M001"}, {"id": "M001"}]},
        ]},
    ])
    report = core_plan.validate_plan(doc)
    assert report["ok"] is False
    assert any("M001" in error for error in report["errors"])


def test_load_workspace_config_keeps_v1_version_guard(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    doc = {"version": 1, "project": "p", "materials": "m", "pbip": "Mini.pbip"}
    (workspace / "workspace.json").write_text(json.dumps(doc), encoding="utf-8")
    assert core_config.load_workspace_config(workspace) == doc
    assert core_config.schema_version_of(doc) is None
    doc["schema_version"] = 1
    (workspace / "workspace.json").write_text(json.dumps(doc), encoding="utf-8")
    assert core_config.schema_version_of(core_config.load_workspace_config(workspace)) == 1
    doc["version"] = 2
    (workspace / "workspace.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported workspace version"):
        core_config.load_workspace_config(workspace)
