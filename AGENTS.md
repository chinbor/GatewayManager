# PrismGate Agent 协作指南

## 开始任务

1. 在 PrismGate 仓库内运行 `git status -sb`，核对分支、工作树与已有改动。读目标模块和相关测试，保留其他开发者未提交的工作，禁止整文件回滚或批量暂存。
2. 从[架构索引](docs/architecture.md)定位业务边界，从[贡献指南](CONTRIBUTING.md)确认环境和目录。服务、模型与工具以当前配置、源码和[生成清单](docs/inventory.md)为准。
3. 跨仓改动分别检查各自规则、Git 状态和验证结果。不要假设本机存在相邻的 BeefTV 或 PrismCanvas 仓库。

## 修改边界

- 保持本地服务仅监听 `127.0.0.1`。本机请求使用 `ProxyHandler({})` 或直连 `HTTPConnection`。标准库优先，避免给 HTTP 服务或 MCP 增加无关依赖。
- SQLite 连接用 `try/finally` 显式 `close()`。测试使用临时目录、临时端口和假凭据。不要改写用户的任务库、账号、浏览器资料或开机启动项。
- 任何输出、示例、截图与提交都不得包含密钥、Cookie、令牌、真实邮箱或密码。不要打印完整配置、请求头与本机状态响应。
- 共用脚本进入 `scripts/`，网关专有脚本保留在网关目录。测试按 `tests/unit`、`tests/integration`、`tests/e2e` 分层，保留包标记，禁止通过修改全局导入路径掩盖错误。
- 修改模型字段、通用参数或异步任务结构时检查 API、MCP 和客户端契约。若涉及外部插件，验证可用的真实插件并说明缺失项，不擅自改写归档。
- 上游变更通过 Daily Radar 评估，不恢复面板一键更新。仅在对应改动已同步且验收后，执行 `python scripts/daily_radar.py --config config/radar-sources.json --mark-synced <id> <sha>`。

## 交付条件

1. 为新增功能或逻辑修复补单元和端到端测试。涉及 HTTP 或持久化时补集成测试。注册表变动用 `python scripts/generate_inventory.py` 重新生成清单。
2. 执行 `python scripts/check.py --e2e`，覆盖 Python 编译、全部控制台 JS 语法、清单漂移、单元、集成和端到端测试。兼容命令为 `python -m unittest discover -s . -p "test_*.py"`。核对用例数量与跳过原因。修改外部插件后另跑 `node --check` 和插件测试。
3. 运行中服务代码变动后，先确认无排队或处理中的任务，按端口、进程路径和命令行锁定本仓实例。重启对应服务，避免终止其他 Python 进程。管理器可用本仓 `.venv\Scripts\pythonw.exe app.py --no-window` 启动。
4. 在独立命令中读取 `/api/status`，核对各网关状态，带鉴权读取 `/v1/models` 并验证实际改动端点。不要用目录读取代替付费生成验证。未授权的付费调用、发布和账号变更不执行。
5. 交付时说明变更、运行命令、通过数、跳过项、在线验证和剩余风险。未跑的检查如实列出。

## 任务定位

变动队列、任务库或目录时，先读[队列与迁移说明](docs/queue-and-storage.md)。使用临时数据验证升级与回滚，不得直接对在线实例执行恢复。

| 迭代需求 | 需要改动的文件 | 配套单测 |
| :--- | :--- | :--- |
| 调整模型分级 / 新增 `auto/*` 别名 / 过滤不可用模型 | `core/model_catalog.py`、`core/v1_gateway.py` | `tests/unit/test_v1_gateway.py` |
| 新增 Colab 开源算力模型或场景模板 | `core/colab_studio.py`、`core/v1_gateway.py`、`ui/index.html`、`ui/app.js` | `tests/unit/test_colab_studio.py` |
| 新增或兼容媒体请求参数 | `core/v1_gateway.py`、`core/model_tester.py` | `tests/unit/test_v1_gateway.py`、`tests/integration/test_v1_routes_and_persistence.py` |
| 调整环境自检或本机代理探测 | `core/preflight.py`、`app.py`、`ui/` | `tests/unit/test_preflight.py` |
| 调整账号续登 / 订阅等级识别 | `core/account_sync.py`、`core/account_probe.py` | `tests/unit/test_account_sync.py`、`tests/unit/test_account_probe.py` |
| 调整每日多源巡检雷达或同步基线 | `config/radar-sources.json`、`scripts/daily_radar.py`、`.github/workflows/daily-radar.yml` | `tests/unit/test_daily_radar.py` |
| 调整 Windows 开箱即用打包流水线 | `.github/workflows/release-windows.yml` | 云端 `workflow_dispatch` 冒烟验收 |
