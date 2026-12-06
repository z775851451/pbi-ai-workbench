"""Unit tests for the UI-free progress capsule model."""
import json
from pathlib import Path

import pbi_progress_model as pm


def event(kind, **fields):
    payload = {"event": kind}
    payload.update(fields)
    return payload


def test_elapsed_is_frozen_at_task_finish():
    model = pm.CapsuleModel()
    model.apply(event("task_started", time="2026-12-06T03:00:00+00:00"))
    model.apply(event("task_finished", ok=True,
                      time="2026-12-06T03:00:37+00:00"))
    assert model.elapsed() == "0:37"
    assert model.elapsed_text() == "耗时 0:37"


def test_manual_phase_is_not_a_green_pass():
    model = pm.CapsuleModel()
    model.apply(event("task_started", time="2026-12-06T03:00:00+00:00"))
    for phase in ("init", "refresh", "mcp", "check"):
        model.apply(event("phase_started", phase=phase, round=1, detail={}))
        model.apply(event("phase_done", phase=phase, round=1,
                          elapsed_seconds=1.0, detail={}))
    model.apply(event("phase_started", phase="visual", round=1, detail={}))
    model.apply(event("phase_manual", phase="visual", round=1,
                      reason="visual_verified=false", elapsed_seconds=1.0,
                      detail={"visual_verified": False}))
    model.apply(event("task_finished", ok=True,
                      time="2026-12-06T03:00:10+00:00"))
    assert model.done_count() == 5  # manual steps count as traversed for the bar
    assert "4/5 阶段" in model.status_line()
    assert "1 项待人工确认" in model.status_line()
    visual = [row for row in model.rows() if row["id"] == "phase:visual"][0]
    assert visual["icon"] == "◌"
    assert visual["tone"] == "manual"


def test_retry_history_survives_phase_overwrite():
    model = pm.CapsuleModel()
    model.apply(event("task_started", time="2026-12-06T03:00:00+00:00"))
    model.apply(event("phase_started", phase="check", round=1, detail={}))
    model.apply(event("phase_failed", phase="check", round=1,
                      reason="reconcile fail", elapsed_seconds=2.0, detail={}))
    model.apply(event("round_started", round=2))
    model.apply(event("phase_started", phase="check", round=2, detail={}))
    model.apply(event("phase_done", phase="check", round=2,
                      elapsed_seconds=1.0, detail={}))
    model.apply(event("task_finished", ok=True,
                      time="2026-12-06T03:00:10+00:00"))
    assert "曾失败" in model.status_line()
    assert "第1轮" in model.status_line()
    rows = model.rows()
    rounds = [row for row in rows if row["label"] == "轮次记录"][0]
    assert rounds["value"] == "2 轮"
    labels = [row["label"] for row in rows
              if row["id"].startswith("phase:check/rounds/round")]
    assert labels == ["第 1 轮", "第 2 轮"]


def test_generic_command_uses_its_own_phase_count():
    model = pm.CapsuleModel()
    model.apply(event("task_started", task="refresh", time="2026-12-06T03:00:00+00:00"))
    model.apply(event("phase_started", phase="refresh", round=1, detail={}))
    model.apply(event("phase_done", phase="refresh", round=1,
                      elapsed_seconds=1.0, detail={}))
    model.apply(event("task_finished", ok=True,
                      time="2026-12-06T03:00:02+00:00"))
    assert model.total_phases() == 1
    assert model.progress() == 1.0
    assert "1/1 阶段" in model.status_line()


def test_check_detail_shows_scope_per_metric_and_artifact_links():
    nodes = pm.check_children({
        "keys": ["月份", "区域"],
        "unique_keys_count": 12,
        "counts": {"within_tolerance": 12, "over_tolerance": 0},
        "scope": "2026Q1 全渠道含税口径",
        "tolerance": "0.01",
        "rel_tolerance": "0.001",
        "per_metric": {"GMV": {"within_tolerance": 12, "over_tolerance": 0},
                       "UV": {"within_tolerance": 12, "over_tolerance": 0}},
        "totals_review_required": True,
        "warnings": ["请复核 ignored_totals"],
        "rows": [{"key": "2026-01 / 北京", "metric": "GMV", "gap": "0",
                  "baseline": "1", "actual": "1", "ok": True}],
        "run_path": "/tmp/run.json",
        "comparison_path": "/tmp/comparison.json",
    })
    labels = {node["label"] for node in nodes}
    assert "键列" in labels
    assert "主键行数" in labels
    assert "分指标判定" in labels
    assert "汇总行已剔除 · 需复核" in labels
    assert "打开 run.json" in labels
    assert "打开 comparison.json" in labels
    assert all("比对键" not in label for label in labels)


def test_replay_events_and_remote_toggle():
    model = pm.CapsuleModel()
    events = [
        event("task_started", time="2026-12-06T03:00:00+00:00"),
        event("phase_started", phase="check", round=1, detail={}),
        event("toggle_phase", phase="check"),
        event("task_finished", ok=False, time="2026-12-06T03:00:05+00:00"),
    ]
    for item in events:
        model.apply(item)
    assert "check" not in model.expanded  # auto-expanded on start, toggle collapsed it
    model.apply(event("toggle_phase", phase="check"))
    assert "check" in model.expanded
    assert model.finished and not model.ok
    assert model.elapsed() == "0:05"


def test_control_channel_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "CONTROL_DIR", tmp_path)
    control_id = pm.control_id_for("refresh", "/tmp/ws", "REC-001", 4242)
    control = pm.prepare_control(control_id, {"command": "refresh"})
    with open(control, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(event("toggle_phase", phase="refresh")) + "\n")
    found = pm.iter_controls()
    assert len(found) == 1
    assert found[0]["item"] is None
    assert pm.control_paths(control_id)[0] == control
    pm.cleanup_control(control_id)
    assert pm.iter_controls() == []


def test_work_item_title_and_plan_tree():
    model = pm.CapsuleModel()
    model.apply(event("task_started", item="REC-001",
                      title="新增 10 个度量值", workspace="/tmp/ws"))
    model.apply(event("phase_started", phase="mcp", round=1, detail={}))
    model.apply(event("goal_planned", goal={"plan_ver": 1}))
    model.apply(event("work_item_planned", work_item={
        "id": "WI-01", "phase": "mcp", "title": "建立 Base 基础度量"}))
    model.apply(event("category_planned", category={
        "id": "C01", "work_item_id": "WI-01", "name": "时间智能"}))
    model.apply(event("step_planned", step={
        "id": "M001", "name": "Sales[GMV QTD]", "action": "新增",
        "work_item_id": "WI-01", "category_id": "C01"}))
    model.apply(event("step_planned", step={
        "id": "M002", "name": "Sales[GMV MTD]", "action": "新增",
        "work_item_id": "WI-01", "category_id": "C01"}))
    model.apply(event("step_done", step_id="M001"))
    model.apply(event("step_started", step_id="M002"))
    assert model.task_title() == "REC-001 · 新增 10 个度量值"
    assert "计划已确认" in model.task_subtitle()
    assert "mcp" in model.expanded  # first planned work item's phase auto-expands
    assert "phase:mcp/wi:WI-01" not in model.expanded  # work item stays collapsed
    labels = [row["label"] for row in model.rows()]
    assert "WI-01 建立 Base 基础度量" in labels
    model.toggle_node("phase:mcp/wi:WI-01")
    labels = [row["label"] for row in model.rows()]
    assert "时间智能" in labels
    model.toggle_node("phase:mcp/wi:WI-01/cat:C01")
    labels = [row["label"] for row in model.rows()]
    assert "✓ Sales[GMV QTD]" in labels
    assert "✓ Sales[GMV QTD]" in labels
    assert "◐ Sales[GMV MTD]" in labels
    assert "Sales[GMV MTD]" in model.current_step_text()
    assert "时间智能" in model.current_step_text()


def test_progress_bus_persists_lifecycle_events(tmp_path):
    import pbi_workbench as pbi

    bus = pbi.ProgressBus()
    bus.set_event_sink([])
    target = tmp_path / "task-events.json"
    bus.set_events_path(target)
    bus.task_started("pbi-task", tmp_path, "REC-001", title="新增 10 个度量值")
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["events"][0]["title"] == "新增 10 个度量值"
    bus.set_events_path(None)


def test_run_task_reuses_existing_workspace(tmp_path):
    import pbi_workbench as pbi

    import shutil

    project = tmp_path / "project"
    materials = tmp_path / "materials"
    workspace = tmp_path / "workspace"
    for folder in (project, materials):
        folder.mkdir()
    fixture = Path("/Users/yuanbo/dev/pbi-ai-workbench/tests/fixtures/mini_pbip")
    shutil.copytree(fixture / "Mini.Report", project / "Mini.Report")
    shutil.copytree(fixture / "Mini.SemanticModel", project / "Mini.SemanticModel")
    (project / "Mini.pbip").write_text(json.dumps({
        "artifacts": [{"report": {"path": "Mini.Report"}}]}), encoding="utf-8")
    pbi.init(project, materials, workspace, "Mini.pbip")

    (tmp_path / "baseline.csv").write_text(
        "月份,GMV\n2026-01,100\n", encoding="utf-8")
    (tmp_path / "actual.csv").write_text(
        "月份,GMV\n2026-01,100\n", encoding="utf-8")
    result = pbi.run_task(
        project, materials, workspace, "REC-001", "新增度量值",
        tmp_path / "actual.csv", tmp_path / "baseline.csv",
        ["月份"], ["GMV"], "0", "测试口径",
        mcp_changes={"1": [{"action": "add", "target": "[GMV QTD]"}]},
    )
    assert result["ok"] is True, result
    events = json.loads(
        (workspace / "work-items" / "REC-001" / "task-events.json").read_text(
            encoding="utf-8"))["events"]
    init_event = next(e for e in events
                      if e["event"] == "phase_started" and e["phase"] == "init")
    assert init_event["detail"]["mode"] == "reuse_existing"
    assert any(e["event"] == "step_done" for e in events)


def test_plan_tree_structure_has_no_cycles():
    model = pm.CapsuleModel()
    model.apply(event("task_started", item="REC-001", workspace="/tmp/ws"))
    model.apply(event("work_item_planned", work_item={
        "id": "WI-02", "phase": "mcp", "title": "新增度量",
        "categories": [
            {"id": "C01", "root": "Sales", "name": "Sales Base",
             "steps": [{"id": "M001", "name": "Sales[Total GMV]", "action": "新增"}]},
            {"id": "C02", "root": "Sales", "name": "Sales Cumulative",
             "steps": [{"id": "M003", "name": "Sales[GMV QTD]", "action": "新增"}]},
        ]}, phase="mcp", round=1))
    model.apply(event("phase_started", phase="mcp", round=1, detail={}))

    nodes = model._plan_nodes_for("mcp")
    assert [n["id"] for n in nodes] == ["wi:WI-02"]  # only the work item on top
    assert [c["id"] for c in nodes[0]["children"]] == ["root:Sales"]
    sales = nodes[0]["children"][0]
    assert [c["id"] for c in sales["children"]] == ["cat:C01", "cat:C02"]
    for category in sales["children"]:
        assert all("wi:" not in c["id"] for c in category["children"])

    seen, stack = set(), [nodes[0]]
    while stack:  # walk the whole tree; a cycle would repeat ids forever
        node = stack.pop()
        assert node["id"] not in seen, "cycle detected at " + node["id"]
        seen.add(node["id"])
        stack.extend(node.get("children") or [])
    assert seen == {"wi:WI-02", "root:Sales", "cat:C01", "cat:C02",
                    "step:M001", "step:M003"}


def test_mcp_change_maps_to_planned_measure():
    import pbi_workbench as pbi

    plan = {"work_items": [{
        "categories": [{"steps": [
            {"id": "M001", "name": "Sales[GMV QTD]"},
        ]}],
    }]}
    assert pbi._resolve_plan_step_id(
        plan, {"target": "[GMV QTD]"}, 0) == "M001"
    assert pbi._resolve_plan_step_id(
        plan, {"target": "[GMV]"}, 0) == "M001"
    assert pbi._resolve_plan_step_id(
        {}, {"target": "[Other]"}, 2) == "[Other]"
