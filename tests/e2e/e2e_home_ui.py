# -*- coding: utf-8 -*-
"""首页可靠性与操作效率（第二批五项）Playwright + Edge 端到端测试。

启动隔离的本地 Mock HTTP 服务直接托管真实 ui/ 静态资源，全程仅使用假数据：
1. 防误停二次确认（受影响服务、活动任务数、查询失败未知、默认焦点在取消）、防双击、连续两次断连与自动恢复；
2. 顶栏“需处理 N 项”异常直达（区分人工停用/未知/故障，代理/凭据/离线最多两次点击到修复入口，绝不自动重启/测试）；
3. 统一键盘行为（原生 switch/分组按钮、弹窗 Tab 陷阱、Esc 只关最上层、关闭还焦、未保存设置询问、跨两次轮询保持焦点）；
4. 精简主表与顶栏图标、摘要标注（模型/自动路由、来源与单位分离）、字号与深浅主题 4.5:1 对比度、1100×660 / 1360×820 / 125% 缩放回归；
5. 空闲刷新优化（收起观察 30 秒 0 次日志请求、展开即拉、快速切换不串显、数据不变不重绘主表）。
"""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parents[2]
UI_DIR = BASE_DIR / "ui"


def _make_base_services():
    return [
        {
            "id": "aistudio2api",
            "name": "AIStudio2API",
            "desc": "Google AI Studio 网关",
            "port": 2048,
            "admin_url": "http://127.0.0.1:2048/",
            "running": True,
            "user_stopped": False,
            "pid": 1001,
            "mem_mb": 42.1,
            "autostart": True,
            "watchdog_restarts": 0,
            "account": {"state": "ok", "summary": "2 个正常账号", "detail": ""},
        },
        {
            "id": "gemini2api",
            "name": "Gemini2API",
            "desc": "Gemini Web 网页网关",
            "port": 8007,
            "admin_url": "http://127.0.0.1:8007/",
            "running": True,
            "user_stopped": False,
            "pid": 1002,
            "mem_mb": 38.4,
            "autostart": True,
            "watchdog_restarts": 0,
            "account": {"state": "ok", "summary": "1 个正常账号", "detail": ""},
        },
        {
            "id": "flowmusic2api",
            "name": "FlowMusic2API",
            "desc": "Flow Music 音乐网关",
            "port": 8008,
            "admin_url": "http://127.0.0.1:8008/manage",
            "running": True,
            "user_stopped": False,
            "pid": 1003,
            "mem_mb": 29.0,
            "autostart": True,
            "watchdog_restarts": 0,
            "account": {"state": "ok", "summary": "正常 · 180 积分", "credits": 180, "detail": ""},
        },
        {
            "id": "flow2api",
            "name": "Flow2API",
            "desc": "Google Flow 生图/视频网关",
            "port": 8009,
            "admin_url": "http://127.0.0.1:8009/manage",
            "running": True,
            "user_stopped": False,
            "pid": 1004,
            "mem_mb": 84.5,
            "autostart": True,
            "watchdog_restarts": 0,
            "account": {"state": "ok", "summary": "正常 · 320 积分", "credits": 320, "detail": ""},
        },
        {
            "id": "vids2api",
            "name": "Vids2API",
            "desc": "Google Vids 网关",
            "port": 8687,
            "admin_url": "http://127.0.0.1:8687/manage",
            "running": True,
            "user_stopped": False,
            "pid": 1005,
            "mem_mb": 51.0,
            "autostart": True,
            "watchdog_restarts": 0,
            "account": {"state": "ok", "summary": "1 个正常账号", "detail": ""},
        },
        {
            "id": "muse2api",
            "name": "Muse2API",
            "desc": "Muse AI 网关",
            "port": 18610,
            "admin_url": "http://127.0.0.1:18610/",
            "running": True,
            "user_stopped": False,
            "pid": 1006,
            "mem_mb": 46.2,
            "autostart": False,
            "watchdog_restarts": 0,
            "account": {"state": "ok", "summary": "Muse 已就绪", "detail": ""},
        },
    ]


class _MockHomeState:
    def __init__(self, port: int):
        self.lock = threading.Lock()
        self.port = port
        self.reset()

    def reset(self):
        with self.lock:
            self.seq = 1
            self.timestamp = "13:10:00"
            self.status_fail = False
            self.stats_fail = False
            self.active_tasks = 2
            self.services = _make_base_services()
            self.preflight_proxy_warn = False
            self.batch_calls = []
            self.action_calls = []
            self.test_model_calls = []
            self.log_requests = []
            self.batch_delay_sec = 0.0
            self.slow_log_service = ""
            self.slow_log_started = threading.Event()
            self.slow_log_gate = threading.Event()
            self.model_total = 121
            self.model_alias_count = 7
            self.proxy_url = "http://127.0.0.1:7897"
            self.accounts = [
                {
                    "email": "demo.ok@example.test",
                    "tier": "Pro",
                    "live_status": "ok",
                    "profile_ready": True,
                    "sync_aistudio2api": True,
                    "sync_gemini2api": True,
                    "sync_flow2api": True,
                    "sync_flowmusic2api": True,
                    "sync_vids2api": True,
                    "auto_heal": True,
                    "gateways": {
                        "aistudio2api": {"state": "ok", "label": "正常"},
                        "vids2api": {"state": "ok", "label": "正常"},
                    },
                },
                {
                    "email": "demo.expired@example.test",
                    "tier": "Free",
                    "live_status": "err",
                    "profile_ready": True,
                    "sync_aistudio2api": True,
                    "sync_gemini2api": True,
                    "sync_flow2api": True,
                    "sync_flowmusic2api": True,
                    "sync_vids2api": True,
                    "auto_heal": True,
                    "gateways": {
                        "aistudio2api": {"state": "ok", "label": "正常"},
                        "vids2api": {"state": "err", "label": "凭据过期"},
                    },
                },
            ]

    def build_status(self):
        with self.lock:
            svcs = [dict(s) for s in self.services]
            running_count = sum(1 for s in svcs if s.get("running"))
            autostart_count = sum(1 for s in svcs if s.get("autostart"))
            return {
                "seq": self.seq,
                "timestamp": self.timestamp,
                "running_count": running_count,
                "total_count": len(svcs),
                "autostart_count": autostart_count,
                "all_autostart": autostart_count == len(svcs),
                "manager_autostart": False,
                "watchdog_enabled": True,
                "notify_enabled": True,
                "low_credit_warn": 200,
                "cookie_expire_warn_days": 7,
                "colab_idle_stop_minutes": 30,
                "proxy_url": self.proxy_url,
                "total_log_mb": 2.4,
                "model_total": self.model_total,
                "model_alias_count": self.model_alias_count,
                "total_watchdog_restarts": 0,
                "services": svcs,
                "colab": {
                    "installed": True,
                    "authenticated": True,
                    "active_sessions": 0,
                    "state": "ok",
                    "summary": "已授权 · 12.50 CU",
                    "total_cu_text": "12.50 CU",
                },
            }


def _build_handler(state: _MockHomeState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_bytes(self, code: int, body: bytes, content_type: str):
            try:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                return

        def _send_json(self, code: int, obj: dict):
            self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                self._send_bytes(200, (UI_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path in ("/style.css", "/app.js", "/history.css", "/history.js",
                        "/access.css", "/access.js", "/model_details.css", "/model_details.js"):
                mime = "text/css" if path.endswith(".css") else "application/javascript"
                self._send_bytes(200, (UI_DIR / path[1:]).read_bytes(), mime + "; charset=utf-8")
                return
            if path == "/logo.png":
                logo = BASE_DIR / "assets" / "logo.png"
                self._send_bytes(200, logo.read_bytes() if logo.exists() else b"", "image/png")
                return

            if path == "/api/status":
                with state.lock:
                    fail = state.status_fail
                if fail:
                    self._send_json(503, {"ok": False, "message": "mock status unreachable"})
                    return
                self._send_json(200, state.build_status())
                return

            if path == "/api/preflight":
                with state.lock:
                    warn_proxy = state.preflight_proxy_warn
                checks = [
                    {
                        "id": "proxy",
                        "name": "本地代理连通性",
                        "status": "warn" if warn_proxy else "pass",
                        "detail": "未检测到监听中的本地代理（127.0.0.1:7897）" if warn_proxy else "本地代理可达",
                        "hint": "请检查代理设置" if warn_proxy else "",
                    }
                ]
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "checked_at": "13:10:00",
                        "summary": {"pass": 0 if warn_proxy else 1, "warn": 1 if warn_proxy else 0, "error": 0},
                        "checks": checks,
                    },
                )
                return

            if path == "/api/v1-gateway":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "gateway": {
                            "openai_base_url": f"http://127.0.0.1:{state.port}/v1",
                            "api_key": "demo-fake-key-home-e2e-0001",
                            "auth_required": True,
                            "max_concurrent": 4,
                            "model_total": 121,
                            "endpoints": [{"method": "GET", "path": "/v1/models", "desc": "模型"}],
                        },
                    },
                )
                return

            if path == "/v1/models":
                self._send_json(200, {"object": "list", "data": []})
                return

            if path == "/api/v1-gateway/stats":
                with state.lock:
                    fail = state.stats_fail
                    active = state.active_tasks
                if fail:
                    self._send_json(503, {"ok": False, "message": "stats unavailable"})
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "stats": {"total": 10, "success_rate": 90, "avg_latency_ms": 120, "active_tasks": active, "recent": []},
                    },
                )
                return

            if path == "/api/account-sync":
                with state.lock:
                    accs = [dict(a) for a in state.accounts]
                self._send_json(200, {"ok": True, "state": {"chrome_available": True, "healing": False, "accounts": accs}})
                return

            if path == "/api/logs":
                qs = parse_qs(parsed.query)
                sid = (qs.get("id") or ["flow2api"])[0]
                with state.lock:
                    state.log_requests.append(sid)
                    slow_sid = state.slow_log_service
                if slow_sid and sid == slow_sid:
                    state.slow_log_started.set()
                    state.slow_log_gate.wait(timeout=3.0)
                self._send_json(200, {"ok": True, "text": f"=== {sid} LOG LINE ==="})
                return

            self._send_json(404, {"ok": False})

        def do_POST(self):
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")

            if parsed.path == "/api/batch":
                act = str(payload.get("action") or "")
                with state.lock:
                    state.batch_calls.append(act)
                    delay = state.batch_delay_sec
                if delay > 0:
                    time.sleep(delay)
                if act == "stop_all":
                    with state.lock:
                        for s in state.services:
                            s["running"] = False
                            s["user_stopped"] = True
                elif act == "start_all":
                    with state.lock:
                        for s in state.services:
                            s["running"] = True
                            s["user_stopped"] = False
                self._send_json(200, {"ok": True, "message": f"mock {act}", "status": state.build_status()})
                return

            if parsed.path == "/api/action":
                with state.lock:
                    state.action_calls.append(dict(payload))
                self._send_json(200, {"ok": True, "message": "mock action", "status": state.build_status()})
                return

            if parsed.path == "/api/test-model":
                with state.lock:
                    state.test_model_calls.append(dict(payload))
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/autostart":
                sid = payload.get("id")
                en = bool(payload.get("enable"))
                with state.lock:
                    for s in state.services:
                        if s["id"] == sid:
                            s["autostart"] = en
                self._send_json(200, {"ok": True, "message": "自启已更新", "status": state.build_status()})
                return

            if parsed.path == "/api/settings":
                with state.lock:
                    if "proxy_url" in payload:
                        state.proxy_url = str(payload["proxy_url"])
                self._send_json(200, {"ok": True, "message": "设置已保存", "status": state.build_status()})
                return

            self._send_json(200, {"ok": True})

    return Handler


class HomeBatch2PlaywrightE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = _MockHomeState(0)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _build_handler(cls.state))
        cls.port = cls.server.server_address[1]
        cls.state.port = cls.port
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel="msedge", headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _new_page(self, width=1100, height=660, scale=1.0, install_clock=False):
        ctx = self.browser.new_context(
            viewport={"width": width, "height": height},
            device_scale_factor=scale,
        )
        page = ctx.new_page()
        if install_clock:
            page.clock.install()
        page.goto(f"http://127.0.0.1:{self.port}/", wait_until="domcontentloaded")
        page.wait_for_selector("tr[data-service-id='aistudio2api']")
        return ctx, page

    def test_01_batch_stop_confirm_disconnect_recovery_and_double_click(self):
        self.state.reset()
        ctx, page = self._new_page()
        try:
            # 1) 打开运维菜单 -> 点全部停止 -> 确认窗弹出、默认焦点在取消、显示受影响服务与活动任务数
            page.click("#btnOpsMenu")
            page.click("#btnBatchToggle")
            page.wait_for_selector("#batchStopModal.show")
            page.wait_for_function("() => document.getElementById('batchStopActiveTasks').textContent.includes('2 个活动任务')")

            self.assertEqual(len(self.state.batch_calls), 0)
            self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.id"), "btnCancelBatchStop")
            self.assertIn("AIStudio2API", page.locator("#batchStopServicesList").inner_text())

            # 点取消不会发出停服请求
            page.click("#btnCancelBatchStop")
            page.wait_for_function("() => !document.getElementById('batchStopModal').classList.contains('show')")
            self.assertEqual(len(self.state.batch_calls), 0)

            # 2) 活动任务查询失败显示“未知”，且连点确认全部停止只发 1 次请求
            self.state.stats_fail = True
            self.state.batch_delay_sec = 0.25
            page.click("#btnOpsMenu")
            page.click("#btnBatchToggle")
            page.wait_for_selector("#batchStopModal.show")
            page.wait_for_function("() => document.getElementById('batchStopActiveTasks').textContent.includes('未知')")

            page.evaluate("() => { confirmBatchStop(); confirmBatchStop(); }")
            page.wait_for_function("() => document.getElementById('statPill').textContent.startsWith('0 /')", timeout=5000)
            self.assertEqual(self.state.batch_calls.count("stop_all"), 1)

            # 3) 模拟断网（连续两次 /api/status 失败）-> 显示断连横幅 + 禁用批量开关 -> 恢复后自动解除
            self.state.batch_delay_sec = 0.0
            self.state.status_fail = True
            page.evaluate("async () => { await pollStatus({ manual: true }); }")
            self.assertTrue(page.locator("#connectionBanner").is_hidden())
            page.evaluate("async () => { await pollStatus({ manual: true }); }")
            page.wait_for_selector("#connectionBanner:not([hidden])")
            self.assertIn("连接中断 · 最后更新于", page.locator("#connectionBannerText").inner_text())
            self.assertTrue(page.locator("#btnBatchToggle").is_disabled())

            # 断连期间尝试调用 toggleAllRunning 不得发任何请求
            before_calls = len(self.state.batch_calls)
            page.evaluate("async () => { await toggleAllRunning(); }")
            self.assertEqual(len(self.state.batch_calls), before_calls)

            # 恢复连接 -> 自动解除断连横幅与禁用态
            self.state.status_fail = False
            page.click("#btnRetryStatus")
            page.wait_for_function("() => document.getElementById('connectionBanner').hidden === true")
            self.assertFalse(page.locator("#btnBatchToggle").is_disabled())
        finally:
            ctx.close()

    def test_02_issues_triage_two_clicks_and_runtime_classification(self):
        self.state.reset()
        with self.state.lock:
            self.state.preflight_proxy_warn = True
            for s in self.state.services:
                if s["id"] == "gemini2api":
                    s["running"] = False
                    s["user_stopped"] = True
                    s["account"] = {"state": "err", "summary": "服务已停"}
                elif s["id"] == "flowmusic2api":
                    s["running"] = False
                    s.pop("user_stopped", None)
                    s["account"] = {"state": "unknown", "summary": "状态未知"}
                elif s["id"] == "flow2api":
                    s["running"] = False
                    s["user_stopped"] = False
                elif s["id"] == "vids2api":
                    s["account"] = {"state": "err", "summary": "凭据已过期", "email": "demo.expired@example.test"}

        ctx, page = self._new_page()
        try:
            page.wait_for_selector("#btnIssuesPill:not([hidden])")
            self.assertEqual(page.locator("#btnIssuesPillText").inner_text().strip(), "需处理 3 项")

            # 主表清晰区分人工停用、状态未知、异常离线
            self.assertIn("人工停用", page.locator("tr[data-service-id='gemini2api'] .cell-status").inner_text())
            self.assertIn("状态未知", page.locator("tr[data-service-id='flowmusic2api'] .cell-status").inner_text())
            self.assertIn("异常离线", page.locator("tr[data-service-id='flow2api'] .cell-status").inner_text())

            # 1) 代理异常：2 次点击直达设置弹窗并聚焦代理字段
            page.click("#btnIssuesPill")
            page.locator(".issue-item[data-issue-type='proxy'] .issue-item-main").click()
            page.wait_for_selector("#alertSettingsModal.show")
            self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.id"), "cfgProxyUrl")
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.getElementById('alertSettingsModal').classList.contains('show')")

            # 2) 凭据异常：2 次点击进入账号托管并高亮定位到对应过期账号卡片
            page.click("#btnIssuesPill")
            page.locator(".issue-item[data-issue-id='cred:vids2api'] .issue-item-main").click()
            page.wait_for_selector("#accountSyncModal.show")
            page.wait_for_selector(".account-sync-card.account-card-highlight[data-account-email='demo.expired@example.test']")
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.getElementById('accountSyncModal').classList.contains('show')")

            # 3) 服务离线：2 次点击定位到对应行启动按钮（且不自动重启）
            page.click("#btnIssuesPill")
            page.locator(".issue-item[data-issue-id='down:flow2api'] .issue-item-main").click()
            self.assertEqual(
                page.evaluate("() => document.activeElement && document.activeElement.getAttribute('data-focus-key')"),
                "power-start:flow2api",
            )
            # 也可 2 次点击直达该服务日志
            page.click("#btnIssuesPill")
            page.locator("button[data-issue-log='flow2api']").click()
            page.wait_for_function("() => !document.getElementById('logDrawer').classList.contains('collapsed')")
            page.wait_for_function(
                "() => document.getElementById('embeddedLogContent').innerText.includes('flow2api LOG LINE')",
                timeout=5000,
            )

            # 严禁自动重启或自动发起付费测试
            self.assertEqual(len(self.state.action_calls), 0)
            self.assertEqual(len(self.state.test_model_calls), 0)
        finally:
            ctx.close()

    def test_03_keyboard_native_controls_modal_trap_esc_unsaved_and_poll_focus(self):
        self.state.reset()
        ctx, page = self._new_page()
        try:
            # 1) 原生按钮控件与键盘切换选中/展开态
            sw = page.locator("button[data-autostart-id='aistudio2api']")
            self.assertEqual(sw.get_attribute("role"), "switch")
            self.assertEqual(sw.get_attribute("aria-checked"), "true")
            sw.focus()
            page.keyboard.press("Space")
            page.wait_for_function(
                "() => document.querySelector(\"button[data-autostart-id='aistudio2api']\").getAttribute('aria-checked') === 'false'"
            )

            grp_btn = page.locator("button.group-toggle-btn[data-group-key='muse']")
            self.assertEqual(grp_btn.get_attribute("aria-expanded"), "true")
            grp_btn.focus()
            page.keyboard.press("Enter")
            self.assertEqual(grp_btn.get_attribute("aria-expanded"), "false")
            # 折叠后焦点应仍在分组按钮上
            self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.getAttribute('data-group-key')"), "muse")
            page.keyboard.press("Enter")
            self.assertEqual(grp_btn.get_attribute("aria-expanded"), "true")

            # 2) 跨两次轮询（含数据变化增量更新）仍保持主表键盘焦点
            target_btn = page.locator("button[data-focus-key='test:flow2api']")
            target_btn.focus()
            page.evaluate("() => { window.__focusAnchor = document.activeElement; }")
            with self.state.lock:
                self.state.services[3]["mem_mb"] = 99.9
                self.state.timestamp = "13:11:01"
            page.evaluate("async () => { await pollStatus({ manual: true }); }")
            with self.state.lock:
                self.state.services[3]["mem_mb"] = 101.2
                self.state.timestamp = "13:11:04"
            page.evaluate("async () => { await pollStatus({ manual: true }); }")
            same_node = page.evaluate("() => document.activeElement === window.__focusAnchor")
            self.assertTrue(same_node, "跨两次轮询且本行内存变化后，焦点 DOM 节点应保持不变")

            # 3) 弹窗 Tab 焦点陷阱 + 未保存设置询问 + Esc 只关最上层 + 关闭还焦
            page.locator("#btnAlertSettings").focus()
            page.keyboard.press("Enter")
            page.wait_for_selector("#alertSettingsModal.show")
            # 弹窗打开后焦点落在弹窗内
            self.assertTrue(page.evaluate("() => document.getElementById('alertSettingsModal').contains(document.activeElement)"))
            # 连续按 Tab 25 次，焦点始终留在设置弹窗内
            for _ in range(25):
                page.keyboard.press("Tab")
                inside = page.evaluate("() => document.getElementById('alertSettingsModal').contains(document.activeElement)")
                self.assertTrue(inside, "Tab 焦点不得逃出最上层弹窗")

            # 修改表单产生未保存改动 -> Esc 弹出未保存确认弹窗
            page.fill("#cfgProxyUrl", "http://127.0.0.1:8888")
            page.keyboard.press("Escape")
            page.wait_for_selector("#unsavedConfirmModal.show")
            self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.id"), "btnUnsavedKeepEditing")
            # Tab 留在最上层 unsavedConfirmModal 内
            for _ in range(8):
                page.keyboard.press("Tab")
                self.assertTrue(page.evaluate("() => document.getElementById('unsavedConfirmModal').contains(document.activeElement)"))

            # Esc 只关最上层 unsavedConfirmModal，下层 alertSettingsModal 保持打开
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.getElementById('unsavedConfirmModal').classList.contains('show')")
            self.assertTrue(page.locator("#alertSettingsModal").evaluate("el => el.classList.contains('show')"))

            # 再次触发关闭并选择放弃修改 -> 两层关闭且焦点还回 #btnAlertSettings
            page.keyboard.press("Escape")
            page.wait_for_selector("#unsavedConfirmModal.show")
            page.click("#btnUnsavedDiscard")
            page.wait_for_function("() => !document.getElementById('alertSettingsModal').classList.contains('show')")
            self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.id"), "btnAlertSettings")

            # 4) 与第一批 v1Overlay Esc 协调并还焦
            page.locator("#btnV1Gateway").focus()
            page.keyboard.press("Enter")
            page.wait_for_selector("#v1Overlay.show")
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.getElementById('v1Overlay').classList.contains('show')")
            self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.id"), "btnV1Gateway")
        finally:
            ctx.close()

    def test_04_table_polish_summary_typography_contrast_and_viewports(self):
        self.state.reset()
        viewports = [
            (1100, 660, 1.0),
            (1360, 820, 1.0),
            (1100, 660, 1.25),
            (880, 528, 1.25),  # 1100x660 在 125% 系统缩放下的等效逻辑尺寸
        ]

        contrast_script = """() => {
          function parseRgb(str) {
            const m = String(str || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
            if (!m) return null;
            return { r: Number(m[1]), g: Number(m[2]), b: Number(m[3]), a: m[4] === undefined ? 1 : Number(m[4]) };
          }
          function blend(fg, bg) {
            const a = fg.a;
            return {
              r: Math.round(fg.r * a + bg.r * (1 - a)),
              g: Math.round(fg.g * a + bg.g * (1 - a)),
              b: Math.round(fg.b * a + bg.b * (1 - a)),
              a: 1,
            };
          }
          function effectiveBg(el) {
            const stack = [];
            let cur = el;
            while (cur && cur.nodeType === 1) {
              const c = parseRgb(getComputedStyle(cur).backgroundColor);
              if (c && c.a > 0) stack.push(c);
              cur = cur.parentElement;
            }
            let base = document.documentElement.getAttribute('data-theme') === 'dark'
              ? { r: 9, g: 13, b: 26, a: 1 }
              : { r: 243, g: 246, b: 251, a: 1 };
            for (let i = stack.length - 1; i >= 0; i--) {
              base = blend(stack[i], base);
            }
            return base;
          }
          function relLum(c) {
            const toLin = (v) => {
              const s = v / 255;
              return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
            };
            return 0.2126 * toLin(c.r) + 0.7152 * toLin(c.g) + 0.0722 * toLin(c.b);
          }
          function ratio(c1, c2) {
            const l1 = relLum(c1), l2 = relLum(c2);
            return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
          }

          const selectors = [
            '.svc-name',
            '.svc-desc',
            '.status-inline.ok',
            '.status-sub',
            '.acc-text',
            '.summary-strip',
            '.summary-refresh',
            'thead th',
            '.group-title',
            '.group-sub',
            '.group-count',
          ];
          const results = [];
          for (const sel of selectors) {
            const el = document.querySelector(sel);
            if (!el) continue;
            const st = getComputedStyle(el);
            const fg = parseRgb(st.color);
            const bg = effectiveBg(el);
            const fontSize = parseFloat(st.fontSize);
            results.push({
              sel,
              fontSize,
              contrast: Number(ratio(fg, bg).toFixed(2)),
            });
          }
          return results;
        }"""

        for w, h, scale in viewports:
            ctx, page = self._new_page(width=w, height=h, scale=scale)
            try:
                for theme in ("dark", "light"):
                    page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
                    # 等待主题切换的 180ms CSS transition 稳定后再测稳态对比度
                    page.wait_for_timeout(260)

                    # 无横向溢出且主表 5 列操作区完整可见
                    layout = page.evaluate(
                        """() => {
                          const docEl = document.documentElement;
                          const stopBtn = document.querySelector("tr[data-service-id='aistudio2api'] .btn-power-stop");
                          const dailyBtns = Array.from(document.querySelectorAll("tr[data-service-id='aistudio2api'] .row-actions-daily button")).map(b => b.textContent.trim());
                          const topPrimaryIds = Array.from(document.querySelectorAll('.top-actions .btn-primary')).map(b => b.id);
                          const topIcons = Array.from(document.querySelectorAll('.top-actions svg.ui-icon')).map(s => ({
                            w: Math.round(s.getBoundingClientRect().width),
                            h: Math.round(s.getBoundingClientRect().height),
                          }));
                          return {
                            noDocOverflow: docEl.scrollWidth <= docEl.clientWidth + 2,
                            dailyBtns,
                            stopAriaLabel: stopBtn ? stopBtn.getAttribute('aria-label') : '',
                            stopVisible: stopBtn ? stopBtn.getBoundingClientRect().width > 0 : false,
                            topPrimaryIds,
                            topIcons,
                          };
                        }"""
                    )
                    self.assertTrue(layout["noDocOverflow"], f"{theme} {w}x{h}@{scale} 出现整页横向溢出")
                    self.assertEqual(layout["dailyBtns"], ["测试", "后台", "日志"])
                    self.assertEqual(layout["stopAriaLabel"], "停止 AIStudio2API")
                    self.assertTrue(layout["stopVisible"])
                    self.assertEqual(layout["topPrimaryIds"], ["btnV1Gateway"])
                    self.assertGreaterEqual(len(layout["topIcons"]), 6)

                    # 摘要标注检查
                    self.assertEqual(page.locator("#kpiModels").inner_text().strip(), "121 个")
                    self.assertEqual(page.locator("#kpiAliases").inner_text().strip(), "7 条")
                    self.assertIn("Flow 积分 320", page.locator("#kpiCredits").inner_text())
                    self.assertIn("Music 积分 180", page.locator("#kpiCredits").inner_text())
                    self.assertNotIn("CU", page.locator("#kpiCredits").inner_text())
                    self.assertEqual(page.locator("#kpiColabCu").inner_text().strip(), "12.50 CU")

                    # 字号与 4.5:1 对比度实测
                    checks = page.evaluate(contrast_script)
                    for item in checks:
                        self.assertGreaterEqual(
                            item["fontSize"],
                            12.0,
                            f"{theme} {item['sel']} 字号过小: {item['fontSize']}px",
                        )
                        self.assertGreaterEqual(
                            item["contrast"],
                            4.5,
                            f"{theme} {item['sel']} 对比度不达标: {item['contrast']}:1",
                        )
                    svc_name = next(x for x in checks if x["sel"] == ".svc-name")
                    self.assertGreaterEqual(svc_name["fontSize"], 13.0)
                    self.assertLessEqual(svc_name["fontSize"], 15.0)
            finally:
                ctx.close()

    def test_05_idle_refresh_log_pause_30s_and_rapid_tab_switch_race(self):
        self.state.reset()
        ctx, page = self._new_page(install_clock=True)
        try:
            # 1) 默认日志抽屉收起，快进 32 秒观察：必须 0 次 /api/logs 请求
            self.assertEqual(len(self.state.log_requests), 0)
            page.clock.run_for(32000)
            time.sleep(0.15)
            self.assertEqual(len(self.state.log_requests), 0, "日志收起 32 秒内不应有任何 /api/logs 请求")

            # 2) 仅在数据变化时重绘主表：相同数据连续轮询 3 次，DOM 变更次数增量为 0；单行变化仅增量更新且其他行节点引用不变
            page.evaluate("() => { window.__aiRowRef = document.querySelector(\"tr[data-service-id='aistudio2api']\"); }")
            mut_before = page.evaluate("() => tableDomMutationCount")
            self.assertIsInstance(mut_before, int)
            self.assertGreater(mut_before, 0)
            page.evaluate("async () => { await pollStatus({ manual: true }); await pollStatus({ manual: true }); await pollStatus({ manual: true }); }")
            mut_after_same = page.evaluate("() => tableDomMutationCount")
            self.assertEqual(mut_after_same, mut_before, "相同状态数据轮询不应触发主表重绘")

            with self.state.lock:
                self.state.services[3]["mem_mb"] = 123.4
            page.evaluate("async () => { await pollStatus({ manual: true }); }")
            mut_after_diff = page.evaluate("() => tableDomMutationCount")
            self.assertEqual(mut_after_diff, mut_before + 1, "单行变化后应仅增量更新 1 次")
            other_row_kept = page.evaluate("() => document.querySelector(\"tr[data-service-id='aistudio2api']\") === window.__aiRowRef")
            self.assertTrue(other_row_kept, "未变更服务行 DOM 节点应原样保留")

            # 3) 展开日志抽屉 -> 立即拉取；收起后再快进 32 秒无新增日志请求
            page.click("#btnToggleLogDrawer")
            page.wait_for_function("() => document.getElementById('embeddedLogContent').textContent.includes('flow2api LOG LINE')")
            self.assertGreaterEqual(len(self.state.log_requests), 1)

            page.click("#btnToggleLogDrawer")
            cnt_after_collapse = len(self.state.log_requests)
            page.clock.run_for(32000)
            time.sleep(0.15)
            self.assertEqual(len(self.state.log_requests), cnt_after_collapse, "收起后 32 秒内不应再发日志请求")

            # 4) 快速切换服务日志不串显：AIStudio 慢返回，切到 Flow 快返回，放行慢响应后仍显示 Flow
            page.click("#btnToggleLogDrawer")
            page.wait_for_function("() => !document.getElementById('logDrawer').classList.contains('collapsed')")
            with self.state.lock:
                self.state.slow_log_service = "aistudio2api"
                self.state.slow_log_started.clear()
                self.state.slow_log_gate.clear()

            page.click("#logTabs .log-tab[data-sid='aistudio2api']")
            self.assertTrue(self.state.slow_log_started.wait(timeout=3.0))
            page.click("#logTabs .log-tab[data-sid='flow2api']")
            page.wait_for_function("() => document.getElementById('embeddedLogContent').textContent.includes('flow2api LOG LINE')")

            self.state.slow_log_gate.set()
            time.sleep(0.25)
            final_log = page.locator("#embeddedLogContent").inner_text()
            self.assertIn("flow2api LOG LINE", final_log)
            self.assertNotIn("aistudio2api LOG LINE", final_log)
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
