# PBI AI Workbench 开发文档

> 读者：接手本项目的开发者或开发型 Agent。
> 配套文档：`README.md`（使用上手）、`docs/CAPSULE_TOOL_GUIDE.md`（工具说明与运维视角）。
> 本文保留早期架构参考，部分实现描述已过时。当前任务模式、停止门禁、Qt 回执及测试隔离见 [TASK_RUNTIME.md](TASK_RUNTIME.md)。执行规则仅以 [仓库工作流](../SKILL.md) 为准。

## 1. 系统架构

```
┌─────────────┐   事件(JSONL, 管道)   ┌──────────────────┐
│ pbi_workbench│ ───────────────────▶ │  pbi_capsule.py   │
│ (CLI, 编排)  │                       │  (NSPanel 渲染)   │
└──────┬──────┘                       └────────▲─────────┘
       │ ProgressBus                            │ 控制文件(.jsonl)
       ▼                                        │
┌──────────────────────────────────────────────┴─────┐
│ 磁盘 = 唯一真相：workspace.json / item.json /       │
│ spec.json / decisions.json / plan.json /           │
│ task-events.json / runs/<RUN>/run.json             │
└────────────────────────────────────────────────────┘
```

三条铁律：
1. **文件是唯一真相**。Agent 与 UI 都不持有核心状态；进程随时可被杀死并从文件恢复。
2. **共享模型无依赖**。`pbi_progress_model.py` 不 import AppKit/tkinter，CLI 与胶囊共用同一套状态语义，保证"CLI 记账 = 界面显示"。
3. **胶囊是独立进程**。CLI 发完事件即退出，胶囊驻留屏幕；二者通过管道（下行事件）与控制文件（上行指令）通信。

## 2. 代码地图

| 文件 | 职责 | 关键入口 |
|---|---|---|
| `pbi_workbench.py` | CLI 薄壳：命令解析/编排/PBIP 扫描/对账/证据门禁/Agent 网关；文档读写与配置/事件/计划读取委托 `core/` | `init/refresh/new_item/context/validate_item/reconcile/run_task/evidence/gateway/capsule/ProgressBus/_execute_command/main` |
| `core/` | L3 核心（M1~M5a）：schema 常量、原子写、配置加载、事件原语与统一解包、计划接口、证据采集与门禁、Agent 网关；**不 import 任何 UI 库** | `schema.SCHEMA_VERSION`、`fs.atomic_write/read_json`、`config.load_workspace_config`、`events.read_events/fold_events/unwrap_event/parse_sse_lines/extract_events_from_text/read_event_stream`、`plan.load_plan/validate_plan`、`evidence.collect_evidence/reconcile_row_counts`、`gates.evaluate_evidence_gate`、`gateway.AgentGateway/create_http_server` |
| `pbi_progress_model.py` | UI 无关的共享状态、协议与 M5a/M5b 事件/多任务模型 | `CapsuleModel`、`MultiTaskCapsuleModel`、`GatewayEventFollower`、`load_replay_events`、`resolve_autoclose_seconds`、`PHASE_ORDER`、`control_id_for/prepare_control/iter_controls` |
| `pbi_capsule_qt.py` | Windows/跨平台 Qt WebEngine 多任务胶囊 Hub（M5a `--follow`/`--replay`、M5b 同屏切换与 30s 自动关闭）；取代早期 `pbi_capsule.py`/`pbi_capsule_win.py` | `TaskSession`、`WorkbenchHubWindow`、`select_task`、`_drain_followers`、`_refresh_autoclose` |
| `pbi_capsule_launcher.py` | 轻量独立回放启动器（通过 `load_replay_events` 打开 `task-events.json` 或 gateway 导出） | `main` |
| `pbi_task_runtime.py` | 任务模式状态机（`real/simulation/repair`）、停止门禁与文件写锁 | `assert_model_write_allowed`、`model_writer_lock`、`delivery_manifest` |
| `tests/` | pytest 套件（原测试 + 20 份 CLI golden + `test_core.py` + `test_m2/m3/m4/m5a/m5b.py`） | `conftest.build_workspace`、`test_progress_model.py`、`baseline/test_cli_snapshots.py`、`test_core.py` |
| `SKILL.md` & `references/` | Agent 工作流规范（含度量组织与描述规范） | 路由入口 + 6 份参考文档 |
| `.github/workflows/` | CI：pytest 矩阵 3.9(钉 ubuntu-22.04)/3.13/3.15 | — |

`pbi_workbench.py` 内部分层（自上而下）：常量与工具函数（`read_json/write` 原子写）→ `ProgressBus` → 扫描与索引（`inventory/refresh`）→ 契约（`SCHEMAS/validate_item`）→ 检索（`context`）→ 对账（`reconcile/_check_detail`）→ 编排（`run_task/_emit_plan/_resolve_plan_step_id`）→ UI 编排（`run_with_progress_window/start_capsule_process/_capsule_command`）→ `main`。

## 3. 数据契约

### 3.0 schema_version 占位（M0）

`workspace.json / item.json / plan.json / task-events.json` 顶层写入 `schema_version: 1`（占位值，M0/M1 均为 1；不是 v2 的 2）。读取端一律宽松：无该字段的旧文件照常读取，不改变任何行为；`core.schema.is_supported` 只做声明，不参与门禁。`plan.json` 仍由 Agent/Skill 生成，CLI 只读（`core.plan.load_plan`）。

### 3.1 工作区目录

```
<workspace>/
├── workspace.json            # version/project/materials/pbip
├── sources/manifest.json     # 材料指纹（sha256+extractor）
├── index/materials/*.json    # 按路径哈希命名的抽取缓存
├── index/powerbi/inventory.json
├── work-items/<ID>/          # ID 格式 (REQ|CHG|BUG|REC)-[0-9]{3,}
│   ├── item.json             # id/title/status/created（不可变锚点）
│   ├── spec.json             # 契约：status/model_changes/filters_and_scope/
│   │                         #         visuals/acceptance_checks/visual_verified
│   ├── decisions.json        # confirmed/pending
│   ├── context.md            # 证据检索产出
│   ├── plan.json             # [开发中] 计划树（见 3.2）
│   ├── task-events.json      # 事件存档（见 §4）
│   ├── checks/  runs/<RUN>/  # run.json + comparison.json
│   ├── evidence/             # [M3] manifest.json / query-results.json / refresh-log.json / row-count-reconcile.json / gate-report.json
│   ├── gateway-task.json     # [M4] Agent 网关任务元数据与终态摘要
├── releases/
```

门禁：`init` 仅接受空目录、workspace 必须在 project/materials 之外、不得位于 git 仓库内；`new_item` 对已存在目录直接失败；`refresh` 重写索引与 manifest，**永不覆盖** `spec.json/decisions.json`。

### 3.2 plan.json（计划树）

由 Agent/Skill 依据需求字典、spec/decisions、材料与 UI 原型生成；CLI 只读取与校验，不生成。

```json
{
  "version": 1, "item": "REC-001", "plan_ver": 1,
  "work_items": [
    {"id": "WI-02", "phase": "mcp", "title": "新增度量",
     "categories": [
       {"id": "C01", "root": "Sales", "name": "Sales Base",
        "steps": [
          {"id": "M001", "name": "Sales[Total GMV]", "action": "新增",
           "description": "销售额合计"}
        ]}
     ]}
  ]
}
```

字段约定：
- `work_items[].phase`：归属五阶段之一（init/refresh/mcp/check/visual），决定渲染位置。
- `categories[].root`：Display Folder 根（业务域，如 `Sales`）；缺省时 category 直接挂在工作项下。
- `steps[].action`：新增/修改/删除；`description`：一句话业务口径，**不写页面用途、不写实现**。
- `plan_ver`：每次计划变更递增；多轮重跑按 `(round, plan_ver)` 隔离。
- 组织规范（分层语言、命名、description）见 `references/modeling.md`。

## 4. 事件协议

### 4.1 生命周期事件（ProgressBus 发出）

| 事件 | 关键字段 | 说明 |
|---|---|---|
| `task_started` | task/workspace/item/title | title 取 `item.json` 的 title，胶囊 Title 由此渲染 |
| `goal_planned` | goal(整个 plan 文档) | 计划下发 |
| `work_item_planned` | work_item, phase | 首个计划工作项自动展开其所属阶段 |
| `category_planned` | category(含 work_item_id) | 触发 root 展开状态注册 |
| `step_planned` | step(含 work_item_id/category_id) | 步骤默认 `pending` |
| `phase_started/done/failed/manual` | phase/round/elapsed_seconds/detail | `_check_detail` 提供口径/分指标/gap 行 |
| `step_started/done/failed/manual` | step_id, detail, reason | MCP 变更映射到计划叶子后回写 |
| `evidence_collected` | evidence (manifest) | [M3] 采集落盘查询结果、刷新日志、行数对账及 SHA-256 清单 |
| `gate_passed` / `gate_failed` | gate (report), reason | [M3] 收尾门禁校验结果；缺证据/对账失败时伴随 `phase_failed(gate)` 与 `task_finished(ok=false)` |
| `task_finished` | ok/reason | 冻结总耗时 |
| `toggle_phase` / `toggle_node` | phase / node | 控制事件（见 §6） |

事件同时写三处：内存 sink（存档用）、管道 writer（胶囊实时渲染）、`task-events.json`（实时落盘）。**落盘规则：除 `phase_progress` 外全部实时写**——`phase_progress` 量大且只影响中间百分比，仅在任务结束随全量事件写入，避免高频重写文件。

### 4.2 run_task 的事件顺序

```
task_started → [若 plan.json 存在] goal_planned → work_item/category/step_planned…
→ phase_started(init)      # workspace.json 存在时 mode=reuse_existing，不重复 init
→ phase_started(refresh)
→ 每轮: round_started → phase_started(mcp) → step_started×N → phase_done → step_done×N
        → phase_started(check) → pass: phase_done / fail: phase_failed（下一轮）
→ phase_started(visual) → phase_manual("visual_verified=false")   # 人工核验，永不为绿勾
→ task_finished
```

要点：
- MCP 变更→计划叶子映射在 `_resolve_plan_step_id`：对 `target` 与计划的 id/name/target 做归一化（去非中英数字）后互相包含匹配，未命中回退 `change.id/target`。
- 异常兜底为 `Exception`（对账类错误会带 `reason` 落入 `task-events.json.failure`）。
- 退出码：`run` 0/1；`reconcile` pass=0 fail=1 not_comparable=2 error=3；`validate`、`diff-inventory`、`capsule` 0/1；参数与环境错误 2。

## 5. 计划树与渲染约定（CapsuleModel）

### 5.1 树形结构与节点 id

`CapsuleModel.rows()` 产出扁平行列表，`TreeView` 按 `ROW_H` 自绘。阶段行为 level 0，展开后逐层 +13px 缩进。**渲染时节点 id = 父路径 + "/" + 本地 id**：

| 层级 | 本地 id | 渲染后示例 |
|---|---|---|
| 阶段 | `phase:<name>` | `phase:mcp` |
| 工作项 | `wi:<ID>` | `phase:mcp/wi:WI-02` |
| 根文件夹 | `root:<名称>` | `phase:mcp/wi:WI-02/root:Sales` |
| 门类 | `cat:<ID>` | `…/root:Sales/cat:C01` |
| 步骤 | `step:<ID>` | `…/cat:C01/step:M001` |
| 轮次组 | `rounds` | `phase:check/rounds` |

结构断言（`test_plan_tree_structure_has_no_cycles`）固定：`_plan_nodes_for(phase)` 顶层**只允许 wi 节点**，且全树走查 id 不得重复（环检测）。**修改树形渲染必须跑此测试并在真机看效果**——曾有循环变量覆盖返回列表导致 wi 节点进入自身子树形成环，label 级断言测不出来。

### 5.2 展开状态约定

- `expanded` 集合存**渲染后完整 id**；`toggle_phase` 只作用于 level 0 的阶段行（`handle_tree_click` 用 `level==0` 判定——非阶段行的 id 同样以 `phase:` 开头，勿改回 `startswith` 判定，曾因此产生脏 key 使点击失效）。
- 自动展开：首个计划工作项所属阶段、每次 `phase_started`、失败阶段及其轮次组、计划根文件夹（root 节点）。工作项与门类默认折叠。
- 失败标记同时展开 `phase:<p>` 与 `phase:<p>/rounds`。

### 5.3 状态语义

| 状态 | 符号 | tone | 计入完成数 |
|---|---|---|---|
| done | ✓ | done | 是 |
| running | ◐ | run | 否 |
| fail | ✗ | fail | 是（进度走满但整体失败） |
| manual | ◌ | manual | 是（进度走满，但不算通过；状态行另报"N 项待人工确认"） |
| pending | ○ | pending | 否 |

父节点状态取该阶段最新事件；`status_line` 附加"曾失败：第 N 轮 xxx"（历史按 `(phase, round)` 保留）。`visual` 阶段发 `phase_manual`，`visual_verified=false` 永不画绿勾（画 `◌`）。总耗时在 `task_finished` 后冻结（`finished_at` 固定，`elapsed()` 不再增长）；成功默认 30s 自动关闭（`PBI_CAPSULE_AUTOCLOSE=0` 常驻）。M5b 新增 UI 无关多任务模型 `MultiTaskCapsuleModel` 与 `resolve_autoclose_seconds()`，浮窗同屏展示多个 gateway 任务、高亮当前任务并支持点选切换。

### 5.4 事件应用（`CapsuleModel.apply`）

纯函数式叠加：`task_started` 重置计划/步骤/展开集合；`goal_planned` 置 `plan`；`work_item_planned` 注册工作项并 `_register_nested`（嵌套的 categories/steps 同样注册，`categories` 以 `(work_item_id, id)` 为 key 去重，`steps` 以 step_id 去重）；step 事件更新 `step_states`。**新增事件类型时必须同时更新 `apply` 与 `rows()`，并补结构断言测试。**

## 6. 控制通道与回放

**跨平台传输与统一事件源**（M2 / M5a）：`core/events.py` 提供 `unwrap_event / parse_sse_lines / extract_events_from_text / read_event_stream`，统一解析原始事件、v2 `core.events.envelope`、JSON-RPC 2.0 `task.event` 通知、NDJSON 与 SSE 帧。`pbi_progress_model.py` 提供 `load_replay_events` 与 `GatewayEventFollower`，支持 `--replay` 直接回放 M4 Gateway 导出事件，以及 `--follow <gateway源>`（HTTP/SSE、JSON-RPC stdio、文件、工作区）跟随实时流。任何平台缺 GUI 依赖或非 TTY 时都降级 stderr 行，不影响 CLI 输出。

- 通道文件：`~/.pbi-workbench/capsules/<control_id>.jsonl`（上行指令）+ `.json`（manifest）+ `.log`（胶囊 stderr）。
- `control_id_for(command, workspace, item, pid)`：sha1 前 12 位，保证同命令同工作项可寻址。
- `iter_controls()` 按 pid 存活过滤；`_capsule_command` 支持按 `--workspace/--item/--task` 过滤后向 `.jsonl` 追加 `toggle_phase` 事件，胶囊端 `tail_control` 线程轮询消费。
- 回放与跟随：`capsule --replay <file>` 支持 `task-events.json` 及 gateway 导出的 JSON/JSONL/SSE；`capsule --follow <source>` 实时跟随 M4 Agent Gateway 事件流。
- 清理：Esc 与 ✕ 走 `controller._terminate()` → `cleanup_control` 删 manifest；`.jsonl/.log` 目前靠手动清理 `[规划中]`。

## 7. UI 实现要点（pbi_capsule.py）

- 窗口：borderless NSPanel，`NSFloatingWindowLevel`（非 ScreenSaver 级，避免遮挡系统弹层），`CanJoinAllSpaces`，按 `visibleFrame` 定位右上角，`MovableByWindowBackground`。
- 主循环：`NSTimer 0.15s → tick_`；tick 内 `apply` 队列事件后仅在 `dirty` 时 `rebuild`。**`rebuild` 有异常保护（traceback 到 stderr 日志），坏事件不得杀死 UI 循环**；同理任何新渲染代码不得在 `apply` 内抛异常。
- 点击：`TreeView.mouseUp_ → handle_tree_click`：先看 `open_path`（存在则 `NSWorkspace` 打开产物，如 run.json/comparison.json），再按 §5.2 规则 toggle。
- 快捷键：Esc 关闭（清理 manifest）、⌘C 复制 `model.summary_text()`。
- 尺寸：WIDTH=340，HEADER_H=100，FOOTER_H=10，树区最大 560-100-10；内容高=`len(rows())*17`，超出滚动。
- debug：`PBI_CAPSULE_DEBUG=1` 将 frame/level 写入 `<tmpdir>/capsule_position_<pid>.txt`。

## 8. 开发工作流

1. **环境**：`.venv`（py3.9 亦可跑，CI 矩阵覆盖 3.9/3.13/3.15）。根目录 `pytest.ini` 已配置 `pythonpath = .`，本地裸跑 `python -m pytest tests/ -q` 可直接解析顶层模块。安装 PyObjC/PySide6 仅影响胶囊，缺失自动降级 stderr 行。
2. **测试**：`python -m pytest tests/ -q --basetemp=/tmp/pbiwb-basetemp`。包含原测试、`tests/baseline/` 19 例 CLI 快照（20 份 golden）、`test_core.py` 及 M3/M4/M5a/M5b 测试。**树形/层级改动必须包含结构断言**；CLI 断言不要写绝对路径（CI 矩阵会挂，曾用 `/Users/yuanbo/...` 翻车）。CLI 输出快照在 `tests/baseline/snapshots/`，靠 `PBIWB_RECORD_SNAPSHOTS=1` 重录；M1 后已验证 11 个命令输出与 git HEAD 的 v1 逐字节一致。沙箱/仓库内临时目录会触发 `init` 的 git 门禁，跑测试用 `--basetemp=/tmp/pbiwb-basetemp`。
   - **core 分层纪律**：`core/` 只能依赖标准库与 `pbi_progress_model`，禁止 import AppKit/tkinter/PySide6，禁止直接读 PBIP 文件；CLI 侧的 `read_json/write/config/_load_plan` 是 core 的 v1 兼容别名，改它们等于改 core。
3. **真机验证**（改胶囊/模型后必做）：
   - 重启演示进程——**已运行的胶囊不会加载新代码**；
   - 胶囊 stderr 必须落文件（构造 Popen 时 `stderr=open(log)`），禁止 DEVNULL；
   - 点击折叠验证可仿照 `/tmp/pbi_toggle_check.py` 的模式：同进程 `build_ui → 喂事件 → 构造 FakeEvent(window 坐标) → handle_tree_click`，断言 `expanded` 前后变化与 `hitTest_` 命中。
4. **CI**：push 触发三矩阵；本机代理对 GitHub HTTPS 偶发 `HTTP2 framing layer` 错误，用 `git -c http.version=HTTP/1.1 push origin main` 兜底。提交信息用英文 conventional commits（feat/fix/docs/ci）。
5. **演示数据纪律**：demo 的 title 与 plan 必须一致（曾出现"标题 10 个度量、计划 6 个"的自相矛盾）；演示事件中的 changes 必须是 list 且 id 对齐计划叶子。

## 9. 扩展指南

- **新增阶段**：`PHASE_LABELS/PHASE_ORDER` 加条目 → 如需专属详情面板，注册 `PHASE_BUILDERS`（入参 detail，输出节点 dict，支持 `note[]` 与 `open_path`）→ `run_task` 中按序 `phase_started/done` → 补 `_touch_phase` 顺序测试（计划事件先注册后续阶段时，refresh 等仍须保持规范序——`_touch_phase` 已按 PHASE_ORDER 插入，勿改回 append）。
- **新增事件类型**：`ProgressBus` 加发射方法 → `CapsuleModel.apply` 加分支 → `rows()`/`status_line` 消费 → 结构断言测试 → 更新本文 §4 表。
- **plan.json 演进**：改字段必须升 `version` 并兼容旧文档渲染；CLI 当前不做强校验 `[规划中]`，schema 校验落地时走 `validate_item` 同款错误清单模式。
- **新增 CLI 命令**：`main` 加子解析器 → `_execute_command` 分支 → 若需胶囊，走 `run_with_progress_window(command, func, success_check, workspace, item)`；**argparse 子命令选项名不得叫 `--command`**（会覆盖子命令字段 `command`，曾致 capsule 被误判为 run）。
- **新增对账指标/容差语义**：改 `reconcile` → `run.json` summary 必须新增字段 → `_check_detail` 透出 → 胶囊 check_children 展示。

## 10. 已知坑与工程约定（踩过的，勿重蹈）

1. 树形渲染的循环变量覆盖返回列表 → 环式无限嵌套（§5.1 有结构断言兜底）。
2. 非阶段行 id 以 `phase:` 开头，`startswith` 判定会让工作项点击失效（§5.2）。
3. argparse 子命令选项 `--command` 覆盖子命令字段（§9）。
4. `mcp_children` 假设 `changes` 为 list——对外部输入做防御（dict/None 均安全），异常发生处必须可降级而非中断循环。
5. 测试/文档禁用绝对用户路径；CI 在陌生检出目录运行。
6. 改共享模型或胶囊代码后，演示/联调进程必须重启；capsule stderr 落盘以便事后定位。
7. `task-events.json` 是 JSON 文档（`{version, created, failure, events[]}`），不是 JSONL；回放加载器按此解析。
8. Workbench 永不修改真实 PBIP/TMDL/PBIR、不执行 DAX；模型改动经 Authoring MCP，由事件如实登记（`description` 里注明"登记不代表实测"）。
9. 人工核验阶段在数据层即 `phase_manual`，任何 UI 不得将其渲染为完成/通过。
10. 文档三件套分工：README（上手）/ CAPSULE_TOOL_GUIDE（使用与运维）/ 本文（开发）。行为变更时三份都要同步。
