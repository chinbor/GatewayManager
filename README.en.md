<p align="center">
  <img src="assets/logo.png" width="96" height="96" alt="PrismGate Logo" />
</p>

<h1 align="center">PrismGate</h1>

<p align="center">
  <b>English</b> | <a href="README.md">简体中文</a>
</p>

> Local-first, All-in-One **Multimodal AI Gateway Manager + OpenAI-Compatible Unified `/v1` Aggregator + Zero-Dependency MCP Server** (formerly `GatewayManager`).

`PrismGate` unifies Google AI, Muse AI, Grok Web/Build, and on-demand Colab GPU studio behind a single local endpoint (`http://127.0.0.1:18999`), featuring a native desktop console (`pywebview` + system tray), account health & subscription tier routing, smart `auto/*` failover aliases, dynamic model lifecycle governance, and a stdio MCP server for AI coding agents.

---

## Preview

| Main Dashboard (7 Gateways + Colab GPU + Live Logs) | Unified `/v1` Gateway Monitor |
| :---: | :---: |
| ![Dashboard](docs/images/dashboard.png) | ![V1 Gateway](docs/images/v1-gateway.png) |

---

## Core Features

- **All-in-One Local Gateway Orchestrator**
  - Built-in sources for **7 multimodal 2API gateways** under `gateways/` (`AIStudio2API`, `Gemini2API`, `FlowMusic2API`, `Flow2API`, `Vids2API`, `muse2api`, `Grok2API`) with strict `.gitignore` separation of runtime credentials and databases.
  - Prebuilt Windows Release bundles an **embedded Python 3.12 runtime** + compiled Go binaries for zero-dependency unzip-and-run setup.
  - Process watchdog auto-heal, automatic log rotation, **one-click Preflight Self-Check (`🧪 自检`)**, **UI-configurable HTTP proxy with port auto-detection** (`7897 / 7890 / 10808 / 10809`), and **5-in-1 low-risk Google account sync** (skips healthy gateways to prevent cookie conflicts, protocol-first refresh, 3-failure circuit breaker).
- **OpenAI-Compatible Multimodal `/v1/*` Aggregator**
  - Unified endpoints for streaming chat & tool calls, image generation/editing, text/image/reference video generation & video extend, AI music, TTS, ASR, and **Colab open-source voice cloning (`F5-TTS`)**.
  - Automatic media normalization: fetches external image/audio URLs into standard `data:<mime>;base64,...` (opt-out via `response_format="url"`) and transcodes M4A/MP4 audio to standard MP3 via `ffmpeg`.
  - Lightweight SQLite task persistence (`data/databases/v1-tasks.db`), concurrency limits, and task cancellation.
- **Smart Routing & Dynamic Model Lifecycle**
  - **`auto/*` semantic aliases**: `auto/chat-best`, `auto/chat-fast`, `auto/image-best`, `auto/video-best`, `auto/video-ref`, `auto/music-best`, `auto/tts-best` — free-tier gateways first, credit-consuming gateways as fallback.
  - **3-class error governance**: automatically classifies upstream failures into *deprecated / 404* (auto-hidden with 7-day reprobe), *subscription tier required / 403* (dynamic visibility based on online Pro/Ultra accounts), and *transient / 429 / 5xx* (3–5 min in-memory circuit breaker).
  - **Account tier sync**: synchronizes real Google subscription tiers (`Free / Plus / Pro / Ultra`) across mixed account pools so standard tasks prefer Free accounts while preserving paid credits.
- **On-Demand Colab CPU/GPU Studio Workbench (13 `/v1` Virtual Models)**
  - **Free CPU (0 CU)**: `colab/video-to-gif`, `colab/kokoro-tts`, `colab/whisper-srt`, `colab/stem-split`.
  - **Budget T4 GPU (instant 3s boot)**: `colab/voice-clone` (F5-TTS), `colab/talking-sonic` (Sonic + `spandrel` RealESRGAN 2x upscale), `colab/music-acestep`, `colab/sdxl-lightning`, `colab/ltx-video`, `colab/upscale-rife` (`spandrel` RealESRGAN_x2plus), `colab/foley` (MMAudio), `colab/rmbg`.
  - **High-Tier A100 (reuses online web session)**: `colab/talking-minimax-h3` (ComfyUI v3 + MiniMax-H3 `int8_convrot`, with a 1-click Colab web notebook launcher in the UI).
  - Multi-account OAuth isolation, Compute Unit (CU) monitoring, 12 one-click preset templates, and an **Auto-Stop Guard** to release idle GPU sessions automatically.
- **Zero-Dependency Local MCP Server (`mcp_server.py`)**
  - Pure Python stdlib JSON-RPC 2.0 over stdio for Claude Code, Codex, Cursor, T3 Code, and Antigravity. The server currently declares **11 tools**, including model listing, image/video/music generation, TTS, ASR, capability lookup, route preview, analytics, and task query/cancel. See [docs/inventory.md](docs/inventory.md).

---

## Quick Start

### Option 1: Prebuilt Windows Release (Recommended)
Download `PrismGate-<version>-windows-amd64.zip` from [GitHub Releases](https://github.com/chinbor/PrismGate/releases), extract it to a short path (e.g. `D:\PrismGate`), and launch `PrismGate.exe`.

**5-Step Onboarding after Launch:**
1. **Proxy (`⚙ Settings` → Auto-Detect)**: Configure your local HTTP proxy (Clash/v2rayN) if your network requires a proxy to reach Google services, Muse AI, Grok, and Colab; leave blank for direct connection.
2. **Google Accounts (`🔑 Account Sync`)**: Sign in once in the isolated Chrome profile and click Sync — automatically provisions all 5 Google gateways (`AIStudio`, `Gemini`, `Flow`, `FlowMusic`, `Vids`) with low-risk auto-keepalive.
3. **Grok Accounts (Optional)**: Open **Account Sync → Grok**. Each Grok account uses its own isolated browser profile. Click **Add account**, sign in at [grok.com](https://grok.com), then finish the same account's Build authorization in that window. Web and Build are enabled by default; Console stays off until you explicitly review cost and enable it.
4. **Muse AI (Optional)**: Click **Admin** on the `Muse2API` row (`http://127.0.0.1:18610/`) to sign in with your Muse account.
5. **Connect Clients (`🔌 V1 Gateway`)**: Copy the Base URL (`http://127.0.0.1:18999/v1`) and Bearer API Key into any OpenAI-compatible app, IDE, or video studio.

### Grok multi-account hosting

1. Set the shared admin username and password in **Settings → Admin password**. After Grok2API starts, open **Account Sync → Grok**. Existing shared credentials are synced to a fresh Grok admin backend automatically.
2. One Grok account covers both Web and Build. After Web login succeeds, the isolated browser stays open for Build authorization. Signed-in cards show the full email. If SSO expires, PrismGate reuses that account's own profile to sign in again.
3. Account cards show Web / Build status and quota, with re-login, refresh, disable, and delete actions. Console is a pay-as-you-go channel and is not enabled by default.
4. To enable Console later, review cost first, then set `PRISMGATE_GROK_API_KEY` and `PRISMGATE_GROK_CHANNELS`, and restart PrismGate.

### Option 2: Run from Source

```bash
git clone https://github.com/chinbor/PrismGate.git
cd PrismGate

pip install -r requirements.txt
python -m core.layout migrate

# Launch with native desktop window & system tray
python app.py

# Or launch silently in system tray (click tray icon anytime to open)
python app.py --no-window
```

Open the local dashboard at `http://127.0.0.1:18999/`. On first launch, a strong random Bearer API key (`gm_...`) is generated automatically and saved to local `data/settings.json`.

### Optional Environment Variables

| Variable | Description | Default |
| :--- | :--- | :--- |
| `GM_PROXY_URL` | HTTP proxy for external media downloads (set `""` for direct connection) | `http://127.0.0.1:7897` |
| `GM_MEDIA_PROXY` | Override proxy specifically for `/v1` media localization | Inherits `GM_PROXY_URL` |
| `GM_V1_MAX_CONCURRENT` | Max concurrent `/v1` async media tasks | `4` |
| `GM_V1_FLOW_CONCURRENT` | Concurrency semaphore for `flow2api` | `1` |
| `GM_V1_TASK_TIMEOUT` | Async task timeout in seconds | `900` |

---

## Unified `/v1` API Reference

All `/v1/*` endpoints require `Authorization: Bearer <v1_api_key>`.

| Method & Path | Purpose |
| :--- | :--- |
| `GET /v1/models` | List available models, `auto/*` aliases, health status & `supported_params` |
| `POST /v1/chat/completions` | Text chat, vision & tool calls (true SSE streaming supported) |
| `POST /v1/images/generations` | Synchronous image generation (`size` auto-mapped to `aspect_ratio`, `n`, `negative_prompt`) |
| `POST /v1/images/tasks` & `GET /v1/images/tasks/{id}` | Async image generation & editing with multi-gateway failover |
| `POST /v1/videos` & `GET /v1/videos/{id}` | Async T2V / I2V / multi-ref R2V / video extend (`video_media_id`) |
| `POST /v1/audio/tasks` & `GET /v1/audio/tasks/{id}` | Async AI music & TTS generation |
| `POST /v1/audio/speech` | OpenAI-compatible TTS & Colab voice cloning (`model="colab/voice-clone"` + `reference_audio`) |
| `POST /v1/audio/transcriptions` | Audio transcription (ASR) |
| `POST /v1/tasks/{id}/cancel` | Cancel queued or processing async tasks |

---

## Local MCP Server Setup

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

## Security & Privacy

- `GatewayManager` binds strictly to loopback (`127.0.0.1`). Do not expose it directly to the public internet without external authentication and TLS.
- All credentials, cookies, account databases, and runtime logs are excluded via `.gitignore`. See [SECURITY.md](SECURITY.md) for details.

---

## Contributing & License

- [Architecture](docs/architecture.md) and [agent guide](AGENTS.md)
- [Contributor guide](CONTRIBUTING.md) · Run `python scripts/check.py` from the repository root.
- Third-party gateway attributions: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- License: [MIT License](LICENSE)
