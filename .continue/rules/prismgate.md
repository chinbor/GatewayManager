---
name: PrismGate
alwaysApply: true
---

# PrismGate

开始任务前读取仓库根目录的 [AGENTS.md](../../AGENTS.md)，按其中的任务索引、修改边界和验收步骤工作。若工具无法打开链接，请从项目根目录直接读取该文件。

先运行 `git status -sb`，保留已有改动。不得输出凭据或修改真实账号与任务库。开发检查使用 `python scripts/check.py`，功能变动按主指南补齐端到端与在线验证。
