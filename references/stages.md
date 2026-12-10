
# 完整开发流程（真实执行）与基线管理

轻量/定点通道只执行适用的安全检查、实现和定向验收，不因 Stage 编号补建完整工作项或全模型扫描；用户要求可见时仍遵守 capsule.md 的早开顺序。

## 修改前基线

仅用于真实任务，排在可见胶囊就绪确认和 Stage 0 之后。首次编辑报表前确保存在 `<workspace>/index/powerbi/inventory.baseline.json`；不存在则：


```powershell

python -X utf8 pbi_workbench.py refresh "<workspace>"
python -X utf8 -c "import shutil, pathlib; p = pathlib.Path(r'<workspace>/index/powerbi'); shutil.copy2(p/'inventory.json', p/'inventory.baseline.json')"

```


后续断链对比均以该基线为准；**不在任务中途用修改后的清单覆盖基线**。

## Stage 0：飞行前门禁

任何业务写入前先只读检查（可见任务先确认主胶囊就绪并记录准备阶段）：


```powershell

python -X utf8 pbi_workbench.py refresh "<workspace>" --status

```


检查 `git_status`、`desktop_status`、`needs_refresh`：

- Desktop 进程状态 ≠ 目标工程状态，也判断不了未保存状态。状态 `unknown`、有 `check_error`、或 Desktop 正在运行且本任务涉及写盘 → 先用 Desktop Bridge 核实目标 `.pbip` 及 `hasUnsavedChanges`；无法确认就暂停相关写入。
- PBIR/TMDL 磁盘写入（含 TE2 离线）且工程正在 Desktop 打开 → 提醒用户保存并关闭后再写。仅切页或只读检查不要求无必要的保存/重开。
- TE2 `--live` 或经批准的 MCP 实时会话改模型 → 无需关 Desktop；先确认目标和保存状态，提醒操作前保存、修改后存盘。
- `git_status.clean == false` → 说明现有未提交改动并确认是否备份；保留无关改动，不擅自提交、还原或覆盖。
- `needs_refresh == true` → 先完整 `refresh` 再继续。

## Stage 1：证据检索与计划驱动建档

可见任务已建工作项则直接复用。否则：


```powershell

python -X utf8 pbi_workbench.py new "<workspace>" <ITEM_ID> "<任务标题>"
python -X utf8 pbi_workbench.py context "<workspace>" <ITEM_ID> <关键词1> <关键词2> --compact

```


- 默认 `--compact`；证据不足才去掉重检全量。工作项 ID：`REQ-xxx` / `CHG-xxx` / `BUG-xxx` / `REC-xxx`。
- 阅读 `work-items/<ITEM_ID>/context.md`：`Limits & Material Warnings` 中解析失败的材料 → 告知用户并请求可读版本或人工补充；`Static PBIP matches` 的 `used_by_visuals` → 确认目标字段关联的页面、书签、RLS 角色和视觉对象。
- 编写**唯一计划文件** `plan.json`：`title`、`status`、`filters_and_scope`、`visuals`、`acceptance_checks`、`decisions.pending` / `decisions.confirmed`（每项为 JSON 对象）、`work_items[].categories[].steps[]`。每步有稳定 ID、操作和目标；新增/修改度量注明目标 Display Folder（`folder`）。独立 TE2 脚本与计划步骤一一对应；计划字段本身不能执行非度量对象。
- **`decisions.pending` 有未确认口径时，不得进入 Stage 2 编写 DAX。**
- 口径依赖字段值分布时可按需探查（不替代业务口径确认；模拟/修复中不得对业务模型执行）：

  
```powershell

  python -X utf8 pbi_workbench.py probe-values "<workspace>" "'Sales'[Region]" "'Sales'[Channel]" --server localhost:<端口>
  
```


- 生成并校验契约（不在建档时顺手写模型）：

  
```powershell

  python -X utf8 pbi_workbench.py apply-plan "<workspace>" <ITEM_ID> --model-engine manual
  
```


  从 `plan.json` 生成 `spec.json` 和 `decisions.json` 并校验；计划更新后同样用 `manual` 重新生成，不直接编辑生成契约。可见任务随后 `capsule --sync-plan`，不要等 `apply-plan --start-capsule` 才开窗。


2. **DAX 验证与对账**：用 `run-dax` 执行关键验证查询，显式传 Desktop 本地 AS 端口，确认目标正确、结果未截断/分页遗漏：

   
```powershell

   python -X utf8 pbi_workbench.py run-dax "<workspace>" 'EVALUATE ROW("Net Sales", [Net Sales])' --server localhost:<端口>
   
```


   dscmd 无法访问 → 停止报告；MCP 能访问也要用户明确同意才切换。

   需与基准 CSV 对比时，**对账的导出规范、`reconcile` 命令与全部参数、退出码含义、多指标汇报原则和 `--ignore-totals` 误删复核，一律按 `pbi-reconcile` 技能执行**，本文件不另存一套。workflow 特有的补充约束：

   - 实时胶囊任务运行时加 `--progress off`，避免在胶囊之外再弹进度窗口；对账结果会自动汇报到活跃胶囊，无需手工推送事件。
   - 失败时查看工作项 `run.json` 的 `top_differences` 与 `dimension_attribution`；真实授权仍有效且无工具异常时修复重验；失败来自工具本身 → 转修复模式，不继续试写业务模型。


## Stage 3：报表视觉编辑与跨层校验

1. Report Author CLI 定点修改 PBIR：只改目标属性，保留原字段绑定和其他格式。
2. 结构校验：`powerbi-report-author validate`
3. 完整流程任务刷新索引并对比基线（轻量/定点只做与影响面相称的校验）：

   
```powershell

   python -X utf8 pbi_workbench.py refresh "<workspace>" --item <ITEM_ID> --progress off
   python -X utf8 pbi_workbench.py diff-inventory "<workspace>" --item <ITEM_ID> --progress off
   
```


   自动汇报到活跃胶囊。`diff-inventory` 退出码 `0` 无新增断链；`1` 有新增断链（含报表、视觉、书签、RLS 角色），必须修复重跑。用户已停止或处于修复/模拟模式时，不为补齐阶段而执行业务检查。

## Stage 4：渲染核验与诚实交付

1. 报表/视觉修改须提示用户在 Desktop 重载 `.pbip`，检查遮挡、空值和交互联动。无法访问 Desktop → 视觉渲染明确标"未验证"。修复/模拟不重载业务报表验收。
2. 真实步骤和适用验收通过后，更新 `plan.json` 状态和 `visual_verified`，再**仅用 manual 引擎**生成校验最终契约（避免重放模型变更，不用 `auto`/`te2` 收尾）：

   
```powershell

   python -X utf8 pbi_workbench.py apply-plan "<workspace>" <ITEM_ID> --model-engine manual
   
```


   实际完成视觉核验才设 `visual_verified: true`；纯模型/对账任务可标已交付，但不得声称完成视觉核验；模拟收尾不把业务计划改成真实已交付。
3. 核验完成且真实任务通过 → 结束胶囊并将验收通过的清单更新为下一任务基线：

   
```powershell

   python -X utf8 pbi_workbench.py task finish --workspace "<workspace>" --item <ITEM_ID>
   python -X utf8 -c "import shutil, pathlib; p = pathlib.Path(r'<workspace>/index/powerbi'); shutil.copy2(p/'inventory.json', p/'inventory.baseline.json')"
   
```


4. 视觉未验证 → 保持 `visual_verified: false`，记录人工核验状态后结束：

   
```powershell

   python -X utf8 pbi_workbench.py capsule visual --workspace "<workspace>" --item <ITEM_ID> --phase-status manual --reason "visual_verified=false"
   python -X utf8 pbi_workbench.py task finish --workspace "<workspace>" --item <ITEM_ID>
   
```


   不把未验证渲染标已完成；不在未验收/模拟/修复的清单上更新业务基线。`task finish`（及兼容入口 `capsule --finish`）只结束任务/胶囊，不证明施工完成；若当前实现会把未执行步骤显示为完成，就不走该路径，保留 manual/failed 状态并报告限制。
5. 最终报告按全局硬规则 8 区分实际完成/仅模拟/未执行或未验证；用户停止后的遗留步骤如实列出，不继续执行凑"完成"。
