# Grok 订阅网关实施与验收方案

适用版本为 [chenyme/grok2api v3.2.0](https://github.com/chenyme/grok2api/tree/v3.2.0)。PrismCanvas 继续访问 PrismGate 的 `127.0.0.1:18999/v1`。PrismGate 管理独立的 Grok2API 进程，进程只监听 `127.0.0.1:8010`。Grok 账号与 Google 账号、Cookie 和续登流程分开存放。

## 交付顺序和通过条件

| 阶段 | 实施内容 | 验收条件 |
| --- | --- | --- |
| 1 本地运行 | 固定上游提交，构建 Windows 程序和管理页，隔离 SQLite、媒体和密钥 | 空账号能登录本地后台，匿名请求被拒绝，重启后本地客户端密钥仍可用 |
| 2 服务接入 | 注册第七个服务，接入启停、自检、日志、模型发现和健康检查 | 旧服务不依赖 Grok，未配置或账号不可用时不冒充健康 |
| 3 多模态 | 复用现有 HTTP、任务存储、MCP 和画布协议，按渠道转换请求 | 假上游覆盖正常结果、权限错误、超时、任务失败、结果下载和降级边界 |
| 4 订阅验收 | 登录自有账号，逐渠道记录套餐、可用模型、请求前后额度和费用 | 真实结果可读取，记录实际使用的渠道。没有计费证据时保留待验证状态 |
| 5 维护 | Daily Radar 跟踪上游，T3 检查漏项，Windows 发布包检查运行文件 | 新版本通过回归后，构建提交和巡检基线一起推进 |

## 本地安装与接入

源码构建在 Windows 下使用 Git、Go 1.26 或以上、Node.js 24 和 npm，脚本按上游锁文件安装 pnpm 11.5.2 依赖。已有程序和前端时可跳过构建。以下命令在仓库根目录运行。

```powershell
pwsh -NoProfile -File .\gateways\Grok2API\build.ps1
python .\gateways\Grok2API\smoke.py
powershell -NoProfile -ExecutionPolicy Bypass -File .\gateways\Grok2API\启动网关.ps1
```

1. 在 PrismGate「设置 → 管理后台密码」管理统一凭据，开启本机免登录后可直接进入「账号托管 → Grok 多账号」。首次启动后同步管理员用户名和密码哈希，并撤销旧管理会话。若之前已单独改密，需在设置页核验原密码。
2. 在 Grok2API 中添加自己的 Web 账号，同步当前权益。全新安装首次启动时会自动创建仅允许 Web 的客户端密钥，保存在受限目录 `data/prismgate.key`。已有安装或需要自定义渠道时，在后台创建相应范围的客户端密钥，通过环境变量 `PRISMGATE_GROK_API_KEY` 覆盖，重启管理器后生效。客户端密钥、后台密码、PrismGate 对外 API Key 三者分开。
3. 分别检查 `/healthz`、`/readyz` 和带客户端鉴权的 `/v1/models`。首个接口只说明进程存活，空账号时第二个接口应返回 503，第三个接口应返回空目录。模型列表只代表当前入口允许的候选，不能证明生成成功或免费。
4. 需要 Build 或 Console 时先核对授权和费用，再显式放开相应的密钥范围和网关配置。相同模型名可来自多个渠道，固定上游的 `Web/`、`Build/`、`Console/` 前缀。不可在某一渠道失败后静默改走付费渠道。

## 按模态验收

| 能力 | 目标接口和样例 | 实测重点 |
| --- | --- | --- |
| 对话 | `/v1/chat/completions`，Web Fast、Auto、Expert、Heavy，Build 动态模型和 Console 文本 | 中文普通与 SSE 响应、工具调用结束原因、无权限时拒绝 |
| 生图 | `/v1/images/generations`、`/v1/images/tasks`，Imagine Lite、标准、2.0、Quality | 比例、数量、图片可解码。Web 不能以传入 quality 作为实际高画质证明 |
| 改图 | 参考图转上游 `/v1/images/edits` | 输入图片确实上传，缺图不得当成文生图 |
| 视频 | `/v1/videos`，Imagine Video 和 1.5 | 文生、图生、多参考分别测试，保存任务 ID，轮询至终态，下载后核对时长、分辨率和音轨 |
| 续写和编辑 | Console 的基础 Imagine Video 路由 | 保留来源和上游素材 ID，失效时给出明确错误，不重复创建任务 |
| 配音 | `/v1/audio/speech`、`/v1/audio/tasks`，Console Voice 系列 | 音色、语言、编码及非空音频，核对音频格式和响应类型 |
| 转写 | `/v1/audio/transcriptions`，Console grok-stt | 发送短音频，核对文本内容及上传格式 |
| 实时语音 | 上游 `/v1/realtime` 和 `/v1/stt` | 单独验证 WebSocket 鉴权、双向音频、断开释放。普通 TTS 通过不能替代实时验收 |
| 独立音乐 | 等待可验证的 Imagine Music 接口 | 能单独创建、查询、下载完整音频并核实权益后才注册。视频音轨、其他平台歌曲均不计入 Grok 音乐 |

真实测试每项先发一个最小请求，保留脱敏记录，包括日期、模型、渠道、用量变化、耗时、响应状态和媒体检查结果。遇到费用不明、401、403、429 或配额耗尽即停止该渠道，不自动重试生成。未知能力不加入自动路由。

## 发布、巡检与回退

- 运行 `python scripts/check.py --e2e`。发布包应含程序、前端、许可证和启停脚本，排除 data、缓存及凭据。临时目录验收使用 `python gateways/Grok2API/smoke.py`，不读取已登录的数据。
- GitHub Actions 每日台北时间 07:17 计划执行，按 `config/radar-sources.json` 比较各仓库。T3 Webhook 检查看板是否覆盖全部服务。上游新增模型时先确认渠道和参数，再开放目录。
- 回退前禁止新建 Grok 任务，等待已有任务结束，执行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\gateways\Grok2API\停止网关.ps1`。取消相关环境变量并恢复上一个已验证版本。升级前成套备份配置、数据库及媒体，数据库迁移不兼容时使用同版本备份，禁止重新生成原有加密密钥。
