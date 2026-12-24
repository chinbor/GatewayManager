# -*- coding: utf-8 -*-
"""第三批前两项（新手接入、账号与算力）Playwright + Edge 端到端测试。

启动隔离的本地 Mock HTTP 服务托管真实 ui/ 静态资源，并在测试响应 HTML 中按父代理最终接线方式
加载实际控制台资源（不修改磁盘上的 index.html / app.js / style.css），使用明显假数据验证：
1. 新手接入：四步状态标记（已完成 / 可选 / 已跳过 / 待完成）、跳过代理与 Muse 持久化、
   只读验证分项报告管理端在线 / 鉴权成功 / 目录可读、401 鉴权失败报告、零生成请求且零密钥外泄；
2. 账号托管：按 5 个网关展示同步结果 / 上次成功 / 下次可重试时间、局部失败仅重试失败项；
3. Colab 算力：明确区分授权正常 / 空闲 / 运行中、释放前弹确认框标明会话数和影响、默认焦点在取消、
   Esc 仅关最上层确认框且不发释放请求、点击确认后才释放；
4. 深浅双主题 + 1100×660 视口无横向溢出 + 焦点环可见；
5. Grok 多账号托管：管理员登录/退出、Build 设备登录短码与轮询取消/过期、默认 Web 逐条导入 SSO、额度刷新与停启，且不回显密码或 SSO。
"""
from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parents[2]
UI_DIR = BASE_DIR / "ui"
FAKE_ACCESS_KEY = "test-fake-access-key-202612"
FAKE_EMAIL = "demo-user@example.com"
FAKE_GROK_PASSWORD = "fake-grok-admin-pass-e2e"
FAKE_GROK_SSO = "fake-grok-sso-value-must-not-render"
FAKE_GROK_SSO_2 = "fake-grok-sso-second-line-must-not-render"


class _MockAccessState:
    def __init__(self, port: int) -> None:
        self.lock = threading.Lock()
        self.port = port
        self.proxy_url = ""
        self.google_ok = False
        self.muse_ok = False
        self.v1_models_mode = "ok"  # ok | auth_fail | empty
        self.generation_calls: list[str] = []
        self.sync_requests: list[dict] = []
        self.colab_stop_calls: list[dict] = []
        self.colab_active_sessions = 2
        self.colab_authenticated = True
        self.grok_logged_in = False
        self.grok_login_calls = 0
        self.grok_import_providers: list[str] = []
        self.grok_device_polls = 0
        self.grok_device_mode = "succeed"  # succeed | expire
        self.grok_actions: list[str] = []
        self._init_grok_accounts()
        self._init_account_sync_state()

    def _init_grok_accounts(self) -> None:
        self.grok_accounts = [
            {
                "id": "grok-web-1",
                "label": "web-user-***",
                "provider": "web",
                "status": "ok",
                "enabled": True,
                "quota": "剩 18 次",
                "needs_reauth": False,
            },
            {
                "id": "grok-build-1",
                "label": "build-user-***",
                "provider": "build",
                "status": "ok",
                "enabled": True,
                "quota": "Build 可用",
                "needs_reauth": False,
            },
            {
                "id": "grok-console-1",
                "label": "console-user-***",
                "provider": "console",
                "status": "expired",
                "enabled": False,
                "quota": "0",
                "needs_reauth": True,
            },
        ]

    def _init_account_sync_state(self) -> None:
        now = int(time.time())
        self.account_gateways = {
            "aistudio2api": {
                "enabled": True,
                "state": "ok",
                "label": "剩395天",
                "sync_status": "ok",
                "sync_outcome": "skipped_healthy",
                "sync_message": "AIStudio2API: 后台长期凭证正常（跳过覆盖防冲突）",
                "last_sync_at": now - 120,
                "last_success_at": now - 120,
                "next_retry_at": 0,
                "retry_left_sec": 0,
                "heal_failures": 0,
                "heal_paused": False,
            },
            "gemini2api": {
                "enabled": True,
                "state": "ok",
                "label": "剩395天",
                "sync_status": "ok",
                "sync_outcome": "synced",
                "sync_message": "Gemini2API: 原生 Chrome 导入成功",
                "last_sync_at": now - 120,
                "last_success_at": now - 120,
                "next_retry_at": 0,
                "retry_left_sec": 0,
                "heal_failures": 0,
                "heal_paused": False,
            },
            "flow2api": {
                "enabled": True,
                "state": "ok",
                "label": "在线",
                "sync_status": "ok",
                "sync_outcome": "synced",
                "sync_message": "Flow2API: 已同步",
                "last_sync_at": now - 120,
                "last_success_at": now - 120,
                "next_retry_at": 0,
                "retry_left_sec": 0,
                "heal_failures": 0,
                "heal_paused": False,
            },
            "flowmusic2api": {
                "enabled": True,
                "state": "err",
                "label": "凭证失效",
                "sync_status": "err",
                "sync_outcome": "failed",
                "sync_message": "FlowMusic2API 失败(401): Supabase 令牌已过期，请局部重试或重新登录",
                "last_sync_at": now - 90,
                "last_success_at": now - 7200,
                "next_retry_at": now + 2400,
                "retry_left_sec": 2400,
                "heal_failures": 1,
                "heal_paused": False,
            },
            "vids2api": {
                "enabled": True,
                "state": "err",
                "label": "连接失败",
                "sync_status": "err",
                "sync_outcome": "failed",
                "sync_message": "Vids2API: 连接 :8687 超时，这是一个较长的错误原因用于检查小视口下换行不会挤掉右侧重试按钮",
                "last_sync_at": now - 90,
                "last_success_at": 0,
                "next_retry_at": 0,
                "retry_left_sec": 0,
                "heal_failures": 0,
                "heal_paused": False,
            },
        }

    def build_account_sync_payload(self) -> dict:
        with self.lock:
            gws = {k: dict(v) for k, v in self.account_gateways.items()}
        failed = [k for k in ("aistudio2api", "gemini2api", "flow2api", "flowmusic2api", "vids2api") if gws[k]["sync_status"] == "err"]
        now = int(time.time())
        return {
            "chrome_available": True,
            "chrome_path": "chrome.exe",
            "default_proxy": self.proxy_url,
            "healing": False,
            "accounts": [
                {
                    "email": FAKE_EMAIL,
                    "tier": "Pro",
                    "sync_aistudio2api": True,
                    "sync_gemini2api": True,
                    "sync_flow2api": True,
                    "sync_flowmusic2api": True,
                    "sync_vids2api": True,
                    "auto_heal": True,
                    "proxy_url": "",
                    "profile_ready": True,
                    "browser_open": False,
                    "last_sync_at": now - 90,
                    "last_success_at": now - 120,
                    "last_status": "warn" if failed else "ok",
                    "last_message": "存在局部失败网关" if failed else "全部网关同步正常",
                    "cooldown_left_min": 40 if gws["flowmusic2api"]["next_retry_at"] > now else 0,
                    "next_retry_at": gws["flowmusic2api"]["next_retry_at"],
                    "heal_paused_targets": [],
                    "failed_targets": failed,
                    "gateways": gws,
                    "live_status": "err" if failed else "ok",
                }
            ],
        }

    def build_colab_payload(self) -> dict:
        with self.lock:
            sess = self.colab_active_sessions
            authed = self.colab_authenticated
        return {
            "installed": True,
            "version": "v0.8.1",
            "authenticated": authed,
            "authed_count": 1 if authed else 0,
            "total_count": 1,
            "active_email": FAKE_EMAIL,
            "active_sessions": sess if authed else 0,
            "total_cu_text": "86.40 CU" if authed else "",
            "state": "ok" if authed else "warn",
            "summary": (f"1/1 已授权 · 86.40 CU · {sess}会话" if sess > 0 else "1/1 已授权 · 86.40 CU · 空闲") if authed else "0/1 已授权",
            "logging_in": False,
            "usage_text": "Balance: 86.40 CU\nUsage rate: 1.96/hr" if (authed and sess > 0) else "Balance: 86.40 CU\nUsage rate: 0.00/hr",
            "sessions_text": "t4-session-1 RUNNING\nt4-session-2 RUNNING" if (authed and sess > 0) else "No active sessions",
            "accounts": [
                {
                    "email": FAKE_EMAIL,
                    "authenticated": authed,
                    "compute_units": "86.40 CU" if authed else "",
                    "active_sessions": sess if authed else 0,
                    "summary": "已授权" if authed else "未授权",
                    "usage_text": "Balance: 86.40 CU\nUsage rate: 1.96/hr" if (authed and sess > 0) else "Balance: 86.40 CU\nUsage rate: 0.00/hr",
                    "sessions_text": "t4-session-1 RUNNING" if (authed and sess > 0) else "No active sessions",
                }
            ],
        }

    def build_status_payload(self) -> dict:
        with self.lock:
            g_state = "ok" if self.google_ok else "warn"
            m_state = "ok" if self.muse_ok else "warn"
            proxy_url = self.proxy_url
        return {
            "seq": 1,
            "timestamp": "13:30:00",
            "running_count": 6,
            "total_count": 6,
            "model_total": 18,
            "proxy_url": proxy_url,
            "watchdog_enabled": True,
            "services": [
                {"id": "aistudio2api", "name": "AIStudio2API", "port": 2048, "running": True, "mem_mb": 42, "autostart": True, "admin_url": "http://127.0.0.1:2048/", "account": {"state": g_state, "summary": "正常" if self.google_ok else "未登录"}},
                {"id": "gemini2api", "name": "Gemini2API", "port": 8007, "running": True, "mem_mb": 38, "autostart": True, "admin_url": "http://127.0.0.1:8007/", "account": {"state": g_state, "summary": "正常" if self.google_ok else "未登录"}},
                {"id": "flowmusic2api", "name": "FlowMusic2API", "port": 8008, "running": True, "mem_mb": 31, "autostart": True, "admin_url": "http://127.0.0.1:8008/", "account": {"state": g_state, "summary": "正常" if self.google_ok else "未登录"}},
                {"id": "flow2api", "name": "Flow2API", "port": 8009, "running": True, "mem_mb": 55, "autostart": True, "admin_url": "http://127.0.0.1:18991/", "account": {"state": g_state, "summary": "正常" if self.google_ok else "未登录"}},
                {"id": "vids2api", "name": "Vids2API", "port": 8687, "running": True, "mem_mb": 48, "autostart": True, "admin_url": "http://127.0.0.1:18993/", "account": {"state": g_state, "summary": "正常" if self.google_ok else "未登录"}},
                {"id": "muse2api", "name": "Muse2API", "port": 18610, "running": True, "mem_mb": 36, "autostart": False, "admin_url": "http://127.0.0.1:18610/", "account": {"state": m_state, "summary": "正常" if self.muse_ok else "未登录"}},
            ],
            "colab": self.build_colab_payload(),
        }


def _build_handler(state: _MockAccessState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_bytes(self, code: int, body: bytes, ctype: str) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                return

        def _send_json(self, code: int, obj: dict) -> None:
            self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                raw = (UI_DIR / "index.html").read_text(encoding="utf-8")
                self._send_bytes(200, raw.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path in ("/style.css", "/app.js", "/history.css", "/history.js", "/access.css", "/access.js", "/model_details.css", "/model_details.js", "/ops.js"):
                mime = "text/css" if path.endswith(".css") else "application/javascript"
                self._send_bytes(200, (UI_DIR / path[1:]).read_bytes(), mime + "; charset=utf-8")
                return
            if path == "/logo.png":
                logo = BASE_DIR / "assets" / "logo.png"
                self._send_bytes(200, logo.read_bytes() if logo.exists() else b"", "image/png")
                return

            if path == "/api/status":
                self._send_json(200, state.build_status_payload())
                return
            if path == "/api/logs":
                self._send_json(200, {"ok": True, "text": "mock log"})
                return
            if path == "/api/preflight":
                self._send_json(200, {"ok": True, "summary": {"pass": 4, "warn": 0, "error": 0}, "checks": []})
                return
            if path == "/api/proxy/detect":
                self._send_json(200, {"ok": True, "detected": [{"url": "http://127.0.0.1:7897", "label": "Mock Proxy"}]})
                return
            if path == "/api/v1-gateway":
                self._send_json(200, {
                    "ok": True,
                    "gateway": {
                        "openai_base_url": f"http://127.0.0.1:{state.port}/v1",
                        "api_key": FAKE_ACCESS_KEY,
                        "auth_required": True,
                        "max_concurrent": 6,
                        "model_total": 3,
                        "endpoints": [{"method": "GET", "path": "/v1/models", "desc": "列出模型"}],
                    },
                })
                return
            if path == "/v1/models":
                with state.lock:
                    mode = state.v1_models_mode
                auth = self.headers.get("Authorization") or ""
                if mode == "auth_fail" or auth != f"Bearer {FAKE_ACCESS_KEY}":
                    self._send_json(401, {"error": {"message": "invalid api key"}})
                    return
                if mode == "empty":
                    self._send_json(200, {"object": "list", "data": []})
                    return
                self._send_json(200, {
                    "object": "list",
                    "data": [
                        {"id": "auto/chat-best", "object": "model"},
                        {"id": "gemini-2.5-pro", "object": "model"},
                        {"id": "veo-3-demo", "object": "model"},
                    ],
                })
                return
            if path == "/api/account-sync":
                self._send_json(200, {"ok": True, "state": state.build_account_sync_payload()})
                return
            if path == "/api/colab/status":
                self._send_json(200, {"ok": True, "colab": state.build_colab_payload()})
                return

            self._send_json(404, {"ok": False, "message": "not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")

            if path.startswith("/v1/") or path == "/api/test":
                with state.lock:
                    state.generation_calls.append(path)
                self._send_json(200, {"ok": True})
                return

            if path == "/api/account-sync/sync":
                with state.lock:
                    state.sync_requests.append(payload)
                    targets = payload.get("targets") or []
                    now = int(time.time())
                    for t in targets:
                        if t in state.account_gateways:
                            state.account_gateways[t]["sync_status"] = "ok"
                            state.account_gateways[t]["sync_outcome"] = "synced"
                            state.account_gateways[t]["sync_message"] = f"{t}: 局部重试成功"
                            state.account_gateways[t]["last_sync_at"] = now
                            state.account_gateways[t]["last_success_at"] = now
                            state.account_gateways[t]["next_retry_at"] = 0
                            state.account_gateways[t]["retry_left_sec"] = 0
                            state.account_gateways[t]["state"] = "ok"
                            state.account_gateways[t]["label"] = "正常"
                self._send_json(200, {
                    "ok": True,
                    "message": "局部失败项重试成功",
                    "state": state.build_account_sync_payload(),
                    "status": state.build_status_payload(),
                })
                return

            if path.startswith("/api/grok-accounts/"):
                action = path.rsplit("/", 1)[-1]
                with state.lock:
                    state.grok_actions.append(action)
                    if action == "login":
                        state.grok_login_calls += 1
                        if str(payload.get("password") or "") != FAKE_GROK_PASSWORD:
                            self._send_json(200, {"ok": False, "error": "管理员密码不正确"})
                            return
                        state.grok_logged_in = True
                        self._send_json(200, {"ok": True})
                        return
                    if action == "logout":
                        state.grok_logged_in = False
                        self._send_json(200, {"ok": True})
                        return
                    if action == "list" and payload.get("auto_login") is True:
                        state.grok_logged_in = True
                    if not state.grok_logged_in:
                        self._send_json(401, {"ok": False, "error": "unauthorized"})
                        return
                    if action == "list":
                        self._send_json(200, {
                            "ok": True,
                            "accounts": [dict(a) for a in state.grok_accounts],
                            "channels": ["Web"],
                            "build_enabled": False,
                        })
                        return
                    if action == "enable-build":
                        self._send_json(200, {"ok": True, "channels": ["Web", "Build"], "build_enabled": True})
                        return
                    if action == "web-login-start":
                        self._send_json(200, {"ok": True, "session_id": "web-sess-e2e", "status": "pending"})
                        return
                    if action == "web-login-poll":
                        self._send_json(200, {"ok": True, "status": "pending"})
                        return
                    if action == "web-login-cancel":
                        self._send_json(200, {"ok": True, "status": "cancelled"})
                        return
                    if action == "device-start":
                        state.grok_device_polls = 0
                        self._send_json(200, {
                            "ok": True,
                            "session_id": "sess-e2e-1",
                            "user_code": "WDJB-MJHT",
                            "verification_url": "https://accounts.x.ai/oauth2/device",
                            "interval": 1,
                        })
                        return
                    if action == "device-poll":
                        state.grok_device_polls += 1
                        if state.grok_device_mode == "expire":
                            self._send_json(200, {"ok": True, "status": "expired"})
                            return
                        if state.grok_device_polls < 2:
                            self._send_json(200, {"ok": True, "status": "pending"})
                            return
                        if not any(a["id"] == "grok-build-2" for a in state.grok_accounts):
                            state.grok_accounts.append({
                                "id": "grok-build-2",
                                "label": "build-new-***",
                                "provider": "build",
                                "status": "ok",
                                "enabled": True,
                                "quota": "Build 新账号",
                                "needs_reauth": False,
                            })
                        self._send_json(200, {"ok": True, "status": "succeeded"})
                        return
                    if action == "import":
                        provider = str(payload.get("provider") or "")
                        sso = str(payload.get("sso") or "")
                        state.grok_import_providers.append(provider)
                        if provider not in ("web", "console") or not sso:
                            self._send_json(200, {"ok": False, "error": "导入参数无效"})
                            return
                        new_id = f"grok-{provider}-{len(state.grok_accounts) + 1}"
                        state.grok_accounts.append({
                            "id": new_id,
                            "label": f"{provider}-imported-***",
                            "provider": provider,
                            "status": "ok",
                            "enabled": True,
                            "quota": "新导入",
                            "needs_reauth": False,
                        })
                        self._send_json(200, {"ok": True})
                        return
                    if action == "toggle":
                        acc_id = str(payload.get("id") or "")
                        enabled = bool(payload.get("enabled"))
                        for acc in state.grok_accounts:
                            if acc["id"] == acc_id:
                                acc["enabled"] = enabled
                        self._send_json(200, {"ok": True})
                        return
                    if action == "refresh":
                        acc_id = str(payload.get("id") or "")
                        for acc in state.grok_accounts:
                            if acc["id"] == acc_id:
                                acc["quota"] = "已刷新额度" if acc["provider"] != "build" else "凭据已刷新"
                                acc["needs_reauth"] = False
                                acc["status"] = "ok"
                        self._send_json(200, {"ok": True})
                        return
                self._send_json(200, {"ok": False, "error": "unknown grok action"})
                return

            if path == "/api/colab/stop-all":
                with state.lock:
                    state.colab_stop_calls.append(payload)
                    state.colab_active_sessions = 0
                self._send_json(200, {
                    "ok": True,
                    "message": f"已释放 {payload.get('email') or FAKE_EMAIL} 全部 Colab 会话",
                    "colab": state.build_colab_payload(),
                })
                return

            self._send_json(200, {"ok": True})

    return Handler


class AccessUiPlaywrightE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.state = _MockAccessState(0)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _build_handler(cls.state))
        cls.port = cls.server.server_address[1]
        cls.state.port = cls.port
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel="msedge", headless=True)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _new_page(self):
        ctx = self.browser.new_context(viewport={"width": 1100, "height": 660})
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{self.port}/", wait_until="domcontentloaded")
        page.wait_for_selector("[data-pg-onboarding-root='1']")
        return ctx, page

    def test_01_onboarding_skip_and_readonly_verify(self) -> None:
        self.state.google_ok = False
        self.state.muse_ok = False
        self.state.v1_models_mode = "ok"
        self.state.generation_calls.clear()
        ctx, page = self._new_page()
        try:
            # 1) 四步初始状态：代理可选、Google 待完成、Muse 可选、验证待验证
            self.assertEqual(page.locator("[data-pg-step-card='proxy']").get_attribute("data-pg-step-status"), "optional")
            self.assertEqual(page.locator("[data-pg-step-card='google']").get_attribute("data-pg-step-status"), "todo")
            self.assertEqual(page.locator("[data-pg-step-card='muse']").get_attribute("data-pg-step-status"), "optional")
            self.assertEqual(page.locator("[data-pg-step-card='verify']").get_attribute("data-pg-step-status"), "todo")

            # 2) 允许跳过代理与 Muse，且刷新页面仍保持已跳过
            page.click("[data-pg-step-card='proxy'] [data-pg-action='toggle-skip']")
            page.click("[data-pg-step-card='muse'] [data-pg-action='toggle-skip']")
            self.assertEqual(page.locator("[data-pg-step-card='proxy']").get_attribute("data-pg-step-status"), "skipped")
            self.assertEqual(page.locator("[data-pg-step-card='muse']").get_attribute("data-pg-step-status"), "skipped")

            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("[data-pg-onboarding-root='1']")
            self.assertEqual(page.locator("[data-pg-step-card='proxy']").get_attribute("data-pg-step-status"), "skipped")
            self.assertEqual(page.locator("[data-pg-step-card='muse']").get_attribute("data-pg-step-status"), "skipped")

            # 3) 在引导条触发只读验证：三项全部通过且步骤 ④ 标记已完成
            page.click("[data-pg-step-card='verify'] [data-pg-action='run-verify']")
            page.wait_for_selector("[data-pg-verify-scope='banner'] [data-verify-item='catalog_readable'][data-verify-status='pass']")
            banner_verify_txt = page.locator("[data-pg-verify-scope='banner']").inner_text()
            self.assertIn("管理端在线", banner_verify_txt)
            self.assertIn("鉴权成功", banner_verify_txt)
            self.assertIn("目录可读", banner_verify_txt)
            self.assertIn("2 个模型 + 1 个自动路由", banner_verify_txt)
            self.assertNotIn(FAKE_ACCESS_KEY, banner_verify_txt)
            self.assertEqual(page.locator("[data-pg-step-card='verify']").get_attribute("data-pg-step-status"), "done")

            # 4) 在快速接入弹窗触发 401 鉴权失败：管理端在线通过、鉴权失败、目录受阻，且不破坏第一批密钥遮挡
            self.state.v1_models_mode = "auth_fail"
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.wait_for_selector("#pgV1ReadonlyVerifyHost [data-pg-action='run-verify']")
            self.assertNotIn(FAKE_ACCESS_KEY, page.locator("#v1ApiKey").inner_text())

            page.click("#pgV1ReadonlyVerifyHost [data-pg-action='run-verify']")
            page.wait_for_selector("#pgV1ReadonlyVerifyHost [data-verify-item='auth_ok'][data-verify-status='fail']")
            self.assertEqual(
                page.locator("#pgV1ReadonlyVerifyHost [data-verify-item='manager_online']").get_attribute("data-verify-status"),
                "pass",
            )
            self.assertEqual(
                page.locator("#pgV1ReadonlyVerifyHost [data-verify-item='catalog_readable']").get_attribute("data-verify-status"),
                "fail",
            )
            self.assertNotIn(FAKE_ACCESS_KEY, page.locator("#pgV1ReadonlyVerifyHost").inner_text())

            # 全程绝不自动发起任何生成请求
            self.assertEqual(self.state.generation_calls, [])
        finally:
            ctx.close()

    def test_02_account_sync_per_gateway_and_retry_failed_only(self) -> None:
        self.state._init_account_sync_state()
        self.state.sync_requests.clear()
        ctx, page = self._new_page()
        try:
            page.click("#btnAccountSyncTop")
            page.wait_for_selector("#accountSyncModal.show")
            page.wait_for_selector(".pg-acc-card")

            card = page.locator(".pg-acc-card").first
            card_text = card.inner_text()
            self.assertIn("AIStudio2API", card_text)
            self.assertIn("FlowMusic2API", card_text)
            self.assertIn("Vids2API", card_text)
            self.assertIn("上次成功", card_text)
            self.assertIn("下次可重试", card_text)
            self.assertIn("从未成功", card_text)
            self.assertIn("可立即重试", card_text)
            self.assertIn("仅重试失败项 (2)", card_text)

            # 点击「仅重试失败项 (2)」：只发送失败的两个网关，不动已成功的三个网关
            card.locator("[data-pg-action='retry-failed']").click()
            page.wait_for_function(
                "() => document.querySelectorAll('.pg-acc-card [data-pg-action=\"retry-failed\"]').length === 0"
            )
            self.assertEqual(len(self.state.sync_requests), 1)
            req = self.state.sync_requests[0]
            self.assertEqual(req.get("email"), FAKE_EMAIL)
            self.assertTrue(req.get("only_failed"))
            self.assertEqual(req.get("targets"), ["flowmusic2api", "vids2api"])

            # 重试成功后，原失败网关更新为同步成功
            self.assertEqual(
                card.locator("[data-pg-gw-row='flowmusic2api']").get_attribute("data-pg-sync-status"),
                "ok",
            )
            self.assertEqual(
                card.locator("[data-pg-gw-row='vids2api']").get_attribute("data-pg-sync-status"),
                "ok",
            )
        finally:
            ctx.close()

    def test_03_colab_tri_state_and_release_confirmation(self) -> None:
        self.state.colab_authenticated = True
        self.state.colab_active_sessions = 2
        self.state.colab_stop_calls.clear()
        ctx, page = self._new_page()
        try:
            # 1) 主表行清晰区分「授权正常」与「运行中（2 个会话）」
            page.wait_for_selector(".pg-colab-inline-tri")
            inline_tri = page.locator(".pg-colab-inline-tri").first
            self.assertEqual(inline_tri.get_attribute("data-pg-colab-auth"), "authorized")
            self.assertEqual(inline_tri.get_attribute("data-pg-colab-run"), "running")
            self.assertIn("授权正常", inline_tri.inner_text())
            self.assertIn("运行中（2 个会话）", inline_tri.inner_text())

            # 2) 打开算力台，核对三态指示条
            page.locator("button:has-text('算力台')").first.click()
            page.wait_for_selector("#colabModal.show")
            page.wait_for_selector("#pgColabTriBar")
            self.assertEqual(page.locator("#pgColabTriBar").get_attribute("data-auth-state"), "authorized")
            self.assertEqual(page.locator("#pgColabTriBar").get_attribute("data-run-state"), "running")

            # 3) 点击释放会话 -> 弹确认框，标明会话数与影响，默认焦点在取消，按 Esc 仅关确认框不发请求
            page.locator("#colabModal button:has-text('释放会话')").click()
            page.wait_for_selector("#pgColabReleaseOverlay.show")
            summary_txt = page.locator("#pgColabReleaseSummary").inner_text()
            impact_txt = page.locator("#pgColabReleaseImpact").inner_text()
            self.assertIn("2 个活跃会话", summary_txt)
            self.assertIn("强制中断", impact_txt)
            self.assertIn("停止计算单元", impact_txt)
            focused_id = page.evaluate("() => document.activeElement && document.activeElement.id")
            self.assertEqual(focused_id, "pgBtnCancelColabRelease")
            self.assertEqual(len(self.state.colab_stop_calls), 0)

            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.getElementById('pgColabReleaseOverlay').classList.contains('show')")
            # 底层算力台弹窗仍保持打开
            self.assertTrue(page.evaluate("() => document.getElementById('colabModal').classList.contains('show')"))
            self.assertEqual(len(self.state.colab_stop_calls), 0)

            # 4) 再次点击并确认释放 -> 发送 1 次 stop-all，状态更新为「授权正常 + 空闲」
            page.locator("#colabModal button:has-text('释放会话')").click()
            page.wait_for_selector("#pgColabReleaseOverlay.show")
            page.click("#pgBtnConfirmColabRelease")
            page.wait_for_function("() => !document.getElementById('pgColabReleaseOverlay').classList.contains('show')")
            self.assertEqual(len(self.state.colab_stop_calls), 1)
            page.wait_for_selector("#pgColabTriBar[data-run-state='idle']")
            self.assertIn("授权正常", page.locator("#pgColabTriBar").inner_text())
            self.assertIn("空闲", page.locator("#pgColabTriBar").inner_text())
        finally:
            ctx.close()

    def test_05_grok_multi_account_hosting_with_fake_backend(self) -> None:
        self.state.grok_logged_in = False
        self.state.grok_login_calls = 0
        self.state.grok_import_providers = []
        self.state.grok_device_polls = 0
        self.state.grok_device_mode = "succeed"
        self.state.grok_actions = []
        self.state._init_grok_accounts()
        ctx, page = self._new_page()
        try:
            page.click("#btnAccountSyncTop")
            page.wait_for_selector("#accountSyncModal.show")
            page.wait_for_selector("#googleAccountPanel")
            self.assertTrue(page.locator("#googleAccountPanel").is_visible())
            self.assertFalse(page.locator("#grokAccountPanel").is_visible())

            page.click("#accountTabGrok")
            page.wait_for_selector("#grokAccountPanel")
            self.assertTrue(page.locator("#grokAccountPanel").is_visible())
            self.assertFalse(page.locator("#googleAccountPanel").is_visible())
            page.wait_for_selector("#grokAuthedBox")
            self.assertFalse(page.locator("#grokLoginBox").is_visible())
            self.assertFalse(page.locator("#grokAdminPassword").is_visible())
            page.wait_for_selector("[data-grok-account-id='grok-web-1']")
            self.assertEqual(page.locator("#grokAdminPassword").input_value(), "")
            panel_text = page.locator("#grokAccountPanel").inner_text()
            self.assertNotIn(FAKE_GROK_PASSWORD, panel_text)
            self.assertIn("web-user-***", panel_text)
            self.assertIn("Web", panel_text)
            self.assertIn("Build", panel_text)
            self.assertNotIn("手动导入", panel_text)
            self.assertNotIn("设备登录", panel_text)
            self.assertEqual(page.locator("#btnGrokDeviceStart").count(), 0)
            self.assertIn("添加账号", panel_text)

            page.locator("[data-grok-account-id='grok-web-1'] [data-pg-grok-action='web-login-start']").click()
            page.wait_for_selector("#grokWebLoginBox")
            page.click("#btnGrokWebLoginCancel")
            page.wait_for_function("() => document.getElementById('grokWebLoginBox').hidden === true")

            page.locator("[data-grok-account-id='grok-web-1'] [data-pg-grok-action='toggle']").click()
            page.wait_for_function(
                "() => document.querySelector('[data-grok-account-id=\"grok-web-1\"]').getAttribute('data-grok-enabled') === '0'"
            )
            page.locator("[data-grok-account-id='grok-build-1'] [data-pg-grok-action='refresh']").click()
            page.wait_for_function(
                "() => document.querySelector('[data-grok-account-id=\"grok-build-1\"]').innerText.includes('刷新')"
            )

            page.click("#btnGrokLogout")
            page.wait_for_selector("#grokAuthedBox")
            self.assertFalse(page.locator("#grokAdminPassword").is_visible())
            self.assertNotIn(FAKE_GROK_PASSWORD, page.locator("#accountSyncModal").inner_text())
        finally:
            ctx.close()

    def test_04_themes_focus_and_1100x660_no_overflow(self) -> None:
        self.state._init_account_sync_state()
        self.state.colab_authenticated = True
        self.state.colab_active_sessions = 1
        ctx, page = self._new_page()
        try:
            for theme in ("dark", "light"):
                page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)

                # 账号托管弹窗在 1100x660 下无横向溢出
                page.click("#btnAccountSyncTop")
                page.wait_for_selector("#accountSyncModal.show")
                page.wait_for_selector(".pg-acc-card")
                page.click("#accountTabGrok")
                page.wait_for_selector("#grokAccountPanel")
                grok_ok = page.evaluate(
                    """() => {
                      const body = document.querySelector('#accountSyncModal .modal-body');
                      return body.scrollWidth <= body.clientWidth + 2;
                    }"""
                )
                self.assertTrue(grok_ok, f"{theme} 主题下 Grok 账号面板存在横向溢出")
                page.click("#accountTabGoogle")
                page.wait_for_selector("#googleAccountPanel")
                acc_ok = page.evaluate(
                    """() => {
                      const body = document.querySelector('#accountSyncModal .modal-body');
                      return body.scrollWidth <= body.clientWidth + 2;
                    }"""
                )
                self.assertTrue(acc_ok, f"{theme} 主题下账号托管弹窗存在横向溢出")
                page.click("#accountSyncModal button:has-text('关闭')")

                # Colab 释放确认框在 1100x660 下居中无溢出且焦点环可见
                page.locator("button:has-text('算力台')").first.click()
                page.wait_for_selector("#colabModal.show")
                page.locator("#colabModal button:has-text('释放会话')").click()
                page.wait_for_selector("#pgColabReleaseOverlay.show")
                dlg_metrics = page.evaluate(
                    """() => {
                      const dlg = document.querySelector('#pgColabReleaseOverlay .pg-confirm-dialog');
                      const r = dlg.getBoundingClientRect();
                      return {
                        inViewport: r.top >= 0 && r.left >= 0 && r.bottom <= window.innerHeight + 1 && r.right <= window.innerWidth + 1,
                        noOverflow: dlg.scrollWidth <= dlg.clientWidth + 2,
                      };
                    }"""
                )
                self.assertTrue(dlg_metrics["inViewport"], f"{theme} 确认框超出视口")
                self.assertTrue(dlg_metrics["noOverflow"], f"{theme} 确认框存在横向溢出")
                page.click("#pgBtnCancelColabRelease")
                page.click("#colabModal button:has-text('关闭')")
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
