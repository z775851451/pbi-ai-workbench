# Stage 2 建模规范与 CLI 静态门禁

命名、说明、文件夹与 DAX 风格以用户全局通用规范为准，本文件不再另抄副本，重点规定写入 `plan.json` 与通过 `apply-plan` 校验时的工程契约约束：

## `plan.json` 映射与规范要点

- **目标显示文件夹（`folder`）**：所有新建/修改度量值必须在类别或步骤中注明 `folder`（按业务/KPI 归类，如 `T4\Table View\Customer No.`；同类 KPI 放同一目录，不隐藏展示或组件度量），缺失会被 `apply-plan` 直接拒绝。
- **直接展示度量命名**：遵循 `<前缀> <角色><序号> Show`（矩阵用 `Row1` / `H1` / `Value1`，柱图用 `XAxis` / `YAxis`；中间组件不带 `Show`）。
- **对象说明（`description`）**：所有新建或修改的模型对象需提供简短、口语化的中文说明；换算类计算项需写明"÷多少、仅哪类生效"。
- **DAX 风格与对账禁用函数**：分支使用拍平的 `SWITCH ( TRUE (), ... )` 与 `LOOKUPVALUE`；面向数值验证/对账的度量或查询严禁包裹 `FORMAT()`。

## `apply-plan` 自动静态门禁（Lint）

`apply-plan` 生成与校验 `spec.json` 时会自动执行以下检查：
- **阻断（errors）**：存在重复步骤 `id` → 直接报错阻断；含表/列/关系/计算组等非度量步骤时若使用 `--model-engine te2 --confirm` → 返回 `mixed_plan_requires_manual_engine` 并阻断，须改用 `manual` 契约后由独立脚本/MCP 串行执行。
- **警告（`modeling_warnings`）**：`add` / `modify` 步骤缺失 `description`，或步骤 `dax` 含 `FORMAT(` 时会在返回与 `confirmation_summary` 中提示修正。
