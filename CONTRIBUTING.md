# 贡献指南（Contributing to GatewayManager）

欢迎提交 Issue、Bug 报告与 Pull Request！在参与开发前，请先阅读本指南以及 [AGENTS.md](AGENTS.md) 中的模块架构说明。

---

## 开发环境准备

1. Fork 本仓库并克隆到本地：
   ```bash
   git clone https://github.com/<your-username>/GatewayManager.git
   cd GatewayManager
   ```
2. 准备 Python 3.10+ 环境并安装可选桌面依赖：
   ```bash
   pip install -r requirements.txt
   ```
3. 复制示例配置用于本地调试：
   ```bash
   cp settings.example.json settings.json
   ```

---

## 编码规范与硬约束

1. **保持轻量零重依赖**：核心路由、HTTP 服务端、SQLite 持久化与 MCP Server 仅使用 Python 标准库，避免引入重型 Web 框架。
2. **Windows SQLite 句柄安全**：操作 SQLite 时务必显式关闭连接（`conn = sqlite3.connect(...); try: ... finally: conn.close()`），不要仅依赖 `with sqlite3.connect(...) as conn:`，防止 Windows 下出现文件锁与 `ResourceWarning`。
3. **本机请求绕过系统代理**：请求 `127.0.0.1` 底层网关时必须显式禁用系统代理（如 `urllib.request.ProxyHandler({})` 或直连 `http.client.HTTPConnection("127.0.0.1", port)`）。
4. **保持中转层通用性**：`/v1/*` 聚合协议遵循 OpenAI 兼容与通用异步任务设计，不针对单一特定客户端硬编码耦合逻辑。

---

## 敏感信息红线（严禁提交）

提交代码或文档前，请确认不包含以下任何内容：
- 真实 `v1_api_key`（`gm_...`）、第三方 API Key、Access Token、Cookie 或后台密码；
- 个人真实邮箱、账号列表或本机绝对路径（如 `C:\Users\...`、`D:\...`）；
- 运行态文件：`settings.json`、`account-profiles.json`、`model-health.json`、`model-lifecycle.json`、`v1-tasks.db`、`.app-profile/`、`profiles/`、`browser-profiles/`、`*.log`。

---

## 提交前验证清单

请在提 PR 前运行以下检查并确保全部通过：

```bash
# 1. 全量单元测试（零网络依赖）
python -m unittest discover -s . -p "test_*.py"

# 2. 核心脚本语法检查
python -m py_compile app.py mcp_server.py

# 3. 前端脚本语法检查（需 Node.js）
node --check ui/app.js
```

---

## Commit 与 PR 规范

- 推荐使用 Conventional Commits 格式：
  - `feat(v1): ...`
  - `fix(window): ...`
  - `docs(readme): ...`
  - `test(health): ...`
- PR 描述请简要说明：**改动背景、核心方案、本地测试与验证结果**。
