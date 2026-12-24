# PrismGate 架构与模块索引

开发与验证步骤见 [贡献指南](../CONTRIBUTING.md)。能力数量以[生成清单](inventory.md)为准。

## 1. 核心职责

`PrismGate` 运行在 `http://127.0.0.1:18999`，承担三套紧密配合的职责：
1. **本机 All-in-One 2API 网关总控台（`/api/*` + `ui/` + `gateways/`）**：内置并统一管理 **7 个**本地网关——含 **5 个 Google 账号托管网关**（`AIStudio2API`、`Gemini2API`、`FlowMusic2API`、`Flow2API`、`Vids2API`）与 **2 个独立账号网关**（`Muse2API` / `muse2api`、`Grok2API` / `grok2api`）——的启停、看门狗自愈、日志裁剪、环境自检（`/api/preflight`）、本地代理自动探测（`/api/proxy/detect`）、Google 账号池自动续登、后台免密代理、Colab 算力池与空闲防烧 CU 守护。
2. **统一多模态聚合网关（`/v1/*` + `mcp_server.py`）**：把 **7 个**底层网关（5 个 Google 服务 + Muse AI + Grok）的异构接口与商业模型 + **13 个 Colab 开源算力虚拟模型（`colab/*`，CPU 0 CU 4 个 + T4 8 个 + A100 1 个分层；已包含在 `GET /v1/models` 目录中，不再重复相加）** 收敛成一套 OpenAI 风格 + 异步任务协议（提供 `/openapi.json` OpenAPI 3.0.3 规范），并通过声明 **11 个工具**（含能力查询、路由预检、统计分析、任务查询/取消及 `transcribe_audio`）的本机 MCP Server `1.2.0` 供外部插件与本机所有 AI Agent 统一调用（离线自动清单见 `docs/inventory.md`）。
3. **自动化持续演进闭环（`.github/workflows/` + `scripts/daily_radar.py`）**：每日通过 `synced_sha...main` 基线增量追踪 **7 个**上游仓库 + 本仓全量 Issues/PRs/评论 + 可扩展社媒反馈源，自动刷新看板 Issue 并推送离线排队 Webhook 给 T3 Code / 任意 ADE 客户端；打 `v*` Tag 自动构建内置嵌入式 Python 3.12 的 Windows 开箱即用客户端安装包。

---

### 从请求定位代码

- 控制台由 `ui/index.html` 加载各功能脚本，访问 `app.py` 的 `/api/*` 路由。Google 账号状态从 `core/account_sync.py` 跟到 `ui/access.js`，Grok 多账号从 `core/grok_accounts.py`、`core/grok_web_login.py` 跟到同一账号托管面板，任务查询从 `core/task_history.py` 跟到 `ui/history.js`。
- 外部客户端和 `mcp_server.py` 通过 `/v1/*` 进入聚合层。模型描述在 `core/model_catalog.py`，路由与参数处理在 `core/v1_gateway.py`，异步任务由 `core/v1_task_store.py` 持久化。
- `core/config.py` 区分程序目录和打包资源目录。源码版从 `scripts/` 启动，便携版直接启动可执行文件。可写配置和数据库跟随程序目录，打包后不能写到临时解压目录。

## 2. 目录与模块职责清单

```text
PrismGate/
├── app.py                        # HTTP 服务器入口（:18999）、/api/* 与 /v1/* 路由分发、pywebview 桌面窗口与系统托盘、后台守护线程
├── mcp_server.py                 # 零依赖本机 MCP Server 1.2.0（stdio JSON-RPC 2.0，11 个工具，直连 127.0.0.1:18999）
├── .gitleaks.toml                # Gitleaks 密钥扫描精准误报豁免配置
├── CHANGELOG.md                  # 人工维护的版本里程碑变更日志
├── assets/                       # 图标与品牌资源
├── config/
│   ├── services.json                 # 7 个内置网关元数据（5 个 Google 网关 + Muse2API + Grok2API；端口、启停脚本、日志路径、默认体检模型）
│   ├── radar-sources.json            # Daily Radar 巡检配置（7 个上游 main 基线 synced_sha、watch_paths、本仓与社媒源）
│   └── settings.example.json         # 默认配置模板（不含真实密钥）
├── gateways/                     # 内置 7 个 2API 网关纯净源码（运行态数据/日志/二进制在 .gitignore 忽略）
│   ├── AIStudio2API/             # (:2048,  Go)     Google AI Studio 网关
│   ├── Gemini2API/               # (:8007,  Go)     Gemini Web 网关
│   ├── FlowMusic2API/            # (:8008,  Go)     Lyria 音乐网关
│   ├── Flow2API/                 # (:8009,  Python) Google Flow 生图/视频/延长网关（优先解析 runtime/python）
│   ├── Vids2API/                 # (:8687,  Python) Google Vids 免打码生图/视频/语音网关（优先解析 runtime/python）
│   ├── muse2api/                 # (:18610, Python) Muse AI 网关（独立账号，优先解析 runtime/python）
│   └── Grok2API/                 # (:8010,  Go)     Grok Web/Build/Console 网关（独立账号，构建时获取）
├── core/                         # 核心业务模块
│   ├── task_queue.py             # 有界排队、并发限制与按客户端轮转（含零耗时安全估算）
│   ├── layout.py                 # 目录升级、备份、恢复（含 cp1252 控制台 UTF-8 输出兼容）
│   ├── task_history.py           # 任务历史查询、参数预览和重试
│   ├── asset_store.py            # >256KB 大文件 data: 媒体自动落盘（data/assets/）与安全读取索引
│   ├── api_keys.py               # 多子 API Key（pgk-*）SHA-256 哈希存储、吊销与 client_id 队列分组绑定
│   ├── analytics.py              # 近 N 天真实任务统计分析（成功率、模态分布、自动容灾次数）
│   ├── diagnostics.py            # 一键导出自动脱敏诊断包
│   ├── openapi.py                # OpenAPI 3.0.3 规范生成（GET /openapi.json）
│   ├── config.py                 # 常量、便携路径（兼容源码与 PyInstaller sys.frozen）、gateway_path() 与 services.json 加载
│   ├── preflight.py              # 首次启动环境自检（内置 Python、7 网关完整性、Chrome、代理、端口）与本机代理端口自动探测
│   ├── v1_gateway.py             # /v1 聚合核心：auto/* 智能路由、候选链容灾、参数归一化、前置校验、TTS/ASR
│   ├── v1_task_store.py          # /v1 异步任务 SQLite 轻量持久化层（显式 conn.close() 兼容 Windows 文件锁）
│   ├── colab_client.py           # 多账号 Google Colab CLI 授权、算力 CU 汇总、脚本执行与空闲自动释放守护
│   ├── colab_voice_clone.py      # Colab F5-TTS 开源语音克隆 Worker（/v1/audio/speech model="colab/voice-clone"）
│   ├── colab_studio.py           # Colab 无限画布多媒体工具箱（13 个 colab/* 虚拟模型，CPU 0 CU + T4 + A100 分层 + Drive 缓存）
│   ├── model_catalog.py          # 7 网关模型抓取、缓存、去重、三维能力画像（15 细分能力 + S/A/B/Legacy 梯队 + supported_params）
│   ├── grok_adapter.py           # Grok2API 渠道前缀、默认 Web、对话/生图/视频/TTS/ASR 适配与健康探测
│   ├── model_tester.py           # 底层多模态适配执行器（openai_chat / gemini_native / flow / muse / grok），负责协议转换与媒体提取
│   ├── model_health.py           # model-health.json 健康账本、404/410 下架识别、3~5 分钟内存短熔断、model-lifecycle.json 动态上下架
│   ├── health_check_runner.py    # 后台低速巡检调度器（按当前主力 S 级模型动态体检）
│   ├── account_probe.py          # 7 网关账号健康探测、Google 订阅等级（Free/Plus/Pro/Ultra）权威聚合与 Flow2API 等级回写
│   ├── account_sync.py           # 基于持久化 Chrome Profile 的一键/后台自动续登与 5 个 Google 网关同步（含冷却、串行锁与冲突保护）
│   ├── admin_auth.py             # 统一后台凭据同步（.env / TOML / SQLite bcrypt）与 Flow/FlowMusic/Vids 本机免密反代（:18991/:18992/:18993）
│   └── log_manager.py            # 事件环形缓冲与网关大日志自动裁剪
├── ui/                           # 原生零构建前端控制台（新增资源须同步加入 app.py 静态白名单）
│   ├── index.html                # 主控台、环境自检、系统/代理设置、账号同步、Colab 模板、聚合监控与折叠式运维工具栏
│   ├── app.js / style.css        # 主控台状态同步、模型测试、主题切换与基础样式
│   ├── access.js / access.css    # Google 账号池同步、逐网关重试与 Colab 算力台交互
│   ├── history.js / history.css  # 异步任务历史分页、详情与重试交互
│   ├── model_details.js / .css   # 模型能力详情抽屉
│   └── ops.js                    # 折叠式运维工具栏（路由预检 / 30 天统计 / 子 API Key / 导出脱敏诊断包）
├── scripts/
│   ├── check.py                  # 本地、CI 与发布共用检查入口
│   ├── 启动管理器.ps1 / .vbs      # Windows 源码版启动器
│   ├── daily_radar.py            # 插件化多源巡检雷达（Compare API 基线增量、全量分页 Issues/评论、65KB 防 422、--mark-synced）
│   └── generate_inventory.py     # 离线可复现能力清单生成与漂移校验（services.json / COLAB_VIRTUAL_MODELS / AUTO_ALIASES / mcp_server.TOOLS）
├── docs/
│   ├── inventory.md              # 自动生成的服务、Colab 虚拟模型、自动路由与 MCP 工具离线清单（CI 校验漂移）
│   ├── daily-triage-prompt.md    # 跨 ADE（T3 Code / Claude Code / Codex / Cursor）通用每日分诊提示词
│   └── images/                   # 脱敏高清界面截图（dashboard.png / v1-gateway.png）
├── .github/
│   ├── ISSUE_TEMPLATE/           # bug_report / feature_request / config.yml
│   ├── pull_request_template.md  # PR 核查模板
│   ├── release.yml               # GitHub Release 自动分类配置
│   ├── dependabot.yml            # 依赖更新巡检配置
│   └── workflows/
│       ├── ci.yml                # 并发控制 + Windows 单测/语法/清单漂移/核心 E2E + Playwright Edge UI E2E + Gitleaks
│       ├── release-windows.yml   # 自动编译 Go 网关 + PyInstaller + 嵌入 Python 3.12（剔除 playwright）+ 冒烟测试 + 发布 Release
│       └── daily-radar.yml       # 每日 07:17 UTC+8 巡检看板刷新 + Artifact 归档 + Webhook 推送
└── tests/                        # unit/、integration/、e2e/
```

> **运行态文件** 由 `data/`、`logs/` 及各内置网关独立管理。详见[任务调度和备份恢复](queue-and-storage.md)。

---

## 3. `/v1` 聚合层与 Colab 工具箱设计约定

### 3.1 智能路由别名（`auto/*`）与 6 种策略
在 `core/v1_gateway.py` 的 `_AUTO_ALIAS_MAP` 维护，遵循 **「免积分主力优先 → 耗积分高阶兜底」** 原则，结合短熔断、近 7 天 SQLite 预热指标与单模型精确可用账号数（`available_accounts`）自动过滤；支持通过请求头 `X-Routing-Strategy` 或 `/api/v1-gateway/route-preview` 选择 `balanced`、`free`、`fast`、`quality`、`stable`、`cost` 6 种策略，并落盘返回简明中文 `routing_reason`：
- `auto/chat-best` / `auto/chat-fast`：旗舰 / 轻量文本与多模态对话
- `auto/image-best`：通用生图与参考图编辑（传 `images` 自动进入图生图）
- `auto/video-best` / `auto/video-ref`：通用生视频 / 多图主体参考生视频
- `auto/music-best` / `auto/tts-best`：音乐作曲 / 语音配音

### 3.2 Colab 开源算力虚拟模型（`colab/*`，共 13 个，CPU + T4 + A100 分层）
由 `core/colab_studio.py` 与 `core/colab_voice_clone.py` 提供，自动曝光在 `GET /v1/models`（已包含在目录总数中，不再重复相加；完整表见 `docs/inventory.md`）：
- **免费 CPU（0 CU 消耗，4 个）**：`colab/video-to-gif`（高清循环 GIF）、`colab/kokoro-tts`（82M 极速旁白）、`colab/whisper-srt`（字/句级 SRT 字幕）、`colab/stem-split`（Demucs 人声/伴奏分离）
- **经济 T4（8 个）**：`colab/voice-clone`（F5-TTS 音色克隆）、`colab/talking-sonic`（Sonic + RealESRGAN 超分数字人口播）、`colab/music-acestep`（带歌词人声歌曲）、`colab/sdxl-lightning`（4 步极速生图/LoRA）、`colab/ltx-video`（2B 极速分镜视频）、`colab/upscale-rife`（1080p/2K 超分+补帧）、`colab/foley`（MMAudio 画面拟音）、`colab/rmbg`（透明 PNG 抠图）
- **高阶 A100（1 个）**：`colab/talking-minimax-h3`（ComfyUI v3 + MiniMax-H3 精品数字人口播，自动复用在线 A100）

### 3.3 参数归一化、容灾与动态生命周期
- **画幅自动换算**：OpenAI `size` 自动归一化为 `aspect_ratio`；支持 `first_frame`/`last_frame`、`negative_prompt`、`n`、`video_media_id`、`reference_audio`、`lyrics`、`lora`、`boomerang` 等参数。
- **持久化与大文件资产**：由 `core/v1_task_store.py` 写入 `data/databases/v1-tasks.db`；超过 256KB 的 `data:` 媒体由 `core/asset_store.py` 自动转存至 `data/assets/` 并替换为 `/api/v1-gateway/assets/{id}` 安全读取端点；重启时自动从 SQLite 预热近 7 天模型成功率与耗时指标，遗留未完成任务标 `failed`。
- **错误三分类**：`model_health.classify_error` 识别 `deprecated`（含 HTTP `404` / `410 Gone`，7 天自动隐藏并定期复探）、`requires_pro`/`requires_ultra`（按在线账号池订阅等级动态显隐）、`transient`（3~5 分钟内存短熔断）。
