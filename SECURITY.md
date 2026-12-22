# 安全策略（Security Policy）

## 安全边界说明

`GatewayManager` 定位为**纯本机运行的桌面网关管家与多模态聚合服务**：

1. **仅绑定回环地址**：主服务（`:18999`）与免密代理均默认绑定 `127.0.0.1`，不向局域网或公网开放监听。**请勿在无额外反向代理鉴权与 HTTPS 保护的情况下直接暴露至公网。**
2. **默认开启 `/v1` 鉴权**：首次启动会自动生成高强度随机 Bearer Key（`gm_...`）写入本地 `settings.json`。如怀疑本机密钥泄露，可在控制台「聚合网关」面板中一键重新生成。
3. **运行态凭据隔离**：所有包含密钥、登录态、Cookie 或账号信息的本地文件均已列入 `.gitignore`（`settings.json`、`account-profiles.json`、`v1-tasks.db`、`.app-profile/`、`profiles/`、`browser-profiles/`、`colab-accounts/`）。切勿强制 `git add -f` 提交上述文件。
4. **不开启宽松 CORS**：管理接口 `/api/*` 不返回 `Access-Control-Allow-Origin: *`，防止任意外部网页跨域读取本机配置或密钥。

---

## 报告安全漏洞

如果你发现了潜在的安全隐患（如鉴权绕过、SSRF、凭据泄露、命令注入等）：

- 请**不要**直接在公开 Issue 中披露可被利用的细节；
- 请通过 GitHub Security Advisories（仓库主页 `Security → Advisories → Report a vulnerability`）私密提交，或联系维护者提供复现步骤与影响范围；
- 我们会尽快确认并在修复后发布更新说明。
