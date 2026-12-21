
# 完整开发流程（真实执行）与基线管理

轻量/定点通道只执行适用的安全检查、实现和定向验收，不因 Stage 编号补建完整工作项或全模型扫描；用户要求可见时仍遵守 capsule.md 的早开顺序。

## 修改前基线

仅用于真实任务，排在可见胶囊就绪确认和 Stage 0 之后。首次编辑报表前确保存在 `<workspace>/index/powerbi/inventory.baseline.json`；不存在则直接用 CLI 保存基线（若基线已存在会默认拒绝覆盖，避免任务中途误覆盖）：


```powershell

python -X utf8 pbi_workbench.py refresh "<workspace>" --save-baseline

```


后续断链对比均以该基线为准；**不在任务中途使用 `--update-baseline` 覆盖基线**。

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
- `needs_refresh == true` → 仅当素材或模型有变更（`materials_changed` / `pbip_changed`）时才先完整 `refresh`；**第二次及后续任务若 `needs_refresh == false`，严禁重跑 `refresh` 或重读全量原始需求文档，直接复用本地缓存索引进入 `context --compact`**。

## Stage 1：证据检索与计划驱动建档

可见任务或复杂通道已通过 `task start` 建好工作项和主胶囊的直接复用；尚未启动的，**进入复杂通道默认先用 `task start` 启动主胶囊**（参见 `references/capsule.md`），避免未开主胶囊导致步骤未入账或 Stage 4 报 `no_active_capsule`。仅在用户明确要求静默时直接用 `new` 建档：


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


  从 `plan.json` 生成 `spec.json` 和 `decisions.json` 并校验；计划更新后同样用 `manual` 重新生成，不直接编辑生成契约。`apply-plan` 会自动执行 `env` 门禁与建模规范 Lint：
  - 存在重复步骤 `id` 时直接返回错误并拒绝生成契约；
  - 新增/修改步骤缺失 `description` 或 `dax` 含 `FORMAT(` 时返回 `modeling_warnings`（同步挂载在 `confirmation_summary`）；
  - 含表/列/关系/计算组等非度量对象的混合计划在 `--model-engine te2 --confirm` 时会被直接拦截（`mixed_plan_requires_manual_engine`），必须走 `manual` 契约并由独立脚本或 MCP 串行施工；
  - `env` 失败时不落盘 `draft` 契约、不进入下一步，处理异常后重跑会自动更新状态并推进。若此前尚未启动胶囊且未传 `--no-capsule`，`apply-plan` 校验通过 `plan.json` 后会自动弹出主胶囊；复杂任务仍建议一开始就用 `task start` 或 `new --complexity complex` 早开主胶囊。
  - **口径未决拦截**：`decisions.pending` 非空时，`apply-plan --confirm` 会直接返回 `pending_decisions_unresolved` 并禁止进入 Stage 2；必须先把全部待决口径与用户对齐并移入 `decisions.confirmed`。
  - **Plan 交互确认门禁（跨客户端通用）**：生成 `draft` 契约且 `waiting_for_confirmation=true` 后，优先调用当前客户端的交互确认工具（如 Antigravity `ask_question` / Claude `AskUserQuestion`，结合返回的 `confirmation_summary`）弹出选项按钮（如“确认执行方案 / 调整方案”）供用户点选；若当前客户端没有交互选项工具，则直接输出结构化 `confirmation_summary` 并强制停止本轮，等待用户文本回复确认。即使用户此前已口头确认业务口径，也不跳过此方案确认门禁，获得确认后再执行 `--confirm` 进入 Stage 2。

## Stage 2：方案确认、模型执行与验证

1. **方案确认与模型执行**：用户点击确认按钮且 `decisions.pending` 清空后，按已选工具链执行 `--confirm`：

```powershell
# 内置 TE2 批量执行：
python -X utf8 pbi_workbench.py apply-plan "<workspace>" <ITEM_ID> --model-engine te2 --confirm
# 外部 MCP / 独立 TE2 脚本串行执行（只确认方案并激活 model 阶段）：
python -X utf8 pbi_workbench.py apply-plan "<workspace>" <ITEM_ID> --model-engine manual --confirm
```

   - **外部写入串行打点规范**：`--model-engine manual --confirm` 不会一次性将全部步骤标为进行中；首步开工前打 `capsule --step S1 --status started`，后续完成上一步并立即切下一步时优先合并使用 `capsule --step S1 --status done --next-step S2`（将往返次数减半；失败打 `failed`、无法验证打 `manual`），全部步骤完成后打 `capsule model --phase-status done`。`--step` 与 `--next-step` 均会校验计划内稳定 ID，未登记的步骤需先修正 `plan.json` 并 `--sync-plan`。

2. **DAX 验证与对账（两类核验均须点亮并完结 `check` 阶段）**：

   根据任务是否存在外部标准答案，分两条路径入账，**不允许外部验算完却绕过 `check` 直接 `task finish`**：

   - **方向 1｜有正确答案（基准对数型：Excel / 源系统表 / 基准 CSV）**：
     先用 `run-dax --query-file ... --out-csv checks/actual.csv` 导出待对数结果，再按 `pbi-reconcile` 技能执行 `reconcile`（自动汇报到活跃胶囊 `check` 阶段）：

```powershell
python -X utf8 pbi_workbench.py run-dax "<workspace>" --query-file "<query.dax>" --out-csv "<workspace>\work-items\<ITEM_ID>\checks\actual.csv" --server localhost:<端口>
```

     `dscmd` 无法访问 → 停止报告；MCP 能访问也要用户明确同意才切换。多指标汇报与 `--ignore-totals` 误删复核一律遵守 `pbi-reconcile`。
     失败时查看工作项 `run.json` 的 `top_differences` 与 `dimension_attribution`；真实授权仍有效且无工具异常时修复重验；失败来自工具本身 → 转修复模式，不继续试写业务模型。

   - **方向 2｜无正确答案（源表自洽型：新增 DAX/视觉计算结果 vs 事实表底数校验）**：
     适用于全新指标开发且无历史基准 CSV。**必须验证 4 项**：① 度量值 vs 事实表独立直接聚合的底数差值=0；② 恒等式/守恒（占比之和=100%、分项汇总=总计、排除 TTL 双重计数）；③ 筛选上下文/切片器固定分母与空值边界；④ 旧核心指标零回归。
     推荐直接用 `run-dax --item <ITEM_ID> --check-name "<核验项名>"` 自动落盘到 `checks/self-checks.json` 并实时点亮胶囊 `check` 阶段；全部自洽核验通过后**必须完结 `check` 阶段**：

```powershell
python -X utf8 pbi_workbench.py run-dax "<workspace>" --query-file "<self_check.dax>" --item <ITEM_ID> --check-name "底数对齐与占比守恒" --server localhost:<端口>
python -X utf8 pbi_workbench.py capsule check --workspace "<workspace>" --item <ITEM_ID> --phase-status done --reason "底数/守恒/切片器/回归自洽核验全通过"
```

     （若经用户批准改用 ADOMD/MCP 外部核验，完成后同样须执行 `capsule check --phase-status started` 与 `--phase-status done --reason "..."` 将核验结论写入胶囊。）


## Stage 3：报表协作边界与跨层校验

1. **视觉对象由用户亲自创建**：默认不替用户新建或添加 Power BI 视觉对象；需要页面视觉配合时，在回复中给出建议绑定字段、筛选条件与格式配置，交由用户在 Desktop 中操作。仅在用户明确授权调整**存量** PBIR 视觉时，方可使用 Report Author CLI 定点修改——仅调展示属性时保留原字段绑定；经用户明确授权的单页孤立存量视觉改绑定/筛选器/书签时，改前确保已有基线，改后须执行 `validate` + `diff-inventory` 断链校验 + Desktop 核验。
2. 只读/修改后的结构校验：`powerbi-report-author validate`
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
3. 核验完成且真实任务通过 → 结束胶囊并将验收通过的清单更新为下一任务基线（`task finish` 会由 CLI 自动扫描工作项与任务时间窗内的真实产出文件并生成可点击打开的 `output` 尾节点；无产出时不显示，Agent 无需手工搜集或推送）：

   
```powershell

   python -X utf8 pbi_workbench.py task finish --workspace "<workspace>" --item <ITEM_ID>
   python -X utf8 pbi_workbench.py refresh "<workspace>" --update-baseline
   
```


4. 无视觉核验时的收尾区分：
   - **纯模型/对账任务（未改动 PBIR/视觉）**：保持 `visual_verified: false`，直接执行 `task finish` 收尾，**不要发送 `capsule visual` 事件**（胶囊保持 4 步核心阶段，有产出时仅末尾自动追加 `output` 阶段）。
   - **涉及报表/视觉修改但未完成渲染核验**：保持 `visual_verified: false`，先记录人工核验状态再结束：

   
```powershell

   python -X utf8 pbi_workbench.py capsule visual --workspace "<workspace>" --item <ITEM_ID> --phase-status manual --reason "visual_verified=false"
   python -X utf8 pbi_workbench.py task finish --workspace "<workspace>" --item <ITEM_ID>
   
```


   不把未验证渲染标已完成；不在未验收/模拟/修复的清单上更新业务基线。`task finish`（及兼容入口 `capsule --finish`）只结束任务/胶囊，不证明施工完成；若当前实现会把未执行步骤显示为完成，就不走该路径，保留 manual/failed 状态并报告限制。
5. 最终报告按全局硬规则 8 区分实际完成/仅模拟/未执行或未验证；用户停止后的遗留步骤如实列出，不继续执行凑"完成"。
