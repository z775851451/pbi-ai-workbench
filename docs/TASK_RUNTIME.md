# 任务运行、回执与停止门禁

适用对象：Workbench 调用者和维护者。执行规则唯一来源是 [仓库工作流](../SKILL.md)，本文只说明已实现的程序接口与边界。

## 任务入口与状态

所有占位符执行前替换为实际值。工作区须已初始化；模拟或修复测试使用临时工作区，不连接业务模型。

```powershell
python -X utf8 pbi_workbench.py task start --workspace "<workspace>" --item REQ-990 --title "流程演示" --task-mode simulation
python -X utf8 pbi_workbench.py task status --workspace "<workspace>" --item REQ-990
python -X utf8 pbi_workbench.py task finish-simulation --workspace "<workspace>" --item REQ-990 --reason "用户要求模拟结束"
```

模式为 real、simulation、repair。新建默认 real，但工具修复/模拟必须显式选择对应模式。`new` 也支持 `--task-mode`。

默认启动要求可见 Qt 窗口和事件消费回执。`--headless` 明确选择只记录事件，不启动窗口，不满足“展示全过程”的要求。已有 headless 会话不能冒充可见会话。

```powershell
python -X utf8 pbi_workbench.py task pause --workspace "<workspace>" --item REQ-990 --reason "目标状态异常"
python -X utf8 pbi_workbench.py task mode --workspace "<workspace>" --item REQ-990 --task-mode repair --reason "修复阻塞点"
python -X utf8 pbi_workbench.py task stop --workspace "<workspace>" --item REQ-990 --reason "用户要求停止"
```

这些命令分别适用不同情形，不是依次执行。pause 与 mode 都使执行状态暂停，显式 `task start` 才恢复。stop 是终止，不允许静默重开旧任务。

停止状态先原子写入 execution.json，再通知 UI。UI 卡住不会推迟停止门禁生效。正在执行的模型保存不强制取消；停止阻止后续操作，不声称已回滚在途修改。

`finish-simulation` 保留此前真实完成事件，只把未完成步骤/阶段标为模拟，结束事件包含 simulation=true。不改业务 plan/spec 的视觉验收结论，不执行剩余施工。Qt 显示“模拟完成，非真实验收”，模拟任务不能通过签收按钮变成真实验收。

`task finish` 结束真实或修复任务，但不是验证器。`task status` 和收尾生成 delivery.json，区分记账为实际完成、仅模拟、未完成和视觉未验证。摘要不能替代模型、数据或渲染证据。

## 阶段与方案确认

主阶段顺序为 `env → refresh → plan → model → check`；`visual` 仅在计划或事件实际包含视觉核验时显示。历史 `init` 映射为 `env`，`mcp` / `bpa` 映射为 `model`。BPA 是模型修改后的质检结果，写在 `model` 的 `phase_done.detail`，不单独占用主阶段。

```powershell
python -X utf8 pbi_workbench.py apply-plan "<workspace>" REQ-990
```

不带 `--confirm` 时只校验并保存草案（`spec.json.status=draft`），同时把完整计划快照追加到当前任务的 spool；修订计划时仍使用同一 item 和 spool，界面按最新快照更新步骤。用户在 Agent 对话中确认后再执行：

```powershell
python -X utf8 pbi_workbench.py apply-plan "<workspace>" REQ-990 --confirm
```

确认执行会复查执行门禁和目标 PBIP/TMDL 文件占用，再将 spec 标为 `in_progress`，依次发送 `plan` 完成、`model` 开始及步骤状态事件。Windows 上只把可确认的文件共享/锁冲突作为环境失败；仅检测到 Power BI Desktop 进程不会被误判为目标文件冲突。环境通过事件在 `detail.docs` 中附带本次材料文件名。模型阶段摘要包含新增/修改/删除数量与 TMDL 校验结果，BPA 违规数写入 `detail.bpa_violations`。执行中发现遗漏步骤时，以 `phase=model`、`step.amended=true` 追加临时计划；交付清单也会将其计入未完成步骤。

## 已实现防护与局限

- execution.json 保存模式、状态、修订号和原因。内置 TE2 执行器仅允许 real + active；启动执行前和取得模型写锁后分别复查。
- 同一目标 PBIP 使用操作系统文件锁，不同任务/工作区无法同时通过内置写入器。进程退出释放锁，锁文件保留，避免删除另一写入器的锁。
- 计划开始事件未收到 UI 消费确认时，不调用模型引擎。结束回执失败时，模型结果仍保留并返回失败，不能重试模型写入来“修 UI”。
- 暂停/终止任务拒绝新的 started 事件，失败/完成等结果仍可如实记账。
- 这些门禁只覆盖 Workbench 自己的执行器，无法拦截外部 MCP、TE2 脚本或 Desktop 操作。代理仍须遵守最新指令、同目标串行和异常停止规则。
- 灰屏等症状不自动触发重启、杀进程或回滚。先停止后续写入，保留证据并报告未确认状态。

## 两种回执

启动回执继续使用 protocol=2，核验 token、item、spool、visible。窗口启动不等于事件已显示。

新会话在最后一条事件中携带 receipt_file 和 receipt_token。Qt 读取完整换行 JSONL，应用事件并更新界面后，写入包含 consumed_offset 和 updated_at 的原子回执。offset 是 UTF-8 字节位置，不是字符数。

CLI 核验本批 token、任务、spool、可见状态以及消费位置不小于写入末尾。旧回执、错任务、隐藏窗口、仅部分记录均不能通过。超时保留已写事件并暂停任务，不把“发出命令”称为界面已更新。旧会话通过 resume 附加新的消费回执确认。已结束任务也允许 `capsule --resume` 只恢复 UI 与确认事件，不重新启用业务执行。最终回执失败返回失败，不把持久化收尾当作画面已更新。

停止或模拟收尾之前已启动的真实执行器结果允许晚到记账，保留原始真实执行模式并更新交付摘要，不把真实写入误记为仅模拟。等待启动回执期间若出现更新的停止/暂停指令，修订号检查禁止旧启动命令重新激活任务。

## 测试隔离

```powershell
python -m pytest tests/ -q
```

测试入口在导入工具前设置独立的 PBI_WORKBENCH_STATE_DIR、PBI_WORKBENCH_HUB_NAME、QT_QPA_PLATFORM=offscreen 和 PBI_WORKBENCH_NO_UI=1。普通回归不启动用户可见窗口，不访问用户主 Hub 或持久状态。

验证启动/转发的用例显式使用临时状态和独立通信名称。PBI_WORKBENCH_NO_UI=1 让普通进度退回 CLI，显式可见任务则失败，不伪造回执。

工具修复只能通过隔离样例、合成事件和 mock 验证，不为验收工具而重启真实模型演示。旧业务任务不自动恢复。
