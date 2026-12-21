
---
name: pbi-reconcile
description: Power BI 数据核对与对账专精技能。当指标数值对不上、需要导出 DAX/模型数据、对比报表导出 CSV 与业务源表、排查度量值差异时必须使用；严禁用肉眼估算或临时脚本代替对账。
---

# Power BI 数据对账流程 (DAX Studio dscmd + Workbench reconcile)

本技能用于配合 `pbi_workbench.py` 完成**模型层（DAX）**与**报表层（Visual Export）**的确定性数据核对，覆盖两类核验场景，严禁 AI 用肉眼估算或未留证即宣布校验通过：
- **方向 1（有基准文件）**：存在历史报表导出、Excel 标准答案或源系统导出 CSV 时，走 `run-dax --query-file ... --out-csv` + `reconcile` 完整比对；
- **方向 2（无基准文件，源表自洽核验）**：全新指标无外部答案表时，核对新增 DAX/视觉计算口径 vs 事实表独立直接聚合（底数守恒、占比=100%、切片器分母边界、旧指标零回归），执行 `run-dax --item <ITEM_ID> --check-name "..."` 自动记录到 `checks/self-checks.json` 并点亮胶囊 `check` 阶段，完成后执行 `capsule check --phase-status done --reason "..."` 结案（若经批准使用外部查询同样须用两步打点 `check` 留证）。

默认模型查询链路是 **DAX Studio CLI (`dscmd`)，通过 Workbench 的 `run-dax` 调用**；TE2 用于用户选定时的模型写入，Workbench `reconcile` 负责 CSV 确定性比较。Power BI Authoring MCP 不是默认查询路径，只有用户明确选择或同意切换后才可使用。

> **占位符纪律**：命令中的 `<workspace>`、`<ITEM_ID>`、`<维度列>`、`<actual.csv>` 等尖括号内容是**占位符**，执行前必须替换为真实值；严禁把尖括号或空引号原样贴进终端。

## 1. 准备 `actual.csv` 的两条路径

### 路径 A：模型层对账（推荐，Stage 2 必做）
默认通过 Workbench `run-dax` 调用本机 **DAX Studio CLI (`dscmd`)**。为目标 Desktop 会话传入明确的 `localhost:<端口>`，并直接用 `--query-file` 与 `--out-csv` 一步生成 `work-items/<ITEM_ID>/checks/actual.csv`（内部以 `UTF-8-SIG` 写出；若查询返回 0 行会直接报错拒写空文件）：

```powershell
python -X utf8 pbi_workbench.py run-dax "<workspace>" `
  --query-file "<workspace>\work-items\<ITEM_ID>\checks\query.dax" `
  --out-csv "<workspace>\work-items\<ITEM_ID>\checks\actual.csv" `
  --server "localhost:<端口>"
```

若 `run-dax` 返回 `warnings`（例如检测到 `FORMAT(` 风险），须先核实并消除格式化后再进入对账；若只需命令行临时探测小表，仍可传内联 DAX 字符串而不传 `--out-csv`。

1. **落盘路径与编码**：确认 CSV 表头、列名和行粒度与 `baseline.csv` 一致；Workbench 输出的查询结果是 JSON `rows`，不要把 JSON 文本直接改名为 `.csv`。
2. **截断红线（严禁带病对账）**：核对查询范围、返回行数及任何行数上限/截断迹象；若结果不完整或疑似被截断，**严禁直接运行 `reconcile`**，必须按维度（如月份/区域）拆分 `TREATAS` 分片查询，合并去重并核对完整性后再保存为 `actual.csv`。
3. **严禁使用 `FORMAT()` 函数**：必须返回纯数值，禁止千分位逗号 `,`、货币符号 `¥/$` 或百分号 `%`。
4. **显式处理 `BLANK()`**：指标列用 `COALESCE([度量值], 0)`；维度主键列用 `COALESCE('Dim'[字段], "(Blank)")` 占位。
5. **用 `SELECTCOLUMNS` 对齐列名**，并严格锁定与 `--scope` 一致的粒度与范围。
6. **标准 DAX 查询模板**：

~~~dax
EVALUATE
SELECTCOLUMNS(
    FILTER(
        SUMMARIZECOLUMNS(
            'DimDate'[Month],
            'DimStore'[Region],
            TREATAS({"2026Q1"}, 'DimDate'[Quarter]),
            "__MetricVal", [GMV]
        ),
        NOT ISBLANK([__MetricVal])
    ),
    "月份", COALESCE('DimDate'[Month], "(Blank)"),
    "区域", COALESCE('DimStore'[Region], "(Blank)"),
    "GMV", COALESCE([__MetricVal], 0)
)
ORDER BY [月份], [区域]
~~~

若 `dscmd` 不可用、连接失败或结果无法确认完整，先停止并报告；即使 MCP 能访问，也不得静默切换。只有用户明确同意改用 Authoring MCP 后，才可经 MCP 查询，并同样执行结果完整性检查与 CSV 落盘规范。

### 路径 B：报表层对账（Stage 4 抽检）
Power BI Desktop 视觉对象导出的 CSV 可能包含总计行，但不要默认假设一定存在。先检查实际导出内容；只有确认存在总计行时才追加 `--ignore-totals`。该参数会忽略任一维度值恰好匹配 `Total`、`合计` 等标记的行，因此可能误删真实业务类别。

## 2. 执行对账命令

~~~powershell
python -X utf8 pbi_workbench.py reconcile "<workspace>" <ITEM_ID> "<actual.csv>" "<baseline.csv>" `
  --key <维度列1> --key <维度列2> `
  --metric <指标列名1> --metric <指标列名2> `
  --tolerance <绝对容差> --rel-tolerance <相对容差如0.001> `
  --scope "<核对范围说明>"
~~~

- `--metric`：可多次传入，支持单次核对多个指标。
- `--rel-tolerance`：可选相对容差（例如 `0.001` 代表 0.1%），满足绝对或相对容差之一即视为 `within_tolerance`。
- `--ignore-totals`：仅在确认输入含总计行时使用；运行后必须检查 `run.json` 的 `ignored_totals` 样本及警告，确认没有真实类别被跳过。
- `--blank-key-as`：可选，将部分或全部为空的维度值归一化为指定占位符（如 `"(Blank)"`）；传入此参数后，全空键不再被 `--ignore-totals` 当作汇总行跳过。
- `--clean-numeric`：可选，剥离常见货币符号（`¥$€£￥`）并校验标准千分位逗号格式后清洗（格式非法仍报错，不静默修复；`%` 不自动转换）。

- `run` 命令也支持以上对账参数（`--rel-tolerance`、`--clean-numeric`、`--blank-key-as`、`--ignore-totals`）。


## 3. 结果解读与汇报规范
- **退出码**：`0 (pass)` / `1 (fail)` / `2 (not_comparable)` / `3 (error)`。
- **多指标汇报原则**：当传入多个 `--metric` 时，**必须以 `run.json` 中的 `per_metric` 分指标计数与差异为准**，以 `unique_keys_count` 表示主键行数；全局 `counts` 为“主键 × 指标”单元格总计，跨单位指标的全局净差/绝对差已置为 `null`。
- **误删复核**：使用 `--ignore-totals` 时，CLI 会在标准错误输出警告，且 `run.json` 会标记 `totals_review_required` 并列出 `warnings`。必须核对 `ignored_totals` 的实际/基准样本，确认没有将真实维度值（如恰好名为 `Total` / `合计` 的门店或分类）误剔除；未核验前不可将结果视为已确认。
