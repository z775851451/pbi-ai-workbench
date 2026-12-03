
---
name: pbi-reconcile
description: Power BI 数据核对与对账专精技能。在需要通过 Authoring MCP 导出 DAX 数据、对比 Power BI 视觉对象导出 CSV 与业务源表、或排查指标差异时使用。
---

# Power BI 高精度数据对账流程 (MCP + Workbench reconcile)

本技能用于配合 `pbi_workbench.py reconcile` 完成**模型层（DAX）**与**报表层（Visual Export）**的确定性数据核对，严禁 AI 用肉眼估算或自行编写临时脚本替代对账。

> **占位符纪律**：命令中的 `<workspace>`、`<ITEM_ID>`、`<维度列>`、`<actual.csv>` 等尖括号内容是**占位符**，执行前必须替换为真实值；严禁把尖括号或空引号原样贴进终端。

## 1. 准备 `actual.csv` 的两条路径

### 路径 A：模型层对账（推荐，Stage 2 必做）
通过 **Power BI Authoring MCP** 执行 DAX 查询后，**MCP 不会自动生成本地文件**，必须由执行方/本地脚本按以下规范落盘：
1. **落盘路径与编码**：将查询结果序列化保存为 `work-items/<ITEM_ID>/checks/actual.csv`（使用 `UTF-8-SIG` 编码，确保列名与 `baseline.csv` 一致）。
2. **截断红线（严禁带病对账）**：核对 MCP 返回行数与分页/上限提示；若触及单次查询行数上限或疑似被截断，**严禁直接运行 `reconcile`**，必须按维度（如月份/区域）拆分 `TREATAS` 分片查询，合并完整后再保存为 `actual.csv`。
3. **严禁使用 `FORMAT()` 函数**：必须返回纯数值，禁止千分位逗号 `,`、货币符号 `¥/$` 或百分号 `%`。
4. **显式处理 `BLANK()`**：指标列用 `COALESCE([度量值], 0)`；维度主键列用 `COALESCE('Dim'[字段], "(Blank)")` 占位。
5. **用 `SELECTCOLUMNS` 对齐列名**，并严格锁定与 `--scope` 一致的粒度与范围。
6. **标准 DAX 导出模板**：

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

### 路径 B：报表层对账（Stage 4 抽检）
Power BI Desktop 视觉对象导出的 CSV 可能包含总计行，但不要默认假设一定存在。先检查实际导出内容；只有确认存在总计行时才追加 `--ignore-totals`。该参数会忽略任一维度值恰好匹配 `Total`、`合计` 等标记的行，因此可能误删真实业务类别。

## 2. 执行对账命令

~~~bash
python pbi_workbench.py reconcile "<workspace>" <ITEM_ID> "<actual.csv>" "<baseline.csv>" \
  --key <维度列1> --key <维度列2> \
  --metric <指标列名1> --metric <指标列名2> \
  --tolerance <绝对容差> --rel-tolerance <相对容差如0.001> \
  --scope "<核对范围说明>"
~~~

- `--metric`：可多次传入，支持单次核对多个指标。
- `--rel-tolerance`：可选相对容差（例如 `0.001` 代表 0.1%），满足绝对或相对容差之一即视为 `within_tolerance`。
- `--ignore-totals`：仅在确认输入含总计行时使用；运行后必须检查 `run.json` 的 `ignored_totals` 样本及警告，确认没有真实类别被跳过。
- `--blank-key-as`：可选，将部分或全部为空的维度值归一化为指定占位符（如 `"(Blank)"`）；传入此参数后，全空键不再被 `--ignore-totals` 当作汇总行跳过。
- `--clean-numeric`：可选，剥离常见货币符号（`¥$€£￥`）并校验标准千分位逗号格式后清洗（格式非法仍报错，不静默修复；`%` 不自动转换）。

## 3. 结果解读与汇报规范
- **退出码**：`0 (pass)` / `1 (fail)` / `2 (not_comparable)` / `3 (error)`。
- **多指标汇报原则**：当传入多个 `--metric` 时，**必须以 `run.json` 中的 `per_metric` 分指标计数与差异为准**，以 `unique_keys_count` 表示主键行数；全局 `counts` 为“主键 × 指标”单元格总计，跨单位指标的全局净差/绝对差已置为 `null`。
- **误删复核**：使用 `--ignore-totals` 时，CLI 会在标准错误输出警告，且 `run.json` 会标记 `totals_review_required` 并列出 `warnings`。必须核对 `ignored_totals` 的实际/基准样本，确认没有将真实维度值（如恰好名为 `Total` / `合计` 的门店或分类）误剔除；未核验前不可将结果视为已确认。
