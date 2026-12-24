# Daily Radar → ADE 客户端每日迭代分诊指南

本指南面向 **T3 Code、Claude Code、Codex、Cursor、Antigravity** 等任意 AI 编程客户端（ADE），用于消费 `.github/workflows/daily-radar.yml` 每天自动生成的 `radar/daily` 巡检看板，产出高信噪比的《每日开发迭代清单》。

---

## 一、如何接入你的 ADE 客户端

### 1. T3 Code（推荐：定时自动汇报）
GitHub Actions 计划在台北时间每天 07:17 运行，完成后通过 Webhook 触发 T3 分诊。以实际运行结果为准，离线时可补跑。

核对服务注册表、巡检来源和最新看板，标注采集失败或漏项。将上游变更与 PrismGate 的 Issues、PR 和近期评论合并去重。更新 Grok2API 时须先验证新版本的 Windows 构建、随包管理页和解压后启停，再同步构建锁定提交与巡检基线。

### 2. Claude Code / Codex / Cursor / 其他 ADE
直接在对话中输入或配置为自定义 Slash Command，调用本机 `gh` CLI 读取最新看板 Issue：

```bash
gh issue list --repo chinbor/PrismGate --label "radar/daily" --state open --limit 1 --json number,title,updatedAt,body
```

---

## 二、标准分诊提示词（跨 ADE 通用）

```text
请读取 chinbor/PrismGate 仓库中带标签 `radar/daily` 的最新 Open Issue（可用 `gh issue list --repo chinbor/PrismGate --label "radar/daily" --state open --limit 1 --json number,title,updatedAt,body`），并结合本地 PrismGate 源码，输出一份《每日开发迭代清单》：

1. 🔴 高优先级（破坏性上游变更 / 紧急 Bug）
   - 核查上游 *2api 的高信号提交（`synced_sha...main` 增量）是否影响 PrismGate 的 core/v1_gateway.py、core/model_catalog.py、core/account_probe.py、gateways/* 或 BeefTV 插件；
   - 核查本仓新增 Bug Issue、活跃 Issue 的最新评论与社媒负面反馈，定位涉及文件与根因假设。

2. 🟡 中优先级（用户需求聚类 & 产品优化）
   - 将 GitHub Issues 与 X / 社区反馈中的同类需求合并去重；
   - 给出建议优先级、预计改动范围和是否值得纳入下一版本。

3. 🟢 低优先级（常规上游同步 & 文档/小修）
   - 列出可直接同步的上游仓库（如无本地冲突）；
   - 同步完成后，执行 `python scripts/daily_radar.py --config config/radar-sources.json --mark-synced <id> <latest_sha>` 推进基线，避免重复提醒。

要求：过滤掉纯文档拼写或无关杂音；每条行动项用 1~2 句话讲清“为什么值得做 + 预计改哪些文件”；最后询问我今天要优先落地哪几项，不要擅自直接修改代码。
```

---

## 三、后续接入 X (Twitter) 与其他社交媒体反馈

当项目推广到 **X (Twitter)、Reddit、Linux.do、V2EX 或自建反馈表** 后，无需改动任何脚本代码，只需编辑仓库根目录的 [config/radar-sources.json](../config/radar-sources.json) 中的 `social_feeds`：

1. **RSS / Atom / RSSHub 源（推荐，零 API 费用）**：
   - 例如通过自建或公共 RSSHub 订阅 X 关键词搜索或官方账号回复，将 `"type": "rss"`、`"url"`、`"keywords"` 填好并将 `"enabled": true`。
2. **标准 JSON Feed 源**：
   - 若后续通过飞书多维表格、Webhook 或第三方舆情导出标准 JSON（含 `items: [{title, url, author, date_published, summary}]`），将 `"type": "json_feed"` 填入即可自动并入每日看板与 ADE 分诊流程。
