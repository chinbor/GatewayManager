# GatewayManager

**简体中文** | [English](README.en.md)

> 纯本机运行的 All-in-One 多模态 **2API 网关总控台 + OpenAI 兼容统一聚合网关 + 本机 MCP Server**。

---

## 界面预览

| 主控制台（5 大内置网关 + Colab 算力 + 实时日志） | `/v1` 统一聚合网关监控 |
| :---: | :---: |
| ![主控制台](docs/images/dashboard.png) | ![聚合网关监控](docs/images/v1-gateway.png) |

`GatewayManager` 面向需要同时管理多个本地 2API 网关（文本、图片、视频、音乐、语音 TTS/ASR）的创作者与 AI Agent 开发者。它以极简零重依赖的 Python 标准库架构，把多个异构本地网关收口到统一地址 `http://127.0.0.1:18999`，提供可视化桌面托盘管理、账号健康监控与订阅分层、智能场景路由（`auto/*`）、动态模型生命周期治理与本机 MCP 工具接入。

---

## 核心特性

- **All-in-One 多网关生命周期总控台**
  - 内置 5 大 2API 网关源码（`AIStudio2API`、`Gemini2API`、`FlowMusic2API`、`Flow2API`、`muse2api`），Windows Release 安装包直接内置嵌入式 Python 3.12 与编译好的二进制，**零宿主机依赖解压即用**。
  - 看门狗进程自愈、大日志自动裁剪、**首次启动环境自检（`🧪 自检`）**、**面板代理可视化配置与端口自动探测**（`7897 / 7890 / 10808 / 10809`）。
  - 桌面端原生 `pywebview` 窗口 + 系统托盘常驻（`--no-window` 支持静默隐藏，点击托盘随时唤出）。
- **Colab 开源算力工具箱（11 个 `/v1` 虚拟模型，CPU 0 CU + T4 分层）**
  - **免费 CPU（0 CU）**：`colab/video-to-gif`（高清循环 GIF）、`colab/kokoro-tts`（82M 极速旁白）、`colab/whisper-srt`（字级 SRT 字幕）、`colab/stem-split`（Demucs 人声分离）。
  - **经济 T4**：`colab/voice-clone`（F5-TTS 音色克隆）、`colab/music-acestep`（带歌词人声歌曲）、`colab/sdxl-lightning`（4 步极速生图/LoRA）、`colab/ltx-video`（2B 极速分镜视频）、`colab/upscale-rife`（超分+补帧）、`colab/foley`（MMAudio 画面拟音）、`colab/rmbg`（透明 PNG 抠图）。
  - 内置多账号 CU 监控与 **空闲自动释放守护**（默认 30 分钟自动销毁闲置 VM 防烧额度）。
- **OpenAI 兼容统一多模态聚合层（`/v1/*`）**
  - 统一文本对话（真流式 SSE + 工具调用透传）、文/图生图、文/图/多图参考生视频、视频续写、AI 作曲、TTS 语音合成与 ASR 语音转写。
  - **跨平台媒体输出标准化**：自动代下载受限外链图片/音频为标准 `data:<mime>;base64,...`（支持 `response_format="url"` 透传），并将 MP4/M4A 音频自动转码为通用 MP3。
  - **参数归一化与前置校验**：自动将 OpenAI `size` 换算为 `aspect_ratio`，统一承接 `first_frame` / `last_frame`、`negative_prompt`、`n`、`video_media_id` 等参数，不合法请求直接秒返 `400`。
  - **SQLite 轻量持久化**：异步任务状态落盘至 `v1-tasks.db`，支持并发排队控制与取消任务。
- **智能路由与动态模型生命周期治理**
  - **`auto/*` 语义化场景别名**：`auto/chat-best`、`auto/chat-fast`、`auto/image-best`、`auto/video-best`、`auto/video-ref`、`auto/music-best`、`auto/tts-best`，按「免积分优先 → 高阶兜底」自动选型与多网关容灾。
  - **三分类错误治理**：自动区分「确认下架 / 404」（临时下架并定期复探）、「订阅权限受限 / 403」（按账号池是否含 Pro/Ultra 动态显隐）与「临时波动 / 429 / 5xx」（3~5 分钟内存短熔断，供 `auto/*` 快速切换）。
  - **人工最高优先级覆盖**：支持在 `settings.json` 中热配置 `v1_disabled_models`（强制禁用）与 `v1_pinned_models`（强制保留）。
- **零依赖本机 MCP Server（`mcp_server.py`）**
  - 开箱即用的 stdio JSON-RPC 2.0 服务，让 Claude Code、Codex、Cursor、Antigravity 等 AI Agent 直接调用生图、生视频、作曲与配音工具。

---

## 系统架构

```text
┌──────────────────────────────────────────────────────────────────────┐
│ 上层调用方（纯本机 127.0.0.1）                                         │
│ ├─ 桌面创作客户端 / 自定义脚本 / OpenAI SDK   → http://127.0.0.1:18999/v1 │
│ └─ AI Agent（Claude Code / Codex / Cursor）  → python mcp_server.py   │
└──────────────────────────────────┬───────────────────────────────────┘
                                   │ Bearer Token (settings.json)
                                   ▼
┌──────────────────────────────────────────────────────────────────────┐
│ GatewayManager (http://127.0.0.1:18999)                              │
│ ├─ 服务守护与 Web/桌面控制台 (/api/* + ui/)                            │
│ ├─ 账号健康探测、自动续登与订阅分层同步                                 │
│ ├─ /v1 统一聚合层 (auto/* 路由 / 容灾 / 参数归一化 / SQLite 任务持久化)  │
│ └─ 模型健康与动态生命周期账本 (短熔断 / 权限显隐 / 下架隐藏)             │
└──────────────────────────────────┬───────────────────────────────────┘
                                   │ 127.0.0.1 直连（绕过系统代理）
                                   ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 底层本地 2API 网关（由 services.json 声明，可自由增删）                 │
│ ├─ AIStudio2API  (:2048)   文本 / 生图 / 视频 / 音乐 / TTS            │
│ ├─ Gemini2API    (:8007)   Gemini Web 文本 / 生图 / 视频 / 音乐       │
│ ├─ FlowMusic2API (:8008)   Lyria 音乐生成                             │
│ ├─ Flow2API      (:8009)   Google Flow 高阶生图 / 视频 / 视频续写     │
│ └─ muse2api      (:18610)  Muse AI 文本 / 生图 / 视频                 │
└──────────────────────────────────────────────────────────────────────┘
```

---

## 快速开始

### 方式一：下载 Windows 开箱即用安装包（推荐）

前往 [GitHub Releases](https://github.com/chinbor/GatewayManager/releases) 下载最新版 `GatewayManager-v*-windows-amd64.zip`（内置 `GatewayManager.exe` + 5 大网关 + 嵌入式 Python 3.12 运行时，**无需安装 Python / Go / Node.js**）：

1. 解压到短路径目录（如 `D:\GatewayManager`）；
2. 双击 `GatewayManager.exe` 启动；
3. 点击顶部 **`⚙ 设置` → `🔍 自动探测`** 确认本地代理，点击 **`🧪 自检`** 检查环境，在下方账号池点击 **一键登录 Google** 即可开始使用。

### 方式二：从源码运行（开发者）

- **Python 3.10+**（核心 HTTP 与 `/v1` 聚合层仅依赖标准库）
- **可选依赖**（桌面窗口与托盘图标）：`pywebview`、`pystray`、`Pillow`
- **可选工具**：`ffmpeg`（用于将 `.m4a` / MP4 容器音频自动转为通用 MP3，加入 `PATH` 即可自动识别）

```bash
git clone https://github.com/chinbor/GatewayManager.git
cd GatewayManager

# 安装桌面端与托盘可选依赖（仅做纯命令行 API 中转时可跳过）
pip install -r requirements.txt

# 复制示例配置（settings.json 已在 .gitignore 中，不会被提交）
cp settings.example.json settings.json
```

> 首次启动时，若 `settings.json` 中的 `v1_api_key` 为空，程序会自动生成高强度随机密钥（`gm_...`）并写回本地 `settings.json`。

### 3. 启动服务

```bash
# 方式 A：带原生桌面窗口与系统托盘启动
python app.py

# 方式 B：静默托盘模式（后台隐藏原生窗口，随时从托盘唤出）
python app.py --no-window
```

启动后访问控制台：`http://127.0.0.1:18999/`。

### 环境变量（可选）

| 环境变量 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `GM_PROXY_URL` | 外链媒体代下载与远端更新检查使用的 HTTP 代理（海外直连可设为空字符串 `""`） | `http://127.0.0.1:7897` |
| `GM_MEDIA_PROXY` | 单独覆盖 `/v1` 外链媒体代下载代理（优先于 `GM_PROXY_URL`） | 继承 `GM_PROXY_URL` |
| `GM_V1_MAX_CONCURRENT` | `/v1` 异步媒体任务最大并发数 | `4` |
| `GM_V1_FLOW_CONCURRENT` | `flow2api` 网关并发信号量上限 | `1` |
| `GM_V1_TASK_TIMEOUT` | 单个异步任务超时秒数 | `900` |

---

## `/v1` 统一 API 速查

所有 `/v1/*` 端点均使用标准 `Authorization: Bearer <v1_api_key>` 鉴权。

| 方法与路径 | 用途 |
| :--- | :--- |
| `GET /v1/models` | 列出全部可用模型、`auto/*` 智能别名、健康度与 `supported_params` |
| `POST /v1/chat/completions` | 文本对话 / 多模态识图 / 工具调用（支持 `stream: true` 真流式 SSE） |
| `POST /v1/images/generations` | 同步生图（支持 `size` 自动换算、`n` 多图、`negative_prompt`） |
| `POST /v1/images/tasks` & `GET /v1/images/tasks/{id}` | 异步生图 / 图生图任务（支持多网关容灾） |
| `POST /v1/videos` & `GET /v1/videos/{id}` | 异步文生视频 / 首尾帧 / 多图参考 / 视频续写（`video_media_id`） |
| `POST /v1/audio/tasks` & `GET /v1/audio/tasks/{id}` | 异步音乐生成 / TTS 任务 |
| `POST /v1/audio/speech` | OpenAI 标准 TTS（直接返回 `audio/wav` 或 `audio/mpeg` 二进制流） |
| `POST /v1/audio/transcriptions` | 音频转写 ASR（返回 `{"text": "..."}`） |
| `POST /v1/tasks/{id}/cancel` | 取消排队中或处理中的异步任务 |

### 调用示例

```bash
# 查看可用模型列表
curl -s http://127.0.0.1:18999/v1/models \
  -H "Authorization: Bearer YOUR_V1_API_KEY"

# 使用 auto/chat-best 发起流式对话
curl -N http://127.0.0.1:18999/v1/chat/completions \
  -H "Authorization: Bearer YOUR_V1_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto/chat-best",
    "stream": true,
    "messages": [{"role": "user", "content": "用一句话介绍 GatewayManager"}]
  }'
```

---

## 接入本机 MCP Server

`mcp_server.py` 零第三方依赖，自动读取同目录 `settings.json` 中的 `v1_api_key`，提供 `list_models`、`generate_image`、`generate_video`、`generate_music`、`text_to_speech` 5 个工具。

在支持 MCP 的客户端配置中加入：

```json
{
  "mcpServers": {
    "gateway-manager": {
      "command": "python",
      "args": ["/path/to/GatewayManager/mcp_server.py"]
    }
  }
}
```

---

## 安全与隐私说明

- `GatewayManager` **仅设计用于本机回环地址（`127.0.0.1`）运行**，请勿直接暴露至公网。
- 所有密钥、账号配置、Cookie、任务数据库均位于 `.gitignore` 忽略清单中（如 `settings.json`、`account-profiles.json`、`v1-tasks.db`）。
- 更多安全实践请查阅 [SECURITY.md](SECURITY.md)。

---

## 开发与贡献

- 面向开发者与 AI Agent 的详细架构说明见 [AGENTS.md](AGENTS.md)。
- 提交 Issue 与 Pull Request 规范见 [CONTRIBUTING.md](CONTRIBUTING.md)。

```bash
# 运行全部单元测试（零网络依赖）
python -m unittest discover -s . -p "test_*.py"
```

---

## License

本项目基于 [MIT License](LICENSE) 开源。
