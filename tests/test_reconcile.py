"""Tests for reconcile: pure parsing helpers and end-to-end reconciliation runs."""
import json

import pytest
from decimal import Decimal, InvalidOperation

from conftest import pbi, write_csv


# ---------------------------------------------------------------------------
# parse_decimal_cell
# ---------------------------------------------------------------------------

class TestParseDecimalCell:
    def test_plain_number(self):
        assert pbi.parse_decimal_cell("123.45") == Decimal("123.45")

    def test_negative_and_plus(self):
        assert pbi.parse_decimal_cell("-7") == Decimal("-7")
        assert pbi.parse_decimal_cell("+7") == Decimal("7")

    def test_scientific(self):
        assert pbi.parse_decimal_cell("1.5E3") == Decimal("1500")

    def test_clean_numeric_strips_currency(self):
        assert pbi.parse_decimal_cell("¥1,234.5", clean_numeric=True) == Decimal("1234.5")
        assert pbi.parse_decimal_cell("$1,000", clean_numeric=True) == Decimal("1000")
        assert pbi.parse_decimal_cell("€2,500", clean_numeric=True) == Decimal("2500")

    def test_clean_numeric_valid_comma_grouping(self):
        assert pbi.parse_decimal_cell("12,345,678.9", clean_numeric=True) == Decimal("12345678.9")

    def test_clean_numeric_invalid_comma_grouping_raises(self):
        with pytest.raises(InvalidOperation):
            pbi.parse_decimal_cell("12,34.5", clean_numeric=True)

    def test_plain_mode_keeps_comma_invalid(self):
        # without --clean-numeric a comma is simply not a number
        with pytest.raises(InvalidOperation):
            pbi.parse_decimal_cell("1,234")

    def test_percent_not_converted(self):
        with pytest.raises(InvalidOperation):
            pbi.parse_decimal_cell("12%", clean_numeric=True)

    def test_garbage_raises(self):
        with pytest.raises(InvalidOperation):
            pbi.parse_decimal_cell("abc")


# ---------------------------------------------------------------------------
# is_total_row
# ---------------------------------------------------------------------------

class TestIsTotalRow:
    def test_markers_case_insensitive(self):
        assert pbi.is_total_row(("Total",))
        assert pbi.is_total_row(("GRAND TOTAL",))
        assert pbi.is_total_row(("合计",))
        assert pbi.is_total_row(("小计",))

    def test_real_values_not_totals(self):
        assert not pbi.is_total_row(("Total Store",))  # only exact equality matches
        assert not pbi.is_total_row(("北京",))

    def test_all_blank_counts_as_total_only_when_allowed(self):
        assert pbi.is_total_row(("", ""))
        assert not pbi.is_total_row(("", ""), allow_all_blank=False)


# ---------------------------------------------------------------------------
# load_values
# ---------------------------------------------------------------------------

class TestLoadValues:
    def test_basic_load(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["1月", "100"], ["2月", "200.5"]])
        values, ignored, blanks = pbi.load_values(f, ["月份"], ["GMV"])
        assert values[("1月",)]["GMV"] == Decimal("100")
        assert values[("2月",)]["GMV"] == Decimal("200.5")
        assert ignored == [] and blanks == 0

    def test_duplicate_headers_rejected(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV", "GMV"], ["1月", "1", "2"]])
        with pytest.raises(ValueError, match="duplicate or missing headers"):
            pbi.load_values(f, ["月份"], ["GMV"])

    def test_missing_required_header_rejected(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "Sales"], ["1月", "1"]])
        with pytest.raises(ValueError, match="duplicate or missing headers"):
            pbi.load_values(f, ["月份"], ["GMV"])

    def test_wrong_column_count_rejected(self, tmp_path):
        f = tmp_path / "a.csv"
        f.write_text("月份,GMV\n1月,100,extra\n", encoding="utf-8-sig")
        with pytest.raises(ValueError, match="wrong column count"):
            pbi.load_values(f, ["月份"], ["GMV"])

    def test_empty_key_rejected(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["", "100"]])
        with pytest.raises(ValueError, match="empty or duplicate key"):
            pbi.load_values(f, ["月份"], ["GMV"])

    def test_duplicate_key_rejected(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["1月", "100"], ["1月", "200"]])
        with pytest.raises(ValueError, match="empty or duplicate key"):
            pbi.load_values(f, ["月份"], ["GMV"])

    def test_invalid_number_reports_file_line_metric(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["1月", "n/a"]])
        with pytest.raises(ValueError, match="line 2 .*GMV.*invalid number"):
            pbi.load_values(f, ["月份"], ["GMV"])

    def test_precision_guard(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["1月", "1E13"]])
        with pytest.raises(ValueError, match="unsupported precision"):
            pbi.load_values(f, ["月份"], ["GMV"])
        f2 = write_csv(tmp_path / "b.csv", [["月份", "GMV"], ["1月", "1E-13"]])
        with pytest.raises(ValueError, match="unsupported precision"):
            pbi.load_values(f2, ["月份"], ["GMV"])

    def test_ignore_totals_records_samples(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [
            ["月份", "GMV"], ["1月", "100"], ["Total", "300"], ["总计", "300"],
        ])
        values, ignored, blanks = pbi.load_values(
            f, ["月份"], ["GMV"], ignore_totals=True
        )
        assert set(values) == {("1月",)}
        assert len(ignored) == 2
        assert ignored[0]["key"] == ["Total"]
        assert ignored[0]["metrics"]["GMV"] == "300"

    def test_blank_key_as_normalizes(self, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "区域", "GMV"], ["1月", "", "50"]])
        values, ignored, blanks = pbi.load_values(
            f, ["月份", "区域"], ["GMV"], blank_key_as="(Blank)"
        )
        assert values[("1月", "(Blank)")]["GMV"] == Decimal("50")
        assert blanks == 1 and ignored == []

    def test_blank_key_as_all_blank_row_not_silently_dropped(self, tmp_path):
        # all-blank key + blank_key_as: kept as a data row, not treated as a total
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["", "50"]])
        values, ignored, blanks = pbi.load_values(
            f, ["月份"], ["GMV"], blank_key_as="(Blank)"
        )
        assert values[("(Blank)",)]["GMV"] == Decimal("50")
        assert ignored == []


# ---------------------------------------------------------------------------
# reconcile end-to-end
# ---------------------------------------------------------------------------

@pytest.fixture()
def item(workspace):
    pbi.new_item(workspace, "REC-001", "对账测试")
    return "REC-001"


class TestReconcileEndToEnd:
    def test_pass_within_absolute_tolerance(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "100.005"]])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "100"]])
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0.01", "测试范围")
        assert result["summary"]["status"] == "pass"
        assert result["summary"]["counts"]["within_tolerance"] == 1

    def test_fail_over_tolerance(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "110"]])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "100"]])
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0.01", "测试范围")
        summary = result["summary"]
        assert summary["status"] == "fail"
        assert summary["top_differences"][0]["gap"] == "10"

    def test_rel_tolerance_catches_small_relative_gap(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "1000.5"]])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "1000"]])
        # absolute tolerance 0 would fail; relative 0.1% (gap 0.5 <= 1000*0.001) passes
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0", "测试范围", rel_tolerance="0.001")
        assert result["summary"]["status"] == "pass"

    def test_rel_tolerance_not_applied_to_zero_baseline(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "5"]])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "0"]])
        # baseline zero: relative tolerance does not apply (README documented behavior)
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0", "测试范围", rel_tolerance="0.5")
        assert result["summary"]["status"] == "fail"

    def test_actual_only_and_baseline_only(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "1"], ["2月", "2"]])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "1"], ["3月", "3"]])
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0", "测试范围")
        summary = result["summary"]
        assert summary["status"] == "fail"
        assert summary["counts"] == {
            "within_tolerance": 1, "over_tolerance": 0,
            "actual_only": 1, "baseline_only": 1,
        }
        kinds = {d["kind"] for d in summary["top_differences"]}
        assert {"actual_only", "baseline_only"} <= kinds

    def test_multi_metric_per_metric_not_merged(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [
            ["月份", "GMV", "UV"], ["1月", "100", "10"],
        ])
        baseline = write_csv(tmp_path / "baseline.csv", [
            ["月份", "GMV", "UV"], ["1月", "102", "11"],
        ])
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"],
                               ["GMV", "UV"], "0", "测试范围")
        summary = result["summary"]
        assert summary["counts"]["over_tolerance"] == 2  # 1 key x 2 metrics
        assert summary["per_metric"]["GMV"]["net_gap"] == "-2"
        assert summary["per_metric"]["UV"]["net_gap"] == "-1"
        # cross-unit gaps must not be summed into a global number
        assert summary["matched_net_gap"] is None
        assert summary["unique_keys_count"] == 1

    def test_ignore_totals_flags_review(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "1"], ["Total", "1"]])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "1"]])
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0", "测试范围", ignore_totals=True)
        summary = result["summary"]
        assert summary["totals_review_required"] is True
        assert summary["ignored_totals"]["actual_count"] == 1
        assert summary["ignored_totals"]["actual_samples"][0]["key"] == ["Total"]
        assert summary["warnings"]

        # evidence persisted to disk
        from pathlib import Path

        run = Path(result["run"])
        on_disk = json.loads((run / "run.json").read_text(encoding="utf-8"))
        assert on_disk["totals_review_required"] is True
        assert (run / "differences.json").is_file()

    def test_blank_key_as_with_ignore_totals_keeps_all_blank_row(self, workspace, item, tmp_path):
        # documented interplay: with --blank-key-as, an all-blank key row is data, not a total,
        # but explicit total markers are still excluded
        actual = write_csv(tmp_path / "actual.csv", [
            ["月份", "GMV"], ["", "50"], ["合计", "50"],
        ])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["(Blank)", "50"]])
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0", "测试范围", blank_key_as="(Blank)", ignore_totals=True)
        summary = result["summary"]
        assert summary["status"] == "pass"
        assert summary["normalized_blank_keys"]["actual"] == 1
        assert summary["ignored_totals"]["actual_count"] == 1

    def test_not_comparable_on_bad_csv(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "oops"]])
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "1"]])
        result = pbi.reconcile(workspace, item, actual, baseline, ["月份"], ["GMV"],
                               "0", "测试范围")
        assert result["summary"]["status"] == "not_comparable"

    def test_error_on_missing_file(self, workspace, item, tmp_path):
        baseline = write_csv(tmp_path / "baseline.csv", [["月份", "GMV"], ["1月", "1"]])
        result = pbi.reconcile(workspace, item, tmp_path / "nope.csv", baseline,
                               ["月份"], ["GMV"], "0", "测试范围")
        assert result["summary"]["status"] == "error"

    def test_input_validation_errors_raise_before_run(self, workspace, item, tmp_path):
        actual = write_csv(tmp_path / "actual.csv", [["月份", "GMV"], ["1月", "1"]])
        with pytest.raises(ValueError, match="unique key columns"):
            pbi.reconcile(workspace, item, actual, actual, ["月份"], ["月份"], "0", "s")
        with pytest.raises(ValueError, match="scope"):
            pbi.reconcile(workspace, item, actual, actual, ["月份"], ["GMV"], "0", "  ")
        with pytest.raises(ValueError, match="Tolerance"):
            pbi.reconcile(workspace, item, actual, actual, ["月份"], ["GMV"], "-1", "s")

    def test_same_file_rejected(self, workspace, item, tmp_path):
        f = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["1月", "1"]])
        # same-file rejection is a ValueError -> surfaced as not_comparable
        result = pbi.reconcile(workspace, item, f, f, ["月份"], ["GMV"], "0", "s")
        assert result["summary"]["status"] == "not_comparable"


# ---------------------------------------------------------------------------
# CLI exit codes
# ---------------------------------------------------------------------------

class TestCliExitCodes:
    def _run(self, capsys, *argv):
        import sys
        argv = ["pbi_workbench.py", *argv]
        old = sys.argv
        sys.argv = argv
        try:
            code = pbi.main()
        finally:
            sys.argv = old
        capsys.readouterr()
        return code

    def test_reconcile_exit_codes(self, workspace, tmp_path, capsys):
        pbi.new_item(workspace, "REC-002", "CLI 对账")
        good_actual = write_csv(tmp_path / "a.csv", [["月份", "GMV"], ["1月", "1"]])
        bad_actual = write_csv(tmp_path / "b.csv", [["月份", "GMV"], ["1月", "9"]])
        baseline = write_csv(tmp_path / "c.csv", [["月份", "GMV"], ["1月", "1"]])
        flags = ["--key", "月份", "--metric", "GMV", "--tolerance", "0",
                 "--scope", "CLI 验证"]
        # CLI order: reconcile <workspace> <item> <actual> <baseline> [flags]
        assert self._run(capsys, "reconcile", str(workspace), "REC-002",
                         str(good_actual), str(baseline), *flags) == 0
        assert self._run(capsys, "reconcile", str(workspace), "REC-002",
                         str(bad_actual), str(baseline), *flags) == 1
        broken = write_csv(tmp_path / "d.csv", [["月份", "GMV"], ["1月", "x"]])
        assert self._run(capsys, "reconcile", str(workspace), "REC-002",
                         str(broken), str(baseline), *flags) == 2

    def test_cli_input_error_exit_2(self, workspace, tmp_path, capsys):
        # bad item ID format -> ValueError -> exit 2
        assert self._run(capsys, "reconcile", str(workspace), "REC-XXX",
                         "no1.csv", "no2.csv",
                         "--key", "月份", "--metric", "GMV",
                         "--tolerance", "0", "--scope", "s") == 2

    def test_new_and_context_exit_zero(self, workspace, capsys):
        (workspace.parent / "materials" / "需求.md").write_text(
            "# 需求\n2026Q1 GMV 口径对齐\n", encoding="utf-8"
        )
        assert self._run(capsys, "new", str(workspace), "REQ-001", "GMV 口径") == 0
        assert self._run(capsys, "context", str(workspace), "REQ-001", "GMV") == 0
