# GatewayManager 开发与迭代指南（AGENTS.md）

本文件是 `GatewayManager` All-in-One 开源单仓面向所有 AI Agent（Claude Code / Codex / Antigravity / Pi / Cursor）与维护者的核心工程指南。

---

## 1. 核心职责

`GatewayManager` 运行在 `http://127.0.0.1:18999`，承担三套紧密配合的职责：
1. **本机 All-in-One 2API 网关总控台（`/api/*` + `ui/` + `gateways/`）**：内置并统一管理 `AIStudio2API`、`Gemini2API`、`FlowMusic2API`、`Flow2API`、`muse2api` 五个本地网关的启停、看门狗自愈、日志裁剪、环境自检（`/api/preflight`）、本地代理自动探测（`/api/proxy/detect`）、Google 账号池自动续登、后台免密代理、Colab 算力池与空闲防烧 CU 守护。
2. **统一多模态聚合网关（`/v1/*` + `mcp_server.py`）**：把 5 个底层网关的异构接口与 90+ 商业模型 + **11 个 Colab 开源算力虚拟模型（`colab/*`，CPU 0 CU + T4 分层）** 收敛成一套 OpenAI 风格 + 异步任务协议，供 `BeefTV` 插件与本机所有 AI Agent 统一调用。
3. **自动化持续演进闭环（`.github/workflows/` + `scripts/daily_radar.py`）**：每日通过 `synced_sha...main` 基线增量追踪 5 个上游仓库 + 本仓全量 Issues/PRs/评论 + 可扩展社媒反馈源，自动刷新看板 Issue 并推送离线排队 Webhook 给 T3 Code / 任意 ADE 客户端；打 `v*` Tag 自动构建内置嵌入式 Python 3.12 的 Windows 开箱即用客户端安装包。

---

## 2. 目录与模块职责清单

```text
GatewayManager/
├── app.py                        # HTTP 服务器入口（:18999）、/api/* 与 /v1/* 路由分发、pywebview 桌面窗口与系统托盘、后台守护线程
├── mcp_server.py                 # 零依赖本机 MCP Server（stdio JSON-RPC 2.0，直连 127.0.0.1:18999/v1）
├── services.json                 # 5 个内置网关元数据（端口、启停脚本、日志路径、默认体检模型）
├── radar-sources.json            # Daily Radar 巡检配置（5 个上游 main 基线 synced_sha、watch_paths、本仓与社媒源）
├── settings.example.json         # 默认配置模板（不含真实密钥）
├── gateways/                     # 内置 5 个 2API 网关纯净源码（运行态数据/日志/二进制在 .gitignore 忽略）
│   ├── AIStudio2API/             # (:2048,  Go)     Google AI Studio 网关
│   ├── Gemini2API/               # (:8007,  Go)     Gemini Web 网关
│   ├── FlowMusic2API/            # (:8008,  Go)     Lyria 音乐网关
│   ├── Flow2API/                 # (:8009,  Python) Google Flow 生图/视频/延长网关（优先解析 runtime/python）
│   └── muse2api/                 # (:18610, Python) Muse AI 网关（优先解析 runtime/python）
├── core/                         # 核心业务模块（单一职责拆分）
│   ├── config.py                 # 常量、便携路径（兼容源码与 PyInstaller sys.frozen）、gateway_path() 与 services.json 加载
│   ├── preflight.py              # 首次启动环境自检（内置 Python、5 网关完整性、Chrome、代理、端口）与本机代理端口自动探测
│   ├── v1_gateway.py             # /v1 聚合核心：auto/* 智能路由、候选链容灾、参数归一化、前置校验、TTS/ASR
│   ├── v1_task_store.py          # /v1 异步任务 SQLite 轻量持久化层（显式 conn.close() 兼容 Windows 文件锁）
│   ├── colab_client.py           # 多账号 Google Colab CLI 授权、算力 CU 汇总、脚本执行与空闲自动释放守护
│   ├── colab_voice_clone.py      # Colab F5-TTS 开源语音克隆 Worker（/v1/audio/speech model="colab/voice-clone"）
│   ├── colab_studio.py           # Colab 无限画布多媒体工具箱（11 个 colab/* 虚拟模型，CPU 0 CU + T4 分层 + Drive 缓存）
│   ├── model_catalog.py          # 5 网关模型抓取、缓存、去重、三维能力画像（15 细分能力 + S/A/B/Legacy 梯队 + supported_params）
│   ├── model_tester.py           # 底层多模态适配执行器（openai_chat / gemini_native / flow / muse），负责协议转换与媒体提取
│   ├── model_health.py           # model-health.json 健康账本、404/410 下架识别、3~5 分钟内存短熔断、model-lifecycle.json 动态上下架
│   ├── health_check_runner.py    # 后台低速巡检调度器（按当前主力 S 级模型动态体检）
│   ├── account_probe.py          # 5 网关账号健康探测、Google 订阅等级（Free/Plus/Pro/Ultra）权威聚合与 Flow2API 等级回写
│   ├── account_sync.py           # 基于持久化 Chrome Profile 的一键/后台自动续登与跨网关同步（含冷却、串行锁与冲突保护）
│   ├── admin_auth.py             # 统一后台凭据同步（.env / TOML / SQLite bcrypt）与 Flow/FlowMusic 本机免密反代（:18991/:18992）
│   └── log_manager.py            # 事件环形缓冲与网关大日志自动裁剪
├── ui/                           # 原生零构建前端控制台
│   ├── index.html                # 主控台、环境自检、系统/代理设置、账号同步、Colab 12 预设模板与聚合监控弹窗
│   ├── app.js                    # 前端状态同步、SSE 实时推送、模型测试、自检与代理自动探测交互
│   └── style.css                 # 控制台样式
├── scripts/
│   └── daily_radar.py            # 插件化多源巡检雷达（Compare API 基线增量、全量分页 Issues/评论、65KB 防 422、--mark-synced）
├── docs/
│   ├── daily-triage-prompt.md    # 跨 ADE（T3 Code / Claude Code / Codex / Cursor）通用每日分诊提示词
│   └── images/                   # 脱敏高清界面截图（dashboard.png / v1-gateway.png）
├── .github/workflows/
│   ├── ci.yml                    # Windows 全量单元测试 + 语法检查 + gitleaks 密钥扫描
│   ├── release-windows.yml       # 自动编译 Go 网关 + PyInstaller + 嵌入 Python 3.12（剔除 playwright）+ 冒烟测试 + 发布 Release
│   └── daily-radar.yml           # 每日 08:30 CST 巡检看板刷新 + Artifact 归档 + T3 Code Webhook 推送
└── test_*.py                     # unittest 单元测试套件（全量零网络依赖，秒级完成）
```

> **运行态文件（均在 `.gitignore` 中，勿提交）**：`settings.json`、`account-profiles.json`、`model-health.json`、`model-lifecycle.json`、`v1-tasks.db`、`.app-profile/`、`profiles/`、`browser-profiles/`、`colab-accounts/`、`logs/`、`runtime/`、`_start_*.log`。

---

## 3. `/v1` 聚合层与 Colab 工具箱设计约定

### 3.1 智能路由别名（`auto/*`）
在 `core/v1_gateway.py` 的 `_AUTO_ALIAS_MAP` 维护，遵循 **「免积分主力优先 → 耗积分高阶兜底」** 原则，结合短熔断与订阅能力自动过滤：
- `auto/chat-best` / `auto/chat-fast`：旗舰 / 轻量文本与多模态对话
- `auto/image-best`：通用生图与参考图编辑（传 `images` 自动进入图生图）
- `auto/video-best` / `auto/video-ref`：通用生视频 / 多图主体参考生视频
- `auto/music-best` / `auto/tts-best`：音乐作曲 / 语音配音

### 3.2 Colab 开源算力虚拟模型（`colab/*`，CPU + T4 分层）
由 `core/colab_studio.py` 与 `core/colab_voice_clone.py` 提供，自动曝光在 `GET /v1/models`：
- **免费 CPU（0 CU 消耗）**：`colab/video-to-gif`（高清循环 GIF）、`colab/kokoro-tts`（82M 极速旁白）、`colab/whisper-srt`（字/句级 SRT 字幕）、`colab/stem-split`（Demucs 人声/伴奏分离）
- **经济 T4**：`colab/voice-clone`（F5-TTS 音色克隆）、`colab/music-acestep`（带歌词人声歌曲）、`colab/sdxl-lightning`（4 步极速生图/LoRA）、`colab/ltx-video`（2B 极速分镜视频）、`colab/upscale-rife`（1080p 超分+补帧）、`colab/foley`（MMAudio 画面拟音）、`colab/rmbg`（透明 PNG 抠图）

### 3.3 参数归一化、容灾与动态生命周期
- **画幅自动换算**：OpenAI `size` 自动归一化为 `aspect_ratio`；支持 `first_frame`/`last_frame`、`negative_prompt`、`n`、`video_media_id`、`reference_audio`、`lyrics`、`lora`、`boomerang` 等参数。
- **持久化**：由 `core/v1_task_store.py` 轻量写入 `v1-tasks.db`（忽略 >256KB 内联 data URL）；重启后未完成任务自动标 `failed`。
- **错误三分类**：`model_health.classify_error` 识别 `deprecated`（含 HTTP `404` / `410 Gone`，7 天自动隐藏并定期复探）、`requires_pro`/`requires_ultra`（按在线账号池订阅等级动态显隐）、`transient`（3~5 分钟内存短熔断）。

---

## 4. 开发与验收标准（SOP）

### 4.1 编码硬约束
1. **Python 零重依赖**：优先使用 Python 标准库（`http.server`、`urllib`、`sqlite3`、`threading`），不随意引入 FastAPI/aiohttp 等第三方框架。
2. **SQLite 句柄必须显式关闭**：统一使用 `conn = sqlite3.connect(...); try: ... finally: conn.close()`，严禁只写 `with sqlite3.connect(...) as conn:`（Windows 会留文件锁）。
3. **本机请求禁用代理**：凡向 `127.0.0.1` 发起 HTTP 请求（`urllib` / `http.client`），必须使用 `ProxyHandler({})` 或直连 `HTTPConnection("127.0.0.1", port)`。
4. **BeefTV 插件同步**：凡改动 `/v1/models` 字段、异步任务返回字段或新增通用参数，同步检查并更新 `../BeefTV/beeftv-plugin-gateway-manager/provider.mjs`。
5. **不恢复面板一键更新**：GatewayManager 为内置单仓模式，所有上游演进统一经由 `Daily Radar` 巡检与代码仓库迭代推进；合并上游改动后执行 `python scripts/daily_radar.py --config radar-sources.json --mark-synced <id> <sha>` 更新基线。

### 4.2 必跑测试与语法检查（新功能/迭代铁律）
> **硬性要求**：任何新功能或逻辑迭代，交付前必须同时具备 **① 对应单元测试 + ② 端到端测试 + ③ 重启服务后的真实在线验证**，不可只跑语法检查或只靠 Mock 宣称完成。

```powershell
# 1. 全量单元测试（应 100% 通过且无 ResourceWarning）
cd GatewayManager
python -m unittest discover -s . -p "test_*.py"

# 2. 前端与 BeefTV 插件语法检查
node --check ui\app.js
node --check ..\BeefTV\beeftv-plugin-gateway-manager\provider.mjs

# 3. 核心脚本语法检查
python -m py_compile app.py mcp_server.py scripts\daily_radar.py
```

### 4.3 修改代码后重启与在线验收
1. 查出监听 `18999` 端口的旧 `python` 进程并结束（务必过滤 `$_.Name -like "python*"` 避免误杀自身终端）。
2. 通过 `explorer.exe` 拉起桌面快捷方式（或 `GatewayManager\.venv\Scripts\pythonw.exe app.py --no-window` 独立脱离终端会话启动），确保托盘进程在命令结束后持续常驻。
3. 在**独立命令**中验证 `GET http://127.0.0.1:18999/api/status` 返回 `200` 且 5 个底层网关均为 `running: true`，并带 Bearer Key 验证 `GET /v1/models` 及本次改动涉及的端点。

---

## 5. 常见迭代任务速查

| 迭代需求 | 需要改动的文件 | 配套单测 |
| :--- | :--- | :--- |
| 调整模型分级 / 新增 `auto/*` 别名 / 过滤不可用模型 | `core/model_catalog.py`、`core/v1_gateway.py` | `test_v1_gateway.py` |
| 新增 Colab 开源算力模型或场景模板 | `core/colab_studio.py`、`core/v1_gateway.py`、`ui/index.html`、`ui/app.js` | `test_colab_studio.py` |
| 新增或兼容媒体请求参数 | `core/v1_gateway.py`、`core/model_tester.py`、`../BeefTV/beeftv-plugin-gateway-manager/provider.mjs` | `test_v1_gateway.py`、`test_v1_routes_and_persistence.py` |
| 调整环境自检或本机代理探测 | `core/preflight.py`、`app.py`、`ui/` | `test_preflight.py` |
| 调整账号续登 / 订阅等级识别 | `core/account_sync.py`、`core/account_probe.py` | `test_account_sync.py`、`test_account_probe.py` |
| 调整每日多源巡检雷达或同步基线 | `radar-sources.json`、`scripts/daily_radar.py`、`.github/workflows/daily-radar.yml` | `test_daily_radar.py` |
| 调整 Windows 开箱即用打包流水线 | `.github/workflows/release-windows.yml` | 云端 `workflow_dispatch` 冒烟验收 |
