# -*- coding: utf-8 -*-
"""聚合网关 UI（快速接入 & 调用监控）Playwright + Edge 端到端测试。

启动隔离的本地 Mock HTTP 服务直接托管真实 ui/ 静态资源，使用明显假凭据验证：
1. 快速接入页默认脱敏、显隐切换、切页/关闭再开重新隐藏、一键复制真实值与可用命令、加载失败不复制旧值；
2. 调用监控页任务筛选（50 条先筛选再展示）、中文状态、失败优先展示错误、复制完整任务 ID、防重复取消、
   仅监控页可见时自动刷新、防并发与防旧结果覆盖、失败可见可重试、零调用成功率破折号；
3. 深浅双主题语义色一致性、真实键盘 Tab 焦点环与 1100x660 视口紧凑排版无溢出。
"""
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
FAKE_DEMO_KEY = "test-fake-demo-token-202601"


def _make_sample_tasks():
    """构造 35 条任务：前 25 条为 succeeded，后 10 条含 failed/processing/queued/cancelled。"""
    tasks = []
    for idx in range(25):
        tasks.append(
            {
                "id": f"task-succeeded-{idx:02d}-full-id-00001111",
                "kind": "image",
                "status": "succeeded",
                "service": "aistudio2api",
                "model": "imagen-demo",
                "prompt_preview": f"已完成任务提示词 #{idx}",
            }
        )
    tasks.extend(
        [
            {
                "id": "task-failed-26-full-id-abcdef123456",
                "kind": "video",
                "status": "failed",
                "service": "flow2api",
                "model": "veo-demo",
                "prompt_preview": "应该被错误文案优先覆盖的提示词",
                "error": "上游额度不足导致生成失败 (HTTP 429)",
            },
            {
                "id": "task-processing-27-full-id-9876543210",
                "kind": "video",
                "status": "processing",
                "service": "flow2api",
                "model": "veo-demo",
                "prompt_preview": "海浪拍打礁石慢镜头",
            },
            {
                "id": "task-queued-28-full-id-5555666677",
                "kind": "audio",
                "status": "queued",
                "service": "flowmusic2api",
                "model": "lyria-demo",
                "prompt_preview": "轻快吉他背景音乐",
            },
            {
                "id": "task-cancelled-29-full-id-4444333322",
                "kind": "image",
                "status": "cancelled",
                "service": "muse2api",
                "model": "muse-demo",
                "prompt_preview": "取消测试提示词",
                "error": "用户已取消",
            },
        ]
    )
    return tasks


class _MockGatewayState:
    def __init__(self, port: int):
        self.lock = threading.Lock()
        self.port = port
        self.gateway_fail = False
        self.monitor_fail = False
        self.stats_mode = "zero"  # zero | populated | stale_race
        self.stats_requests = 0
        self.cancel_requests = []
        self.cancel_delay_sec = 0.0
        self.tasks = _make_sample_tasks()
        self.race_gate = threading.Event()
        self.race_slow_started = threading.Event()
        self.race_call_index = 0

    def reset_for_monitor(self):
        with self.lock:
            self.monitor_fail = False
            self.stats_mode = "populated"
            self.stats_requests = 0
            self.cancel_requests.clear()
            self.cancel_delay_sec = 0.0
            self.tasks = _make_sample_tasks()
            self.race_gate.clear()
            self.race_slow_started.clear()
            self.race_call_index = 0


def _build_handler(state: _MockGatewayState):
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
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, raw, "application/json; charset=utf-8")

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                self._send_bytes(200, (UI_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path in ("/style.css", "/app.js", "/access.js", "/access.css",
                        "/history.js", "/history.css", "/model_details.js", "/model_details.css", "/ops.js"):
                mime = "text/css" if path.endswith(".css") else "application/javascript"
                self._send_bytes(200, (UI_DIR / path[1:]).read_bytes(), mime + "; charset=utf-8")
                return
            if path == "/logo.png":
                logo = BASE_DIR / "assets" / "logo.png"
                data = logo.read_bytes() if logo.exists() else b""
                self._send_bytes(200, data, "image/png")
                return

            if path == "/api/status":
                self._send_json(
                    200,
                    {
                        "seq": 1,
                        "timestamp": "12:00:00",
                        "running_count": 1,
                        "total_count": 1,
                        "model_total": 12,
                        "services": [],
                        "colab": {"installed": False, "authenticated": False, "active_sessions": 0},
                    },
                )
                return
            if path == "/api/logs":
                self._send_json(200, {"ok": True, "text": "mock log"})
                return
            if path == "/api/preflight":
                self._send_json(200, {"ok": True, "summary": {"pass": 1, "warn": 0, "error": 0}, "checks": []})
                return

            if path == "/api/v1-gateway":
                with state.lock:
                    should_fail = state.gateway_fail
                    port = state.port
                if should_fail:
                    self._send_json(500, {"ok": False, "message": "mock gateway down"})
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "gateway": {
                            "openai_base_url": f"http://127.0.0.1:{port}/v1",
                            "api_key": FAKE_DEMO_KEY,
                            "auth_required": True,
                            "max_concurrent": 8,
                            "model_total": 12,
                            "endpoints": [
                                {"method": "GET", "path": "/v1/models", "desc": "列出模型"},
                                {"method": "POST", "path": "/v1/chat/completions", "desc": "对话补全"},
                            ],
                        },
                    },
                )
                return

            if path == "/v1/models":
                self._send_json(200, {"object": "list", "data": []})
                return

            if path == "/api/v1-gateway/stats":
                with state.lock:
                    state.stats_requests += 1
                    fail = state.monitor_fail
                    mode = state.stats_mode
                    if mode == "stale_race":
                        state.race_call_index += 1
                        race_idx = state.race_call_index
                    else:
                        race_idx = 0

                if fail:
                    self._send_json(503, {"ok": False, "message": "mock monitor unavailable"})
                    return

                if mode == "stale_race" and race_idx == 1:
                    state.race_slow_started.set()
                    state.race_gate.wait(timeout=3.0)
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "stats": {
                                "total": 11,
                                "success_rate": 50.0,
                                "avg_latency_ms": 999,
                                "active_tasks": 2,
                                "recent": [],
                            },
                        },
                    )
                    return

                if mode == "stale_race" and race_idx >= 2:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "stats": {
                                "total": 99,
                                "success_rate": 98.5,
                                "avg_latency_ms": 88,
                                "active_tasks": 1,
                                "recent": [],
                            },
                        },
                    )
                    return

                if mode == "zero":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "stats": {
                                "total": 0,
                                "success_rate": 100.0,
                                "avg_latency_ms": 0,
                                "active_tasks": 0,
                                "recent": [],
                            },
                        },
                    )
                    return

                self._send_json(
                    200,
                    {
                        "ok": True,
                        "stats": {
                            "total": 20,
                            "success_rate": 90.0,
                            "avg_latency_ms": 215,
                            "active_tasks": 2,
                            "recent": [
                                {
                                    "time": "12:00:01",
                                    "ok": True,
                                    "status": 200,
                                    "endpoint": "/v1/chat/completions",
                                    "service": "aistudio2api",
                                    "model": "auto/chat-best",
                                    "stream": True,
                                    "failover": False,
                                    "elapsed_ms": 180,
                                },
                                {
                                    "time": "12:00:02",
                                    "ok": False,
                                    "status": 502,
                                    "endpoint": "/v1/videos",
                                    "service": "flow2api",
                                    "model": "veo-demo",
                                    "error": "上游网关暂时不可用",
                                    "elapsed_ms": 420,
                                },
                            ],
                        },
                    },
                )
                return

            if path == "/api/v1-gateway/tasks":
                with state.lock:
                    fail = state.monitor_fail
                    tasks = [dict(t) for t in state.tasks]
                if fail:
                    self._send_json(503, {"ok": False, "message": "mock tasks unavailable"})
                    return
                self._send_json(200, {"ok": True, "tasks": tasks, "queue": {
                    "paused": getattr(state, "paused", False), "running": 1, "workers": 4,
                    "queued": 2, "capacity": 64, "estimated_wait_seconds": 12,
                    "database": {"ready": True}}})
                return

            if path == "/api/v1-gateway/route-preview":
                self._send_json(200, {"ok": True, "route": {"reason": "策略：免费优先（free）；选中 aistudio2api/gemini-nano-banana-3"}})
                return

            if path == "/api/v1-gateway/analytics":
                self._send_json(200, {
                    "ok": True,
                    "analytics": {
                        "summary": {"last_30d": {"total": 147, "succeeded": 106, "failed": 40, "cancelled": 1, "success_rate": 72.6}},
                        "by_kind": {"image": 77, "video": 67, "audio": 3},
                        "failover_succeeded": 5,
                        "cost_note": "本地仅记录调用量与状态，不伪造费用金额",
                    },
                })
                return

            if path == "/api/v1-gateway/diagnostics":
                self._send_json(200, {"ok": True, "diagnostics": {"redacted": True, "gateways_online": 6}})
                return

            if path == "/api/v1-gateway/keys":
                with state.lock:
                    keys = list(getattr(state, "ops_keys", []))
                self._send_json(200, {"ok": True, "keys": keys})
                return

            self._send_json(404, {"ok": False, "message": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")

            if parsed.path == "/api/v1-gateway/keys":
                with state.lock:
                    keys = list(getattr(state, "ops_keys", []))
                    item = {
                        "id": "key-demo-1",
                        "name": payload.get("name") or "Demo",
                        "client_id": payload.get("client_id") or "",
                        "key_prefix": "pgk-demo****",
                        "revoked": False,
                    }
                    keys.append(item)
                    state.ops_keys = keys
                self._send_json(200, {"ok": True, "key": {**item, "api_key": "pgk-demo-secret-once"}})
                return

            if parsed.path == "/api/v1-gateway/keys/revoke":
                with state.lock:
                    for k in getattr(state, "ops_keys", []):
                        if k["id"] == payload.get("id"):
                            k["revoked"] = True
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/api/v1-gateway/queue":
                state.paused = payload["action"] == "pause"
                self._send_json(200, {"ok": True})
                return
            if parsed.path == "/api/v1-gateway/tasks/cancel":
                tid = str(payload.get("id") or "")
                with state.lock:
                    state.cancel_requests.append(tid)
                    delay = state.cancel_delay_sec
                if delay > 0:
                    time.sleep(delay)
                with state.lock:
                    for item in state.tasks:
                        if item["id"] == tid:
                            item["status"] = "cancelled"
                            item["error"] = "用户已取消"
                    tasks = [dict(t) for t in state.tasks]
                self._send_json(200, {"ok": True, "message": "任务已标记取消", "tasks": tasks})
                return

            if parsed.path == "/api/v1-gateway/stats/reset":
                with state.lock:
                    state.stats_mode = "zero"
                self._send_json(200, {"ok": True, "message": "统计已清零"})
                return

            self._send_json(200, {"ok": True})

    return Handler


class V1UiPlaywrightE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = _MockGatewayState(0)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _build_handler(cls.state))
        cls.port = cls.server.server_address[1]
        cls.state.port = cls.port
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel="msedge", headless=True, args=["--no-proxy-server"])

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _new_page(self):
        ctx = self.browser.new_context(viewport={"width": 1100, "height": 660})
        page = ctx.new_page()
        page.add_init_script(
            """
            window.__copiedTexts = [];
            Object.defineProperty(navigator, 'clipboard', {
              configurable: true,
              value: {
                writeText: async (text) => {
                  window.__copiedTexts.push(String(text));
                }
              }
            });
            """
        )
        page.goto(f"http://127.0.0.1:{self.port}/", wait_until="load")
        return ctx, page

    def test_01_connect_panel_masking_reveal_copy_and_failure_guard(self):
        self.state.gateway_fail = False
        ctx, page = self._new_page()
        try:
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.wait_for_function("() => !document.getElementById('btnCopyV1ApiKey').disabled")

            # 1) 默认脱敏：API Key 与全部示例命令均不包含完整假 Key
            key_text = page.locator("#v1ApiKey").inner_text()
            self.assertNotIn(FAKE_DEMO_KEY, key_text)
            self.assertEqual(page.locator("#v1ApiKey").get_attribute("data-masked"), "true")
            example_texts = page.locator("#v1Examples .v1-example-code").all_inner_texts()
            self.assertGreaterEqual(len(example_texts), 5)
            for txt in example_texts:
                self.assertNotIn(FAKE_DEMO_KEY, txt)

            # 2) 脱敏状态下点击复制按钮，复制到的是真实假 Key 和可用命令
            page.click("#btnCopyV1ApiKey")
            page.locator("#v1Examples .v1-copy-example-btn").nth(1).click()
            copied = page.evaluate("() => window.__copiedTexts")
            self.assertEqual(copied[-2], FAKE_DEMO_KEY)
            self.assertIn(FAKE_DEMO_KEY, copied[-1])
            self.assertIn(f"http://127.0.0.1:{self.port}/v1/models", copied[-1])

            # 3) 显隐切换 -> 切页重新隐藏 -> 关闭再开重新隐藏
            page.click("#btnToggleV1Key")
            self.assertEqual(page.locator("#v1ApiKey").inner_text(), FAKE_DEMO_KEY)
            self.assertEqual(page.locator("#btnToggleV1Key").get_attribute("aria-pressed"), "true")
            self.assertIn(FAKE_DEMO_KEY, page.locator("#v1Examples .v1-example-code").nth(1).inner_text())

            page.click(".v1-tab[data-tab='endpoints']")
            page.click(".v1-tab[data-tab='connect']")
            self.assertNotIn(FAKE_DEMO_KEY, page.locator("#v1ApiKey").inner_text())
            self.assertEqual(page.locator("#v1ApiKey").get_attribute("data-masked"), "true")

            page.click("#btnToggleV1Key")
            self.assertEqual(page.locator("#v1ApiKey").inner_text(), FAKE_DEMO_KEY)
            page.click("#v1Overlay .v1-head-actions button:last-child")
            page.wait_for_function("() => !document.getElementById('v1Overlay').classList.contains('show')")
            page.click("#btnV1Gateway")
            page.wait_for_function("() => !document.getElementById('btnCopyV1ApiKey').disabled")
            self.assertNotIn(FAKE_DEMO_KEY, page.locator("#v1ApiKey").inner_text())

            # 4) 加载失败不可复制旧值，且可见错误与重试按钮
            self.state.gateway_fail = True
            before_copy_len = page.evaluate("() => window.__copiedTexts.length")
            page.evaluate("() => refreshV1Gateway()")
            page.wait_for_selector("#v1ConnectError:not([hidden])")
            self.assertTrue(page.locator("#btnCopyV1ApiKey").is_disabled())
            self.assertTrue(page.locator("#btnCopyV1BaseUrl").is_disabled())
            self.assertTrue(page.locator("#btnToggleV1Key").is_disabled())
            self.assertEqual(page.locator("#v1Examples .v1-example").count(), 0)

            # 即使直接调用复制函数也不得写入旧值
            page.evaluate("async () => { await copyV1Field('v1ApiKey'); await copyV1Code(0); }")
            after_copy_len = page.evaluate("() => window.__copiedTexts.length")
            self.assertEqual(after_copy_len, before_copy_len)

            # 点击重试恢复
            self.state.gateway_fail = False
            page.click("#btnRetryV1Connect")
            page.wait_for_function("() => !document.getElementById('btnCopyV1ApiKey').disabled")
            self.assertTrue(page.locator("#v1ConnectError").is_hidden())
            self.assertEqual(page.locator("#v1ApiKey").get_attribute("data-masked"), "true")
        finally:
            ctx.close()

    def test_queue_controls(self):
        self.state.monitor_fail = False
        self.state.paused = False
        ctx, page = self._new_page()
        try:
            page.click("#btnV1Gateway")
            page.click(".v1-tab[data-tab='monitor']")
            page.wait_for_selector("#queueToggle[data-action=pause]")
            self.assertIn("2/64", page.inner_text("#queueSummary"))
            page.click("#queueToggle")
            page.wait_for_selector("#queueToggle[data-action=resume]")
            self.assertIn("已暂停", page.inner_text("#queueSummary"))
            page.click("#queueToggle")
            page.wait_for_selector("#queueToggle[data-action=pause]")
        finally:
            ctx.close()

    def test_02_monitor_panel_filters_cn_status_cancel_dedup_polling_and_race(self):
        self.state.gateway_fail = False
        self.state.stats_mode = "zero"
        self.state.monitor_fail = False
        self.state.stats_requests = 0
        ctx, page = self._new_page()
        try:
            # 停留在快速接入页时不触发监控轮询
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            time.sleep(0.35)
            self.assertEqual(self.state.stats_requests, 0)

            # 切到调用监控页：零调用成功率用破折号
            page.click(".v1-tab[data-tab='monitor']")
            page.wait_for_function("() => document.getElementById('v1StatTotal').textContent === '0'")
            self.assertEqual(page.locator("#v1StatRate").inner_text().strip(), "—")

            # 切换为有数据（含 29 条任务，失败任务排在第 26 条）
            self.state.reset_for_monitor()
            page.click("#btnRefreshV1Monitor")
            page.wait_for_function("() => document.getElementById('v1StatTotal').textContent === '20'")
            self.assertEqual(page.locator("#v1StatRate").inner_text().strip(), "90%")

            # 筛选「失败」：先筛选再展示，能看到第 26 条失败任务、中文状态与优先错误信息
            page.click("#v1TaskFilterBar .v1-filter-btn[data-filter='failed']")
            failed_rows = page.locator("#v1TaskList .v1-mon-row")
            self.assertEqual(failed_rows.count(), 1)
            failed_text = failed_rows.first.inner_text()
            self.assertIn("失败", failed_text)
            self.assertIn("上游额度不足导致生成失败 (HTTP 429)", failed_text)

            # 复制完整任务 ID
            failed_rows.first.locator(".v1-task-id-btn").click()
            copied = page.evaluate("() => window.__copiedTexts")
            self.assertEqual(copied[-1], "task-failed-26-full-id-abcdef123456")

            # 筛选「进行中」：验证中文状态 & 防重复取消
            page.click("#v1TaskFilterBar .v1-filter-btn[data-filter='active']")
            active_text = page.locator("#v1TaskList").inner_text()
            self.assertIn("处理中", active_text)
            self.assertIn("排队中", active_text)

            self.state.cancel_delay_sec = 0.45
            cancel_btn = page.locator("#v1TaskList .v1-cancel-btn[data-task-id='task-processing-27-full-id-9876543210']")
            cancel_btn.click()
            # 取消进行中按钮立即禁用并文案变为「取消中…」，同时二次调用被忽略
            self.assertTrue(cancel_btn.is_disabled())
            self.assertIn("取消中", cancel_btn.inner_text())
            page.evaluate("() => cancelV1Task('task-processing-27-full-id-9876543210')")
            page.wait_for_function(
                "() => document.getElementById('v1TaskCountActive').textContent === '1'",
                timeout=5000,
            )
            self.assertEqual(
                self.state.cancel_requests.count("task-processing-27-full-id-9876543210"),
                1,
            )

            # 筛选「已完成/取消」：含中文「已完成」「已取消」
            page.click("#v1TaskFilterBar .v1-filter-btn[data-filter='done']")
            done_text = page.locator("#v1TaskList").inner_text()
            self.assertIn("已完成", done_text)
            self.assertIn("已取消", done_text)

            # 防旧结果覆盖：请求 1 慢 (total=11)，请求 2 快 (total=99)
            with self.state.lock:
                self.state.stats_mode = "stale_race"
                self.state.race_call_index = 0
                self.state.race_gate.clear()
                self.state.race_slow_started.clear()

            page.evaluate("() => { refreshV1Monitor({ source: 'auto' }); }")
            self.assertTrue(self.state.race_slow_started.wait(timeout=3.0))
            # 手动刷新发起请求 2（快，返回 total=99）
            page.click("#btnRefreshV1Monitor")
            page.wait_for_function("() => document.getElementById('v1StatTotal').textContent === '99'")
            # 放行更早的慢请求 1，等待后仍应保持 99
            self.state.race_gate.set()
            time.sleep(0.25)
            self.assertEqual(page.locator("#v1StatTotal").inner_text().strip(), "99")

            # 监控失败可见可重试
            self.state.stats_mode = "populated"
            self.state.monitor_fail = True
            page.click("#btnRefreshV1Monitor")
            page.wait_for_selector("#v1MonitorError:not([hidden])")
            self.assertIn("加载监控数据失败", page.locator("#v1MonitorErrorText").inner_text())

            self.state.monitor_fail = False
            page.click("#btnRetryV1Monitor")
            page.wait_for_function("() => document.getElementById('v1MonitorError').hidden === true")
            self.assertEqual(page.locator("#v1StatTotal").inner_text().strip(), "20")

            # 切离监控页后停止自动刷新
            page.click(".v1-tab[data-tab='connect']")
            time.sleep(0.2)
            req_after_leave = self.state.stats_requests
            time.sleep(0.5)
            self.assertEqual(self.state.stats_requests, req_after_leave)
        finally:
            ctx.close()

    def test_03_themes_keyboard_focus_and_1100x660_layout(self):
        self.state.gateway_fail = False
        self.state.reset_for_monitor()
        ctx, page = self._new_page()
        try:
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.wait_for_function("() => !document.getElementById('btnCopyV1ApiKey').disabled")

            theme_row_bgs = {}
            for theme in ("dark", "light"):
                page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)

                # 快速接入页在 1100x660 下不超出视口且无横向溢出
                page.click(".v1-tab[data-tab='connect']")
                connect_metrics = page.evaluate(
                    """async () => {
                      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                      const ov = document.querySelector('#v1Overlay');
                      const modal = document.querySelector('#v1Overlay .v1-modal');
                      const body = document.querySelector('#v1Overlay .modal-body');
                      const rect = modal.getBoundingClientRect();
                      const cs = getComputedStyle(modal);
                      const ocs = getComputedStyle(ov);
                      return {
                        inViewport: rect.top >= 0 && rect.left >= 0 && rect.bottom <= window.innerHeight + 1 && rect.right <= window.innerWidth + 1,
                        noHorizontalOverflow: body.scrollWidth <= body.clientWidth + 2,
                        rect: { top: rect.top, left: rect.left, bottom: rect.bottom, right: rect.right, height: rect.height, width: rect.width },
                        iw: window.innerWidth,
                        ih: window.innerHeight,
                        maxHeight: cs.maxHeight,
                        scrollWidth: body.scrollWidth,
                        clientWidth: body.clientWidth,
                        ovDisplay: ocs.display,
                        ovPadding: ocs.padding,
                      };
                    }"""
                )
                self.assertTrue(connect_metrics["inViewport"], f"{theme} 快速接入弹窗超出 1100x660 视口: {connect_metrics}")
                self.assertTrue(connect_metrics["noHorizontalOverflow"], f"{theme} 快速接入面板存在横向溢出: {connect_metrics}")

                # 调用监控页在 1100x660 下不超出视口且无横向溢出
                page.click(".v1-tab[data-tab='monitor']")
                page.wait_for_function("() => document.querySelectorAll('#v1TaskList .v1-mon-row').length > 0")
                monitor_metrics = page.evaluate(
                    """() => {
                      const body = document.querySelector('#v1Overlay .modal-body');
                      const row = document.querySelector('#v1TaskList .v1-mon-row');
                      const st = getComputedStyle(row);
                      return {
                        noHorizontalOverflow: body.scrollWidth <= body.clientWidth + 2,
                        rowBg: st.backgroundColor,
                        rowColor: st.color,
                      };
                    }"""
                )
                self.assertTrue(monitor_metrics["noHorizontalOverflow"], f"{theme} 调用监控面板存在横向溢出")
                theme_row_bgs[theme] = monitor_metrics["rowBg"]

            # 深浅主题监控行背景色应明显区分（不再硬编码同一浅色）
            self.assertNotEqual(theme_row_bgs["dark"], theme_row_bgs["light"])

            # 键盘焦点可达且具有可见 outline
            page.locator(".v1-tab[data-tab='connect']").focus()
            page.keyboard.press("Tab")
            focus_info = page.evaluate(
                """() => {
                  const el = document.activeElement;
                  if (!el) return null;
                  const st = getComputedStyle(el);
                  return {
                    tag: el.tagName,
                    cls: el.className,
                    outlineStyle: st.outlineStyle,
                    outlineWidth: st.outlineWidth,
                  };
                }"""
            )
            self.assertIsNotNone(focus_info)
            self.assertNotEqual(focus_info["outlineStyle"], "none")
            self.assertNotEqual(focus_info["outlineWidth"], "0px")
        finally:
            ctx.close()

    def test_04_ops_drawer_interactions(self):
        self.state.gateway_fail = False
        self.state.ops_keys = []
        ctx, page = self._new_page()
        try:
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.click(".v1-ops-drawer > summary")
            page.wait_for_selector("#opsRouteStrategy")

            # 1. 路由预检
            page.select_option("#opsRouteStrategy", "free")
            page.get_by_role("button", name="预检路由").click()
            page.wait_for_function("() => document.getElementById('opsOutput').textContent.includes('免费优先')")

            # 2. 30 天统计
            page.get_by_role("button", name="30天统计").click()
            page.wait_for_function("() => document.getElementById('opsOutput').textContent.includes('147')")

            # 3. 导出脱敏诊断包
            with page.expect_download() as dl_info:
                page.get_by_role("button", name="导出诊断包").click()
            self.assertEqual(dl_info.value.suggested_filename, "prismgate-diagnostics.json")

            # 4. 创建与吊销子 API Key
            page.fill("#opsKeyName", "PrismCanvas")
            page.fill("#opsKeyClient", "canvas-dev")
            page.get_by_role("button", name="创建子 Key").click()
            page.wait_for_function("() => document.getElementById('opsOutput').textContent.includes('pgk-demo-secret-once')")
            page.wait_for_function("() => document.getElementById('opsKeysList').textContent.includes('PrismCanvas')")

            page.locator("#opsKeysList").get_by_role("button", name="吊销").click()
            page.wait_for_function("() => document.getElementById('opsKeysList').textContent.includes('已吊销')")
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
