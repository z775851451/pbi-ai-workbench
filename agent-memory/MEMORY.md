# agent-memory

## 项目速览
- Power BI AI Workbench：单文件 CLI（pbi_workbench.py，~1600 行），只读侦察 + 契约 + CSV 对账
- 仓库：github.com/z775851451/pbi-ai-workbench（main，CI=GitHub Actions 3.9/3.13/3.15）
- 本机副本：~/dev/pbi-ai-workbench（.venv 内跑 pytest）

## 参与的 Agent

| Agent | 首次参与 | 说明 |
|---|---|---|
| default (Hermes) | 2026-12-03 | 测试体系/validate/diff-inventory/CI 建设 |

## 长期约定
- [2026-12-03] (default) 改 pbi_workbench.py 后必须跑全量 pytest（81 例）；给扫描器加能力先在 tests/fixtures/mini_pbip 加样本
- [2026-12-03] (default) 断链对比基线=inventory.baseline.json，diff-inventory 按 (kind,table,field) 语义身份判新增
- [2026-12-03] (default) 推 GitHub 走代理：git -c http.proxy=http://127.0.0.1:7897 push（直连 443 不通）
