# Power BI AI Workbench

面向 Power BI（PBIP / TMDL / PBIR）工程开发的**契约驱动本地工作台与桌面进度中枢**。  
通过 **Skills 路由 + Python CLI + 本地 Workspace 契约 + Qt WebEngine 多任务胶囊**，把需求检索、方案审批、模型施工、DAX 对账、断链核验与产物交付串联为一条可追踪、可拦截、可复盘的闭环链路。

> **核心原则**：Plan 驱动执行与进度展示；CLI 自动完成索引、门禁、入账与产物扫描（零冗余 Agent Token）；模拟不写业务模型，未在 Desktop 人工核验不宣称视觉签收。

---

## 1. 系统整体架构与端到端全链路

### 1.1 整体链路图

```mermaid
flowchart TD
    U["用户 / AI Agent"] --> R["复杂度路由 (SKILL.md)<br/>轻量 / 定点 / 复杂"]
    R --> CLI["CLI 编排入口<br/>pbi_workbench.py"]

    subgraph WS["独立 Workspace（与 PBIP / Git 隔离）"]
        W1["workspace.json & sources/manifest.json"]
        W2["index/materials/ & index/powerbi/inventory.json"]
        W3["work-items/&lt;ITEM_ID&gt;/<br/>spec.json · decisions.json · plan.json · context.md"]
        W4["capsule-live.jsonl (实时事件流)<br/>task-events.json (持久化归档) · delivery.json"]
    end

    CLI <--> WS
    CLI --> RT["运行时门禁与锁<br/>pbi_task_runtime.py"]

    subgraph TOOLS["外部执行工具链（按授权串行调用）"]
        T1["Power BI Authoring MCP<br/>语义模型读写"]
        T2["Tabular Editor 2 CLI<br/>纯度量批量执行 / BPA"]
        T3["DAX Studio CLI (dscmd)<br/>DAX 查询与 CSV 导出"]
        T4["Report Author CLI<br/>PBIR 校验与定向调整"]
        T5["Power BI Desktop<br/>人工渲染核验与签收"]
    end

    RT -->|"写锁 + 模式/停止门禁"| TOOLS
    TOOLS -->|"执行结果 / CSV / BPA"| CLI

    CLI -->|"QLocalSocket IPC + Protocol v2 回执"| HUB["Qt WebEngine 多任务 Hub<br/>pbi_capsule_qt.py"]
    W4 -->|"350ms 增量偏移量轮询"| HUB
    HUB <-->|"跨项目记忆 / 归档 / 主题"| STATE["~/.pbi-workbench/hub-state.json"]
    HUB -->|"人工签收回写 visual_verified"| W3
```

### 1.2 代码模块分层

| 层级 | 核心文件 | 职责 |
|---|---|---|
| **路由与规范层** | `SKILL.md`、`references/*.md` | 定义三档复杂度路由、全局安全门禁、工具链边界与零冗余 Token 原则 |
| **CLI 编排层** | `pbi_workbench.py`、`pbi_local_tools.py` | 提供 `init/refresh/new/context/validate/apply-plan/probe-values/run-dax/reconcile/diff-inventory/task/capsule/run` 全部子命令 |
| **核心契约层** | `core/`（`schema.py`、`plan.py`、`stages.py`、`events.py`、`workbench.py`） | Schema 校验、v1/v2 阶段编排、计划树规范化、事件双写与模板加载 |
| **运行时门禁层** | `pbi_task_runtime.py`、`pbi_progress_model.py` | 任务模式状态机（`real/simulation/repair`）、文件级模型写锁、进度模型与清单派生 |
| **桌面胶囊层** | `pbi_capsule_qt.py`、`启动 PBI Workbench.vbs` | Windows 单实例 Qt WebEngine 液态玻璃多任务 Hub、PBI 复合角标图标、跨项目历史自动发现与原地重启 |

---

## 2. 复杂度三档路由

按**逻辑复杂度与影响范围**分流（步骤数量不单独升级）：

```mermaid
flowchart LR
    REQ["收到 Power BI 需求"] --> Q1{"仅改存量视觉样式≤3项<br/>不改口径/字段/模型?"}
    Q1 -- "是" --> L["轻量 (light)<br/>轨道: env → check"]
    Q1 -- "否" --> Q2{"逻辑明确且孤立<br/>无跨层/多指标联动?"}
    Q2 -- "是" --> T["定点流 (targeted)<br/>轨道: env → model → check"]
    Q2 -- "否" --> C["完整流 (complex)<br/>轨道: env → plan → model → check → visual → output"]
```

| 通道 | 适用场景 | 有效阶段 | 胶囊策略 |
|---|---|---|---|
| **轻量 (`light`)** | 单页存量视觉样式微调（≤3 项），不涉及字段/度量/关系 | `env → check` | 默认不启胶囊，仍执行写盘安全检查与 Desktop 核验 |
| **定点 (`targeted`)** | 口径明确的简单度量批量处理、单个自包含复杂指标、多视觉同类展示属性批量调整，或经授权的单页孤立存量视觉改绑定/筛选器/书签 | `env → model → check` | 按需 `context --compact`，通常不建 `plan.json`；改视觉绑定/筛选器/书签须先有基线并补 `diff-inventory` |
| **复杂 (`complex`)** | 多指标联动、关系/计算组/RLS/字段参数变更、跨模型与报表回归 | `env → plan → model → check (+visual/output)` | 默认 `task start` 启动主胶囊并校验可见回执 |

---

## 3. 分步骤完整链路、后台逻辑与目的

### Step 0：`env` 环境初始化、索引刷新与可见性门禁

- **目的**：将工作区与业务 PBIP/Git 仓库物理隔离；建立可增量复用的材料与 PBIP 静态索引；在真实执行前锁定任务模式并确认桌面胶囊真正可见。

```mermaid
flowchart LR
    A["init / refresh --status"] --> B["环境探测<br/>Git状态 · Desktop进程 · 材料变更"]
    B --> C["refresh (全量/增量)"]
    C --> D["index/materials/*<br/>index/powerbi/inventory.json"]
    D --> E["task start / new --start-capsule"]
    E --> F["拉起或连接 Qt Hub<br/>校验 Protocol v2 Receipt"]
```

- **后台运行逻辑**：
  1. **隔离校验**：`init` 强制校验 `<workspace>` 位于 PBIP 目录、材料目录及任何 Git 仓库之外，写入 `workspace.json`。
  2. **增量索引**：`refresh` 计算材料目录文件哈希并写入 `sources/manifest.json`，仅重解析变更文件（Excel/Word/Markdown/TXT）；同步扫描 `.tmdl` 与 `.json` 生成 `index/powerbi/inventory.json`（表、列、度量、关系、页面、视觉绑定与断链静态清单）。
  3. **模式与启动门禁**：`task start` 在工作项目录写入运行态文件，锁定 `task_mode`（`real` / `simulation` / `repair`）；启动胶囊时传入 `--ready-file` 与 `--ready-token`，必须收到 Qt Hub 回写的 `visible=true, protocol=2` 回执才放行，杜绝“进程起来了但界面灰屏/不可见”。

---

### Step 1：`spec` / `context` 证据检索与契约校验

- **目的**：用材料原文与模型静态依赖替代口头猜测，把“已确认口径”和“待决策项”显式固化为机器可校验的契约，防止施工走偏。

```mermaid
flowchart LR
    A["new &lt;ITEM_ID&gt; &lt;title&gt;"] --> B["初始化工作项<br/>item.json · spec.json · decisions.json"]
    B --> C["context &lt;关键词...&gt;"]
    C --> D["词表扩展 + 材料检索<br/>+ PBIP 静态血缘扫描"]
    D --> E["生成 context.md"]
    E --> F["补全 spec.json &amp; decisions.json"]
    F --> G["validate 契约校验"]
```

- **后台运行逻辑**：
  1. **工作项建档**：`new` 校验 ID 格式 `(REQ|CHG|BUG|REC)-[0-9]{3,}`，防重并创建标准目录。
  2. **多级词表发现**：`context` 按 `workspace → item → 仓库根目录` 顺序自动加载 `glossary.json` 扩展同义词；对长度 ≤4 的纯 ASCII 词按英文词边界精确匹配，避免误命中。
  3. **静态影响分析**：交叉比对 `inventory.json`，输出命中的度量/列/关系及下游报表引用，写入 `context.md`。
  4. **契约校验**：`validate` 校验 `spec.json` 范围、验收标准与 `decisions.json` 结构；存在未决项时记录待确认数量并阻断静默施工。

---

### Step 2：`plan` 方案编排与人工确认门禁

- **目的**：把需求拆解为原子级变更步骤（每步绑定稳定 `step_id`、操作类型与 PBI 对象类型），在写模型前由用户确认方案，作为后续施工与胶囊进度的唯一驱动源。

```mermaid
flowchart LR
    A["编写 plan.json<br/>门类 · 步骤 · DAX · 决策"] --> B["capsule --sync-plan"]
    B --> C["Plan 规范化与去重<br/>13 类 PBI 对象映射"]
    C --> D{"存在待确认决策或<br/>awaiting_confirmation?"}
    D -- "是" --> E["胶囊切琥珀色待确认态<br/>暂停等待用户审批"]
    D -- "否" --> F["锁定步骤清单<br/>进入 model 阶段"]
```

- **后台运行逻辑**：
  1. **统一对象模型**：`plan.json` 支持 13 类对象 `kind`（`measure`、`calculation_group`、`column`、`table`、`relationship`、`hierarchy`、`partition`、`role`、`parameter`、`page`、`visual`、`filter`、`bookmark`）及 `action`（`add` / `modify` / `remove`）。
  2. **单源驱动胶囊**：`capsule --sync-plan` 将计划树推入 `capsule-live.jsonl` 并持久化到 `task-events.json`，Qt Hub 自动派生收起态极简清单与展开态分组步骤树，无需 Agent 手工拼装 UI 状态。
  3. **确认门禁**：`awaiting_confirmation: true` 时，水波主题切换为琥珀色，任务状态显示待确认图标并冻结自动推进，直至用户确认后继续。

---

### Step 3：`model` / `report` 串行写入与实时事件打点

- **目的**：在严格串行写锁与模式门禁保护下执行模型/报表改动，并把每一步的真实开始、成功、失败与 DAX 改前/改后内容实时同步到胶囊。

```mermaid
flowchart LR
    A["准备执行步骤"] --> B["assert_model_write_allowed<br/>校验模式与暂停/停止状态"]
    B --> C["model_writer_lock<br/>获取模型文件排他锁"]
    C --> D{"执行路径"}
    D -- "纯度量批量" --> E["apply-plan (TE2 CLI)"]
    D -- "非度量 / 复合模型" --> F["Power BI Authoring MCP<br/>+ capsule --step 打点"]
    D -- "存量 PBIR" --> G["Report Author CLI"]
    E & F & G --> H["追加 step_started / step_done / step_failed<br/>至 capsule-live.jsonl &amp; task-events.json"]
    H --> I["Qt Hub 实时刷新水波<br/>与 PBI 复合角标状态"]
```

- **后台运行逻辑**：
  1. **写前双门禁**：`pbi_task_runtime.assert_model_write_allowed()` 拦截 `simulation`、`repair` 或已 `paused/stopped` 状态的写入请求；`model_writer_lock()` 通过跨进程文件锁确保同一模型任意时刻只有一个写入器。
  2. **实时事件流**：每个步骤实际执行前写 `step_started`，拿到真实返回后才写 `step_done` 或 `step_failed`（附带失败原因与 `dax_before` / `dax_after`）；临时补充的步骤自动标记 `amended: true`（在图标右下角叠加琥珀星标）。
  3. **零假进度**：不允许批处理结束后一次性补写假完成；若执行异常，胶囊立即变红并冻结后续推进。

---

### Step 4：`check` DAX 查询、CSV 对账与静态断链校验

- **目的**：用量化数据与结构比对验证改动正确性，避免“公式没报错但数字算错”或“改了字段导致报表视觉断链”。

```mermaid
flowchart LR
    A["run-dax / probe-values<br/>(dscmd 查询模型)"] --> B["导出 actual.csv"]
    B --> C["reconcile<br/>actual.csv vs baseline.csv"]
    C --> D["按 Key/Metric/Tolerance 比对<br/>PASS / FAIL / NOT_COMPARABLE"]
    E["refresh (更新清单)"] --> F["diff-inventory<br/>对比 inventory.baseline.json"]
    F --> G["识别新增断链与失效绑定"]
    D & G --> H["自动入账 check 阶段<br/>同步 BPA 格式建议计数"]
```

- **后台运行逻辑**：
  1. **模型实测导出**：`probe-values` 与 `run-dax` 调用 `dscmd` 对目标模型执行只读 DAX 查询并将结果落盘至 `checks/` 目录 CSV。
  2. **严格对账**：`reconcile` 按指定主键列、指标列与容差逐行比对，区分 `PASS`、`FAIL` 与结构不可比（`NOT_COMPARABLE`），生成明细差异报告并自动向主胶囊 `check` 阶段汇报。
  3. **断链回归**：`diff-inventory` 将最新 `inventory.json` 与改前基线 `inventory.baseline.json` 对比，检出新增的缺失字段引用、坏关系或视觉断链；如运行了 BPA，则汇总违规条数展示为盾牌角标。

---

### Step 5：`visual` Desktop 人工渲染核验与签收

- **目的**：CLI 与静态扫描无法替代 Power BI Desktop 真实渲染效果（布局、遮挡、切片器联动、交互筛选），强制由人工完成最后一公里验收。

```mermaid
flowchart LR
    A["check 通过且含视觉影响"] --> B["登记 phase_manual (visual)<br/>胶囊显示待签收"]
    B --> C["用户在 Power BI Desktop<br/>重载 PBIP 核验渲染与交互"]
    C --> D{"核验通过?"}
    D -- "否" --> E["回 Agent 修复并重走 check"]
    D -- "是" --> F["点击胶囊「确认视觉无误并签收」"]
    F --> G["回写 spec.json<br/>visual_verified = true"]
```

- **后台运行逻辑**：
  1. **防伪造签收**：模拟任务（`is_simulation == True`）在界面与后端双重禁用签收按钮，结束状态锁定为 `simulated`（“模拟完成，非真实验收”）。
  2. **原子落盘**：真实任务点击签收后，Qt Hub 原子更新 `spec.json` 的 `visual_verified: true`，状态图标由「已完成」升级为「已签收交付」盾牌对勾。

---

### Step 6：`output` 自动产物发现与交付收尾

- **目的**：任务结束后自动盘点本次产出的业务文件（对账 CSV、分析报告、截图、脚本等），在胶囊最后阶段提供一键打开的文件清单，**完全由 CLI 自动化完成，不消耗 Agent Token**。

```mermaid
flowchart LR
    A["task finish"] --> B["_discover_task_outputs()<br/>自动扫描工作项与产物目录"]
    B --> C["过滤内部控制文件<br/>(plan.json / task-events.json 等)"]
    C --> D["_infer_output_purpose()<br/>按类型推断文件用途"]
    D --> E["写入 output 阶段事件<br/>+ 保存 delivery.json"]
    E --> F["胶囊展示可点击产物列表<br/>点击直接调用系统打开"]
```

- **后台运行逻辑**：
  1. **自动扫描与过滤**：`_discover_task_outputs()` 在任务收尾时扫描工作项目录，自动排除框架内部文件（`item.json`、`spec.json`、`decisions.json`、`plan.json`、`task-events.json`、`capsule-live.jsonl`、`delivery.json` 等）。
  2. **按需生成阶段**：仅当存在真实业务产物时，自动追加 `output` 阶段并附带文件扩展名、路径、来源与推断用途；无产物时不展示空阶段。
  3. **交付清单一览**：`pbi_task_runtime.save_manifest()` 汇总模型变更、对账结果、视觉签收状态与产物路径，落盘为 `delivery.json`。

---

## 4. 后台通信与桌面 Hub 运行机制

### 4.1 单实例 IPC + JSONL Spool + Protocol v2 消费回执

CLI 是短生命周期进程，桌面胶囊（`pbi_capsule_qt.py`）是独立常驻的 PySide6 + QWebEngineView 进程，两者通过以下机制解耦通信：

```mermaid
sequenceDiagram
    participant CLI as pbi_workbench.py (短进程)
    participant FS as capsule-live.jsonl & ready_file
    participant IPC as QLocalServer (pbi-workbench-hub-v2)
    participant HUB as WorkbenchHubWindow (Qt 常驻进程)

    CLI->>IPC: 尝试连接单实例 Socket 并发送任务 payload
    alt Hub 未运行
        CLI->>HUB: pythonw.exe 无黑框拉起新进程
        HUB->>IPC: 监听 QLocalServer
    else Hub 已运行
        IPC->>HUB: register_task(payload)
    end
    HUB->>HUB: 渲染 WebEngine 页面并确认窗口可见
    HUB->>FS: 原子写入 ready_file (visible=true, protocol=2, token)
    CLI->>FS: 校验回执匹配后立即退出 (stdout 保持纯 JSON)
    loop 任务执行期间
        CLI->>FS: 追加事件行到 capsule-live.jsonl
        HUB->>FS: 每 350ms 按 file_offset 增量读取新事件
        HUB->>HUB: 更新液态进度 / 图标状态 / 推送 WebChannel
    end
```

### 4.2 跨项目历史自动发现与原地重启

- **持久化状态文件**：`~/.pbi-workbench/hub-state.json` 统一保存 `workspaces`（历史项目工作区列表）、`archived`、`hidden`、`theme`、`edge_dock`。
- **启动自动扫描**：Hub 启动时调用 `_scan_all_known_workspaces()`，自动扫描已记忆的 `workspaces` 及同级工作目录下的所有 `*/PBI AI Workbench/work-items`；不同项目若出现同名 `REQ-xxx` 编号自动按父目录隔离 key，展开工作台后在 **「已归档」** 页签 + **「全部项目 ▾」** 菜单即可跨项目检索。
- **原地重启（`_restart_hub`）**：点击托盘菜单或顶栏「重启工作台」时，先保存 `ui_state`、关闭 `QLocalServer` 释放单实例锁、隐藏托盘，再以 `DETACHED_PROCESS` 原样拉起新进程并退出旧进程。

### 4.3 界面与图标设计规范

- **三形态切换**：展开工作台（多任务卡片 + 阶段轨道 + 步骤详情 + DAX 放大审查）↔ 收起液态胶囊（顶部汇总 + 活跃卡片极简清单）↔ 桌面侧边 3D 圆柱吸附条。
- **视觉图标化（悬停 Tooltip 显示完整中文）**：
  - **模型/报表步骤**：Power BI Desktop 风格主对象图标（计算器、双层计算组、表、列、折线关系、阶梯层级等）+ **右上角 Fluent 紧凑操作角标**（绿 `+` 新增 / 蓝 `✎` 修改 / 红 `×` 删除；临时增补在右下角叠加琥珀星标）。
  - **全局状态与等级**：Fluent 双色无框语义图标覆盖复杂度等级、执行模式、顶栏汇总、任务状态、步骤状态与 BPA 建议，消除冗余文字标签。

---

## 5. 快速开始

### 5.1 安装依赖（Windows PowerShell）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install PySide6 openpyxl python-docx pytest
```

### 5.2 启动桌面工作台（无需打包，改代码即生效）

- **双击启动（推荐）**：直接双击仓库根目录的 **`启动 PBI Workbench.vbs`**（内部通过 `.venv\Scripts\pythonw.exe` 无黑框启动，永远读取最新源码，无需重建）。
- **命令行启动**：
  ```powershell
  .\.venv\Scripts\python.exe -X utf8 pbi_capsule_qt.py --collapsed
  ```
- **演示模式（合成数据）**：
  ```powershell
  .\.venv\Scripts\python.exe -X utf8 demo_capsule.py
  ```

### 5.3 核心 CLI 速查

| 阶段 | 命令 | 说明 |
|---|---|---|
| 初始化 | `python -X utf8 pbi_workbench.py init <project> <materials> [workspace] --pbip <file.pbip>` | 创建隔离工作区并登记 PBIP 与材料目录 |
| 门禁与索引 | `python -X utf8 pbi_workbench.py refresh <workspace> [--status]` | `--status` 只读检查；不带参数执行增量索引刷新 |
| 建档与启动 | `python -X utf8 pbi_workbench.py task start --workspace <workspace> --item <ITEM_ID> --title <标题> --task-mode real --complexity complex` | 锁定模式、启动主胶囊并校验 Protocol v2 可见回执 |
| 检索与校验 | `python -X utf8 pbi_workbench.py context <workspace> <ITEM_ID> <关键词...>` / `validate ...` | 提取材料证据与静态血缘，校验 `spec.json` 与 `decisions.json` |
| 计划同步 | `python -X utf8 pbi_workbench.py capsule --workspace <workspace> --item <ITEM_ID> --sync-plan` | 将 `plan.json` 推送到主胶囊驱动步骤树 |
| 模型执行 | `python -X utf8 pbi_workbench.py apply-plan <workspace> <ITEM_ID> [--live]` | 内置 TE2 执行器（仅限纯度量计划；非度量走已选外部工具链） |
| 查询与对账 | `python -X utf8 pbi_workbench.py run-dax ...` / `reconcile ...` / `diff-inventory ...` | `dscmd` 查询导出、CSV 容差对账、PBIP 断链对比 |
| 生命周期 | `python -X utf8 pbi_workbench.py task pause\|stop\|mode\|finish --workspace <workspace> --item <ITEM_ID>` | 控制任务状态（暂停后用 `task start` 恢复），`finish` 自动扫描产出生成 `delivery.json` |

---

## 6. Workspace 目录结构

```text
<workspace>/
├── workspace.json                      # PBIP、材料路径与项目元信息
├── sources/manifest.json               # 材料文件增量哈希清单
├── index/
│   ├── materials/                      # 材料解析缓存
│   └── powerbi/
│       ├── inventory.json              # PBIP / TMDL / PBIR 静态清单
│       └── inventory.baseline.json     # 改前基线（供 diff-inventory 对比）
└── work-items/<ITEM_ID>/
    ├── item.json                       # 工作项元数据与复杂度
    ├── spec.json                       # 范围、验收标准与 visual_verified 签收标记
    ├── decisions.json                  # 待确认口径与审批记录
    ├── context.md                      # 检索命中的材料证据与静态影响面
    ├── plan.json                       # 原子变更计划树（含 13 类 PBI 对象与 DAX）
    ├── capsule-live.jsonl              # 实时 JSONL 事件流（供 Qt Hub 增量轮询）
    ├── task-events.json                # 完整事件归档（支持随时回放）
    ├── delivery.json                   # 最终交付清单与自动发现的产物列表
    ├── checks/                         # DAX 查询导出与对账结果 CSV
    └── runs/                           # 历次运行快照
```

---

## 7. 能力边界与安全红线

| 边界项 | 说明 |
|---|---|
| **不直接发布 / 不自建视觉** | 不发布到 Power BI Service；视觉对象由用户在 Desktop 亲自创建，Workbench 不擅自新建视觉 |
| **内置执行器范围** | `apply-plan` 的 TE2 执行器仅支持纯度量；表、列、关系、计算组等非度量对象需使用已批准的外部工具链（如 Power BI Authoring MCP）串行执行 |
| **诚实交付** | 静态检查、契约校验与模拟完成均不等价于引擎验证或视觉验收；未在 Desktop 核验签收保持 `visual_verified: false` |
| **异常即停** | 胶囊异常、回执失败或工具报错时立即停止后续业务写入，保留事件流与错误现场，不用 `--force` 掩盖问题 |
