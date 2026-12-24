# 异步队列与数据迁移

## 提交与重试

以下约定适用于 `POST /v1/images/tasks`、`POST /v1/videos` 和 `POST /v1/audio/tasks`。同步生图、对话和语音接口不经过这条队列。

| 可选请求头 | 用途 |
| --- | --- |
| `X-Client-Id` | 客户端标识，最多 128 字符。未指定时共享默认队列分组。使用 `pgk-*` 子 API Key 且绑定了 `client_id` 时，服务端会强制使用绑定值作为队列分组，防止伪造或漏传占满队列。 |
| `Idempotency-Key` | 一次创作意图使用一个键，最多 200 字符。只有主动重新生成时才换键。 |
| `X-Task-Priority` | 0 普通、1 优先、2 加急。同级按客户端轮转，每等待 60 秒提高一级。 |
| `X-Routing-Strategy` | 可选路由策略：`balanced`、`free`、`fast`、`quality`、`stable`、`cost`。响应与任务记录会返回简明 `routing_reason` 说明。 |

例如镜头 3 第一次生成时，发送 `X-Client-Id: prismcanvas` 和 `Idempotency-Key: episode1-shot3-take1`。连接断开后用同样请求头和 JSON 重试。同客户端同键同内容返回原 ID 与 `replayed: true`，即使服务已重启也不重复派发。键与请求的摘要随任务库保存。修改任务类型或请求体会收到 409。队列已满返回 429，数据库不能安全接单时返回 503。恢复旧数据库会丢失快照之后的幂等记录，先核对上游再提交。

控制台进入「聚合网关 → 调用监控」。暂停只拦截新派发，仍接受排队；取消全部排队不影响已开始的任务。等待时间按最近 30 次执行均值和线程数粗估，账号与网关拥堵会增加实际耗时。暂停仅在当前进程有效。超时计时覆盖排队和执行两个阶段，开始执行时重新计时，暂停不会冻结排队期限。

- 读取 `GET /api/v1-gateway/tasks?summary=1` 的 `queue` 查看容量、运行数、待写记录、数据库及备份状态。
- 向本机 `POST /api/v1-gateway/queue` 发送 JSON。操作为 `{"action":"pause"}`、`{"action":"resume"}`、`{"action":"clear_pending"}` 或 `{"action":"cancel","ids":["任务ID"]}`。批量按 ID 最多 500 项。
- 单次提交明确返回 429 时，等待 1 秒和 2 秒，最多再试两次。轮询失联和超时不重放生成。客户端收到 `outcome_unknown` 时先核对上游。已发出的请求可能继续产生费用，取消表示停止本地后续调用，不能保证上游中止或退款。未结束的底层调用仍占用线程。
- 任务库写入失败后，本地保留待写状态并重试，暂停新提交。请先排查磁盘可用空间和目录权限。重启时遗留的排队或执行中任务会标记为失败，不自动重发。

## 目录与备份

`config/` 存放服务声明、巡检源和示例配置，`assets/` 存放品牌文件。运行中的设置为 `data/settings.json`，账号和受管浏览器在 `data/accounts/`，模型账本及历史缓存目录在 `data/cache/`，大于 256KB 的自动落盘媒体在 `data/assets/`（通过 `GET /api/v1-gateway/assets/{id}` 安全读取），任务库为 `data/databases/v1-tasks.db`（启动时自动预热近 7 天动态模型指标）。管理器历史启动日志进入 `logs/`。内置网关各自的凭据、数据库与服务日志留在网关目录。

从旧版升级前先等待任务结束，退出管理器和受管浏览器。新版首次运行会为旧版运行文件创建校验快照，再逐项迁移。若同名新旧文件同时存在则停止，手动核对后再继续。不要提前用示例配置覆盖旧配置。外部脚本若直接读取旧路径，需要更新。

在程序根目录执行以下命令。完整快照只包含管理器维护的数据，不覆盖各网关独立数据库。快照含敏感内容，应与凭据同等保护，不上传、不提交。预留至少一份副本空间。

```powershell
python -m core.layout migrate
python -m core.layout backup
python -m core.layout restore <快照目录名>
python -m core.layout rollback <迁移前快照目录名>
python -m core.layout restore-db tasks-YYYYMMDD.db
```

按需选择一条命令。使用 `restore` 恢复至新目录，使用 `rollback` 恢复旧路径后配合旧版代码运行。恢复只替换清单中存在的项目，被替换的数据保留在 `data/backups/restore-*/previous/`。新版再次启动会重新进行迁移。数据库在启动及每小时检查时按本地日期创建每日副本，保留最近 7 份自动副本；完整快照由用户管理。
