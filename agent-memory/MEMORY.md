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

## 长期约定
- [2026-12-03] (default) 改 pbi_workbench.py 后必须跑全量 pytest（81 例）；给扫描器加能力先在 tests/fixtures/mini_pbip 加样本
- [2026-12-03] (default) 断链对比基线=inventory.baseline.json，diff-inventory 按 (kind,table,field) 语义身份判新增
- [2026-12-03] (default) 推 GitHub 走代理：git -c http.proxy=http://127.0.0.1:7897 push（直连 443 不通）
- [2026-12-05] (default) 进度显示架构：ProgressBus（set_listener/report）→ 显示层可插拔；窗口模式仅限 TTY，非 TTY 降级 stderr 行；Apple Tk 8.5 禁用 update() 泵（重入死锁）
- [2026-12-06] (WorkBuddy) 浮窗改为共享纯模型 `pbi_progress_model.py` + 独立 `pbi_capsule.py`（NSPanel，非 Tk）：task_finished 冻结耗时；visual 发 phase_manual 画 ◌，禁止绿 ✓；phases 按 (phase, round) 记历史；非 run 命令由 run_with_progress_window 补 task/phase 终态；CLI `capsule <phase> --workspace/--item` 经控制文件远程展开，`capsule --replay <task-events.json>` 回放。成功默认 30s 自动关闭（PBI_CAPSULE_AUTOCLOSE=0 常驻）。修改后跑全量 pytest（88 例）。
- [2026-12-06] (WorkBuddy) **M0/M1 迁移基线**：`core/`（schema/fs/config/events/plan）为 L3 核心，无 UI 依赖；CLI 的 read_json/write/config/_load_plan 是其 v1 兼容别名。四类文档顶层 `schema_version: 1` 为占位，读取宽松。`tests/baseline/` 20 个 golden 锁 CLI 输出（normalize 脱敏），`test_core.py` 13 例。改动须保 125 例全绿 + 11 命令输出与 v1 逐字节一致。跑测试用 `--basetemp=/tmp/pbiwb-basetemp`（沙箱与 init 的 git 门禁会冲突）；子目录勿建 conftest.py（遮蔽顶层 `from conftest import pbi`）。
