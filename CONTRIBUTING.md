# 参与 PrismGate 开发

第一次贡献可以从复现一个 Issue 开始。先记录操作步骤、预期结果、实际表现和版本，再用最小用例重现。涉及凭据泄露时请走[安全报告流程](SECURITY.md)，不要把真实日志贴进公开 Issue。

## 在 Windows 上准备环境

在自己的 Fork 中创建功能分支。`main` 受保护：禁止直接推送和强制推送，合并前必须开 Pull Request 并通过全部 CI。当前仓库由单人维护，审查人数为 0，作者可以在 CI 通过后自行合并；GitHub 仍不允许给自己的 PR 点批准。有第二位维护者后，再把审查人数改回至少 1 人。下列命令从仓库根目录运行，使用 Python 3.12 和 Node.js 20 或 22。前端无需安装 npm 包。只跑离线检查时可跳过桌面依赖。

```powershell
git switch -c fix/short-description
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe scripts/check.py
```

要调试桌面程序，先确认本机 18999 端口空闲。配置仅在首次运行前复制，保留已有账号与设置。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
python -m core.layout migrate
if (!(Test-Path data/settings.json)) { Copy-Item config/settings.example.json data/settings.json }
.\.venv\Scripts\python.exe app.py
```

开发时在终端看报错，日常启动也可以双击 `scripts/启动管理器.vbs`。关闭窗口会隐藏到托盘。需要退出时使用托盘菜单。若旧快捷方式指向根目录的启动脚本，请改指向 `scripts/` 中的同名文件。旧版由管理器创建的 VBS 自启项可在控制台关闭后重新开启。各内置网关的运行时、账号和编译产物独立准备，离线检查不需要登录。

## 文件放在哪里

| 场景 | 位置 | 边界 |
| --- | --- | --- |
| 增加路由或 MCP 工具 | `app.py`、`mcp_server.py` | 入口负责协议转换，复用业务逻辑 |
| 模型能力、账号同步、任务持久化 | `core/` | 优先使用标准库，按业务职责拆分 |
| 控制台交互与样式 | `ui/` | 功能脚本与样式同名，检查 HTML 引用 |
| 单个内置网关的适配 | `gateways/<名称>/` | 随网关分发的启停脚本留在各自目录 |
| 启动、巡检、校验、生成文档 | `scripts/` | 仓库级工具从脚本位置定位根目录 |
| 回归测试 | `tests/unit/`、`tests/integration/`、`tests/e2e/` | 依据测试跨越的边界选择目录 |
| 使用说明与设计 | `docs/` | [架构索引](docs/architecture.md)可按模块查找实现 |
| 包装、发布、巡检调度 | `.github/workflows/` | CI 和发布调用同一检查入口 |

例如新增视频参数时，先在 `core/model_catalog.py` 描述模型能力，在 `core/v1_gateway.py` 归一化输入，再覆盖未知参数、默认值及 HTTP 请求。控制台和 MCP 若消费该字段，一起验证。保持协议通用，避免绑定某个客户端。

## 选择测试

以下命令使用已激活的虚拟环境。若未激活，请用 `.\.venv\Scripts\python.exe` 替换 `python`。

```powershell
# 一个模块
python -m unittest tests.unit.test_v1_gateway -v
# 集成测试，覆盖本机 HTTP、临时数据库和模块协作
python -m unittest discover -s tests/integration -t . -p "test_*.py"
# 离线检查，与 CI 和 Windows 发布前一致
python scripts/check.py
# 首次安装浏览器测试依赖，另需本机已安装 Microsoft Edge
python -m pip install playwright
python scripts/check.py --e2e
```

单元与集成测试用 `test_*.py` 命名。端到端用 `e2e_*.py`，单独运行可用 `python -m unittest discover -s tests/e2e -t . -p "e2e_*.py"`。新增测试子包保留 `__init__.py`，让仓库根目录的 unittest 发现命令也能找到测试。

可选的 BeefTV 契约测试默认查找同级仓库。插件位于其他位置时，设置 `$env:BEEFTV_PROVIDER_PATH` 指向可信的 `provider.mjs` 文件。缺失时该用例会跳过，请在 PR 中说明。

## 使用 AI 编程助手

请直接打开 PrismGate 仓库。若从包含多个仓库的父目录启动，请在任务中明确指定读取 `PrismGate/AGENTS.md`，部分客户端只搜索当前目录及其上级。

[AGENTS.md](AGENTS.md) 维护完整协作规范。项目规则入口按加载方式分组。

| 工具 | 入口 | 使用方式 |
| --- | --- | --- |
| Codex、Pi、OpenCode、Cursor、Windsurf、Cline、Kiro | `AGENTS.md` | 使用客户端的项目规则支持 |
| Claude Code | [CLAUDE.md](CLAUDE.md) | 显式导入主指南，可用 `/memory` 核对 |
| Gemini CLI、Antigravity | [GEMINI.md](GEMINI.md) | Gemini CLI 支持导入，其他客户端也可直接读取主指南 |
| GitHub Copilot | [.github/copilot-instructions.md](.github/copilot-instructions.md) | 仓库级提示 |
| JetBrains Junie | [.junie/AGENTS.md](.junie/AGENTS.md) | 项目指南 |
| Continue | [.continue/rules/prismgate.md](.continue/rules/prismgate.md) | 项目规则 |
| TRAE | [.trae/rules/project_rules.md](.trae/rules/project_rules.md) | 项目规则 |
| Aider | [.aider.conf.yml](.aider.conf.yml) | 将主指南作为只读上下文 |

更改协作规则时先更新主指南。入口文件只负责导入或引导读取。客户端版本、工作区信任设置和组织策略可能影响自动加载。无法自动读取时，手动把主指南加入上下文。

## 维护与编码约定

### 提交信息与 Changelog 策略

推荐使用 Conventional Commits 前缀：`feat`（新功能）、`fix`（修复）、`refactor`（重构）、`perf`（性能）、`docs`（文档）、`test`（测试）、`ci`（流水线）、`chore`（杂项），格式如 `fix(v1): 修复视频参数归一化`。

- **`CHANGELOG.md` 人工按里程碑维护**：不在 `main` 上挂载自动回写 bot，避免污染提交历史和引发推送冲突。
- **GitHub Release 说明自动生成**：打 `v*` tag 发版时由 `.github/workflows/release-windows.yml`（`generate_release_notes: true` + `.github/release.yml`）在远端 Release 页生成中文分类说明。合并进 `main` 的提交都应来自带标签的 Pull Request；重要版本建议顺手补全 `CHANGELOG.md` 摘要。

### 常见踩坑与硬性约束

- **`/api/status` 热路径禁忌**：`get_fast_status()` 及其回调链不能做同步 HTTP 请求、查外部命令或扫 Chrome Profile（例如 `ColabClient` 需调用 `AccountSyncManager.list_emails()` 而非 `list_state()`），否则在网关离线或冷启动时会造成数秒阻塞。
- **英文 Windows / CI 兼容性**：CLI 输出中文前调用 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`（避开 `cp1252` 崩溃）；测试路径断言统一 `.resolve()`（避开 `RUNNER~1` 短路径差异）；Playwright 断言异步文案必须用 `wait_for_function` 等待。
- **静态资源与白名单**：在 `ui/` 新增 `.js` / `.css` 后，必须加入 `app.py` 的静态文件白名单并在 `ui/index.html` 中携带 `?v=` 查询参数。
- **Gitleaks 误报处理**：仅在 `.gitleaks.toml` 用 `commits + paths + regexes` 精准豁免已核实的假阳性（如 DOM 按钮 ID），禁止全局放宽或关闭扫描。

## 送审前

- 功能改动补充单元和端到端用例。使用临时数据库和虚拟凭据，显式关闭 SQLite 连接。本地请求直连 `127.0.0.1` 并禁用系统代理。
- 修改服务、路由别名、Colab 或 MCP 清单后执行 `python scripts/generate_inventory.py`，检查 [生成结果](docs/inventory.md)。
- 本地跑通 `python scripts/check.py --e2e`（涉及 CLI 中文输出时可加 `$env:PYTHONIOENCODING='cp1252'` 自检）；推送功能分支并开 PR 后，确认 GitHub Actions `CI` 全部 3 个 Job 通过，再自行合并。
- 服务代码变动后确认没有活动任务，重启目标服务，验证 `/api/status`、鉴权后的 `/v1/models` 和改动路径。记录真实验证范围，标明未验证的外部依赖。
- 检查 `git status --short` 和 `git diff --cached`。不要提交本机配置、账号、数据库、Cookie、令牌、日志、个人路径、浏览器资料或生成产物。
- PR 写清问题、复现步骤、方案、兼容性、测试结果与回退方法。界面截图先脱敏。
