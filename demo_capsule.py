
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).parent
DEMO_DIR = BASE_DIR / "demo_cases"
CAPSULE_SCRIPT = BASE_DIR / "pbi_capsule_qt.py"
WORKBENCH_CLI = BASE_DIR / "pbi_workbench.py"
HUB_STATE_FILE = Path(os.environ.get("PBI_WORKBENCH_STATE_DIR") or (Path.home() / ".pbi-workbench")) / "hub-state.json"

def kill_existing_capsule():
    """清理后台已运行的胶囊进程（排除自身），确保每次运行都能重新弹出。"""
    if sys.platform == "win32":
        ps_cmd = (
            f"Get-CimInstance Win32_Process | Where-Object {{ "
            f"$_.Name -like 'python*' -and $_.ProcessId -ne {os.getpid()} -and "
            f"($_.CommandLine -like '*pbi_capsule_qt*' -or "
            f"($_.CommandLine -like '*capsule*' -and $_.CommandLine -notlike '*demo_capsule*')) "
            f"}} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=False)
        time.sleep(0.4)

def reset_demo_ui_state():
    """清除 hub-state.json 里上次演示留下的归档/隐藏记录，保证重复运行状态全新。"""
    if not HUB_STATE_FILE.is_file():
        return
    try:
        state = json.loads(HUB_STATE_FILE.read_text(encoding="utf-8-sig"))
        if not isinstance(state, dict):
            return
        prefix = f"{DEMO_DIR.name}::"
        if isinstance(state.get("archived"), dict):
            state["archived"] = {k: v for k, v in state["archived"].items() if not k.startswith(prefix)}
        if isinstance(state.get("hidden"), list):
            state["hidden"] = [k for k in state["hidden"] if not str(k).startswith(prefix)]
        HUB_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass

def write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

def generate_demo_folder() -> list[Path]:
    """每次运行清空并重新生成 demo_cases/ 下的全部演示任务。"""
    if DEMO_DIR.exists():
        shutil.rmtree(DEMO_DIR, ignore_errors=True)

    write_json(DEMO_DIR / "workspace.json", {"pbip": "SalesAnalytics.pbip", "project": str(DEMO_DIR)})

    now = datetime.now().astimezone()
    t = lambda mins: (now - timedelta(minutes=mins)).isoformat()

    cases = [
        # 1. 环境检查失败（黄色水体 + 报错详情）
        (
            "REQ-DEMO-01",
            "修复日期表关系异常（环境报错示例）",
            {"status": "in_progress", "visual_verified": False},
            None,
            {
                "events": [
                    {"event": "task_started", "item": "REQ-DEMO-01", "title": "修复日期表关系异常（环境报错示例）", "task_mode": "repair", "complexity": "light", "time": t(6)},
                    {"event": "phase_started", "phase": "env", "time": t(6)},
                    {
                        "event": "phase_failed", "phase": "env", "time": t(5),
                        "reason": "TMDL 写入受阻：SalesAnalytics.pbip 正被 Power BI Desktop 占用",
                        "detail": {"docs": ["日期表规范.md"]},
                    },
                    {"event": "task_finished", "ok": False, "reason": "环境检查未通过：文件被占用", "time": t(5)},
                ]
            },
        ),
        # 2. 方案待确认（黄色水体 + Plan 步骤预览 + 待确认提示条）
        (
            "REQ-DEMO-02",
            "华南区库存周转率口径调整（方案待确认）",
            {"status": "draft", "visual_verified": False},
            {"pending": [{"id": "d1", "question": "确认期末库存均值是否剔除在途仓"}]},
            {
                "events": [
                    {"event": "task_started", "item": "REQ-DEMO-02", "title": "华南区库存周转率口径调整（方案待确认）", "task_mode": "real", "time": t(5)},
                    {"event": "phase_done", "phase": "env", "elapsed_seconds": 1.1, "detail": {"docs": ["库存字典_v2.xlsx", "华南口径.md"]}, "time": t(5)},
                    {"event": "phase_done", "phase": "refresh", "elapsed_seconds": 1.6, "detail": {"summary_lines": ["扫描素材 6 份 · 断链 0 处"]}, "time": t(4)},
                    {
                        "event": "phase_planned",
                        "phase": "plan",
                        "detail": {
                            "awaiting_confirmation": True,
                            "pending_decisions_count": 1,
                            "summary_lines": ["待确认口径 1 项 · 变更 1 项"],
                        },
                        "time": t(4),
                    },
                    {
                        "event": "goal_planned", "time": t(4),
                        "goal": {
                            "work_items": [{
                                "id": "WI-PLAN", "phase": "plan",
                                "categories": [{
                                    "id": "cat_inv", "name": "库存周转指标", "phase": "plan", "execution_phase": "model",
                                    "steps": [{
                                        "id": "inv_1", "action": "modify", "kind": "measure", "target": "库存周转率",
                                        "phase": "plan", "execution_phase": "model",
                                        "description": "按华南区剔除在途仓口径重算，等待确认",
                                        "old_dax": "库存周转率 = DIVIDE([销售成本], [期末库存])",
                                        "dax": "库存周转率 = DIVIDE([销售成本], [华南区期末库存均值])",
                                    }],
                                }],
                            }]
                        },
                    },
                    {"event": "focus_updated", "focus": "待确认在途仓剔除口径", "time": t(3)},
                ]
            },
        ),
        # 3. 模型施工中（蓝色水体 + 极简清单 + 增删改 / 关系 / 临时增补 / Diff / BPA）
        (
            "REQ-DEMO-03",
            "新增渠道毛利分析度量值组（模型施工中）",
            {"status": "in_progress", "visual_verified": False},
            None,
            {
                "events": [
                    {"event": "task_started", "item": "REQ-DEMO-03", "title": "新增渠道毛利分析度量值组（模型施工中）", "task_mode": "real", "time": t(4)},
                    {
                        "event": "phase_done", "phase": "env", "elapsed_seconds": 1.4, "time": t(4),
                        "detail": {"summary_lines": ["已连接 SalesAnalytics.pbip", "真实执行模式"], "docs": ["销售毛利指标字典_v2.xlsx", "渠道口径说明.md"]},
                    },
                    {"event": "phase_done", "phase": "refresh", "elapsed_seconds": 2.0, "detail": {"summary_lines": ["扫描素材 12 份 · 复用缓存 9 份 · 断链 0 处"]}, "time": t(3)},
                    {"event": "phase_done", "phase": "plan", "elapsed_seconds": 2.5, "detail": {"awaiting_confirmation": False, "summary_lines": ["共规划 2 个门类 · 5 项变更 · 已确认"]}, "time": t(3)},
                    {
                        "event": "goal_planned", "time": t(3),
                        "goal": {
                            "work_items": [{
                                "id": "WI-MOD", "phase": "plan",
                                "categories": [
                                    {
                                        "id": "cat_gp", "name": "毛利核心指标", "phase": "plan", "execution_phase": "model",
                                        "steps": [
                                            {"id": "m1", "action": "add", "kind": "measure", "target": "毛利额", "phase": "plan", "execution_phase": "model", "description": "基础毛利额", "dax": "毛利额 = [净销售额] - [销售成本]"},
                                            {
                                                "id": "m2", "action": "modify", "kind": "measure", "target": "毛利率 YoY",
                                                "phase": "plan", "execution_phase": "model",
                                                "description": "点「放大审查」可看改前/改后对比",
                                                "old_dax": "毛利率 YoY = [毛利率] - CALCULATE([毛利率], SAMEPERIODLASTYEAR('日期表'[Date]))",
                                                "dax": "毛利率 YoY = VAR CurRate = [毛利率] VAR PrevRate = CALCULATE([毛利率], SAMEPERIODLASTYEAR('日期表'[Date])) RETURN IF(NOT ISBLANK(PrevRate), CurRate - PrevRate, BLANK())",
                                            },
                                            {"id": "m3", "action": "remove", "kind": "measure", "target": "旧版毛利估算(废弃)", "phase": "plan", "execution_phase": "model", "description": "清理历史冗余度量值"},
                                        ],
                                    },
                                    {
                                        "id": "cat_rel", "name": "模型关系与增补", "phase": "plan", "execution_phase": "model",
                                        "steps": [
                                            {"id": "m4", "action": "add", "kind": "relationship", "target": "渠道表[ChannelID] -> 事实表[ChannelID]", "phase": "plan", "execution_phase": "model", "description": "执行中发现缺少关联，临时增补关系", "amended": True},
                                            {"id": "m5", "action": "add", "kind": "measure", "target": "渠道毛利贡献率", "phase": "plan", "execution_phase": "model", "description": "占全渠道总毛利比例", "dax": "渠道毛利贡献率 = DIVIDE([毛利额], CALCULATE([毛利额], ALL('渠道表')))"},
                                        ],
                                    },
                                ],
                            }]
                        },
                    },
                    {"event": "phase_started", "phase": "model", "time": t(2)},
                    {"event": "step_done", "step_id": "m1", "time": t(2)},
                    {"event": "step_done", "step_id": "m2", "time": t(2)},
                    {"event": "step_done", "step_id": "m3", "time": t(1)},
                    {"event": "step_done", "step_id": "m4", "time": t(1)},
                    {"event": "step_started", "step_id": "m5", "time": t(1)},
                    {"event": "phase_progress", "phase": "model", "message": "正在写入：渠道毛利贡献率…", "detail": {"bpa_violations": 2}, "time": t(1)},
                ]
            },
        ),
        # 4. 对数核验暂停（黄色水体 + 定点流 3 步轻轨 + 暂停提示）
        (
            "REQ-DEMO-04",
            "月度动销率汇总核对（对数暂停示例）",
            {"status": "in_progress", "visual_verified": False},
            None,
            {
                "events": [
                    {"event": "task_started", "item": "REQ-DEMO-04", "title": "月度动销率汇总核对（对数暂停示例）", "task_mode": "real", "complexity": "targeted", "time": t(8)},
                    {"event": "phase_done", "phase": "env", "elapsed_seconds": 1.0, "time": t(8)},
                    {"event": "phase_done", "phase": "model", "elapsed_seconds": 6.8, "detail": {"summary_lines": ["修改 2 项 · TMDL 通过"]}, "time": t(5)},
                    {"event": "phase_started", "phase": "check", "time": t(4)},
                    {"event": "task_paused", "reason": "汇总行存在 2 处超差，已暂停等待复核", "time": t(3)},
                ]
            },
        ),
        # 5. 视觉渲染待签收（黄色水体 + 5条鱼 + 可点击签收按钮）
        (
            "REQ-DEMO-05",
            "管理驾驶舱 KPI 卡片视觉核对（待签收）",
            {"status": "in_progress", "visual_verified": False},
            None,
            {
                "events": [
                    {"event": "task_started", "item": "REQ-DEMO-05", "title": "管理驾驶舱 KPI 卡片视觉核对（待签收）", "task_mode": "real", "time": t(7)},
                    {"event": "phase_done", "phase": "env", "elapsed_seconds": 0.9, "time": t(7)},
                    {"event": "phase_done", "phase": "refresh", "elapsed_seconds": 1.3, "time": t(6)},
                    {"event": "phase_done", "phase": "plan", "elapsed_seconds": 1.8, "time": t(5)},
                    {"event": "phase_done", "phase": "model", "elapsed_seconds": 5.4, "detail": {"summary_lines": ["新增 2 项 · TMDL 校验通过"]}, "time": t(4)},
                    {"event": "phase_done", "phase": "check", "elapsed_seconds": 3.1, "detail": {"summary_lines": ["主键 1,240 行 · 净差额 0.00"]}, "time": t(2)},
                    {"event": "phase_manual", "phase": "visual", "reason": "请在 Power BI Desktop 中核对看板配色后签收", "time": t(1)},
                ]
            },
        ),
        # 6. 全部完成（蓝色满水位 + 5条鱼 + 极简 3/3 步自定义清单战报 + output 产出列表）
        (
            "REQ-DEMO-06",
            "全渠道净销售额口径统一（已完成）",
            {"status": "delivered", "visual_verified": True},
            None,
            {
                "events": [
                    {"event": "task_started", "item": "REQ-DEMO-06", "title": "全渠道净销售额口径统一（已完成）", "task_mode": "real", "time": t(10)},
                    {"event": "phase_done", "phase": "env", "elapsed_seconds": 0.8, "time": t(10)},
                    {"event": "phase_done", "phase": "refresh", "elapsed_seconds": 1.2, "time": t(9)},
                    {"event": "phase_done", "phase": "plan", "elapsed_seconds": 1.5, "time": t(8)},
                    {"event": "phase_done", "phase": "model", "elapsed_seconds": 4.6, "detail": {"summary_lines": ["修改 3 项 · BPA 0 建议"]}, "time": t(6)},
                    {"event": "phase_done", "phase": "check", "elapsed_seconds": 2.9, "detail": {"summary_lines": ["全部在容差范围内 · 净差额 0.00"]}, "time": t(4)},
                    {"event": "phase_done", "phase": "visual", "elapsed_seconds": 1.0, "detail": {"summary_lines": ["已签收交付"]}, "time": t(2)},
                    {
                        "event": "phase_done",
                        "phase": "output",
                        "elapsed_seconds": 0.2,
                        "detail": {
                            "summary_lines": ["自动归集 3 个产出文件（点击可直接打开）"],
                            "outputs": [
                                {
                                    "name": "deneb-sales-trend.md",
                                    "path": str((DEMO_DIR / "work-items" / "REQ-DEMO-06" / "deneb-sales-trend.md").resolve()),
                                    "ext": "MD",
                                    "source": "工作项产出",
                                    "purpose": "Deneb 销售趋势图字段绑定与切片器说明",
                                },
                                {
                                    "name": "apply-net-sales.csx",
                                    "path": str((DEMO_DIR / "work-items" / "REQ-DEMO-06" / "apply-net-sales.csx").resolve()),
                                    "ext": "CSX",
                                    "source": "工作项产出",
                                    "purpose": "Tabular Editor 批量更新净销售额与毛利度量脚本",
                                },
                                {
                                    "name": "reconcile-summary.csv",
                                    "path": str((DEMO_DIR / "work-items" / "REQ-DEMO-06" / "reconcile-summary.csv").resolve()),
                                    "ext": "CSV",
                                    "source": "工作项产出",
                                    "purpose": "全渠道对账明细结果（3 列 · 2 行）",
                                },
                            ],
                        },
                        "time": t(2),
                    },
                    {
                        "event": "checklist_updated",
                        "focus": "全部校验与签收已完成",
                        "steps": [
                            {"title": "对齐全渠道净销售额口径并确认方案", "status": "done"},
                            {"title": "批量更新 3 项核心度量并过 BPA 质检", "status": "done"},
                            {"title": "完成 DAX 对数校验与 Desktop 渲染签收", "status": "done"},
                        ],
                        "time": t(2),
                    },
                    {"event": "task_finished", "ok": True, "time": t(2)},
                ]
            },
        ),
    ]

    demo_out_dir = DEMO_DIR / "work-items" / "REQ-DEMO-06"
    demo_out_dir.mkdir(parents=True, exist_ok=True)
    (demo_out_dir / "deneb-sales-trend.md").write_text(
        "# Deneb 销售趋势图字段绑定与切片器说明\n\n- X 轴：`DimDate[Month]`\n- 度量：`Net Sales Value1 Show`\n",
        encoding="utf-8",
    )
    (demo_out_dir / "apply-net-sales.csx").write_text(
        "// Tabular Editor 批量更新净销售额与毛利度量脚本\n// 仅作演示产出文件打开测试\n",
        encoding="utf-8",
    )
    (demo_out_dir / "reconcile-summary.csv").write_text(
        "渠道,模型值,差额\n天猫,1284500.00,0.00\n抖音,864200.00,0.00\n",
        encoding="utf-8-sig",
    )

    event_files = []
    for item_id, title, spec, decisions, events_doc in cases:
        item_dir = DEMO_DIR / "work-items" / item_id
        write_json(item_dir / "item.json", {"title": title})
        write_json(item_dir / "spec.json", spec)
        if decisions:
            write_json(item_dir / "decisions.json", decisions)
        ev_file = item_dir / "task-events.json"
        write_json(ev_file, events_doc)
        event_files.append(ev_file)

    print(f"已在 {DEMO_DIR} 生成 {len(event_files)} 个演示任务。")
    return event_files

def launch_and_load(event_files: list[Path], *, collapsed: bool = True, show_all: bool = False):
    use_direct = CAPSULE_SCRIPT.is_file()
    base_cmd = (
        [sys.executable, "-X", "utf8", str(CAPSULE_SCRIPT)]
        if use_direct
        else [sys.executable, "-X", "utf8", str(WORKBENCH_CLI), "capsule"]
    )

    if show_all:
        to_load = event_files
    else:
        # 默认仅在首屏推送最核心的 2 个活跃任务（REQ-DEMO-02 方案待确认 + REQ-DEMO-03 模型施工中），
        # 其余 4 个场景自动进入“已归档”页签随时可展开查看或恢复。
        to_load = [event_files[1], event_files[2]]

    # 启动第一个任务拉起主窗口
    first_cmd = list(base_cmd)
    if use_direct and collapsed:
        first_cmd.append("--collapsed")
    first_cmd += ["--replay", str(to_load[0])]
    if use_direct:
        proc = subprocess.Popen(first_cmd)
        time.sleep(1.8)
    else:
        subprocess.run(first_cmd, check=False)
        proc = None
        time.sleep(1.0)

    # 依次把其余任务通过 IPC 推入同一个胶囊窗口
    for ev_file in to_load[1:]:
        subprocess.run(base_cmd + ["--replay", str(ev_file)], check=False)
        time.sleep(0.25)

    print(f"已加载 {len(to_load)} 个活跃演示任务（其余 {len(event_files) - len(to_load)} 个位于「已归档」页签）！")
    if proc is not None:
        proc.wait()

def main():
    parser = argparse.ArgumentParser(description="演示新版 PBI Workbench 胶囊（默认以折叠态极简清单启动）")
    parser.add_argument("--expanded", action="store_true", help="以展开态完整工作台面板启动")
    parser.add_argument("--all", action="store_true", help="首屏同时推送全部 6 个演示任务（默认仅推送 2 个核心活跃任务）")
    args = parser.parse_args()

    kill_existing_capsule()
    reset_demo_ui_state()
    event_files = generate_demo_folder()
    launch_and_load(event_files, collapsed=not args.expanded, show_all=args.all)

if __name__ == "__main__":
    main()
