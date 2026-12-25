"""Unit tests for the UI-free progress capsule model."""
import json
from pathlib import Path

import pytest

import pbi_progress_model as pm


def event(kind, **fields):
    payload = {"event": kind}
    payload.update(fields)
    return payload


def test_shared_phase_names_and_kind_labels():
    assert pm.CORE_PHASE_ORDER == ["env", "plan", "model", "check"]
    assert pm.PHASE_ORDER == pm.CORE_PHASE_ORDER
    assert pm.PHASE_ORDER is not pm.CORE_PHASE_ORDER
    assert pm.OPTIONAL_PHASE_ORDER == {
        "spec": ("after", "env"),
        "refresh": ("after", "env"),
        "plan": ("after", "env"),
        "report": ("after", "model"),
        "visual": ("after", "check"),
        "output": ("after", "visual"),
    }
    assert pm.PHASE_TITLES == {
        "env": "env",
        "spec": "spec",
        "refresh": "refresh",
        "plan": "plan",
        "model": "model",
        "report": "report",
        "check": "check",
        "visual": "visual",
        "output": "output",
    }
    assert pm.PHASE_ALIASES == {
        "init": "env", "mcp": "model", "bpa": "model"}
    assert pm.normalize_phase("init") == "env"
    assert pm.normalize_phase("mcp") == "model"
    assert pm.normalize_phase("bpa") == "model"
    assert pm.normalize_phase("model") == "model"
    assert pm.normalize_phase("custom") == "custom"
    assert pm.normalize_phase(None) is None
    assert pm.KIND_LABELS == {
        "measure": "measure", "column": "column", "calculation_group": "calculation_group",
        "relationship": "relationship", "table": "table", "partition": "partition",
        "role": "role", "parameter": "parameter", "hierarchy": "hierarchy",
        "page": "page", "visual": "visual", "filter": "filter",
        "bookmark": "bookmark",
    }
    assert pm.mcp_children is pm.model_children


@pytest.mark.parametrize("field", ["state", "status"])
@pytest.mark.parametrize("active_phase", ["mcp", "model"])
@pytest.mark.parametrize("reverse", [False, True])
def test_normalize_phases_prefers_progress_to_pending(field, active_phase, reverse):
    active = {field: "done", "id": active_phase, "name": "旧标题",
              "elapsed": 2, "detail": {"changes": [{"target": "[GMV]"}]}}
    pending_phase = "model" if active_phase == "mcp" else "mcp"
    entries = [(active_phase, active), (pending_phase, {field: "pending"})]
    raw = dict(reversed(entries) if reverse else entries)
    saved = json.dumps(raw, ensure_ascii=False)
    normalized = pm.normalize_phases(raw)
    assert list(normalized) == ["model"]
    assert normalized["model"][field] == "done"
    assert normalized["model"]["id"] == "model"
    assert normalized["model"]["name"] == pm.PHASE_TITLES["model"]
    assert normalized["model"]["elapsed"] == 2
    assert normalized["model"]["detail"]["changes"] == [{"target": "[GMV]"}]
    assert json.dumps(raw, ensure_ascii=False) == saved


@pytest.mark.parametrize("field", ["state", "status"])
def test_normalize_phases_uses_latest_meaningful_entry(field):
    for phases in ({"mcp": {field: "running"}, "model": {field: "done"}},
                   {"model": {field: "running"}, "mcp": {field: "done"}}):
        assert pm.normalize_phases(phases)["model"][field] == "done"
    normalized = pm.normalize_phases({
        "mcp": {field: "done", "updated_at": "2026-12-08T02:00:00Z",
                "detail": {"note": "new", "changes": [1]}},
        "model": {field: "running", "updated_at": "2026-12-08T01:00:00Z",
                  "detail": {"note": "old", "round": 1}},
    })
    assert normalized["model"][field] == "done"
    assert normalized["model"]["detail"] == {
        "note": "new", "changes": [1], "round": 1}
    assert pm.normalize_phases(normalized) == normalized


def test_normalize_phases_handles_mixed_representations_and_entry_lists():
    for raw in ({"mcp": {"state": "fail"}, "model": {"status": "pending"}},
                {"model": {"status": "failed"}, "mcp": {"state": "pending"}}):
        normalized = pm.normalize_phases(raw)
        assert normalized["model"]["state"] == "fail"
        assert normalized["model"]["status"] == "failed"
    normalized = pm.normalize_phases([
        {"id": "model", "status": "pending"},
        {"id": "mcp", "status": "done"},
        {"id": "custom", "state": "manual"},
    ])
    assert list(normalized) == ["model", "custom"]
    assert normalized["model"]["id"] == "model"
    assert normalized["model"]["status"] == "done"
    assert pm.normalize_phases(None) == {}


def test_effective_phase_order_only_inserts_present_optional_phases():
    core = ["env", "plan", "model", "check"]
    assert pm.get_effective_phase_order({}) == core
    assert pm.get_effective_phase_order(["mcp", "model"]) == core
    assert pm.get_effective_phase_order({"report", "spec", "mcp"}) == [
        "env", "spec", "plan", "model", "report", "check"]
    assert pm.get_effective_phase_order({"refresh", "spec", "report"}) == [
        "env", "refresh", "spec", "plan", "model", "report", "check"]
    assert pm.get_effective_phase_order({"report": {"state": "pending"}}) == [
        "env", "plan", "model", "report", "check"]
    assert pm.get_effective_phase_order({"visual"}) == core + ["visual"]
    assert pm.get_effective_phase_order(["custom-b", "custom-a", "custom-b"]) == (
        core + ["custom-b", "custom-a"])


def test_legacy_phase_replay_uses_one_canonical_phase_and_history():
    model = pm.CapsuleModel()
    for item in [
        event("task_started"),
        event("phase_planned", phase="model"),
        event("phase_started", phase="mcp", round=1),
        event("phase_failed", phase="mcp", round=1, reason="retry"),
        event("phase_planned", phase="model"),
        event("phase_started", phase="model", round=2),
        event("phase_done", phase="mcp", round=2, elapsed_seconds=2),
    ]:
        model.apply(item)
    assert model.phase_order == ["model"]
    assert list(model.phases) == ["model"]
    assert model.phases["model"]["state"] == "done"
    assert set(model.history) == {("model", 1), ("model", 2)}
    assert model.total_phases() == model.done_count() == 1
    assert model.progress() == 1
    assert [row["id"] for row in model.rows() if row["level"] == 0] == ["phase:model"]
    assert "mcp" not in model.expanded
    model.apply(event("toggle_phase", phase="mcp"))
    assert "model" not in model.expanded
    model.apply(event("toggle_node", node="phase:mcp"))
    assert "model" in model.expanded
    model.apply(event("toggle_node", node="phase:mcp/rounds"))
    assert "phase:model/rounds" not in model.expanded
    model.toggle_node("phase:model/rounds")
    assert "phase:model/rounds" in model.expanded


def test_nested_plans_normalize_without_mutating_replay_payload():
    model = pm.CapsuleModel()
    payload = event("work_item_planned", phase="mcp", work_item={
        "id": "WI-1", "phase": "mcp", "categories": [{
            "id": "C1", "root": "Sales", "phase": "mcp", "steps": [
                {"id": "M1", "phase": "mcp", "name": "GMV"}]}],
        "steps": [{"id": "M2", "phase": "mcp"}],
    })
    saved = json.dumps(payload)
    model.apply(event("goal_planned", goal={"work_items": [payload["work_item"]]}))
    model.apply(payload)
    assert model.plan["work_items"][0]["phase"] == "model"
    assert model.work_items[0]["phase"] == "model"
    assert model.work_items[0]["categories"][0]["phase"] == "model"
    assert model.categories[("WI-1", "C1")]["phase"] == "model"
    assert all(step["phase"] == "model" for step in model.steps.values())
    assert "phase:model/wi:WI-1/root:Sales" in model.expanded
    model.toggle_node("phase:mcp/wi:WI-1")
    model.toggle_node("phase:mcp/wi:WI-1/root:Sales/cat:C1")
    ids = {row["id"] for row in model.rows()}
    assert "phase:model/wi:WI-1/root:Sales/cat:C1/step:M1" in ids
    assert all("phase:mcp" not in row_id for row_id in ids)
    assert json.dumps(payload) == saved


def test_plan_snapshot_replaces_stale_steps_and_preserves_matching_status():
    model = pm.CapsuleModel()
    model.apply(event("goal_planned", goal={"work_items": [{
        "id": "WI-1", "phase": "plan", "steps": [
            {"id": "S1", "phase": "plan", "dax": "1"},
            {"id": "S2", "phase": "plan", "dax": "2"},
        ],
    }]}))
    model.apply(event("step_done", step_id="S1"))
    model.apply(event("goal_planned", goal={"work_items": [{
        "id": "WI-1", "phase": "plan", "steps": [
            {"id": "S1", "phase": "plan", "dax": "1 + 1"},
            {"id": "S3", "phase": "model", "amended": True},
        ],
    }]}))

    assert set(model.steps) == {"S1", "S3"}
    assert model.steps["S1"]["dax"] == "1 + 1"
    assert model.step_states["S1"] == "done"
    assert model.steps["S3"]["amended"] is True


def test_optional_phases_sort_dynamically_and_absent_phases_stay_hidden():
    model = pm.CapsuleModel()
    for phase in reversed(pm.CORE_PHASE_ORDER):
        model.apply(event("phase_planned", phase=phase))
    assert model.phase_order == pm.CORE_PHASE_ORDER
    assert len(model.rows()) == 4
    model.apply(event("work_item_planned", work_item={
        "id": "REPORT-1", "phase": "report", "steps": [{"id": "V1"}]}))
    model.apply(event("phase_planned", phase="spec"))
    model.apply(event("phase_planned", phase="custom"))
    expected = [
        "env", "spec", "plan", "model", "report", "check",
        "custom",
    ]
    assert model.phase_order == expected
    assert model.total_phases() == 7
    assert [row["id"] for row in model.rows() if row["level"] == 0] == [
        "phase:" + phase for phase in expected]
    assert model.phases["report"]["state"] == "pending"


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
    assert "model" in model.expanded  # legacy work item auto-expands canonically
    assert "mcp" not in model.expanded
    assert "phase:model/wi:WI-01" not in model.expanded  # work item stays collapsed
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
    fixture = Path(__file__).resolve().parent / "fixtures" / "mini_pbip"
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
    env_event = next(e for e in events
                     if e["event"] == "phase_started" and e["phase"] == "env")
    assert env_event["detail"]["mode"] == "reuse_existing"
    env_done = next(e for e in events
                    if e["event"] == "phase_done" and e["phase"] == "env")
    assert env_done["detail"]["summary_lines"]
    assert env_done["detail"]["docs"] == []
    assert any("Desktop 状态:" in line
               for line in env_done["detail"]["summary_lines"])
    assert any(line.startswith("Git 状态:")
               for line in env_done["detail"]["summary_lines"])
    assert any(line.startswith("断链基线:")
               for line in env_done["detail"]["summary_lines"])
    assert any(line.startswith("改前快照:")
               for line in env_done["detail"]["summary_lines"])
    refresh_done = next(e for e in events
                        if e["event"] == "phase_done" and e["phase"] == "refresh")
    refresh_lines = refresh_done["detail"]["summary_lines"]
    assert any(line.startswith("材料索引:") for line in refresh_lines)
    assert any(line.startswith("静态断链:") for line in refresh_lines)
    assert any(line.startswith("口径拍板:") for line in refresh_lines)
    assert any(line.startswith("契约校验:") for line in refresh_lines)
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
