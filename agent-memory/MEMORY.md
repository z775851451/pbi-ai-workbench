# agent-memory

## 项目速览
- Power BI AI Workbench：单文件 CLI（pbi_workbench.py，~1600 行），只读侦察 + 契约 + CSV 对账
- 仓库：github.com/z775851451/pbi-ai-workbench（main，CI=GitHub Actions 3.9/3.13/3.15）
- 本机副本：~/dev/pbi-ai-workbench（.venv 内跑 pytest）

## 参与的 Agent

| Agent | 首次参与 | 说明 |
|---|---|---|
| default (Hermes) | 2026-12-03 | 测试体系/validate/diff-inventory/CI 建设 |
| WorkBuddy | 2026-12-06 | 进度浮窗只读审查与改进提案 |
| Antigravity | 2026-12-26 | 拉齐 M5a/M5b 基线 + 全仓深度代码审查与 M3/M4/M5 安全/并发加固 |

## 长期约定
- [2026-12-03] (default) 改 pbi_workbench.py 后必须跑全量 pytest（81 例）；给扫描器加能力先在 tests/fixtures/mini_pbip 加样本
- [2026-12-03] (default) 断链对比基线=inventory.baseline.json，diff-inventory 按 (kind,table,field) 语义身份判新增
- [2026-12-03] (default) 推 GitHub 走代理：git -c http.proxy=http://127.0.0.1:7897 push（直连 443 不通）
- [2026-12-05] (default) 进度显示架构：ProgressBus（set_listener/report）→ 显示层可插拔；窗口模式仅限 TTY，非 TTY 降级 stderr 行；Apple Tk 8.5 禁用 update() 泵（重入死锁）
- [2026-12-06] (WorkBuddy) 浮窗改为共享纯模型 `pbi_progress_model.py` + 独立 `pbi_capsule.py`（NSPanel，非 Tk）：task_finished 冻结耗时；visual 发 phase_manual 画 ◌，禁止绿 ✓；phases 按 (phase, round) 记历史；非 run 命令由 run_with_progress_window 补 task/phase 终态；CLI `capsule <phase> --workspace/--item` 经控制文件远程展开，`capsule --replay <task-events.json>` 回放。成功默认 30s 自动关闭（PBI_CAPSULE_AUTOCLOSE=0 常驻）。修改后跑全量 pytest（88 例）。
- [2026-12-06] (WorkBuddy) **M0/M1 迁移基线**：`core/`（schema/fs/config/events/plan）为 L3 核心，无 UI 依赖；CLI 的 read_json/write/config/_load_plan 是其 v1 兼容别名。四类文档顶层 `schema_version: 1` 为占位，读取宽松。`tests/baseline/` 20 个 golden 锁 CLI 输出（normalize 脱敏），`test_core.py` 13 例。改动须保 125 例全绿 + 11 命令输出与 v1 逐字节一致。跑测试用 `--basetemp=/tmp/pbiwb-basetemp`（沙箱与 init 的 git 门禁会冲突）；子目录勿建 conftest.py（遮蔽顶层 `from conftest import pbi`）。
- [2026-12-25] (default) **开发分期定义**（源自 2026-12-06 WorkBuddy 收工记录，此前仅存于会话记录）：M0/M1=schema 占位+core/ 核心抽取（已完成）；M2=配置与六阶段引擎（12-06 发布，`--engine v2`）；**M3=证据与门禁**：run 结束采集可复核证据（查询结果/刷新日志/行数对账）+门禁校验；**M4=Agent 网关**：外部 agent 标准接入层（提交任务/接收事件流/结果）；**M5=Capsule v2**（M5a 统一事件源 `--replay`/`--follow` + M5b 多任务同屏切换与 30s 自动关闭）。
- [2026-12-26] (Antigravity) **M3/M4/M5 已全量落地并完成安全与并发加固**：`pytest.ini` 已配置 `pythonpath = .`，本地裸跑 `.venv/bin/python -m pytest tests/ -q --basetemp=/tmp/pbiwb-basetemp` 无需 `PYTHONPATH=.`；M3 门禁强制校验安全 `kind`（阻断路径穿越）、强制 `manifest.sha256` 存在并交叉核验明细数组；M4 HTTP 网关默认仅限 loopback（`allow_remote=False`）、请求体上限 10 MiB（超限 413）、先落盘终态再广播 SSE/队列 EOF 哨兵；M5 `GatewayEventFollower` 防止半写 JSON 重置游标、支持 `.sse` 跨 chunk 缓冲与瞬态重连、正确回收 `stdio_cmd` 子进程；`MultiTaskCapsuleModel` 按 workspace 隔离同名 item；Qt `HUB_HTML` 用 `jsAttr()` 转义内联 JS 参数。
