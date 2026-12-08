"""M2 tests: project config, six stages, templates, v2 engine flag."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from core import stages as core_stages
from core import templates as core_templates
from core import workbench as core_workbench
from core import yaml as core_yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_yaml_parses_architecture_example():
    doc = core_yaml.loads("""
schema: pbi-workbench/project/v1
project:
  id: sales-analysis
  name: 销售分析
naming:
  require_description: true
  max_folder_depth: 3
folders:
  roots: [Sales, Finance, Inventory]
verification:
  packs:
    default: [pbi.structure, pbi.dax.static]
  command_allowlist:
    - pbi-tools
    - TabularEditor
stages:
  order: [scope, discover, plan, execute, verify, accept]
  accept:
    required_when: [affects_visual]
""")
    assert doc["schema"] == "pbi-workbench/project/v1"
    assert doc["project"]["name"] == "销售分析"
    assert doc["naming"]["require_description"] is True
    assert doc["folders"]["roots"] == ["Sales", "Finance", "Inventory"]
    assert doc["verification"]["packs"]["default"] == ["pbi.structure", "pbi.dax.static"]
    assert doc["stages"]["accept"]["required_when"] == ["affects_visual"]


def test_yaml_handles_inline_mapping_and_comments():
    doc = core_yaml.loads("""
stages:
  scope: {required: true, mode: standard}
  accept: {required_when: [affects_visual]}  # trailing comment
""")
    assert doc["stages"]["scope"] == {"required": True, "mode": "standard"}
    assert doc["stages"]["accept"]["required_when"] == ["affects_visual"]


def test_yaml_rejects_tab_indent():
    with pytest.raises(ValueError, match="spaces"):
        core_yaml.loads("a:\n\tb: 1")


def test_stage_order_and_mapping():
    assert core_stages.stage_for_phase("model") == ("execute", "dual_write")
    assert core_stages.stage_for_phase("mcp") == ("execute", "dual_write")
    assert core_stages.stage_for_phase("visual") == ("accept", "manual")
    assert core_stages.stage_for_phase("unknown") == (None, None)
    assert core_stages.validate_order(list(core_stages.STAGE_ORDER))["ok"]
    assert not core_stages.validate_order(["scope", "mcp"])["ok"]


def test_required_stages_visual_conditional():
    plain = core_stages.required_stages("change", affects_visual=False)
    with_visual = core_stages.required_stages("change", affects_visual=True)
    assert "accept" not in plain
    assert "accept" in with_visual
    assert "scope" in core_stages.required_stages("fix")


def test_template_matching_and_dod():
    names = core_templates.list_templates()
    assert "measure-change" in names
    assert "default" in names
    template, source = core_templates.match_template({
        "meta": {"task_type": "change", "scope": ["measure"]}})
    assert template["id"] == "measure-change"
    assert source == "matched"
    dod = core_templates.template_dod(template)
    assert "V-RECONCILE" in dod["verifications"]
    explicit, source = core_templates.match_template({
        "meta": {"template": "visual-change"}})
    assert explicit["id"] == "visual-change"
    assert source == "explicit"


def test_workbench_config_defaults_and_overlay(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    cfg = core_workbench.load_workbench_config(workspace)
    assert cfg["schema"] == "pbi-workbench/project/v1"
    assert cfg["verification"]["command_allowlist"] == ["pbi-tools"]
    assert cfg["evidence"]["retention"] == "project_lifetime"
    (workspace / "workbench.yaml").write_text("""
schema: pbi-workbench/project/v1
project:
  id: sales
verification:
  command_allowlist: [TabularEditor]
""", encoding="utf-8")
    cfg = core_workbench.load_workbench_config(workspace)
    assert cfg["project"]["id"] == "sales"
    # list config merges rather than replaces
    assert cfg["verification"]["command_allowlist"] == ["pbi-tools", "TabularEditor"]
    assert cfg["stages"]["order"] == list(core_stages.STAGE_ORDER)


def test_workbench_config_rejects_bad_order(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "workbench.yaml").write_text("""
schema: pbi-workbench/project/v1
stages:
  order: [scope, mcp]
""", encoding="utf-8")
    with pytest.raises(ValueError, match="stages.order"):
        core_workbench.load_workbench_config(workspace)


def test_v2_enabled_flag():
    assert core_workbench.v2_enabled("v2") is False
    assert core_workbench.v2_enabled(True) is True
    assert core_workbench.v2_enabled({"engine": {"mode": "v2"}}) is True
    assert core_workbench.v2_enabled({"engine": {"mode": "v1"}}) is False


def test_v2_flag_adds_six_stage_events(tmp_path):
    """--engine=v2 run emits scope/plan/accept stage events in addition to v1."""
    from conftest import build_workspace

    workspace = build_workspace(tmp_path)
    (tmp_path / "a.csv").write_text("key,Metric\nA,100\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("key,Metric\nA,100\n", encoding="utf-8")
    (tmp_path / "ch.json").write_text(
        json.dumps({"1": [{"id": "M001", "target": "Sales[GMV]", "action": "add"}]}),
        encoding="utf-8")
    proc = subprocess.run([
        sys.executable, str(REPO_ROOT / "pbi_workbench.py"), "--engine", "v2",
        "run", tmp_path / "project", tmp_path / "materials",
        workspace, "REC-001", "V2 run",
        "--actual", tmp_path / "a.csv", "--baseline", tmp_path / "b.csv",
        "--key", "key", "--metric", "Metric", "--scope", "dev",
        "--progress", "off", "--mcp-changes", tmp_path / "ch.json",
    ], capture_output=True, text=True, cwd=str(REPO_ROOT))
    assert proc.returncode == 0, proc.stderr
    events = json.loads((workspace / "work-items" / "REC-001" /
                         "task-events.json").read_text(encoding="utf-8"))["events"]
    stages = {e.get("stage") for e in events if e.get("stage")}
    assert {"scope", "plan", "accept"}.issubset(stages)
    assert all(e.get("phase") for e in events if e.get("stage")), "dual-write"
    assert not any(e.get("stage") for e in events[:1]), "task_started stays v1"
