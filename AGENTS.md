# GatewayManager 开发与迭代指南（AGENTS.md）

本文件是 `GatewayManager` 仓库面向所有 AI Agent（Claude Code / Codex / Antigravity / Pi / Cursor）与维护者的核心工程指南。

---

## 1. 核心职责

`GatewayManager` 运行在 `http://127.0.0.1:18999`，承担两套紧密配合的职责：
1. **本机 2API 网关总控台（`/api/*` + `ui/`）**：统一管理 `AIStudio2API`、`Gemini2API`、`FlowMusic2API`、`Flow2API`、`muse2api` 五个本地网关的启停、看门狗自愈、日志裁剪、Git 更新与 Go 编译、Google 账号池自动续登、后台免密代理、Colab CLI 算力池状态。
2. **统一多模态聚合网关（`/v1/*` + `mcp_server.py`）**：把 5 个底层网关的异构接口与 90+ 模型收敛成一套 OpenAI 风格 + 异步任务协议，供 `BeefTV` 插件与本机所有 AI Agent 统一调用。

---

## 2. 目录与模块职责清单

```text
GatewayManager/
├── app.py                        # HTTP 服务器入口（:18999）、所有 /api/* 与 /v1/* 路由分发、服务进程控制与后台守护线程
├── mcp_server.py                 # 零依赖本机 MCP Server（stdio JSON-RPC 2.0，直连 127.0.0.1:18999/v1）
├── services.json                 # 5 个底层网关元数据（端口、启停脚本、日志路径、Git 上游与 Go 编译目标）
├── ui/                           # 原生零构建前端控制台
│   ├── index.html                # 主控台与账号同步/凭据/模型调试/聚合监控弹窗 DOM
│   ├── app.js                    # 前端状态同步、SSE 实时推送、模型测试与控制交互
│   └── style.css                 # 控制台样式
├── core/                         # 核心业务模块（单一职责拆分）
│   ├── config.py                 # 常量、路径、settings.json 读写与默认值
│   ├── v1_gateway.py             # /v1 聚合核心：auto/* 智能路由、候选链容灾、参数归一化、前置校验、SQLite 任务持久化、TTS/ASR
│   ├── model_catalog.py          # 5 网关模型抓取、缓存、去重、三维能力画像（15 细分能力 + S/A/B/Legacy 梯队 + supported_params）
│   ├── model_tester.py           # 底层多模态适配执行器（openai_chat / gemini_native / flow / muse），负责协议转换与媒体提取
│   ├── model_health.py           # model-health.json 健康账本、错误分类、3~5 分钟内存短熔断、model-lifecycle.json 动态上下架
│   ├── health_check_runner.py    # 后台低速巡检调度器（按当前主力 S 级模型动态体检）
│   ├── account_probe.py          # 5 网关账号健康探测、Google 订阅等级（Free/Plus/Pro/Ultra）权威聚合与 Flow2API 等级回写
│   ├── account_sync.py           # 基于持久化 Chrome Profile 的一键/后台自动续登与跨网关同步（含冷却、串行锁与冲突保护）
│   ├── admin_auth.py             # 统一后台凭据同步（.env / TOML / SQLite bcrypt）与 Flow/FlowMusic 本机免密反代（:18991/:18992）
│   ├── colab_client.py           # 多账号 Google Colab CLI 授权、算力 CU 汇总与脚本执行
│   ├── updater.py                # 5 个底层网关 Git 远端检查、拉取更新、分支对齐与 Go 二进制重编译
│   ├── log_manager.py            # 事件环形缓冲与网关大日志自动裁剪
│   └── process_utils.py          # Windows 进程/端口探测与无窗口启动工具
└── test_*.py                     # unittest 单元测试套件（全量零网络依赖，秒级完成）
```

> **运行态文件（均在 `.gitignore` 中，勿提交）**：`settings.json`、`account-profiles.json`、`model-health.json`（按需）、`model-lifecycle.json`、`v1-tasks.db`、`.app-profile/`、`browser-profiles/`、`logs/`、`_start_*.log`。

---

## 3. `/v1` 聚合层设计约定

### 3.1 智能路由别名（`auto/*`）
在 `core/v1_gateway.py` 的 `_AUTO_ALIAS_MAP` 维护，遵循 **「免积分主力优先 → 耗积分高阶兜底」** 原则，结合短熔断与订阅能力自动过滤：
- `auto/chat-best` / `auto/chat-fast`：旗舰 / 轻量文本与多模态对话
- `auto/image-best`：通用生图与参考图编辑（传 `images` 自动进入图生图）
- `auto/video-best` / `auto/video-ref`：通用生视频 / 多图主体参考生视频
- `auto/music-best` / `auto/tts-best`：音乐作曲 / 语音配音

### 3.2 参数归一化与前置校验（`normalize_media_params`）
- **画幅自动换算**：支持 OpenAI `size`（如 `1920x1080`、`1024x1792`、`1024x1024`）自动归一化为标准 `aspect_ratio`（`16:9`、`9:16`、`1:1`）。
- **多端参数统一接住**：`resolution`、`quality`、`service_id`、`negative_prompt`、`voice`、`first_frame` + `last_frame`（自动组装为有序 `images`）、生图 `n`（1~4 自动循环补齐）、视频延长 `video_media_id`。
- **前置快速失败**：按 `model_catalog` 元数据校验 `min_images`、`max_images`、`requires_video_id`，不合法直接秒回清晰 `HTTP 400`，不浪费上游等待。
- **能力自描述**：`GET /v1/models` 每个真实模型均返回 `tier`、`sub_category`、`sub_category_label`、`recommended`、`tags`、`supported_params`。

### 3.3 异步任务容灾与持久化
- `/v1/images/tasks`、`/v1/videos`、`/v1/audio/tasks` 全部通过 `resolve_model_candidates` 获取候选链，`_run_task` 顺序容灾，首节点失败立即触发 `model_health.observe_outcome`（短熔断/生命周期打标）并自动切换下一候选。
- 任务状态轻量写入 `v1-tasks.db`（忽略 >256KB 的内联 data URL 防止数据库膨胀）；重启后未完成任务自动标 `failed` 并附明确重启原因，已完成任务结果保留可查。
- 针对 Flow 视频响应自动提取 `video_media_id`，供 `omni-1.2-flash-extend` 等续写模型闭环调用。

### 3.4 动态过滤与模型生命周期
- 自动过滤不兼容 HTTP/离线视频工作流的实时流/坏模型（如 `*-live*`、`gemini-gif*`）。
- `model_health.classify_error` 将上游错误分为 `deprecated`（连续命中进入下架隐藏）、`requires_pro`（依赖账号池是否有 Pro/Ultra 动态显隐）、`transient`（触发 3~5 分钟内存短熔断）。

---

## 4. 开发与验收标准（SOP）

### 4.1 编码硬约束
1. **Python 零重依赖**：优先使用 Python 标准库（`http.server`、`urllib`、`sqlite3`、`threading`），不随意引入 FastAPI/aiohttp 等第三方框架。
2. **SQLite 句柄必须显式关闭**：统一使用 `conn = sqlite3.connect(...); try: ... finally: conn.close()`，严禁只写 `with sqlite3.connect(...) as conn:`（Windows 会留文件锁）。
3. **本机请求禁用代理**：凡向 `127.0.0.1` 发起 HTTP 请求（`urllib` / `http.client`），必须使用 `ProxyHandler({})` 或直连 `HTTPConnection("127.0.0.1", port)`。
4. **BeefTV 插件同步**：凡改动 `/v1/models` 字段、异步任务返回字段或新增通用参数，同步检查并更新 `../BeefTV/beeftv-plugin-gateway-manager/provider.mjs`。

### 4.2 必跑测试与语法检查（新功能/迭代铁律）
> **硬性要求**：任何新功能或逻辑迭代，交付前必须同时具备 **① 对应单元测试 + ② 端到端测试 + ③ 重启服务后的真实在线验证**，不可只跑语法检查或只靠 Mock 宣称完成。

```powershell
# 1. 全量单元测试（应 100% 通过且无 ResourceWarning）
cd "D:\Desktop links\Workspace\无限画布视频工作流\GatewayManager"
python -m unittest discover -s . -p "test_*.py"

# 2. 前端与 BeefTV 插件语法检查
node --check ui\app.js
node --check ..\BeefTV\beeftv-plugin-gateway-manager\provider.mjs

# 3. MCP Server 语法检查
python -m py_compile app.py mcp_server.py
```

### 4.3 修改代码后重启与在线验收
1. 查出监听 `18999` 端口的旧进程并结束，再用 `..\Gateway\Flow2API\.venv\Scripts\pythonw.exe`（不要直接用系统默认 `python`，系统默认环境无 `pystray` 依赖）配合 `Start-Process` 独立拉起 `app.py --no-window`（或执行 `.\启动管理器.ps1`）。
2. 等待 3~5 秒后验证 `GET http://127.0.0.1:18999/api/status` 返回 `200` 且 5 个底层网关均为 `running: true`。
3. 带 Bearer Key 验证 `GET /v1/models` 及本次改动涉及的端点。

---

## 5. 常见迭代任务速查

| 迭代需求 | 需要改动的文件 | 配套单测 |
| :--- | :--- | :--- |
| 调整模型分级 / 新增 `auto/*` 别名 / 过滤不可用模型 | `core/model_catalog.py`、`core/v1_gateway.py` | `test_v1_gateway.py` |
| 新增或兼容媒体请求参数 | `core/v1_gateway.py` (`normalize_media_params` / `_execute`)、`core/model_tester.py`、`../BeefTV/beeftv-plugin-gateway-manager/provider.mjs` | `test_v1_gateway.py`、`test_v1_routes_and_persistence.py` |
| 调整账号续登 / 订阅等级识别 | `core/account_sync.py`、`core/account_probe.py` | `test_account_sync.py`、`test_account_probe.py` |
| 修改统一后台免密代理或凭据同步 | `core/admin_auth.py` | `test_admin_auth.py` |
| 新增 `/v1/*` 端点或 MCP 工具 | `core/v1_gateway.py`、`app.py`、`mcp_server.py` | `test_v1_routes_and_persistence.py`、`test_mcp_server.py` |
| 修改健康体检清单或熔断策略 | `core/health_check_runner.py`、`core/model_health.py` | `test_health_sweep.py`、`test_model_health.py` |
