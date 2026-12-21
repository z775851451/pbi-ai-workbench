import csv
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import pbi


def _sample_plan(*, steps, pending=None):
    return {
        "item": "REQ-901",
        "title": "CLI 与技能硬化测试",
        "status": "draft",
        "filters_and_scope": ["2026 Q1"],
        "visuals": [],
        "acceptance_checks": ["DAX verification passes"],
        "decisions": {
            "confirmed": [{"topic": "currency", "value": "local"}],
            "pending": pending or [],
        },
        "work_items": [{
            "id": "WI-001",
            "categories": [{
                "id": "CAT-001",
                "name": "Core KPI",
                "folder": "KPI\\Core",
                "steps": steps,
            }],
        }],
    }


def test_run_dax_query_file_out_csv_format_warning_and_empty_guard(workspace, tmp_path, monkeypatch):
    query_file = tmp_path / "check.dax"
    query_file.write_text('EVALUATE ROW("月份", "2026-01", "GMV", FORMAT([GMV], "#,##0"))', encoding="utf-8")
    out_csv = tmp_path / "checks" / "actual.csv"

    captured = []

    def fake_dscmd(cfg, dax_text, server, timeout):
        captured.append((dax_text, server, timeout))
        return {"ok": True, "server": server or "localhost:50000", "rows": [{"月份": "2026-01", "GMV": 123.45}]}

    monkeypatch.setattr(pbi.pbi_local_tools, "run_dscmd_query", fake_dscmd)

    res = pbi._execute_command(SimpleNamespace(
        command="run-dax",
        workspace=workspace,
        query=None,
        query_file=query_file,
        out_csv=out_csv,
        server="localhost:51234",
        timeout=30,
    ))
    assert res["ok"] is True
    assert res["row_count"] == 1
    assert res["columns"] == ["月份", "GMV"]
    assert res["out_csv"] == str(out_csv)
    assert any("FORMAT()" in w for w in res.get("warnings", []))
    assert out_csv.read_bytes().startswith(b"\xef\xbb\xbf")  # utf-8-sig BOM
    with open(out_csv, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows == [{"月份": "2026-01", "GMV": "123.45"}]
    assert captured[0][1:] == ("localhost:51234", 30)

    # Empty rows must refuse writing CSV
    monkeypatch.setattr(
        pbi.pbi_local_tools,
        "run_dscmd_query",
        lambda cfg, dax_text, server, timeout: {"ok": True, "server": "localhost:51234", "rows": []},
    )
    empty_csv = tmp_path / "checks" / "empty.csv"
    with pytest.raises(ValueError, match="0 rows"):
        pbi.run_dax(workspace, query_file=query_file, server="localhost:51234", out_csv=empty_csv)
    assert not empty_csv.exists()

    # Inline query and query_file are mutually exclusive / one required
    with pytest.raises(ValueError, match="either inline DAX query or --query-file"):
        pbi.run_dax(workspace, query="EVALUATE ROW(\"x\", 1)", query_file=query_file)
    with pytest.raises(ValueError, match="either inline DAX query or --query-file"):
        pbi.run_dax(workspace)


def test_apply_plan_modeling_lint_and_mixed_object_guard(workspace):
    pbi.new_item(workspace, "REQ-901", "Initial")
    folder = workspace / "work-items" / "REQ-901"

    # 1) Duplicate step ID blocks contract generation
    dup_plan = _sample_plan(steps=[
        {"id": "S1", "action": "add", "name": "Sales[A]", "dax": "1"},
        {"id": "S1", "action": "modify", "name": "Sales[B]", "dax": "2"},
    ])
    (folder / "plan.json").write_text(json.dumps(dup_plan, ensure_ascii=False), encoding="utf-8")
    dup_res = pbi.apply_plan(workspace, "REQ-901", model_engine="manual", no_capsule=True)
    assert dup_res["ok"] is False
    assert any("duplicate step id" in err for err in dup_res["errors"])

    # 2) Missing description & FORMAT() emit modeling_warnings in draft and confirmation_summary
    warn_plan = _sample_plan(steps=[
        {
            "id": "S1",
            "kind": "relationship",
            "action": "add",
            "target": "DimDate[Date] -> Sales[Date]",
            "dax": "",
            "description": "",
        },
        {
            "id": "S2",
            "kind": "measure",
            "action": "add",
            "name": "Sales[Formatted Sales]",
            "dax": 'FORMAT(SUM(Sales[Amount]), "#,##0")',
        },
    ])
    (folder / "plan.json").write_text(json.dumps(warn_plan, ensure_ascii=False), encoding="utf-8")
    draft_res = pbi.apply_plan(workspace, "REQ-901", model_engine="manual", no_capsule=True)
    assert draft_res["ok"] is True
    assert len(draft_res["modeling_warnings"]) == 3
    assert draft_res["confirmation_summary"]["modeling_warnings"] == draft_res["modeling_warnings"]

    # 3) Mixed object plan refuses --model-engine te2 --confirm
    mixed_confirm = pbi.apply_plan(workspace, "REQ-901", model_engine="te2", confirm=True, no_capsule=True)
    assert mixed_confirm["ok"] is False
    assert mixed_confirm["reason"] == "mixed_plan_requires_manual_engine"
    assert mixed_confirm["non_measure_steps"] == ["S1"]


def test_refresh_baseline_flags_and_overwrite_guard(workspace):
    # Cannot combine --save-baseline and --update-baseline or --status
    with pytest.raises(ValueError, match="Cannot pass both"):
        pbi.refresh(workspace, save_baseline=True, update_baseline=True)
    with pytest.raises(ValueError, match="cannot be combined with --status"):
        pbi.refresh(workspace, status_only=True, save_baseline=True)

    # First --save-baseline creates inventory.baseline.json
    first = pbi._execute_command(SimpleNamespace(
        command="refresh", workspace=workspace, status=False, item=None,
        save_baseline=True, update_baseline=False,
    ))
    baseline_path = workspace / "index" / "powerbi" / "inventory.baseline.json"
    assert first["baseline_saved"] is True
    assert first["baseline_action"] == "created"
    assert baseline_path.is_file()

    # Second --save-baseline refuses mid-task overwrite
    with pytest.raises(ValueError, match="already exists"):
        pbi.refresh(workspace, save_baseline=True)

    # Explicit --update-baseline overwrites cleanly
    updated = pbi._execute_command(SimpleNamespace(
        command="refresh", workspace=workspace, status=False, item=None,
        save_baseline=False, update_baseline=True,
    ))
    assert updated["baseline_saved"] is True
    assert updated["baseline_action"] == "updated"

    # CLI help exposes the new flags
    ref_help = subprocess.run(
        [sys.executable, "-X", "utf8", pbi.__file__, "refresh", "--help"],
        text=True, capture_output=True, check=False,
    )
    assert ref_help.returncode == 0
    assert "--save-baseline" in ref_help.stdout
    assert "--update-baseline" in ref_help.stdout

    dax_help = subprocess.run(
        [sys.executable, "-X", "utf8", pbi.__file__, "run-dax", "--help"],
        text=True, capture_output=True, check=False,
    )
    assert dax_help.returncode == 0
    assert "--query-file" in dax_help.stdout
    assert "--out-csv" in dax_help.stdout


def test_skill_and_reference_docs_are_single_sourced_and_aligned():
    repo_root = Path(pbi.__file__).resolve().parent
    root_skill = (repo_root / "SKILL.md").read_text(encoding="utf-8")
    stages_md = (repo_root / "references" / "stages.md").read_text(encoding="utf-8")
    toolchain_md = (repo_root / "references" / "toolchain.md").read_text(encoding="utf-8")
    reconcile_md = (repo_root / "references" / "pbi-reconcile.md").read_text(encoding="utf-8")

    assert root_skill.startswith("---\n") or root_skill.startswith("---\r\n")
    assert "install_loader.py" not in root_skill
    assert "不得擅自替用户新建或添加视觉对象" in root_skill
    assert "references/pbi-reconcile.md" in root_skill
    assert r"real\|simulation\|repair" not in root_skill
    assert "refresh --save-baseline" in root_skill
    assert "visuals" in root_skill and "自动升档" in root_skill
    assert "--save-baseline" in stages_md
    assert "--update-baseline" in stages_md
    assert "默认不替用户新建或添加 Power BI 视觉对象" in stages_md
    assert "不替代用户新建视觉对象" in toolchain_md
    assert "上云操作" in toolchain_md
    assert "--query-file" in reconcile_md
    assert "--out-csv" in reconcile_md
    assert "python -X utf8 pbi_workbench.py reconcile" in reconcile_md

    reconcile_loaders = [
        Path.home() / ".gemini" / "config" / "plugins" / "migrated-settings" / "skills" / "pbi-reconcile" / "SKILL.md",
        Path.home() / ".claude" / "skills" / "pbi-reconcile" / "SKILL.md",
    ]
    for loader_path in reconcile_loaders:
        if loader_path.is_file():
            content = loader_path.read_text(encoding="utf-8")
            assert content.startswith("---\n") or content.startswith("---\r\n")
            assert "references/pbi-reconcile.md" in content
            assert "MCP 不会自动生成本地文件" not in content

    workflow_loaders = [
        Path.home() / ".gemini" / "config" / "plugins" / "migrated-settings" / "skills" / "pbi-dev-workflow" / "SKILL.md",
        Path.home() / ".claude" / "skills" / "pbi-dev-workflow" / "SKILL.md",
    ]
    for loader_path in workflow_loaders:
        if loader_path.is_file():
            content = loader_path.read_text(encoding="utf-8")
            assert content.startswith("---\n") or content.startswith("---\r\n")
            assert "PBI-AI-Workbench-CLI/SKILL.md" in content
            assert "Skills/pbi-dev-workflow" not in content


def test_core_track_optional_refresh_and_custom_phase_insertion(workspace, monkeypatch):
    import pbi_progress_model as pm

    assert pm.CORE_PHASE_ORDER == ["env", "plan", "model", "check"]
    assert pm.OPTIONAL_PHASE_ORDER["refresh"] == ("after", "env")
    assert pm.get_effective_phase_order({}) == ["env", "plan", "model", "check"]
    assert pm.get_effective_phase_order({"refresh": {"status": "done"}}) == [
        "env", "refresh", "plan", "model", "check"
    ]
    assert pm.get_effective_phase_order({
        "env": {"status": "done"},
        "data_probe": {"status": "done", "after": "plan"},
        "plan": {"status": "done"},
        "model": {"status": "pending"},
        "check": {"status": "pending"},
        "extra_tail": {"status": "pending"},
    }) == ["env", "plan", "data_probe", "model", "check", "extra_tail"]

    pbi.new_item(workspace, "REQ-902", "自定义轨道与去重测试")
    folder = workspace / "work-items" / "REQ-902"
    spool = workspace / "spool-902.jsonl"
    spool.write_text("", encoding="utf-8")
    monkeypatch.setattr(pbi, "_start_capsule_spool", lambda *a, **kw: SimpleNamespace(
        receipt={"ok": True, "protocol": 2, "visible": True},
        writer=SimpleNamespace(write=lambda line: spool.write_text(spool.read_text("utf-8") + line, "utf-8"), flush=lambda: None, path=spool),
        close=lambda: None,
    ))
    monkeypatch.setattr(pbi, "_capsule_renderer", lambda: (Path("pbi_capsule_qt.py"), "spool-qt"))
    monkeypatch.setattr(pbi, "_append_capsule_events", lambda ws, it, evs: (
        [spool.write_text(spool.read_text("utf-8") + json.dumps(ev, ensure_ascii=False) + "\n", "utf-8") for ev in evs],
        (folder / "capsule-live.jsonl").write_text(
            ((folder / "capsule-live.jsonl").read_text("utf-8") if (folder / "capsule-live.jsonl").exists() else "")
            + "".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in evs),
            encoding="utf-8",
        ),
        {"ok": True},
    )[-1])

    pbi.task_runtime.update_state(folder, state="active")
    (folder / "capsule-session.json").write_text(json.dumps({"spool": str(spool)}), encoding="utf-8")
    (folder / "capsule-live.jsonl").write_text("", encoding="utf-8")

    # Custom phase via CLI options --phase-title and --after
    cap_res = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-902", phase="data_probe",
        phase_status="done", phase_title="源表字段探查", after="plan", reason="字段抽检 100% 匹配",
    ))
    assert cap_res["ok"] is True
    last_ev = json.loads(spool.read_text(encoding="utf-8").splitlines()[-1])
    assert last_ev["phase"] == "data_probe"
    assert last_ev["title"] == "源表字段探查"
    assert last_ev["after"] == "plan"
    assert last_ev["detail"]["summary_lines"] == ["字段抽检 100% 匹配"]

    # sync_plan deduplication: first sync emits, identical second sync skips, status change re-emits
    plan_doc = _sample_plan(steps=[{"id": "S1", "action": "add", "name": "Sales[Net]", "dax": "SUM(Sales[A])", "description": "净额"}])
    plan_doc["item"] = "REQ-902"
    (folder / "plan.json").write_text(json.dumps(plan_doc, ensure_ascii=False), encoding="utf-8")
    (folder / "spec.json").write_text(json.dumps(dict(pbi.SPEC_TEMPLATE, status="draft")), encoding="utf-8")
    first_sync = pbi._capsule_live_command(SimpleNamespace(workspace=workspace, item="REQ-902", sync_plan=True))
    assert first_sync.get("skipped") is not True
    second_sync = pbi._capsule_live_command(SimpleNamespace(workspace=workspace, item="REQ-902", sync_plan=True))
    assert second_sync.get("skipped") is True
    assert second_sync.get("reason") == "plan_unchanged"
    (folder / "spec.json").write_text(json.dumps(dict(pbi.SPEC_TEMPLATE, status="in_progress")), encoding="utf-8")
    third_sync = pbi._capsule_live_command(SimpleNamespace(workspace=workspace, item="REQ-902", sync_plan=True))
    assert third_sync.get("skipped") is not True


def test_run_dax_self_check_lights_check_phase_and_finish_warns_when_check_missing(workspace, tmp_path, monkeypatch):
    def _stub_append(target_folder, target_spool):
        def _append(_ws, _it, evs):
            live_file = target_folder / "capsule-live.jsonl"
            existing = [json.loads(l) for l in live_file.read_text("utf-8").splitlines() if l.strip()] if live_file.exists() else []
            existing.extend(evs)
            live_file.write_text("".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in existing), encoding="utf-8")
            (target_folder / "task-events.json").write_text(json.dumps({"version": 1, "events": existing}, ensure_ascii=False), encoding="utf-8")
            target_spool.write_text("".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in existing), encoding="utf-8")
            return {"ok": True}
        return _append

    # First test: finish without check emits warning + check_executed=False
    pbi.new_item(workspace, "REQ-903", "漏check拦截测试")
    folder1 = workspace / "work-items" / "REQ-903"
    spool1 = tmp_path / "spool1.jsonl"
    spool1.write_text("", encoding="utf-8")
    (folder1 / "capsule-session.json").write_text(json.dumps({"spool": str(spool1)}), encoding="utf-8")
    (folder1 / "capsule-live.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(pbi, "_append_capsule_events", _stub_append(folder1, spool1))

    fin_no_check = pbi._task_command(SimpleNamespace(
        action="finish", workspace=workspace, item="REQ-903", reason="跳过验证直接结束",
    ))
    assert any("check" in w for w in fin_no_check.get("warnings", []))
    fin_ev = json.loads(spool1.read_text(encoding="utf-8").splitlines()[-1])
    assert fin_ev["event"] == "task_finished"
    assert fin_ev["check_executed"] is False

    # Second test: run-dax --item records self-checks.json & emits check progress to capsule
    pbi.new_item(workspace, "REQ-904", "源表自洽核验入账")
    folder2 = workspace / "work-items" / "REQ-904"
    spool2 = tmp_path / "spool2.jsonl"
    spool2.write_text("", encoding="utf-8")
    (folder2 / "capsule-session.json").write_text(json.dumps({"spool": str(spool2)}), encoding="utf-8")
    (folder2 / "capsule-live.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(pbi, "_append_capsule_events", _stub_append(folder2, spool2))
    monkeypatch.setattr(
        pbi.pbi_local_tools,
        "run_dscmd_query",
        lambda cfg, dax_text, server, timeout: {"ok": True, "server": "localhost:51000", "rows": [{"Metric": 100, "FactSum": 100, "Diff": 0}]},
    )

    dax_res = pbi.run_dax(
        workspace,
        query='EVALUATE ROW("Metric", [Sales], "FactSum", SUM(Fact[Amt]), "Diff", [Sales] - SUM(Fact[Amt]))',
        server="localhost:51000",
        item="REQ-904",
        check_name="事实表底数守恒",
    )
    assert dax_res["self_check_recorded"] is True
    assert dax_res["self_check_count"] == 1
    checks_doc = json.loads((folder2 / "checks" / "self-checks.json").read_text("utf-8"))
    assert checks_doc["checks"][0]["name"] == "事实表底数守恒"
    evs = [json.loads(l) for l in spool2.read_text("utf-8").splitlines() if l.strip()]
    assert [e["event"] for e in evs] == ["phase_started", "phase_progress"]
    assert all(e["phase"] == "check" for e in evs)

    pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-904", phase="check", phase_status="done", reason="源表自洽核验全部通过",
    ))
    fin_with_check = pbi._task_command(SimpleNamespace(
        action="finish", workspace=workspace, item="REQ-904", reason="完成交付",
    ))
    assert "warnings" not in fin_with_check or not any("check" in w for w in fin_with_check["warnings"])


def test_task_finish_auto_discovers_outputs_and_skips_internal_files(workspace, tmp_path, monkeypatch):
    import os
    import time

    def _stub_append(target_folder, target_spool):
        def _append(_ws, _it, evs):
            live_file = target_folder / "capsule-live.jsonl"
            existing = [json.loads(l) for l in live_file.read_text("utf-8").splitlines() if l.strip()] if live_file.exists() else []
            existing.extend(evs)
            live_file.write_text("".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in existing), encoding="utf-8")
            (target_folder / "task-events.json").write_text(json.dumps({"version": 1, "events": existing}, ensure_ascii=False), encoding="utf-8")
            target_spool.write_text("".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in existing), encoding="utf-8")
            return {"ok": True}
        return _append

    # Case 1: task with NO extra deliverable files -> no output phase emitted
    pbi.new_item(workspace, "REQ-905", "无额外产出任务")
    f_empty = workspace / "work-items" / "REQ-905"
    spool_empty = tmp_path / "spool_905.jsonl"
    spool_empty.write_text("", encoding="utf-8")
    (f_empty / "capsule-session.json").write_text(json.dumps({"spool": str(spool_empty)}), encoding="utf-8")
    (f_empty / "capsule-live.jsonl").write_text("", encoding="utf-8")
    (f_empty / "plan.json").write_text(json.dumps(_sample_plan(steps=[])), encoding="utf-8")
    (f_empty / "live-S1.out.txt").write_text("temp stdout log", encoding="utf-8")
    monkeypatch.setattr(pbi, "_append_capsule_events", _stub_append(f_empty, spool_empty))
    fin_empty = pbi._task_command(SimpleNamespace(action="finish", workspace=workspace, item="REQ-905", reason="done"))
    assert "outputs" not in fin_empty
    evs_empty = [json.loads(l) for l in spool_empty.read_text("utf-8").splitlines() if l.strip()]
    assert not any(e.get("phase") == "output" for e in evs_empty)

    # Case 2: task WITH work-item & project-level deliverables -> output phase emitted automatically
    pbi.new_item(workspace, "REQ-906", "带真实产出任务")
    f_out = workspace / "work-items" / "REQ-906"
    spool_out = tmp_path / "spool_906.jsonl"
    spool_out.write_text("", encoding="utf-8")
    (f_out / "capsule-session.json").write_text(json.dumps({"spool": str(spool_out)}), encoding="utf-8")
    start_iso = "2026-12-18T10:00:00+00:00"
    start_ts = pbi.parse_event_time(start_iso)
    init_evs = [
        {"event": "task_started", "item": "REQ-906", "time": start_iso},
        {"event": "phase_done", "phase": "check", "time": start_iso},
    ]
    (f_out / "capsule-live.jsonl").write_text("".join(json.dumps(e) + "\n" for e in init_evs), encoding="utf-8")
    (f_out / "task-events.json").write_text(json.dumps({"version": 1, "events": init_evs}), encoding="utf-8")

    # Work-item deliverables + internal noise files
    (f_out / "plan.json").write_text("{}", encoding="utf-8")
    (f_out / "live-S001.err.txt").write_text("stderr", encoding="utf-8")
    (f_out / "apply-advocacy.csx").write_text("// 批量生成 Advocacy 核心度量脚本\n", encoding="utf-8")
    (f_out / "baseline-check.csv").write_text("Tier,Value\nTop,100\n", encoding="utf-8-sig")

    # Project deliverables inside task window vs stale earlier doc vs .SemanticModel internal file
    cfg = pbi.config(workspace)
    proj_dir = Path(cfg["project"])
    mem_dir = proj_dir / "agent-memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    doc_in_win = mem_dir / "deneb-tier.md"
    doc_in_win.write_text("# Deneb 网红分级字段绑定清单\n\n绑定说明", encoding="utf-8")
    os.utime(doc_in_win, (start_ts + 10, start_ts + 10))
    stale_doc = mem_dir / "old-note.md"
    stale_doc.write_text("# 旧文档", encoding="utf-8")
    os.utime(stale_doc, (start_ts - 3600, start_ts - 3600))
    for sm_dir in proj_dir.glob("*.SemanticModel"):
        sm_file = sm_dir / "extra.md"
        sm_file.write_text("# model internal", encoding="utf-8")
        os.utime(sm_file, (start_ts + 10, start_ts + 10))

    monkeypatch.setattr(pbi, "_append_capsule_events", _stub_append(f_out, spool_out))
    monkeypatch.setattr(pbi.time, "time", lambda: start_ts + 30)
    fin_out = pbi._task_command(SimpleNamespace(action="finish", workspace=workspace, item="REQ-906", reason="交付完成"))
    names = {o["name"]: o for o in fin_out["outputs"]}
    assert "apply-advocacy.csx" in names
    assert "baseline-check.csv" in names
    assert "deneb-tier.md" in names
    assert "plan.json" not in names
    assert "live-S001.err.txt" not in names
    assert "old-note.md" not in names
    assert "extra.md" not in names
    assert "批量生成 Advocacy 核心度量脚本" in names["apply-advocacy.csx"]["purpose"]
    assert "Deneb 网红分级字段绑定清单" in names["deneb-tier.md"]["purpose"]
    assert "Tier, Value" in names["baseline-check.csv"]["purpose"]

    evs_out = [json.loads(l) for l in spool_out.read_text("utf-8").splitlines() if l.strip()]
    out_evs = [e for e in evs_out if e.get("event") == "phase_done" and e.get("phase") == "output"]
    assert len(out_evs) == 1
    assert len(out_evs[0]["detail"]["outputs"]) == 3

    # Skill prompts document automation-first / zero-redundant-token & auto output rules
    repo_root = Path(pbi.__file__).resolve().parent
    assert "自动化优先与零冗余 Token 原则" in (repo_root / "SKILL.md").read_text("utf-8")
    assert "严禁 Agent 手工拼接或推送 `output` 事件" in (repo_root / "references" / "capsule.md").read_text("utf-8")
    assert "自动扫描工作项与任务时间窗内的真实产出文件" in (repo_root / "references" / "stages.md").read_text("utf-8")


def test_next_step_chaining_and_pbip_status_change_detection(workspace, monkeypatch):
    import os
    import time

    # 1. --next-step chaining on capsule --step
    pbi.new_item(workspace, "REQ-907", "合并打点与状态检测")
    folder = workspace / "work-items" / "REQ-907"
    plan_doc = _sample_plan(steps=[
        {"id": "S1", "action": "add", "name": "Sales[M1]", "dax": "1", "description": "M1"},
        {"id": "S2", "action": "add", "name": "Sales[M2]", "dax": "2", "description": "M2"},
    ])
    plan_doc["item"] = "REQ-907"
    (folder / "plan.json").write_text(json.dumps(plan_doc, ensure_ascii=False), encoding="utf-8")
    spool = workspace / "spool_907.jsonl"
    spool.write_text("", encoding="utf-8")
    (folder / "capsule-session.json").write_text(json.dumps({"spool": str(spool)}), encoding="utf-8")
    (folder / "capsule-live.jsonl").write_text("", encoding="utf-8")
    recorded = []
    monkeypatch.setattr(pbi, "_append_capsule_events", lambda ws, it, evs: (recorded.extend(evs), {"ok": True})[1])

    # Requires --status done
    bad_status = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-907", step=["S1"], status="started", next_step="S2",
    ))
    assert bad_status["ok"] is False
    assert bad_status["reason"] == "next_step_requires_done_status"

    # Rejects unknown next_step
    bad_next = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-907", step=["S1"], status="done", next_step="S999",
    ))
    assert bad_next["ok"] is False
    assert bad_next["reason"] == "unknown_step_id"
    assert "S999" in bad_next["unknown_step_ids"]

    # Valid --step S1 --status done --next-step S2 emits done + progress + next started
    ok_res = pbi._capsule_live_command(SimpleNamespace(
        workspace=workspace, item="REQ-907", step=["S1"], status="done", next_step="S2",
    ))
    assert ok_res["ok"] is True
    assert [(e["event"], e.get("step_id")) for e in recorded] == [
        ("step_done", "S1"),
        ("phase_progress", None),
        ("step_started", "S2"),
    ]

    # 2. refresh --status reports materials_changed and pbip_changed independently
    pbi.refresh(workspace)
    clean_st = pbi.refresh(workspace, status_only=True)
    assert clean_st["materials_changed"] is False
    assert clean_st["pbip_changed"] is False
    assert clean_st["needs_refresh"] is False

    cfg = pbi.config(workspace)
    proj_dir = Path(cfg["project"])
    tmdl_files = list(proj_dir.glob("*.SemanticModel/**/*.tmdl"))
    assert tmdl_files
    future = time.time() + 10
    os.utime(tmdl_files[0], (future, future))
    pbip_dirty = pbi.refresh(workspace, status_only=True)
    assert pbip_dirty["materials_changed"] is False
    assert pbip_dirty["pbip_changed"] is True
    assert pbip_dirty["needs_refresh"] is True

    # 3. Doc assertions for cross-client plan gate, --next-step, and second-task cache reuse
    repo_root = Path(pbi.__file__).resolve().parent
    stages_md = (repo_root / "references" / "stages.md").read_text("utf-8")
    capsule_md = (repo_root / "references" / "capsule.md").read_text("utf-8")
    assert "跨客户端通用" in stages_md
    assert "第二次及后续任务" in stages_md
    assert "--next-step" in stages_md
    assert "--next-step" in capsule_md


def test_complexity_persistence_tracks_and_auto_upgrade(workspace, monkeypatch):
    import pbi_progress_model as pm

    assert pm.get_effective_phase_order({}, complexity="light") == ["env", "check"]
    assert pm.get_effective_phase_order({}, complexity="targeted") == ["env", "model", "check"]
    assert pm.get_effective_phase_order({}, complexity="complex") == ["env", "plan", "model", "check"]

    created = pbi.new_item(workspace, "REQ-908", "定点度量调整", complexity="targeted")
    assert created["complexity"] == "targeted"
    folder = workspace / "work-items" / "REQ-908"
    assert json.loads((folder / "item.json").read_text(encoding="utf-8"))["complexity"] == "targeted"

    # Measure-only single-category plan keeps targeted complexity
    targeted_plan = _sample_plan(steps=[
        {"id": "S1", "kind": "measure", "action": "add", "name": "Sales[Net2]", "dax": "SUM(Sales[A])", "description": "净额2"}
    ])
    targeted_plan["item"] = "REQ-908"
    (folder / "plan.json").write_text(json.dumps(targeted_plan, ensure_ascii=False), encoding="utf-8")
    keep_res = pbi.apply_plan(workspace, "REQ-908", model_engine="manual", no_capsule=True)
    assert keep_res["ok"] is True
    assert keep_res["complexity"] == "targeted"
    assert not keep_res.get("complexity_upgraded")

    # Adding a non-measure object (relationship) auto-upgrades item & emits task_complexity_changed
    spool = workspace / "spool_908.jsonl"
    spool.write_text("", encoding="utf-8")
    (folder / "capsule-session.json").write_text(json.dumps({"spool": str(spool)}), encoding="utf-8")
    (folder / "capsule-live.jsonl").write_text("", encoding="utf-8")
    emitted = []
    monkeypatch.setattr(pbi, "_append_capsule_events", lambda ws, it, evs: (emitted.extend(evs), {"ok": True})[1])

    mixed_plan = _sample_plan(steps=[
        {"id": "S1", "kind": "relationship", "action": "add", "target": "Dim[ID] -> Fact[ID]", "dax": "", "description": "新增关系"}
    ])
    mixed_plan["item"] = "REQ-908"
    (folder / "plan.json").write_text(json.dumps(mixed_plan, ensure_ascii=False), encoding="utf-8")
    up_res = pbi.apply_plan(workspace, "REQ-908", model_engine="manual", no_capsule=True)
    assert up_res["ok"] is True
    assert up_res["complexity"] == "complex"
    assert up_res["complexity_upgraded"] is True
    assert json.loads((folder / "item.json").read_text(encoding="utf-8"))["complexity"] == "complex"
    upgrade_evs = [e for e in emitted if e.get("event") == "task_complexity_changed"]
    assert len(upgrade_evs) == 1
    assert upgrade_evs[0]["complexity"] == "complex"
