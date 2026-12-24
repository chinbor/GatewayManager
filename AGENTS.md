# PrismGate Agent 协作指南

## 开始任务

1. 在 PrismGate 仓库内运行 `git status -sb`，核对分支、工作树与已有改动。读目标模块和相关测试，保留其他开发者未提交的工作，禁止整文件回滚或批量暂存。
2. 从[架构索引](docs/architecture.md)定位业务边界，从[贡献指南](CONTRIBUTING.md)确认环境和目录。服务、模型与工具以当前配置、源码和[生成清单](docs/inventory.md)为准。
3. 跨仓改动分别检查各自规则、Git 状态和验证结果。不要假设本机存在相邻的 BeefTV 或 PrismCanvas 仓库。

## 修改边界

- 保持本地服务仅监听 `127.0.0.1`。本机请求使用 `ProxyHandler({})` 或直连 `HTTPConnection`。标准库优先，避免给 HTTP 服务或 MCP 增加无关依赖。
- **热路径禁止阻塞 IO**：`/api/status`（`get_fast_status()` 及其回调链，如 `ColabClient` 的 `emails_getter`）只允许读取内存或极轻本地列表（如 `AccountSyncManager.list_emails()`），禁止发起同步 HTTP、查找外部可执行文件或探测 Chrome。
- SQLite 连接用 `try/finally` 显式 `close()`。测试使用临时目录、临时端口和假凭据。不要改写用户的任务库、账号、浏览器资料或开机启动项。
- **跨平台与 Windows CI 兼容**：面向终端输出中文的 CLI 入口调用 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`（兼容英文 Windows `cp1252`）；测试比较路径统一 `.resolve()`（兼容 8.3 短路径如 `RUNNER~1`）；Playwright 断言异步文案必须用 `wait_for_function` 等待完成。
- **账号等级与续登原则**：不轻信网关顶层 `tier` 或总账号数；单模型可用数需基于权威信号（`AIStudio2API` `callable_models`、`Gemini2API` `models`、`Flow2API` 等级规则、`Vids2API` 分模态配额与 `session_error` 判定）。三端后台（`:18991/:18992/:18993`）401 统一走 `_open_with_admin_proxy_retry()`；开机代理未就绪时暂缓自动续登以防误触发退避冷却。
- **Grok 独立账号**：Grok 不走 Google 账号池。每个账号一份独立浏览器环境，一次登录同时接入 Web 和 Build；后台巡检不得关闭正在登录的浏览器。默认只开放 Web / Build，Console、实时语音和独立音乐未验收前不得加入自动路由。更新 Grok2API 时先验证 Windows 构建、随包管理页和解压后启停，再同步 `gateways/Grok2API/build.ps1` 锁定提交与 `config/radar-sources.json` 基线。
- **安全与脱敏**：任何输出、示例、截图与提交都不得包含密钥、Cookie、令牌、真实邮箱或密码。不要打印完整配置、请求头与本机状态响应。Gitleaks 误报仅允许在 `.gitleaks.toml` 按具体 `commits + paths + regexes` 精准豁免，禁止全局放宽规则。
- **模块与文档分层**：共用脚本进入 `scripts/`，网关专有脚本保留在网关目录。新增 `ui/` 静态脚本须同步加入 `app.py` 静态白名单并带 `?v=` 版本号，更新引用时检查 `tests/integration/test_console_integration.py`。测试按 `tests/unit`、`tests/integration`、`tests/e2e` 分层，保留包标记，禁止通过修改全局导入路径掩盖错误。
- **协议与发版约定**：修改模型字段、通用参数或异步任务结构时同步核对 HTTP API、OpenAPI（`core/openapi.py`）、`mcp_server.py` 和控制台。`CHANGELOG.md` 由人工按里程碑维护，不挂自动回写 bot；发版打 `v*` tag 时由 `.github/workflows/release-windows.yml` 自动生成 GitHub Release 说明。
- 上游变更通过 Daily Radar 评估，不恢复面板一键更新。仅在对应改动已同步且验收后，执行 `python scripts/daily_radar.py --config config/radar-sources.json --mark-synced <id> <sha>`。

## 交付条件

1. 为新增功能或逻辑修复补单元和端到端测试。涉及 HTTP、静态白名单或持久化时补集成测试。注册表变动（网关、`auto/*`、`colab/*`、MCP 工具）用 `python scripts/generate_inventory.py` 重新生成清单。
2. 执行 `python scripts/check.py --e2e`，覆盖 Python 编译、全部控制台 JS 语法、清单漂移、单元、集成和端到端测试。涉及 CLI 中文输出时加验 `$env:PYTHONIOENCODING='cp1252'`。修改外部插件后另跑 `node --check` 和插件测试。
3. 从功能分支开 Pull Request，等 GitHub Actions `CI` 全部 3 个 Job（`Unit Tests, Syntax & Core E2E`、`UI E2E`、`Secret Leak Scan`）跑绿后再合并。当前单人维护，审查人数为 0，作者可在 CI 通过后自行合并。`main` 禁止直接推送和强制推送。
4. 运行中服务代码变动后，先确认无排队或处理中的任务，按端口、进程路径和命令行锁定本仓实例。重启对应服务，避免终止其他 Python 进程。管理器可用本仓 `.venv\Scripts\pythonw.exe app.py --no-window` 启动。
5. 在独立命令中读取 `/api/status`，核对各网关状态，带鉴权读取 `/v1/models` 并验证实际改动端点。不要用目录读取代替付费生成验证。未授权的付费调用、发布和账号变更不执行。
6. 交付时说明变更、运行命令、通过数、跳过项、在线验证和剩余风险。未跑的检查如实列出。

## 任务定位

变动队列、任务库或目录时，先读[队列与迁移说明](docs/queue-and-storage.md)。使用临时数据验证升级与回滚，不得直接对在线实例执行恢复。

| 迭代需求 | 需要改动的文件 | 配套测试 |
| :--- | :--- | :--- |
| 调整模型分级 / 新增 `auto/*` 别名 / 6 种路由策略 | `core/model_catalog.py`、`core/v1_gateway.py` | `tests/unit/test_v1_gateway.py`、`tests/unit/test_batch4_routing.py` |
| 新增 Colab 开源算力模型或场景模板 | `core/colab_studio.py`、`core/v1_gateway.py`、`ui/index.html`、`ui/app.js` | `tests/unit/test_colab_studio.py` |
| 新增或兼容媒体请求参数 | `core/v1_gateway.py`、`core/model_tester.py`、`core/openapi.py` | `tests/unit/test_v1_gateway.py`、`tests/integration/test_v1_routes_and_persistence.py` |
| 队列调度、幂等、大文件资产落盘 | `core/task_queue.py`、`core/asset_store.py`、`core/v1_gateway.py`、`app.py` | `tests/unit/test_task_queue.py`、`tests/e2e/e2e_task_service.py` |
| 多 API Key、统计分析、脱敏诊断包 | `core/api_keys.py`、`core/analytics.py`、`core/diagnostics.py`、`ui/ops.js` | `tests/unit/test_batch5_analytics.py`、`tests/unit/test_batch6_platform.py`、`tests/e2e/e2e_v1_ui.py` |
| 调整 MCP Server 工具（当前 11 个） | `mcp_server.py`、`docs/inventory.md`（脚本生成） | `tests/unit/test_mcp_server.py`、`tests/unit/test_inventory.py` |
| 调整环境自检或本机代理探测 | `core/preflight.py`、`app.py`、`ui/` | `tests/unit/test_preflight.py` |
| 调整账号续登 / 订阅等级识别 | `core/account_sync.py`、`core/account_probe.py` | `tests/unit/test_account_sync.py`、`tests/unit/test_account_probe.py` |
| 调整 Grok 多账号、Web/Build 登录或渠道开关 | `core/grok_accounts.py`、`core/grok_web_login.py`、`core/grok_adapter.py`、`core/grok_channels.py`、`ui/access.js` | `tests/unit/test_grok_accounts.py`、`tests/unit/test_grok_web_login.py`、`tests/unit/test_grok_adapter.py`、`tests/e2e/e2e_access_ui.py` |
| 调整每日多源巡检雷达或同步基线 | `config/radar-sources.json`、`scripts/daily_radar.py`、`.github/workflows/daily-radar.yml` | `tests/unit/test_daily_radar.py` |
| 调整 CI、Gitleaks 或 Windows 打包发版 | `.github/workflows/ci.yml`、`.gitleaks.toml`、`.github/workflows/release-windows.yml` | 推送分支验证云端 CI / `workflow_dispatch` 冒烟 |
