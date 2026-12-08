# PBI AI Workbench · 胶囊工具说明书（历史架构参考）

> 当前执行规则以 [仓库工作流](../Skills/pbi-dev-workflow/SKILL.md) 为准，任务模式、停止与事件回执见 [任务运行说明](TASK_RUNTIME.md)。
> 下文保留早期架构与设计记录，不是当前操作手册。Windows 当前使用 Qt Hub，模型阶段使用 model，mcp 仅兼容别名。旧文中“Workbench 不写模型”“固定五阶段”“非 TTY 不弹窗”等叙述已过时，不可据此执行任务。

> 适用对象：Power BI / DAX 开发者、调用 Workbench 的 Agent、运维与协作方。
> 状态标记：`[已实现]` = 当前代码具备；`[规划中]` = 设计已定但未落地；`[待修正]` = 已知缺陷或冲突。
> 前提：文件是唯一真相（workspace.json / item.json / plan.json / task-events.json），Agent 不承担核心状态存储。

## 0. 版本说明

- 初稿已完成，并经 UI 子 Agent 与代码评审子 Agent 分别 review；本版已合并两方反馈。
- 已优化内容见第 8 节；仍需确认的问题见第 8 节末尾。

## 1. 工具定位

Workbench 把**只读侦察、契约管理、确定性对账**交给 CLI，把**任务进度可视化**交给独立的胶囊浮窗（macOS 用 PyObjC NSPanel，Windows 用 tkinter）。

- **Work Item 是稳定锚点**：`work-items/<ID>/` 承接目标、契约、证据与事件，防止 Agent 执行漂移。
- **胶囊是状态呈现层**：读取 Work Item 的计划与事件，逐层展示阶段、工作项、门类、度量值叶子。
- **Agent 是辅助能力**：负责提议计划、执行步骤、写回文件；进程退出后状态可从文件恢复。

边界：Workbench 不修改真实 PBIP/TMDL/PBIR，不执行 DAX，不发布到 Power BI Service；模型改动由 Authoring MCP 完成，视觉验收由人工在 Desktop 完成。

## 2. 核心功能

| 功能 | 状态 | 说明 |
|---|---|---|
| `init` 首次初始化 | [已实现] | 仅接受空目录；非空直接拒绝并提示改用 `refresh` |
| `refresh` 全量刷新 | [已实现] | 重建 inventory/manifest/材料缓存；不覆盖 `spec.json` / `decisions.json` |
| `refresh --status` 只读检查 | [已实现] | 报告材料新增/修改/移除、Git 状态与 Desktop 提示 |
| `new / context / validate / reconcile / diff-inventory` | [已实现] | 工作项、证据检索、契约校验、CSV 对账、断链基线对比 |
| `run` 编排运行 | [已实现] | init/refresh → MCP → check → visual，失败按轮次重试；工作区已存在时复用并 `refresh`，失败返回 1 |
| 胶囊基础渲染 | [已实现] | 5 阶段树、耗时冻结、多轮历史、人工步骤 `◌`、展开详情、Esc / 复制摘要、回放、远程展开；macOS PyObjC + Windows tkinter 双渲染器 |
| 事件实时推胶囊 | [已实现] | macOS 走继承管道，Windows 走 JSONL spool 文件；生命周期事件实时落盘到 `task-events.json`，`phase_progress` 仅在结束写入 |
| Work Item 作为标题与目标 | [已实现] | Title 取 `item.json` 的 `id + title`（不可变锚点），workspace 降为副标题 |
| 分层 work items 与 `plan.json` | [已实现读取，规划生成] | CLI 读取 `plan.json` 并推送工作项/门类/度量值计划事件；计划文件由 Agent/Skill 写入 |
| `step_*` 事件与实时落盘 | [已实现] | MCP 变更按目标名称映射到计划叶子并推 `step_started/done`；生命周期事件实时落盘，`phase_progress` 仅在结束写入 |
| 成功手动关闭 | [已实现] | 默认手动关闭；`PBI_CAPSULE_AUTOCLOSE=<秒>` 可显式开启自动关闭 |

## 3. 使用流程

### 3.1 三条入口路径

| 路径 | 判定 | 动作 | 幂等保护 |
|---|---|---|---|
| 首次创建 | workspace 不存在/为空，且 item 目录不存在 | `init` → `new` → 写 `plan.json` → 推 `goal_planned` | `init` 对非空目录拒绝；重复创建 item 失败 |
| 已存在刷新 | `workspace.json` 存在且 item 目录已存在 | **禁止 init**；先 `refresh --status`，必要时完整 `refresh`；再读 plan 校验 | 无变化不重写 plan、不重复推 planned 事件 |
| 部分输入更新 | item 与 plan 均已存在，仅部分 refs 变化 | `refresh` 扫差异 → plan 增量补丁，只更新受影响节点并重算 hash/ver | 未变化节点保持原 ID 与状态 |

`run` 通过 `workspace.json` 判断存在性：已存在则复用并 `refresh`，不重复 `init`；`--pbip` 透传给首次创建。

### 3.2 计划写入 item [规划中]

- `item.json` 保留不可变核心 `id/title/status/created`，新增引用字段 `plan_ref`、`plan_ver`、`plan_hash`、`plan_status`。
- 规范内容写入 `work-items/<ID>/plan.json`：`version / item / plan_ver / hash / inputs / work_items / files / acceptance`。
- 写入顺序：临时文件 → schema 校验 → 原子替换 → 更新 `item.json` 引用 → 推事件。校验失败保留旧 plan。

### 3.3 运行期读取与同步

1. CLI 读 `workspace.json` → `item.json`，并在存在 `plan.json` 时读取计划；基于 `plan_ref/plan_hash` 的强校验 [规划中]。
2. 当前实现：树结构为 5 阶段 + plan 中的工作项/门类/度量叶子，状态覆盖来自事件流；生命周期事件实时写入 `task-events.json`，胶囊通过管道实时接收。
3. 当前实现：MCP 变更映射为计划叶子的 `step_started / step_done` 事件，同时写入文件与推送胶囊。
4. 胶囊重开或 `--replay` 时从 `task-events.json` 重建；回放只读事件，不恢复展开状态与窗口位置 [已实现]。

## 4. 界面说明

### 4.1 当前实际显示

```text
REC-001 · 口径对齐                    ← Title 取 item.json 的 id + title
计划已确认 · 1 个门类 · 2 个步骤       ← 有 plan.json 时显示计划摘要
第 2 轮                       耗时 0:39 ← 任务结束后冻结
任务完成 ✓ 4/5 阶段 · 1 项待人工确认
├─ ✓ init · 工作区初始化     1.5s
├─ ✓ refresh · 索引与断链扫描 1.8s
├─ ✓ MCP · Authoring 修改模型 1.4s
│  └─ ✓ WI-01 建立 Base 基础度量
│     └─ ◐ 时间智能 · Sales[GMV MTD] 编写中
├─ ✓ 对数核验 · reconcile     1.1s
└─ ◌ Desktop · 视觉核验       1.2s   ← 人工步骤为 ◌，不是绿勾
```

### 4.2 计划树示例 [已实现，需 plan.json]

```text
REC-001 · 新增 10 个度量值            ← Title = Work Item ID + 标题
计划已确认 · 1 个门类 · 10 个度量值待新增
当前步骤 · 新增度量值 2/10
待填写：Sales[GMV MTD] · 所属门类：时间智能
├─ ✓ init · 初始化文件夹 0:04
│  └─ ✓ 补充准备事项 0:03
├─ ◐ MCP · 按工作项执行 4/8
│  ├─ ✓ WI-01 调整模型关系
│  ├─ ◐ WI-02 建立 Base 基础度量 2/10
│  │  └─ ◐ 时间智能 2/10
│  │     ├─ ✓ Sales[GMV QTD] · 0:03
│  │     ├─ ✓ Sales[GMV YTD] · 0:04
│  │     └─ ◐ Sales[GMV MTD] 编写中
│  └─ ○ WI-03 分类并归属度量文件夹
├─ ○ check · 对账核验
└─ ◌ visual · 视觉核验（待人工）
```

### 4.3 层级含义

| 层级 | 内容 | 含义 | 状态 |
|---|---|---|---|
| L0 | Work Item 锚点 / 计划摘要 / 下一步 | ID、标题、数量、待填写名称与门类 | [已实现，需 plan.json] |
| L1 | 阶段 | `init / refresh / MCP / check / visual` | [已实现] |
| L2 | 工作项 | 调整模型关系、初始化文件夹、Base 度量、同环比、复杂计算、新增列、分类归属、视觉核验 | [已实现，需 plan.json] |
| L3 | 门类 | 业务分组（如时间智能），不是开发点 | [已实现，需 plan.json] |
| L4 | 度量值/关系/列叶子 | 名称、动作、状态、耗时、证据路径 | [已实现，需 plan.json] |

### 4.4 状态、进度与交互

- 状态符号：`✓` 完成、`◐` 进行中、`○` 未开始、`✗` 失败、`◌` 待人工；`↻` 重跑为 [规划中]。
- 当前实现：父节点状态取该阶段最新事件，进度条按阶段完成数/5 计；失败与人工计入进度条分母。
- 目标实现：父节点按 `失败 > 待人工 > 进行 > 完成` 上卷；进度按叶子步骤完成数/总数，失败与人工不计完成 [规划中，待确认口径]。
- 耗时在 `task_finished` 后冻结；节点后时间来自事件 `elapsed_seconds`。
- 交互：点击展开/折叠；Esc 关闭；⌘C 复制摘要；可拖动；点产物链接打开 `run.json` / `comparison.json`。
- 成功默认手动关闭；设置 `PBI_CAPSULE_AUTOCLOSE=<秒>` 才会自动关闭。

## 5. 关键操作步骤

### 5.1 首次初始化

```bash
python -X utf8 pbi_workbench.py init "<project_dir>" "<materials_dir>" [workspace_dir] --pbip "<xxx.pbip>"
```

目录必须为空；非空时报错并改用 `refresh`。`init` 本身不接受 `--progress`。

### 5.2 已有工作区刷新

```bash
python -X utf8 pbi_workbench.py refresh "<workspace>" --status
python -X utf8 pbi_workbench.py refresh "<workspace>"
```

第一条只读检查，第二条全量刷新。不要对已存在工作区再跑 `init`。

### 5.3 编排运行

```bash
python -X utf8 pbi_workbench.py run "<project>" "<materials>" "<workspace>" REC-001 "销售报表模型开发" \
  --actual actual.csv --baseline baseline.csv \
  --key 月份 --metric GMV --tolerance 0.01 \
  --scope "2026Q1 全渠道含税口径" \
  --mcp-changes changes.json --round-inputs round-inputs.json \
  --progress on
```

`changes.json` 形如 `{"1": [{"action":"modify","target":"[GMV]"}], "2": [...]}`；`round-inputs.json` 形如 `{"2": "/path/to/actual-round2.csv"}`。
工作区已存在时 `run` 会复用并 `refresh`；失败返回 1。

### 5.4 胶囊控制与回放

```bash
python -X utf8 pbi_workbench.py capsule check --workspace "<workspace>" --item REC-001 --task run
python -X utf8 pbi_workbench.py capsule --replay "<workspace>/work-items/REC-001/task-events.json"
```

`check` 是阶段 ID 而非子命令；控制文件位于 `~/.pbi-workbench/capsules/`。命令失败返回 1。

### 5.5 对账与 gap

对账表逐行写 `键列 / 指标 / 基线值 / 修改后值 / gap`，最后一列 gap 必须体现"对了哪些、正确值、修改后值"，不是装饰性统计。产物在 `runs/<RUN-ID>/comparison.json` 与 `run.json`。

### 5.6 Skill 补全过程 [规划中]

需求字典与相关资料全部确认、`spec.status=confirmed`、`decisions.pending` 清空后：读 `item/spec/decisions/context`、需求字典、PBIP inventory、UI 原型 → 补全 `plan.json` 与文件列表 → `validate_item` + plan schema 校验 → 推 `plan_updated`。缺失的图片或字典不阻断，只标为 `blocked`。

## 6. 注意事项

- Work Item 的 `id/title/status` 不可变，计划只能引用它。
- 未经显式同意不得修改源文件；Workbench 默认只读 PBIP/TMDL/PBIR。
- 人工核验必须显示 `◌`，不得画绿勾；`visual_verified=false` 不能视为已验收。
- 图片、字典、原型都是可选 refs，缺失不阻断；展示只由 `plan.json` + work item 目录内容驱动。
- stdout 保持纯 JSON，非 TTY 自动降级 stderr 进度行；`run` / `capsule` 失败返回 1。
- 多轮重跑按 `(phase, round)` 保留历史；引入 plan 后改为 `(round, plan_ver)` [规划中]。
- 度量值按门类两级展开；每个度量值只作为叶子，不单列开发点。
- Esc 关闭会清理控制 manifest；`~/.pbi-workbench/capsules/` 下的 `.jsonl/.log` 仍建议加定期清理策略 [规划中]。

## 7. 常见问题

| 问题 | 原因 | 处理 |
|---|---|---|
| 胶囊不弹出 | 非 TTY、缺 GUI 依赖（macOS 无 PyObjC / Windows 无 tkinter）、无 GUI 会话 | 自动降级 stderr 行；检查环境与 `--progress` |
| `init` 报错"非空目录" | 工作区已存在 | 改走 `refresh`，不要重复 init |
| `run` 报"Use an empty workspace" | 旧版本无条件 init；当前已修复 | 已存在工作区会 `refresh` 并透传 `--pbip`；若仍报错检查 `workspace.json` |
| 标题不是 Work Item | 旧版本 Title 固定 | 当前取 `item.json` 的 `id + title`；标题不可变，改标题需改 item |
| 耗时一直增长 | 旧版本未冻结 | 已在 `task_finished` 冻结；仍增长请检查事件 |
| 第 1 轮失败看不到 | 旧版本阶段被覆盖 | 当前按 `(phase, round)` 保留历史 |
| 浮窗自动消失 | 旧版本 30 秒自动关闭 | 当前默认手动关闭；如已设置 `PBI_CAPSULE_AUTOCLOSE`，取消该变量 |
| `task-events.json` 不含最新步骤 | `phase_progress` 不在实时落盘范围 | 生命周期与步骤事件已实时落盘；`phase_progress` 仅结束写入 |
| plan 引用文件缺失 | 输入不齐 | 对应节点标 `blocked`，其余照常执行 |
| 胶囊和文件状态不一致 | Agent 内存与文件分叉 | 以文件为准，用 `--replay` 重建 |
| `capsule` 失败退出码 | 旧版本恒为 0 | 当前失败返回 1，可安全用于脚本判断 |

## 8. 审查结论

### 已优化内容

1. **行为修复**：胶囊默认手动关闭；Esc 关闭清理控制 manifest；`run` 复用已存在工作区并透传 `--pbip`；`run`/`capsule` 失败返回 1；生命周期事件实时落盘。
2. **Work Item 锚点**：胶囊 Title 从固定文案改为 `item.json` 的 `id + title`；`task_started` 携带 title。
3. **计划驱动**：CLI 读取 `work-items/<ID>/plan.json`，推送 `goal_planned / work_item_planned / category_planned / step_planned`；胶囊按 L2 工作项 → L3 门类 → L4 度量值叶子渲染。
4. **步骤回写**：MCP 变更按目标名称映射到计划叶子，推 `step_started / step_done` 并更新当前步骤提示；映射测试覆盖 `[GMV]` → `Sales[GMV QTD]`。
5. **验证**：全量 pytest 92 通过；真机冒烟验证复用工作区、plan 事件、步骤映射、手动关闭与失败退出码。
6. 说明书状态标记同步更新，FAQ 改为修复后的真实行为。

### 仍需确认的问题

| 问题 | 影响 | 建议确认方 |
|---|---|---|
| `plan.json` 生成方与 schema 版本 | 多 Agent 写 plan 的一致性；当前 CLI 只读不生成 | 用户 + 架构 |
| 门类命名规范 | 跨工作项分组一致性 | 用户 |
| 叶子进度口径：失败/人工是否入分母 | 进度条语义，当前仍按阶段计数 | 用户 |
| 控制目录 `.jsonl/.log` 清理与 `waitpid` | 长期驻留资源泄漏 | 代码 |
| `task-events.json` 是否实时写入 `phase_progress` | 崩溃恢复粒度与文件体积权衡 | 代码 |
