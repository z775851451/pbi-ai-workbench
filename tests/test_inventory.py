"""Tests for the PBIP static scanner (inventory) against the mini PBIP fixture.

Fixture layout (tests/fixtures/mini_pbip) encodes:
- healthy refs: report filter (Sales.Region), page filter (Sales.Month),
  visual measures/columns, hierarchy level (DateTable.Calendar.Year),
  field parameter targets (Sales.Region/Sales.Month via 'Field Params'[Pick Fields]),
  RLS role (Sales.Region), relationship file.
- broken refs: Sales[MissingColumn], bookmark measure 'Ghost Measure',
  DateTable.Calendar.BadLevel, field param target Sales[NonExist].
"""
import json

from conftest import pbi

FIXTURE_PROJECT_URL = None  # fixture is committed under tests/fixtures/mini_pbip


def scan_fixture():
    from pathlib import Path

    project = Path(__file__).resolve().parent / "fixtures" / "mini_pbip"
    return pbi.inventory(project, "Mini.pbip")


def index_broken(model):
    broken = []
    for report in model["reports"]:
        for ref in report["broken_references"]:
            broken.append((ref.get("kind"), ref["table"], ref["field"]))
    return sorted(broken)


class TestInventoryScan:
    def test_report_and_model_discovered(self):
        model = scan_fixture()
        assert len(model["reports"]) == 1
        report = model["reports"][0]
        assert report["report"] == "Mini.Report"
        assert report["model"] == "Mini.SemanticModel"
        assert report["relationship_files"] == [
            "Mini.SemanticModel/definition/relationships.tmdl"
        ]

    def test_tables_and_fields_registered(self):
        model = scan_fixture()
        report = model["reports"][0]
        tables = {t["table"]: t for t in report["tables"]}
        assert set(tables) == {"Sales", "DateTable", "Field Params"}
        sales_decls = {d["clean_name"] for d in tables["Sales"]["declarations"]}
        assert {"Region", "Month", "Price", "Total"} <= sales_decls

    def test_rls_role_reference_extracted(self):
        model = scan_fixture()
        roles = model["reports"][0]["role_references"]
        assert roles == [{
            "role": "Region Limit",
            "table": "Sales",
            "field": "Region",
            "file": "Mini.SemanticModel/definition/roles/Region Limit.tmdl",
        }]

    def test_happy_path_references_not_broken(self):
        model = scan_fixture()
        broken = index_broken(model)
        # healthy column/measure refs must NOT appear
        assert ("column", "Sales", "Region") not in broken
        assert ("column", "Sales", "Month") not in broken
        assert ("measure", "Sales", "Total") not in broken
        # healthy hierarchy level and field param targets must NOT appear
        assert not any(
            kind == "hierarchy_level" and field == "Calendar.Year"
            for kind, _, field in broken
        )
        assert not any(
            kind == "field_parameter_target" and field == "Region"
            for kind, _, field in broken
        )

    def test_broken_references_detected(self):
        model = scan_fixture()
        broken = index_broken(model)
        assert ("column", "Sales", "MissingColumn") in broken
        assert ("measure", "Sales", "Ghost Measure") in broken  # from bookmark
        assert ("hierarchy_level", "DateTable", "Calendar.BadLevel") in broken
        assert ("field_parameter_target", "Sales", "NonExist") in broken
        # every broken ref carries page/visual provenance
        for report in model["reports"]:
            for ref in report["broken_references"]:
                assert "file" in ref and "page" in ref

    def test_field_parameter_targets_mapped(self):
        model = scan_fixture()
        fp = model["reports"][0]["field_parameter_targets"]
        assert fp["field params.pick fields"] == [
            {"table": "Sales", "field": "Region"},
            {"table": "Sales", "field": "Month"},
        ]
        assert fp["field params.bad picks"] == [
            {"table": "Sales", "field": "NonExist"},
        ]

    def test_bookmark_registered(self):
        model = scan_fixture()
        bookmarks = model["reports"][0]["bookmarks"]
        assert len(bookmarks) == 1
        assert bookmarks[0]["name"] == "Brand Focus"
        assert bookmarks[0]["field_references"] == [
            {"table": "Sales", "field": "Ghost Measure", "kind": "measure"}
        ]

    def test_pages_and_visuals_registered(self):
        model = scan_fixture()
        pages = model["reports"][0]["pages"]
        assert len(pages) == 1
        page = pages[0]
        assert page["name"] == "Sales Overview"
        assert len(page["visuals"]) == 1
        assert page["visuals"][0]["type"] == "clusteredColumnChart"

    def test_quoted_names_unquoted(self):
        model = scan_fixture()
        report = model["reports"][0]
        # 'DateTable' declared quoted in TMDL; refs come unquoted from PBIR
        tables = {t["table"] for t in report["tables"]}
        assert "DateTable" in tables

    def test_broken_warning_emitted(self):
        model = scan_fixture()
        assert any(
            "Broken PBIR->TMDL references" in w for w in model["warnings"]
        )


class TestInventoryEdgeCases:
    def test_pbip_without_artifacts_warns(self, tmp_path):
        (tmp_path / "Empty.pbip").write_text(json.dumps({"artifacts": []}), encoding="utf-8")
        model = pbi.inventory(tmp_path, "Empty.pbip")
        assert model["reports"] == []
        assert "No readable report reference" in model["warnings"][0]

    def test_pbip_outside_project_rejected(self, tmp_path):
        import pytest

        (tmp_path / "A.pbip").write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="PBIP points outside"):
            pbi.inventory(tmp_path, "../A.pbip")

    def test_missing_report_dir_warns(self, tmp_path):
        (tmp_path / "X.pbip").write_text(
            json.dumps({"artifacts": [{"report": {"path": "Nope"}}]}), encoding="utf-8"
        )
        model = pbi.inventory(tmp_path, "X.pbip")
        assert any("Report path not available" in w for w in model["warnings"])
