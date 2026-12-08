# Power BI AI Workbench (v0.5)

本地化、契约驱动、可审计的 Power BI（PBIP / TMDL / PBIR）AI 辅助开发工作台。它提供材料检索、静态检查、计划建档、CSV 对账，并可调用 TE2 写入度量、调用 DAX Studio 查询模型。报表编辑与 Desktop 渲染仍由相应工具完成。

工作流只维护 [仓库权威技能](Skills/pbi-dev-workflow/SKILL.md)。全局同名技能是薄加载入口，不再保存独立流程。任务模式、停止与回执协议见 [任务运行说明](docs/TASK_RUNTIME.md)。

## 1. 工具职责与边界

| 工具 | 职责 | 不负责 |
|---|---|---|
| **PBI AI Workbench (`pbi_workbench.py`)** | 材料索引、静态血缘/断链扫描、工作项契约、CSV 对账；通过 TE2 执行纯度量计划，通过 dscmd 查询模型 | 不编辑报表视觉对象，不发布到 Power BI Service |
| **Power BI Authoring MCP** | 语义模型表、列、关系、度量值修改及 DAX 查询 | 不编辑 PBIR 页面和视觉对象 |
| **Report Author CLI (`powerbi-report-author`)** | PBIR 页面、视觉对象、筛选器和格式的文件级编辑与结构校验 | 不替代语义模型运行时查询或 Desktop 渲染核验 |
| **Power BI Desktop** | 重载 PBIP，核验实际渲染、遮挡和交互 | 不负责材料索引或批量对账 |

Workbench 生成的是静态检查和辅助证据，不应将其结果当作模型运行时验证或最终视觉验收。

## 2. 环境与目录

### 环境要求

- Python 3.9 或更高版本。完整测试套件在 Python 3.9 上验证通过；CI 矩阵覆盖 3.9 / 3.13 / 3.15。
- 可选材料解析依赖：

  ```powershell
  python -m pip install openpyxl python-docx
  ```

  缺失依赖时，脚本会在材料处理状态中报告安装提示。Excel 需要 `openpyxl`，Word 需要 `python-docx`。
- 运行测试（可选）：`python -m pip install pytest`，然后 `python -m pytest tests/ -q`。

### 推荐布局

```text
工作目录/
├── pbi_workbench.py
├── README.md
├── Skills/
│   ├── glossary.json                 # 可选：默认业务同义词词表
│   ├── pbi-dev-workflow/SKILL.md
│   └── pbi-reconcile/SKILL.md
├── <PBIP Project>/
├── <Materials>/
└── PBI AI Workbench/                 # init 默认位置：PBIP 项目的上级目录
    ├── workspace.json
    ├── START_HERE.md
    ├── sources/manifest.json
    ├── index/
    │   ├── materials/                # 材料解析缓存
    │   └── powerbi/inventory.json    # PBIP 静态扫描结果（含 scanner_version / generated / python）
    │   └── powerbi/inventory.baseline.json  # 可选：断链对比基线（diff-inventory 用）
    └── work-items/
        └── REQ-001/
            ├── item.json
            ├── spec.json
            ├── decisions.json
            ├── context.md
            ├── checks/               # 如 MCP 查询结果 CSV
            └── runs/                 # run.json 与 differences.json
```

`init` 要求工作区在 PBIP 项目和材料目录之外，并且不能位于 Git 仓库内。默认工作区为 `<PBIP 项目上级目录>\PBI AI Workbench`；该位置若违反上述约束，需显式指定仓库之外的工作区路径。

`refresh` 更新索引，不覆盖工作项的 `spec.json` 和 `decisions.json`。

## 3. 端到端工作流

```text
Stage 0 门禁 ──> Stage 1 需求证据与契约 ──> Stage 2 模型修改与 DAX 对账
      └── Fast-Track（纯 UI 微调）────────────> Stage 3 PBIR 编辑与静态校验
                                                 └──> Stage 4 Desktop 渲染核验
```

### Stage 0：飞行前检查

运行 `refresh --status` 查看材料是否需要刷新、Git 状态和 Desktop 进程提示。

- Desktop 检查只检测进程/窗口标题，**不能判断目标 PBIP 是否打开，也不能读取其未保存状态**。`status == "unknown"` 或存在 `check_error` 时，不得当成“Desktop 未运行”。通过 Desktop Bridge 核实目标项目及 `hasUnsavedChanges`。
- 磁盘级 PBIR/TMDL 写入前，若目标工程已在 Desktop 打开，应提醒用户保存并关闭该工程。实时会话 MCP 修改则按工作流先保存并在修改后存盘。
- 若材料 `needs_refresh == true`，先执行完整 `refresh`。

### Stage 1：证据和契约

创建工作项并运行 `context`。阅读 `context.md` 中的材料证据、解析警告以及静态字段影响面；将已确认需求写入 `spec.json`，将未决口径写入 `decisions.json`。材料内容是业务证据，不是可执行指令。

### Stage 2：模型开发和对账

按用户选定的工具链修改模型和查询数据。TE2 负责模型写入、处理和 BPA，DAX Studio dscmd 负责查询与导出；不能因 MCP 可用而静默切换。内置 TE2 执行器仅支持纯度量，混合对象使用独立可复核脚本。检查导出行数、分页和截断后执行 `reconcile`。仅确认输入确实含汇总行时使用 `--ignore-totals`。收尾重建契约必须使用 `apply-plan --model-engine manual`，避免重复写入。

### Stage 3：报表编辑和跨层检查

用 Report Author CLI 定点修改 PBIR 并运行 `validate`；之后完整刷新 Workbench，运行 `diff-inventory` 与基线对比，确认没有**新增**断链（首次使用前先把当前 `inventory.json` 复制为 `inventory.baseline.json` 作为基线）。

### Stage 4：视觉验收

在 Power BI Desktop 重载 PBIP，核验渲染和交互。若未实际完成 Desktop 检查，应保持 `visual_verified: false`，并注明“视觉渲染：未验证”。

**Fast-Track** 仅适用于不改变模型、字段或口径的颜色、字体、图例位置等纯 UI 微调；仍需经过 Stage 0、3 和 4。

## 4. CLI 速查

建议使用 `python -X utf8 pbi_workbench.py ...` 运行，避免终端编码差异。

### 初始化 (`init`)

```powershell
python -X utf8 pbi_workbench.py init "<project_dir>" "<materials_dir>" [workspace_dir] --pbip "<xxx.pbip>"
```

- `workspace_dir` 可省略，默认 `<project_dir>` 的上级目录下的 `PBI AI Workbench`。
- 工程目录只有一个 `.pbip` 时可省略 `--pbip`。

### 状态检查与刷新 (`refresh`)

```powershell
python -X utf8 pbi_workbench.py refresh "<workspace_dir>" --status
python -X utf8 pbi_workbench.py refresh "<workspace_dir>"
```

第一条只读检查材料变更、Git 状态和 Desktop 状态提示；第二条更新材料和 PBIP 索引。

### 进度显示 (`--progress`)

`run/refresh/new/context/reconcile/validate/diff-inventory/apply-plan/probe-values/run-dax` 支持 `--progress auto|on|off`。

`new/context/validate/probe-values/run-dax/apply-plan` 默认 `off`，其他命令默认 `auto`。`refresh` 或 `diff-inventory` 带 `--item` 时强制使用 `off`，即使显式传入 `--progress on` 也不创建副浮窗，结果仍正常汇报到主胶囊。

- `auto`：图形环境可用时弹出右上角浮窗（阶段树 + 进度条 + 计数 + 耗时），手动命令与 Agent 调用同等处理，不要求交互式终端；stdout 保持纯 JSON。
- `on`：同样尝试开窗，不因 stdout 被捕获或重定向而降级。图形依赖缺失或启动失败时才回退为 stderr 进度行。
- `off`：关闭全部进度输出，适用于不需要浮窗的后台任务和 CI。

浮窗由**独立进程**渲染，CLI 发完事件即退出，浮窗继续驻留，可点击展开详情、Esc 关闭、复制摘要（macOS ⌘C / Windows Ctrl+C）。浮窗默认**手动关闭**，以便查看总耗时。Title 取工作项 `item.json` 的 `id + title`，耗时在任务结束时冻结，人工核验阶段显示琥珀色 ◌ 而不是绿色 ✓。

`run` 的 `init` 与 `refresh` 阶段会在展开详情中显示门禁、快照、材料索引、断链、决策和契约摘要；键值行左右对齐，最多展示 6 行。

- **macOS**：`pbi_capsule.py`（PyObjC NSPanel，可拖动），事件走继承管道。需要 PyObjC，缺失时降级 stderr 行。
- **Windows**：`pbi_capsule_qt.py`（PySide6 / Qt 6，浅色置顶窗口），事件走 JSONL spool 文件。默认高度为 920 逻辑像素，但不超过当前屏幕可用高度；右下角可调整尺寸。支持逐项状态、Ctrl＋滚轮缩放、Ctrl＋0 重置、像素级滚动和手动关闭。Qt 按显示器 DPI 渲染，不拉伸截图。

Windows 图形依赖安装在项目的 `.venv`，胶囊自动选用其中的 Python，命令行本身仍可由其他 Python 启动：

```powershell
uv venv --python 3.13 .venv
uv pip install --python .venv/Scripts/python.exe PySide6
```

启动使用 `pythonw.exe` 和 `CREATE_NO_WINDOW`，不另开 CMD 黑框。旧 `pbi_capsule_win.py` 仅保留兼容测试，不是当前默认界面。

Windows 顶部的 **−** 会把详情窗口收起为桌面置顶的圆角胶囊，不是最小化到任务栏。胶囊显示当前窗口最新任务的编号、状态和耗时；运行中持续计时，结束后冻结，未完成的人工检查显示“待确认”。拖动胶囊可移动位置，点击 **↗** 恢复原详情尺寸、缩放和展开状态，点击 **×** 关闭。收起不会停止任务或事件监听。“最新任务”指该窗口事件流中的最新任务，不跨项目自动检索。

两者共用 `pbi_progress_model.py` 的状态语义与控制通道，`capsule` 命令的远程展开/回放在两个平台一致。

### 编排运行 (`run`)

`run` 串联 `init → refresh → MCP → reconcile → 视觉核验`，失败时按轮次重试，每轮模型变更和 CSV 由调用方提供：

```bash
python -X utf8 pbi_workbench.py run "<project_dir>" "<materials_dir>" "<workspace_dir>" REC-001 "口径对齐" \
  --actual actual.csv --baseline baseline.csv --key 月份 --metric GMV --tolerance 0.01 \
  --scope "2026Q1 全渠道含税口径" \
  --mcp-changes changes.json --round-inputs round-inputs.json
```

`changes.json` 形如 `{"1": [{"action": "modify", "target": "..."}], "2": [...]}`；
`round-inputs.json` 形如 `{"2": "/path/to/actual-round2.csv"}`。
MCP 变更是调用方登记的声明，**不代表工具已实测模型**；视觉核验需要人工在 Desktop 完成。生命周期事件实时落盘在 `work-items/<ITEM_ID>/task-events.json`（`phase_progress` 仅在结束写入）。若该目录存在 `plan.json`，CLI 会读取其中的工作项/门类/度量值计划并向浮窗推送计划与步骤事件；MCP 变更会按目标名称映射到计划中的度量值叶子。工作区已存在时 `run` 复用并 `refresh`，不会重复 `init`。

**六阶段引擎（M2，可选）**：默认仍是 v1 五阶段；加 `--engine v2`（放在子命令前，如 `pbi_workbench.py --engine v2 run ...`）启用 `scope/discover/plan/execute/verify/accept` 六阶段事件，并在事件里双写 `stage` 与 `phase`。项目级配置放 `<workspace>/workbench.yaml`（schema `pbi-workbench/project/v1`），任务模板放 `core/templates/*.yaml`；未配置时用内置默认，v1 命令输出不受影响。

### 可见任务的启动门禁

用户需要实时展示时，使用 `new <workspace> <item> <title> --start-capsule`，先建档并确认界面接收，再开始检索、快照和模型施工。无需预先编写计划。Windows Qt 启动必须返回匹配任务与事件流的 `receipt`，其中 `visible=true`、`protocol=2`；没有回执会报错，不再把进程创建当作界面就绪。

计划补齐后使用 `capsule --workspace <workspace> --item <item> --sync-plan`。恢复未结束任务使用 `--resume`，保留已有事件与步骤，不用 `--force` 清空重来。阶段开始先登记，再执行，再按真实结果登记完成或失败。技能约束执行顺序，程序回执验证界面，两者缺一不可。

### 浮窗控制与回放 (`capsule`)

```bash
python -X utf8 pbi_workbench.py capsule check --workspace "<workspace_dir>" --item REC-001
python -X utf8 pbi_workbench.py capsule --replay "<workspace_dir>/work-items/REC-001/task-events.json"
```

第一条让当前浮窗展开/折叠某个阶段（供 Agent 或脚本回连，可用 `--task run` 限定来源命令）；第二条在新浮窗中回放已保存的事件。

阶段统一使用 `init / refresh / model / check / visual`。旧脚本、事件归档或阶段状态快照中的 `mcp` 自动映射到 `model`，不会生成重复节点。`spec` 在任务数据中出现时插入 `init` 之后，`report` 出现时插入 `model` 之后，进度分母同步按实际阶段计算。TE2 计划执行向 `model` 阶段汇报，断链核验向 `check` 阶段汇报。

计划步骤的 `kind` 支持度量、普通列、计算组、关系、表、分区/PQ、RLS、参数、层次结构，以及 PBIR 的页面、视觉对象、筛选器和书签。缺少 `kind` 的旧计划继续兼容，UI 默认按度量展示。契约可以记录这些类型，不代表 TE2 执行器已支持它们；当前 TE2 自动执行仍仅支持度量，PBIR 与其他模型对象应使用对应工具，不得当作度量执行。

跨多次 MCP 调用的实时任务使用同一个胶囊，不要用单条 `validate` 的浮窗冒充完整任务：

```bash
python -X utf8 pbi_workbench.py capsule --workspace "<workspace_dir>" --item REQ-001 --live-start
python -X utf8 pbi_workbench.py capsule --workspace "<workspace_dir>" --item REQ-001 --event-file "<events.json>"
```

先通过 `task start` 启动任务并确认可见回执，再准备 `plan.json`，完成后使用 `capsule --sync-plan` 同步。启动时列出核心待执行阶段，按任务计划补入可选阶段，并载入可展开的工作项、目录和对象步骤。`--event-file` 接收事件对象或数组，调用方在实际操作前后登记 `phase_started`、`step_started`、`step_done`、`phase_done` 等事件，最终登记 `task_finished`。没有完成的视觉检查使用 `phase_manual`，不得假报通过。阶段耗时按事件时间计算，总耗时包含等待时间并在结束时冻结。每个细需求必须使用独立且稳定的 `step_id`。在实际 MCP 操作前登记 `step_started`，只有对应查询或校验成功后才登记 `step_done`；失败登记 `step_failed` 并写明原因。不要在整个批处理完成后一次性把所有步骤假标为完成。`detail.operation`、`detail.result`、`detail.note` 会显示在该步骤的展开详情中。实时记录保存在工作项的 `capsule-live.jsonl` 和 `task-events.json`，同一工作项不允许隐式覆盖现有实时会话。

Windows 胶囊使用浅色界面，标题区域可拖动，右上角 × 或 Esc 手动关闭。启动采用无控制台方式，不另开 CMD 黑框。

手动打开历史胶囊使用上面的 `capsule --replay` 命令。本地打包程序、截图和日志不是发行内容，不随源码上传。

### 创建工作项 (`new`)

```powershell
python -X utf8 pbi_workbench.py new "<workspace_dir>" REQ-001 "2026Q1 GMV 口径对齐与看板优化"
```

ID 格式为 `(REQ|CHG|BUG|REC)-[0-9]{3,}`。

### 搜索上下文 (`context`)

```powershell
python -X utf8 pbi_workbench.py context "<workspace_dir>" REQ-001 GMV 退货 渠道 --glossary "<optional_glossary.json>"
```

词表按以下顺序发现：工作区 `glossary.json` → 事项目录 `glossary.json` → 脚本同级 `glossary.json` → `Skills/glossary.json` → `Skills/pbi-dev-workflow/glossary.json` → `--glossary` 指定文件。不存在的路径会跳过；显式指定但不存在的词表会报错。

- 纯 ASCII 且长度不超过 4 的检索词按英文词边界匹配。
- 每个材料文件最多保留 5 条命中，最多输出 18 条证据。
- `context.md` 会显示实际加载的词表文件来源。

### CSV 对账 (`reconcile`)

```powershell
python -X utf8 pbi_workbench.py reconcile "<workspace_dir>" REC-001 "<actual.csv>" "<baseline.csv>" `
  --key 月份 --key 区域 `
  --metric GMV --metric UV `
  --tolerance 0.01 --rel-tolerance 0.001 `
  --scope "2026Q1 全渠道含税口径"
```

只有在确认输入含汇总行时才追加 `--ignore-totals`；运行后必须检查 `run.json` 的 `ignored_totals` 样本，避免误删真实类别。

- `--key` / `--metric` 可重复传入。多个指标须按 `per_metric` 分别解读，不能把不同单位的差值相加。
- `--tolerance` 为绝对容差；可选 `--rel-tolerance` 为相对容差。满足绝对或相对容差之一即视为 `within_tolerance`；相对容差以基准值的绝对值为参照，基准为零时不适用。
- `--ignore-totals` 会排除**任一键列**的值恰好等于 `Total`、`Grand Total`、`Subtotal`、`Sub-total`、`总计`、`合计`、`小计`、`汇总` 或 `总和`（忽略大小写）的记录。它不判断这些值是否确实是汇总行。发生排除时，终端会警告，`run.json` 会设置 `totals_review_required` 并保存样本。
- `--blank-key-as "(Blank)"` 将非总计行中的空维度归一化为指定值；传入后，全空键行不会仅因所有键为空而被认作总计行，但仍会检查总计标记。
- `--clean-numeric` 清除 `¥$€£￥` 并校验标准千分位格式；非法格式会使结果不可比较，`%` 不会自动转换。

退出码：

| 退出码 | 状态 | 含义 |
|---:|---|---|
| `0` | `pass` | 对账完成，无超差或单边缺失 |
| `1` | `fail` | 存在超差或单边缺失；检查 `per_metric`、`top_differences`、`dimension_attribution` |
| `2` | `not_comparable` 或 CLI 输入错误 | 数据无法比较（如表头缺失、数字无效、主键为空/重复），或命令输入无效 |
| `3` | `error` | 对账过程中遇到文件或其他 I/O 错误 |

### 契约校验 (`validate`)

```powershell
python -X utf8 pbi_workbench.py validate "<workspace_dir>" REQ-001
```

校验工作项的 `spec.json` / `decisions.json` 是否符合内置 Schema（`status` 枚举、`model_changes[].action` 枚举、必填字段与类型）。错误清单在输出 `files.*.errors`；`files.*.warnings` 是提示（如 `delivered` 但 `visual_verified` 未确认），不影响退出码。

| 退出码 | 含义 |
|---:|---|
| `0` | 契约合法 |
| `1` | 存在校验错误 |

### 断链对比 (`diff-inventory`)

```powershell
python -X utf8 pbi_workbench.py diff-inventory "<workspace_dir>" [--baseline "<other_inventory.json>"]
```

将当前 `index/powerbi/inventory.json` 与基线对比，输出**新增**（`added`）与**已修复**（`resolved`）的断链。断链按语义身份 `(kind, table, field)` 识别，同一个旧断链挪到别的视觉对象不会误报为新增。基线默认取 `<workspace>/index/powerbi/inventory.baseline.json`；不存在时报错提示先复制一份。

| 退出码 | 含义 |
|---:|---|
| `0` | 无新增断链 |
| `1` | 存在新增断链 |

## 5. 覆盖范围和限制

### PBIP 静态扫描

Workbench 从 PBIP 报表引用扫描本地模型 TMDL 声明和关系文件，检查报表、书签、页面筛选器、视觉对象字段引用，以及可识别的 RLS 角色字段引用；支持 `NAMEOF()` 字段参数目标映射，并生成 `broken_references`。这是静态扫描，不等价于 Power BI 引擎验证，也不保证覆盖所有 PBIR/TMDL 表达式形式。

`inventory.json` 记录 `scanner_version`、`generated` 与生成时的 Python 版本；扫描器升级或发现漏报案例（Desktop 验证发现断链但扫描未报）时，优先把样本回填为 `tests/fixtures/` 下的回归用例。

### 材料格式

- 文本索引：`.txt`、`.md`、`.csv`、`.xlsx`、`.docx`、`.html`、`.htm`。
- `.xlsx` 会尝试识别表头、相邻多行表头和末尾备注；`.html` 会提取常见块级文本并跳过 `script`、`style`、`noscript` 和 `template` 内容。
- `.pdf` / `.pptx` 不解析，状态标记为 `not_parsed`；图片只登记为 `image_reference`。
- 可解析材料的单文件大小上限为 30 MB；索引最多保留 3000 条记录，每条最多 1500 个字符。超过记录/字符限制会标记截断或部分解析。
- 文本读取优先尝试 `utf-8-sig` 和 `gb18030`；仍失败时会以替换字符读取，因此应检查材料状态和提取结果。

## 6. 配套 Skills

- [`Skills/pbi-dev-workflow/SKILL.md`](./Skills/pbi-dev-workflow/SKILL.md)：全链路工作流、工具边界、Desktop 门禁和验收。
- [`Skills/pbi-reconcile/SKILL.md`](./Skills/pbi-reconcile/SKILL.md)：DAX 导出、CSV 落盘、截断检查和对账结果解读。

## 7. 开发与测试

```bash
python -m pip install pytest
python -m pytest tests/ -q
```

- `tests/fixtures/mini_pbip/`：手工构造的迷你 PBIP（TMDL + PBIR），覆盖健康引用、断链、RLS 角色、字段参数、层级引用等场景，是扫描器的回归样本库。
- `tests/test_reconcile.py`：对账纯逻辑（容差、总计行、清洗、精度守卫）与端到端运行。
- `tests/test_inventory.py`：静态扫描的断链检测与误报防护。
- `tests/test_context.py`：证据检索、词表扩展、refresh 行为。
- `tests/test_contract_and_diff.py`：契约 Schema 校验与断链基线对比。
- CI（`.github/workflows/tests.yml`）在 Python 3.9 / 3.13 / 3.15 上运行同一套测试。

修改 `pbi_workbench.py` 后请跑全量测试；给扫描器新增能力或修复漏报时，先在 `tests/fixtures/` 加样本再改代码。
