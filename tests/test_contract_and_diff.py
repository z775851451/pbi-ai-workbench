"""Tests for contract validation (validate) and inventory diffing (diff-inventory)."""
import json

import pytest

from conftest import pbi


@pytest.fixture()
def item(workspace):
    pbi.new_item(workspace, "REQ-001", "契约测试")
    return "REQ-001"


def spec_path(workspace, item):
    return workspace / "work-items" / item / "spec.json"


class TestValidateContract:
    def test_fresh_item_passes(self, workspace, item):
        report = pbi.validate_item(workspace, item)
        assert report["ok"] is True
        assert report["files"]["spec.json"]["ok"] is True
        assert report["files"]["decisions.json"]["ok"] is True
        assert report["files"]["spec.json"]["errors"] == []

    def test_missing_required_field_detected(self, workspace, item):
        path = spec_path(workspace, item)
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["visual_verified"]
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        assert report["ok"] is False
        errors = report["files"]["spec.json"]["errors"]
        assert any("missing required field 'visual_verified'" in e for e in errors)

    def test_wrong_enum_value_detected(self, workspace, item):
        path = spec_path(workspace, item)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["status"] = "done"  # not in enum
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        errors = report["files"]["spec.json"]["errors"]
        assert any("must be one of" in e and "draft" in e for e in errors)

    def test_wrong_type_detected(self, workspace, item):
        path = spec_path(workspace, item)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["visual_verified"] = "yes"  # must be boolean
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        errors = report["files"]["spec.json"]["errors"]
        assert any("visual_verified: expected type boolean" in e for e in errors)

    def test_model_change_item_requires_action(self, workspace, item):
        path = spec_path(workspace, item)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["model_changes"] = [{"target": "Sales[Net GMV]"}]  # missing 'action'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        errors = report["files"]["spec.json"]["errors"]
        assert any("model_changes[0]" in e and "action" in e for e in errors)

    def test_valid_model_change_passes(self, workspace, item):
        path = spec_path(workspace, item)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["model_changes"] = [{
            "action": "add", "target": "Sales[净GMV]",
            "dax": "SUMX(Sales, Sales[Price] * 0.9)",
            "description": "折后 GMV",
        }]
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        assert report["files"]["spec.json"]["errors"] == []

    def test_decisions_entries_must_be_objects(self, workspace, item):
        path = workspace / "work-items" / item / "decisions.json"
        path.write_text(json.dumps({"confirmed": ["not an object"], "pending": []}),
                        encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        errors = report["files"]["decisions.json"]["errors"]
        assert any("confirmed[0]" in e and "expected type object" in e for e in errors)

    def test_broken_json_reported(self, workspace, item):
        path = spec_path(workspace, item)
        path.write_text("{not valid json", encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        assert report["ok"] is False
        assert any("JSON parse error" in e
                   for e in report["files"]["spec.json"]["errors"])

    def test_delivered_without_visual_verification_warns(self, workspace, item):
        path = spec_path(workspace, item)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["status"] = "delivered"
        data["acceptance_checks"] = ["对账 pass"]
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = pbi.validate_item(workspace, item)
        assert report["ok"] is True  # warnings don't fail validation
        warnings = report["files"]["spec.json"]["warnings"]
        assert any("visual_verified" in w for w in warnings)

    def test_nonexistent_item_raises(self, workspace):
        with pytest.raises(ValueError, match="Work item not found"):
            pbi.validate_item(workspace, "REQ-999")


class TestValidateCli:
    def _run(self, capsys, *argv):
        import sys
        old = sys.argv
        sys.argv = ["pbi_workbench.py", *argv]
        try:
            code = pbi.main()
        finally:
            sys.argv = old
        capsys.readouterr()
        return code

    def test_validate_exit_codes(self, workspace, item, capsys):
        assert self._run(capsys, "validate", str(workspace), item) == 0
        path = spec_path(workspace, item)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["visual_verified"] = "nope"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        assert self._run(capsys, "validate", str(workspace), item) == 1


class TestDiffInventory:
    def _model(self, broken):
        report_refs = [{"kind": k, "table": t, "field": f,
                        "page": "Sales Overview", "visual_id": "v1",
                        "file": "Mini.Report/definition/pages/p1/v1/visual.json"}
                       for k, t, f in broken]
        return {"reports": [{
            "report": "Mini.Report",
            "broken_references": report_refs,
        }], "warnings": []}

    def test_no_changes(self):
        old = self._model([("column", "Sales", "Ghost")])
        result = pbi.diff_inventory(old, json.loads(json.dumps(old)))
        assert result["no_new_breaks"] is True
        assert result["added"] == [] and result["resolved"] == []
        assert result["old_count"] == 1 and result["new_count"] == 1

    def test_new_break_detected(self):
        old = self._model([("column", "Sales", "Ghost")])
        new = self._model([("column", "Sales", "Ghost"),
                           ("measure", "Sales", "New Ghost")])
        result = pbi.diff_inventory(old, new)
        assert result["no_new_breaks"] is False
        assert result["added"] == [{
            "kind": "measure", "table": "Sales", "field": "New Ghost",
            "page": "Sales Overview", "visual_id": "v1",
            "file": "Mini.Report/definition/pages/p1/v1/visual.json",
        }]

    def test_resolved_break_reported(self):
        old = self._model([("column", "Sales", "Ghost")])
        new = self._model([])
        result = pbi.diff_inventory(old, new)
        assert result["no_new_breaks"] is True
        assert result["resolved"][0]["field"] == "Ghost"

    def test_moved_break_not_flagged_as_new(self):
        # same break appearing on a different visual is the same known break
        old = self._model([("column", "Sales", "Ghost")])
        new = self._model([])
        new["reports"][0]["broken_references"].append({
            "kind": "column", "table": "Sales", "field": "Ghost",
            "page": "Sales Overview", "visual_id": "v2-moved",
            "file": "other.json",
        })
        result = pbi.diff_inventory(old, new)
        assert result["added"] == [] and result["no_new_breaks"] is True


class TestRunDiffInventory:
    def test_baseline_roundtrip(self, workspace):
        pbi.refresh(workspace)
        inventory_path = workspace / "index" / "powerbi" / "inventory.json"
        baseline_path = workspace / "index" / "powerbi" / "inventory.baseline.json"
        baseline_path.write_text(inventory_path.read_text(encoding="utf-8"),
                                 encoding="utf-8")

        # inject a new broken reference into the project: visual references a ghost field
        visual = (workspace.parent / "project" / "Mini.Report"
                  / "definition" / "pages" / "p1" / "v2" / "visual.json")
        visual.parent.mkdir(parents=True)
        visual.write_text(json.dumps({
            "name": "v2",
            "visual": {"visualType": "card", "query": {"queryState": {"Values": {
                "projections": [{"object": {"Measure": {
                    "Expression": {"SourceRef": {"Entity": "Sales"}},
                    "Property": "Brand New Ghost"}}}]}}}},
        }, indent=2), encoding="utf-8")

        pbi.refresh(workspace)
        result = pbi.run_diff_inventory(workspace)
        assert result["no_new_breaks"] is False
        assert result["added"][0]["field"] == "Brand New Ghost"
        assert result["added"][0]["kind"] == "measure"

    def test_explicit_baseline_path(self, workspace, tmp_path):
        pbi.refresh(workspace)
        baseline = tmp_path / "old.json"
        baseline.write_text(json.dumps({"reports": [], "warnings": []}), encoding="utf-8")
        result = pbi.run_diff_inventory(workspace, baseline_path=baseline)
        # current fixture has pre-existing breaks; all of them are "added" vs empty baseline
        assert result["new_count"] >= 4

    def test_missing_inventory_raises(self, workspace):
        (workspace / "index" / "powerbi" / "inventory.json").unlink()
        with pytest.raises(ValueError, match="No inventory.json found"):
            pbi.run_diff_inventory(workspace)

    def test_missing_baseline_raises(self, workspace):
        pbi.refresh(workspace)
        with pytest.raises(ValueError, match="Baseline inventory not found"):
            pbi.run_diff_inventory(workspace)
