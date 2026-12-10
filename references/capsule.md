
# 胶囊可见任务的硬顺序

用户要求展示全过程、测试胶囊或实时跟踪时，本节**优先于复杂度分流**：只读定位工作区并确认执行模式后**立即启动主胶囊**，不先检索、摸枚举、建快照或写完计划。

## 启动

优先统一入口 `task start`（真实任务示例见 modes-and-task.md；模拟/修复测试指定相应 `--task-mode` 并用临时工作区，不复用业务任务冒充施工）。兼容入口：


```powershell

python -X utf8 pbi_workbench.py new "<workspace>" <ITEM_ID> "<任务标题>" --start-capsule
python -X utf8 pbi_workbench.py capsule --workspace "<workspace>" --item <ITEM_ID> --live-start
python -X utf8 pbi_workbench.py capsule --workspace "<workspace>" --item <ITEM_ID> --resume

```


- 已有工作项用 `--live-start`；已有未结束会话用相同目标的 `--resume`。
- **必须核验 receipt**：`visible=true`、item 与当前任务一致、`protocol=2`。没有界面确认就停止，不得继续业务步骤或宣称启动成功。

## 运行期

- 胶囊可在没有 `plan.json` 时启动。准备过程也实时汇报：先 `phase_started` 再执行门禁/快照/索引/口径确认，成功后 `phase_done`。
- 计划完成后同步，保留同一事件流，不重开副胶囊，不将事后补记冒充实时展示：

  
```powershell

  python -X utf8 pbi_workbench.py capsule --workspace "<workspace>" --item <ITEM_ID> --sync-plan
  
```


- 模型/报表步骤先 `step_started`，真正执行并验证后才 `done`；失败 `failed`，无法验证 `manual`。按现有事件接口记录，不发明 `--started` 等参数。
- `new/context/validate/probe-values/run-dax` 默认 progress=off；`refresh/diff-inventory` 带 `--item` 不开副窗。

## 停止与归档

- 灰屏等异常按全局硬规则 4 处理；`--resume` 不是绕过用户停止指令的授权。
- 确需归档陈旧会话：先确认会话不在运行并获得用户同意，再用已实现的 `--force`；不能当作自动重启手段。
