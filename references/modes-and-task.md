
# 执行模式与 task 状态入口

## 三种模式

- **真实执行（real）**：只执行用户批准的对象、目标和工具链。模型写入、查询验证、BPA、对账与渲染分别留下实际证据；命令成功不代表其他验收已通过。
- **模拟演示（simulation）**：运行 `demo_capsule.py`，产生 6 个可见胶囊，按用户要求展示流程、事件和回执，但不修改业务模型或报表。不产生真实证据，不能替代验收。
- **工具修复（repair）**：先暂停所有业务写入和已排队的施工。只改获准的工具文件，用单元测试、临时工作区、mock 或合成事件验证。**不得拿业务模型试修复**——包括 TE2 写入/BPA/处理、dscmd/MCP 查询、刷新、对账或报表重载。工具测试通过只说明工具测试通过；回到业务前重新确认用户最新意图、目标和当前状态，不自动接着跑旧队列。

## task 命令（接口说明，不授权业务测试）


```powershell

python -X utf8 pbi_workbench.py task start --workspace "<workspace>" --item <ITEM_ID> --title "<任务标题>" --task-mode real --complexity complex
python -X utf8 pbi_workbench.py task status --workspace "<workspace>" --item <ITEM_ID>
python -X utf8 pbi_workbench.py task pause --workspace "<workspace>" --item <ITEM_ID> --reason "<暂停原因>"
python -X utf8 pbi_workbench.py task mode --workspace "<workspace>" --item <ITEM_ID> --task-mode repair --reason "<修复原因>"
python -X utf8 pbi_workbench.py task stop --workspace "<workspace>" --item <ITEM_ID> --reason "<用户停止原因>"

```


以上按情形选择，**不是依次全部执行**。语义要点：

- `--task-mode` 已实现 `real` / `simulation` / `repair`；`new` 也接受该参数。模拟/修复测试用临时工作区并传相应模式，不以 `real` 启动测试。
- `--complexity` 支持三档：`light`（轻量，默认 `env → check`）、`targeted`（定点流，默认 `env → model → check`）、`complex`（完整流，默认 `env → plan → model → check`），持久化到 `item.json` 并透传胶囊；若 `apply-plan` 检测到非度量对象、未决口径、`visuals` 或多门类变更，CLI 会自动将其升档为 `complex`（只升不降）。
- `task start --headless` 只记事件、无窗口可见承诺，只适合明确允许无界面的隔离测试。**可见启动既要窗口启动回执，也要后续事件消费回执**；命令已发出或 spool 已写入 ≠ 画面已更新。
- `mode` 会把任务暂停；切回 `real` 不自动恢复，须用户明确同意后 `task start`。
- `stop` 为终止：不重开该任务，不用 resume/force 继续旧队列。
- 用户暂停/停止或进入修复时，在可用状态入口记录动作；即使 UI 卡住也先停业务，不等界面恢复。

## 收尾


```powershell

python -X utf8 pbi_workbench.py task finish-simulation --workspace "<workspace>" --item <ITEM_ID> --reason "<模拟收尾原因>"
python -X utf8 pbi_workbench.py task finish --workspace "<workspace>" --item <ITEM_ID> --reason 见命令实现

```


- `finish-simulation` 仅在用户明确要求模拟收尾时使用：保留历史真实完成证据，只给剩余步骤/阶段加明确的模拟打点，不执行剩余业务变更；不能拿模拟完成证明真实验收；已停止的任务不为模拟收尾而重开。
- `task status` / `task finish` 生成的 `delivery.json` 由执行状态和事件派生，是**状态摘要，不是独立验收凭证**。真实任务结束用 `task finish`；无实际证据的结果仍写未验证，不因 manifest 或 finish 成功改口。
