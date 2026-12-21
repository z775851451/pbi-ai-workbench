
# 胶囊可见任务的硬顺序

用户要求展示全过程、测试胶囊或实时跟踪时，本节**优先于复杂度分流**：只读定位工作区并确认执行模式后**立即启动主胶囊**，不先检索、摸枚举、建快照或写完计划。

## 启动

若运行环境会在每次 CLI 命令返回后回收子进程（例如部分 IDE 工具终端），先用守护进程启动持久 Qt Hub，再执行 `task start`（Hub 启动后会待机监听，收到首个真实任务时自动弹窗并接管后续事件）：

```powershell

python -X utf8 pbi_workbench.py hub

```

优先统一入口 `task start`（真实任务示例见 modes-and-task.md；模拟/修复测试指定相应 `--task-mode` 并用临时工作区，不复用业务任务冒充施工）。兼容入口：


```powershell

python -X utf8 pbi_workbench.py new "<workspace>" <ITEM_ID> "<任务标题>" --start-capsule
python -X utf8 pbi_workbench.py capsule --workspace "<workspace>" --item <ITEM_ID> --live-start
python -X utf8 pbi_workbench.py capsule --workspace "<workspace>" --item <ITEM_ID> --resume

```


- 已有工作项用 `--live-start`；已有未结束会话用相同目标的 `--resume`。
- **必须核验 receipt**：`visible=true`、item 与当前任务一致、`protocol=2`。没有界面确认就停止，不得继续业务步骤或宣称启动成功。

## 运行期

- 胶囊可在没有 `plan.json` 时启动。准备过程也实时汇报：先 `capsule <阶段> --phase-status started` 再执行门禁/快照/索引/口径确认，成功后 `capsule <阶段> --phase-status done`。
- **轨道结构纪律**：`complex` 完整流默认 4 步骨架 `env → plan → model → check`（不可删改）；`targeted` 定点流默认 3 步轻轨 `env → model → check`；`light` 轻量流默认 2 步 `env → check`。`refresh`、`report`、`visual` 为按需插槽，有真实业务产出时末尾追加 `output`。胶囊卡片展示三档徽章（`完整流`/`定点流`/`轻量`）并在 `apply-plan` 检测到跨对象变更时自动升档。
- 如具体任务确需新增轨道节点（例如 `data_probe` / `bpa`），可用 `capsule <自定义ID> --phase-status started --phase-title "<中文名>" --after <锚点>` 挂载到对应阶段之后，不得以此删除或绕过核心 4 步；同时 `plan` 修改后再同步支持去重（计划内容未变时 `--sync-plan` 自动跳过重复推送）。
- 计划完成后同步，保留同一事件流，不重开副胶囊，不将事后补记冒充实时展示：

  
```powershell

  python -X utf8 pbi_workbench.py capsule --workspace "<workspace>" --item <ITEM_ID> --sync-plan
  
```

  - 数据核验阶段 `check` 为核心门禁：无论走有基准文件的 `reconcile`，还是无基准文件的源表自洽核验（`run-dax --item` + `capsule check --phase-status done --reason "..."`），都必须点亮并完结 `check` 后再调用 `task finish`（否则 `task finish` 会发警告并在胶囊标记 `review`）。


- 模型/报表步骤首步开工 `capsule --step S1 --status started`，完成当前并切换下一步时优先用合并命令 `capsule --step S1 --status done --next-step S2` 省掉一次 CLI 往返；失败 `failed`，无法验证 `manual`。外部 TE2 脚本或 MCP 不会自动写入胶囊事件，须按现有事件接口（`capsule --step <ID> --status started|done|failed|manual`）同步实际步骤，且 CLI 会校验 `<ID>` 是否已在 `plan.json` / `step_planned` 中登记（未知 ID 会直接报错 `unknown_step_id`）。
- 折叠态极简清单支持由 `plan.json` 自动派生（3~6 行里程碑），也可用 `--checklist` / `--checklist-file` 与 `--focus` 在阶段切换时全量覆写：
  - 文案纪律：严控 **3~6 条业务里程碑**，使用简短中文动宾短语（不带编号与代码标识符），状态仅用 `pending / in_progress / done / failed / skipped`；只在阶段切换时更新，不在同一条步骤内反复刷屏。
- `init/refresh/diff-inventory/new/context/validate/probe-values/run-dax` 默认 `progress=off`，不弹只含单阶段的孤立副胶囊；有活跃主胶囊时，`refresh/diff-inventory` 带 `--item <ITEM_ID>` 自动汇报到主胶囊。

## 自动推送矩阵与 `output` 自动归集（零冗余 Token）

以下动作全部由 CLI 自动推送并同步到主胶囊，**严禁 Agent 额外耗费 Token 手工遍历目录或手动补发同构事件**：
- `apply-plan`：自动推 `env` 门禁状态与 `plan` 方案变更；重复调用且方案未变时 `--sync-plan` 自动指纹去重跳过。
- `refresh --item <ID>` / `diff-inventory --item <ID>` / `reconcile` / `run-dax --item <ID>`：自动将结果汇报到对应阶段并落盘证据。
- `task finish`（及 `capsule --finish`）：自动扫描工作项与任务时间窗内的项目产出文件（自动剔除 `plan.json` / `spec.json` / 内部日志等框架文件）并提取文件作用；只要存在真实业务产出，自动在轨道末尾新增 `output` 英文阶段（卡片内点击文件可直接用系统默认程序打开）；若本次无额外业务产出则不出现 `output` 阶段。**严禁 Agent 手工拼接或推送 `output` 事件**。

## 停止与归档

- 灰屏等异常按全局硬规则 4 处理；`--resume` 不是绕过用户停止指令的授权。
- 确需归档陈旧会话：先确认会话不在运行并获得用户同意，再用已实现的 `--force`；不能当作自动重启手段。
