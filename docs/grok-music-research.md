# Grok 音乐服务调研与 PrismGate 验收

2026-12-24 核对。当前建议保留 PrismGate 的独立作曲路由，暂不发布 Grok 音乐模型。没有使用真实订阅进行生成。

## 服务选择

| 需要 | 可选服务 | 证据与限制 |
| --- | --- | --- |
| 直接生成配乐或带歌词歌曲 | PrismGate 的 `auto/music-best` | 已检查本机路由候选，仍需对应 Google 账号和可用额度 |
| 开源歌曲生成 | `colab/music-acestep` | 已在本机目录中注册，使用独立算力，未启动 Colab 作业 |
| Grok 视频内的对白和环境声 | [Grok 视频生成](https://docs.grok.com/developers/model-capabilities/video/generation) | 音轨随视频交付，不能证明能独立创建或下载歌曲 |
| Grok 网页 Music 面板 | [Imagine](https://grok.com/imagine) | 有第三方演示。当前账号是否开放、能否单独导出、调用额度均未验证 |
| Grok 语音 | [官方模型目录](https://docs.grok.com/developers/models) | 语音合成、语音识别和实时对话均不计为独立作曲 |
| 通过 Grok 使用其他音乐服务 | [Artlist 插件](https://grok.com/marketplace/plugins/cursor/artlist) | 第三方服务，需单独核实账号和授权范围 |
| 独立作曲 API 备选 | [Eleven Music](https://elevenlabs.io/docs/api-reference/music/compose) | 公开提供 `POST /v1/music`，应单独配置和计费。本次未接入 |

## Grok 官方与上游核对

在 [开发者模型清单](https://docs.grok.com/developers/models)、[API 更新记录](https://docs.grok.com/developers/release-notes) 和 [Grok2API v3.2.0](https://github.com/chenyme/grok2api/releases/tag/v3.2.0) 中未找到可核实的独立音乐模型或作曲端点。上游 [后续提交](https://github.com/chenyme/grok2api/commit/4bc094a2e8c256e214e2576d7ac70eccdf42c558) 仅更新说明文档和图片。

- Web 目录 [`backend/internal/infra/provider/web/catalog.go`](https://github.com/chenyme/grok2api/blob/v3.2.0/backend/internal/infra/provider/web/catalog.go)：对话四档，图像 Lite / 标准 / 2.0 / 编辑，视频仅 `grok-imagine-video`。
- Console 媒体目录 [`backend/internal/infra/provider/console/catalog.go`](https://github.com/chenyme/grok2api/blob/v3.2.0/backend/internal/infra/provider/console/catalog.go)：图像、`grok-imagine-video`、`grok-imagine-video-1.5`、`grok-voice-*`、`grok-stt`。
- 推理路由 [`backend/internal/transport/http/inference/handler.go`](https://github.com/chenyme/grok2api/blob/v3.2.0/backend/internal/transport/http/inference/handler.go)：图像、视频、TTS、STT、Realtime。没有 `/v1/music`。
- [`openai_audio_handler.go`](https://github.com/chenyme/grok2api/blob/v3.2.0/backend/internal/transport/http/inference/openai_audio_handler.go)：`/v1/audio/tasks` 注释写明与 `/v1/audio/speech` 相同，默认同步返回音频字节。这是 TTS 兼容路径，不是 PrismGate 的异步作曲任务。

消费端 Music 面板的公开观察（均非官方发布）：

- [ArtRealmAI，2026-10-14](https://artrealmai.com/article/grok-imagine-music-in-app-video-soundtracks)：网页 Imagine 出现 Music / Original Audio 面板，可写歌词并铺到视频；明确写无公开音乐 API。
- [Goaeon，2026-10-13](https://www.goaeon.com/read/grok-imagine-music/)：同样基于用户演示，并写明截至其核对未见官方宣布。
- [TechPilot.ai，页面更新 2026-12-11](https://techpilot.ai/tools/grok-imagine/)：仍写 Music 面板在滚动开放、无官方宣布、无音乐 API。
- [sunomarket，2026-12 更新](https://sunomarket.com/blog/grok-music)：作者声明没有 Grok 账号、未实测面板；结论是可给 Imagine 短片配乐，但没有文档证明能按用户歌词导出独立歌曲。


## 本机只读验证

- 带鉴权读取 `GET /v1/models` 成功，目录中包含 Lyria、Gemini Music 和 ACE-Step。目录可见不代表已生成作品。
- `GET /api/v1-gateway/route-preview?model=auto%2Fmusic-best` 返回 HTTP 200。候选为 AIStudio2API 的 lyria-4、FlowMusic2API 的 lyria-4 和 lyria-pro、Gemini2API 的 gemini-music。没有 Grok 路由。
- PrismGate 的 `POST /v1/audio/tasks` 支持音乐任务。Grok2API v3.2.0 的同名端点返回语音合成结果。直接转发会导致作曲请求被误处理。
- 本地假上游测试覆盖目录过滤、直接请求和流式对话入口，未经支持的 Grok 音乐与实时语音模型应在发起网络请求前被拒绝。

## 开放音乐模型前的验收条件

1. 找到可复现、获授权的独立音频生成接口，确认套餐、费用及限额。
2. 使用自有测试账号验证器乐和人声歌曲，检查可独立获取的音频、格式、时长、播放及持久化。异步协议还需测试轮询、失败、取消和重复提交。
3. 明确模型及服务归属，验证无权限、额度耗尽和登录过期时不会偷偷改走其他付费服务。
4. 通过验收后再注册为 `category=music`，单独评估是否加入自动路由。每日巡检继续跟踪上游变化。
