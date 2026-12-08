"""Backend phase producers, legacy controls and expanded contract kind vocabulary."""
import json
import sys
from types import SimpleNamespace
from pathlib import Path

import pbi_local_tools
import pytest

from conftest import pbi


KINDS = [
    "measure", "column", "calculation_group", "relationship", "table",
    "partition", "role", "parameter", "hierarchy", "page", "visual", "filter", "bookmark",
]


@pytest.mark.parametrize("kind", KINDS + [None, "custom_kind"])
def test_contract_accepts_extended_and_legacy_kinds(kind):
    spec = dict(pbi.SPEC_TEMPLATE, model_changes=[{
        "action": "modify", "target": "Target", "kind": kind,
    }])
    assert pbi.validate_contract(spec, "spec") == []


def test_contract_still_accepts_missing_kind_and_rejects_nonstring_kind():
    spec = dict(pbi.SPEC_TEMPLATE, model_changes=[{"action": "add"}])
    assert not pbi.validate_contract(spec, "spec")
    spec["model_changes"][0]["kind"] = 123
    assert any("kind" in err for err in pbi.validate_contract(spec, "spec"))


def test_progress_bus_emits_canonical_model_without_mutating_legacy_plan():
    bus = pbi.ProgressBus()
    events = []
    bus.set_event_sink(events)
    work_item = {"id": "WI-1", "phase": "mcp"}
    bus.work_item_planned(work_item)
    bus.phase_started("mcp")
    bus.phase_done()
    assert work_item["phase"] == "mcp"
    assert events[0]["work_item"]["phase"] == "model"
    assert [ev["phase"] for ev in events] == ["model", "model", "model"]


def test_append_matches_elapsed_against_legacy_phase_start(workspace):
    pbi.new_item(workspace, "REQ-001", "旧任务兼容")
    folder = workspace / "work-items" / "REQ-001"
    spool = workspace / "spool.jsonl"
    spool.write_text("", encoding="utf-8")
    (folder / "capsule-session.json").write_text(json.dumps({"spool": str(spool)}), encoding="utf-8")
    start = {"event": "phase_started", "phase": "mcp", "time": "2026-12-08T00:00:00+00:00"}
    (folder / "capsule-live.jsonl").write_text(json.dumps(start) + "\n", encoding="utf-8")
    event = {"event": "phase_done", "phase": "mcp", "time": "2026-12-08T00:00:10+00:00"}
    result = pbi._append_capsule_events(workspace, "REQ-001", [event])
    assert result["ok"]
    appended = json.loads(spool.read_text(encoding="utf-8"))
    assert appended["phase"] == "model"
    assert appended["elapsed_seconds"] == 10
    assert event["phase"] == "mcp"


@pytest.mark.parametrize("phase", ["mcp", "model", "spec", "report"])
def test_capsule_cli_accepts_old_and_optional_phase_ids(monkeypatch, capsys, phase):
    seen = []
    monkeypatch.setattr(sys, "argv", [pbi.__file__, "capsule", phase])
    monkeypatch.setattr(pbi, "_capsule_command", lambda args: seen.append(args.phase) or {"ok": True})
    assert pbi.main() == 0
    assert seen == [phase]
    capsys.readouterr()


def test_capsule_toggle_writes_canonical_model(monkeypatch, tmp_path):
    control = tmp_path / "control.jsonl"
    monkeypatch.setattr(pbi, "iter_controls", lambda: [{"control": str(control)}])
    result = pbi._capsule_command(SimpleNamespace(
        phase="mcp", replay=None, workspace=None, item=None, command_filter=None,
    ))
    assert result["phase"] == "model"
    assert json.loads(control.read_text(encoding="utf-8"))["phase"] == "model"


@pytest.mark.parametrize("kind", [kind for kind in KINDS if kind != "measure"] + ["custom_kind"])
@pytest.mark.parametrize("live", [True, False])
def test_extended_kinds_cannot_be_misapplied_as_measures(monkeypatch, tmp_path, kind, live):
    monkeypatch.setattr(pbi_local_tools, "find_te2_executable", lambda cfg: Path("TabularEditor.exe"))
    monkeypatch.setattr(pbi_local_tools.subprocess, "run", lambda *a, **kw: pytest.fail("Must not execute TE2"))
    with pytest.raises(ValueError, match="目前只支持度量"):
        pbi_local_tools.apply_plan_with_te2({}, tmp_path, [{
            "id": "S1", "action": "modify", "kind": kind,
            "table": "Sales", "target": "Column Or Visual",
        }], live=live)
    assert list(tmp_path.iterdir()) == []
