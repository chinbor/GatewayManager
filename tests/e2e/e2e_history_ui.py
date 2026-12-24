# -*- coding: utf-8 -*-
"""第三批「查历史」Playwright + Edge 隔离端到端测试。

使用临时 SQLite 数据库与隔离 Mock HTTP 服务，在不修改磁盘 ui/index.html 与不触碰真实运行数据的前提下：
- 加载实际控制台 HTML 与历史模块；
- 校验：独立 Tab 不影响原任务面板、按时间分页、按完整 ID 查询、摘要与详情分离、
  失败跳对应网关日志（含 Colab 回退管家）、不可完整恢复参数阻断重试、
  预览参数二次确认并复用 /v1 提交+Bearer 鉴权、模拟重启后历史可查、
  深浅主题与 1100x660 紧凑布局及 Esc 分层关闭。
"""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from core import task_history, v1_gateway, v1_task_store

BASE_DIR = Path(__file__).resolve().parents[2]
UI_DIR = BASE_DIR / "ui"
FAKE_V1_KEY = "test-fake-history-token-202612"


class _MockHistoryState:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.lock = threading.Lock()
        self.port = 0
        self.v1_submissions: list[dict] = []
        self.detail_requests: list[str] = []
        self.list_requests: list[str] = []
        self.log_requests: list[str] = []
        self.tasks_mem: dict[str, dict] = {}
        self.tasks_lock = threading.Lock()
        self.seed_data()

    def seed_data(self):
        with self.tasks_lock:
            self.tasks_mem.clear()
        v1_task_store.init_task_db(self.db_path, self.tasks_mem)
        base_ts = 1766500000.0
        # 构造 24 条假历史，覆盖：
        # - 最新第 23 条：flow2api 失败，完整可重试快照
        # - 第 22 条：colab 失败，内联参考图导致不可完整恢复（应阻止重试 + 日志回退管家）
        # - 第 21 条：已取消任务，展示“取消不等同于上游退款”
        # - 第 20 条：旧版无快照任务（应阻止重试）
        # - 其余 0~19 条：常规成功/失败历史用于验证 3 页分页与最老 ID 精确查找
        for idx in range(24):
            tid = f"hist-e2e-{idx:03d}-abcdef012345"
            ts = base_ts + idx * 60.0
            if idx == 23:
                snap = task_history.build_request_snapshot(
                    "video",
                    {"model": "auto/video-best", "prompt": "海浪拍打礁石慢镜头，电影质感", "aspect_ratio": "16:9", "duration": "5"},
                    {"prompt": "海浪拍打礁石慢镜头，电影质感", "aspect_ratio": "16:9", "duration": "5", "images": [], "n": 1, "keep_url": False},
                    requested_model="auto/video-best",
                    resolved_model="veo-demo",
                    resolved_service="flow2api",
                )
                rec = {
                    "id": tid,
                    "kind": "video",
                    "status": "failed",
                    "model": "veo-demo",
                    "requested_model": "auto/video-best",
                    "service": "flow2api",
                    "prompt": "海浪拍打礁石慢镜头，电影质感",
                    "created_at": ts,
                    "updated_at": ts + 4.2,
                    "error": "上游 Flow2API 返回 HTTP 429 额度不足",
                    "attempts": [{"service": "flow2api", "model": "veo-demo", "ok": False, "error": "HTTP 429 额度不足"}],
                    "media": {},
                    "request_snapshot": snap,
                }
            elif idx == 22:
                inline_img = "data:image/png;base64," + ("B" * 4096)
                snap = task_history.build_request_snapshot(
                    "image",
                    {"model": "colab/rmbg", "prompt": "透明背景抠图", "images": [inline_img]},
                    {"prompt": "透明背景抠图", "images": [inline_img], "n": 1, "keep_url": False},
                    requested_model="colab/rmbg",
                    resolved_model="colab/rmbg",
                    resolved_service="colab",
                )
                rec = {
                    "id": tid,
                    "kind": "image",
                    "status": "failed",
                    "model": "colab/rmbg",
                    "requested_model": "colab/rmbg",
                    "service": "colab",
                    "prompt": "透明背景抠图",
                    "created_at": ts,
                    "updated_at": ts + 12.0,
                    "error": "Colab 会话分配超时 (503)",
                    "attempts": [{"service": "colab", "model": "colab/rmbg", "ok": False, "error": "503"}],
                    "media": {},
                    "request_snapshot": snap,
                }
            elif idx == 21:
                snap = task_history.build_request_snapshot(
                    "audio",
                    {"model": "auto/music-best", "prompt": "轻快吉他配乐"},
                    {"prompt": "轻快吉他配乐", "images": [], "n": 1, "keep_url": False},
                    requested_model="auto/music-best",
                    resolved_model="lyria-demo",
                    resolved_service="flowmusic2api",
                )
                rec = {
                    "id": tid,
                    "kind": "audio",
                    "status": "cancelled",
                    "model": "lyria-demo",
                    "requested_model": "auto/music-best",
                    "service": "flowmusic2api",
                    "prompt": "轻快吉他配乐",
                    "created_at": ts,
                    "updated_at": ts + 1.5,
                    "error": "用户已取消",
                    "media": {},
                    "request_snapshot": snap,
                }
            elif idx == 20:
                rec = {
                    "id": tid,
                    "kind": "image",
                    "status": "succeeded",
                    "model": "imagen-legacy",
                    "requested_model": "",
                    "service": "aistudio2api",
                    "prompt": "历史旧版无快照任务",
                    "created_at": ts,
                    "updated_at": ts + 2.0,
                    "media": {"images": ["https://cdn.example.com/legacy.png"]},
                }
            else:
                snap = task_history.build_request_snapshot(
                    "image",
                    {"model": "imagen-demo", "prompt": f"历史测试提示词 #{idx}"},
                    {"prompt": f"历史测试提示词 #{idx}", "images": [], "n": 1, "keep_url": False},
                    requested_model="imagen-demo",
                    resolved_model="imagen-demo",
                    resolved_service="aistudio2api",
                )
                rec = {
                    "id": tid,
                    "kind": "image",
                    "status": "succeeded",
                    "model": "imagen-demo",
                    "requested_model": "imagen-demo",
                    "service": "aistudio2api",
                    "prompt": f"历史测试提示词 #{idx}",
                    "created_at": ts,
                    "updated_at": ts + 1.2,
                    "media": {"images": [f"https://cdn.example.com/img-{idx}.png"]},
                    "request_snapshot": snap,
                }
            v1_task_store.persist_task(self.db_path, rec)
            with self.tasks_lock:
                self.tasks_mem[tid] = rec

    def simulate_restart(self):
        """清空内存任务缓存并执行启动回载，模拟管家重启。"""
        with self.tasks_lock:
            self.tasks_mem.clear()
            v1_task_store.init_task_db(self.db_path, self.tasks_mem, limit=5)


def _build_handler(state: _MockHistoryState):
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
                html = (UI_DIR / "index.html").read_text(encoding="utf-8")
                self._send_bytes(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return

            if path in ("/style.css", "/app.js", "/history.css", "/history.js", "/access.css", "/access.js", "/model_details.css", "/model_details.js"):
                fpath = UI_DIR / path.lstrip("/")
                ctype = "text/css; charset=utf-8" if path.endswith(".css") else "application/javascript; charset=utf-8"
                self._send_bytes(200, fpath.read_bytes(), ctype)
                return

            if path == "/logo.png":
                logo = BASE_DIR / "assets" / "logo.png"
                self._send_bytes(200, logo.read_bytes() if logo.exists() else b"", "image/png")
                return

            if path == "/api/status":
                self._send_json(
                    200,
                    {
                        "seq": 1,
                        "timestamp": "13:00:00",
                        "running_count": 1,
                        "total_count": 1,
                        "model_total": 10,
                        "services": [],
                        "colab": {"installed": False, "authenticated": False, "active_sessions": 0},
                    },
                )
                return

            if path == "/api/preflight":
                self._send_json(200, {"ok": True, "summary": {"pass": 1, "warn": 0, "error": 0}, "checks": []})
                return

            if path == "/api/logs":
                qs = parsed.query
                with state.lock:
                    state.log_requests.append(qs)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "text": f"=== mock log ({qs}) ===\n[13:00:01] [ERROR] veo-demo HTTP 429 额度不足\n[13:00:02] [V1] colab/rmbg ERR(503)",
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
                            "api_key": FAKE_V1_KEY,
                            "auth_required": True,
                            "max_concurrent": 4,
                            "model_total": 10,
                            "endpoints": [],
                        },
                    },
                )
                return

            if path == "/v1/models":
                self._send_json(200, {"object": "list", "data": []})
                return

            if path == "/api/v1-gateway/stats":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "stats": {"total": 1, "success_rate": 100.0, "avg_latency_ms": 120, "active_tasks": 0, "recent": []},
                    },
                )
                return

            if path == "/api/v1-gateway/tasks":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "tasks": [
                            {
                                "id": "orig-monitor-task-001",
                                "kind": "image",
                                "status": "succeeded",
                                "service": "aistudio2api",
                                "model": "imagen-demo",
                                "prompt_preview": "原任务面板样本",
                            }
                        ],
                    },
                )
                return

            if path == "/api/v1-gateway/history" or path.startswith("/api/v1-gateway/history/"):
                with state.lock:
                    if path == "/api/v1-gateway/history":
                        state.list_requests.append(parsed.query)
                    else:
                        state.detail_requests.append(path)
                handled = task_history.handle_history_get(
                    path,
                    parsed.query,
                    state.db_path,
                    state.tasks_mem,
                    state.tasks_lock,
                )
                if handled is not None:
                    self._send_json(handled[0], handled[1])
                    return

            self._send_json(404, {"ok": False, "message": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")

            if parsed.path in ("/v1/images/tasks", "/v1/videos", "/v1/audio/tasks"):
                auth = self.headers.get("Authorization") or ""
                if auth != f"Bearer {FAKE_V1_KEY}":
                    self._send_json(401, {"error": {"message": "unauthorized"}})
                    return
                kind = "image" if "images" in parsed.path else ("video" if "videos" in parsed.path else "audio")
                new_id = f"retried-{kind}-{int(time.time() * 1000)}"
                now = time.time()
                snap = task_history.build_request_snapshot(
                    kind,
                    payload,
                    {
                        "prompt": str(payload.get("prompt") or ""),
                        "aspect_ratio": str(payload.get("aspect_ratio") or ""),
                        "duration": str(payload.get("duration") or ""),
                        "images": list(payload.get("images") or []),
                        "n": int(payload.get("n") or 1),
                        "keep_url": False,
                    },
                    requested_model=str(payload.get("model") or ""),
                    resolved_model="veo-demo",
                    resolved_service="flow2api",
                )
                rec = {
                    "id": new_id,
                    "kind": kind,
                    "status": "queued",
                    "model": "veo-demo",
                    "requested_model": str(payload.get("model") or ""),
                    "service": "flow2api",
                    "prompt": str(payload.get("prompt") or "")[:200],
                    "created_at": now,
                    "updated_at": now,
                    "media": {},
                    "request_snapshot": snap,
                }
                v1_task_store.persist_task(state.db_path, rec)
                with state.tasks_lock:
                    state.tasks_mem[new_id] = rec
                with state.lock:
                    state.v1_submissions.append({"path": parsed.path, "payload": payload, "id": new_id})
                self._send_json(200, {"id": new_id, "status": "queued", "model": "veo-demo", "service": "flow2api"})
                return

            self._send_json(200, {"ok": True})

    return Handler


class HistoryUiPlaywrightE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.db_path = str(Path(cls.temp.name) / "e2e-history.db")
        cls.state = _MockHistoryState(cls.db_path)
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
            cls.temp.cleanup()

    def _new_page(self):
        ctx = self.browser.new_context(viewport={"width": 1100, "height": 660})
        page = ctx.new_page()
        page.add_init_script(
            """
            window.__copiedTexts = [];
            Object.defineProperty(navigator, 'clipboard', {
              configurable: true,
              value: { writeText: async (text) => { window.__copiedTexts.push(String(text)); } }
            });
            """
        )
        page.goto(f"http://127.0.0.1:{self.port}/", wait_until="domcontentloaded")
        return ctx, page

    def test_01_full_history_flow_pagination_lookup_detail_log_retry_and_restart(self):
        ctx, page = self._new_page()
        try:
            # 打开聚合网关：先验证原监控任务面板完全不受影响
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.click(".v1-tab[data-tab='monitor']")
            page.wait_for_selector("#v1TaskList .v1-mon-row")
            self.assertIn("原任务面板样本", page.locator("#v1TaskList").inner_text())

            # 切换到「任务历史」独立 Tab
            page.click("#v1TabHistory")
            page.wait_for_selector("#v1PanelHistory.active")
            page.wait_for_selector("#pgHistList .pg-hist-row")

            # 切换每页 10 条并翻页（24 条 -> 第 1 页 10 条，第 2 页 10 条，第 3 页 4 条）
            page.select_option("#pgHistLimit", "10")
            page.wait_for_function("() => document.querySelectorAll('#pgHistList .pg-hist-row').length === 10")
            self.assertIn("共 24 条 · 第 1 页", page.locator("#pgHistPagerInfo").inner_text())
            self.assertTrue(page.locator("#pgHistPrevBtn").is_disabled())
            self.assertFalse(page.locator("#pgHistNextBtn").is_disabled())

            page.click("#pgHistNextBtn")
            page.wait_for_function("() => document.getElementById('pgHistPagerInfo').textContent.includes('第 2 页')")
            self.assertEqual(page.locator("#pgHistList .pg-hist-row").count(), 10)

            page.click("#pgHistNextBtn")
            page.wait_for_function("() => document.getElementById('pgHistPagerInfo').textContent.includes('第 3 页')")
            self.assertEqual(page.locator("#pgHistList .pg-hist-row").count(), 4)
            self.assertTrue(page.locator("#pgHistNextBtn").is_disabled())

            # 返回上一页
            page.click("#pgHistPrevBtn")
            page.wait_for_function("() => document.getElementById('pgHistPagerInfo').textContent.includes('第 2 页')")

            # 按完整 ID 精确查找最老一条（第 000 条）
            page.fill("#pgHistIdInput", "hist-e2e-000-abcdef012345")
            page.click("#pgHistBtnLookup")
            page.wait_for_selector("#pgHistList .pg-hist-row[data-task-id='hist-e2e-000-abcdef012345']")
            self.assertIn("历史测试提示词 #0", page.locator("#pgHistList").inner_text())

            # 查找不存在 ID 明确提示
            page.fill("#pgHistIdInput", "not-found-id-xyz")
            page.click("#pgHistBtnLookup")
            page.wait_for_function("() => document.getElementById('pgHistList').textContent.includes('未找到任务 ID')")

            # 清空回到第一页
            page.click("#pgHistBtnClearId")
            page.wait_for_function("() => document.querySelectorAll('#pgHistList .pg-hist-row').length === 10")

            # 验证已取消任务展示“取消不等同于上游退款”
            self.assertIn("不等同于上游退款", page.locator("#pgHistList").inner_text())

            # 1) 打开含内联参考图的失败任务详情（#22）：应阻止直接重试，按钮禁用
            row_blocked = page.locator("#pgHistList .pg-hist-row[data-task-id='hist-e2e-022-abcdef012345']")
            row_blocked.locator(".pg-hist-detail-btn").click()
            page.wait_for_selector("#pgHistDetailView:not([hidden])")
            page.click("#pgHistDetailRetryBtn")
            page.wait_for_selector("#pgHistRetryOverlay.show")
            self.assertTrue(page.locator("#pgHistRetryBlocked").is_visible())
            self.assertIn("内联媒体", page.locator("#pgHistRetryBlocked").inner_text())
            self.assertTrue(page.locator("#pgHistRetryConfirmBtn").is_disabled())
            # Esc 应只关闭最上层重试弹层，不关闭外层聚合弹窗
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.getElementById('pgHistRetryOverlay').classList.contains('show')")
            self.assertTrue(page.locator("#v1Overlay.show").is_visible())

            # 对 colab 失败任务点击查看日志 -> 自动回退到「管家」日志 Tab 并展开底部日志抽屉
            page.click("#pgHistDetailErrLogBtn")
            page.wait_for_function("() => !document.getElementById('v1Overlay').classList.contains('show')")
            page.wait_for_function("() => !document.getElementById('logDrawer').classList.contains('collapsed')")
            self.assertTrue(page.locator("#logTabs .log-tab[data-sid='manager']").evaluate("el => el.classList.contains('active')"))

            # 重新打开聚合网关 -> 切到历史 -> 对 flow2api 失败任务 (#23) 验证“看日志”直达 Flow Tab
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.click("#v1TabHistory")
            page.wait_for_selector("#pgHistList .pg-hist-row[data-task-id='hist-e2e-023-abcdef012345']")
            page.locator("#pgHistList .pg-hist-row[data-task-id='hist-e2e-023-abcdef012345'] .pg-hist-jump-log-btn").click()
            page.wait_for_function("() => !document.getElementById('logDrawer').classList.contains('collapsed')")
            self.assertTrue(page.locator("#logTabs .log-tab[data-sid='flow2api']").evaluate("el => el.classList.contains('active')"))
            self.assertEqual(page.locator("#logFilterInput").input_value(), "veo-demo")

            # 重新打开历史 -> 打开可完整恢复任务 (#23) 详情 -> 预览参数并确认重试（走 /v1/videos + Bearer Key）
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.click("#v1TabHistory")
            page.wait_for_selector("#pgHistList .pg-hist-row[data-task-id='hist-e2e-023-abcdef012345']")
            page.locator("#pgHistList .pg-hist-row[data-task-id='hist-e2e-023-abcdef012345'] .pg-hist-detail-btn").click()
            page.wait_for_selector("#pgHistDetailView:not([hidden])")
            page.click("#pgHistDetailRetryBtn")
            page.wait_for_selector("#pgHistRetryOverlay.show")

            # 预览中必须含额度警告、目标接口与参数，且绝不能暴露 API Key
            retry_text = page.locator("#pgHistRetryBody").inner_text()
            self.assertIn("消耗", retry_text)
            self.assertIn("/v1/videos", retry_text)
            self.assertIn("auto/video-best", retry_text)
            self.assertNotIn(FAKE_V1_KEY, retry_text)
            self.assertFalse(page.locator("#pgHistRetryConfirmBtn").is_disabled())

            # 点击确认提交重试
            page.click("#pgHistRetryConfirmBtn")
            page.wait_for_selector("#pgHistRetrySuccess:not([hidden])")
            self.assertEqual(len(self.state.v1_submissions), 1)
            sub = self.state.v1_submissions[0]
            self.assertEqual(sub["path"], "/v1/videos")
            self.assertEqual(sub["payload"]["model"], "auto/video-best")
            self.assertEqual(sub["payload"]["aspect_ratio"], "16:9")
            new_tid = sub["id"]

            # 模拟重启：清空后端内存缓存，仅回载最近 5 条；原 queued 新任务应自动标为重启中断失败且可查，最老第 000 条仍可查
            self.state.simulate_restart()
            page.fill("#pgHistIdInput", new_tid)
            page.click("#pgHistBtnLookup")
            page.wait_for_function("() => document.querySelectorAll('#pgHistList .pg-hist-row').length === 1")
            restarted_text = page.locator("#pgHistList").inner_text()
            self.assertIn("失败", restarted_text)
            self.assertIn("网关管理器已重启，任务中断", restarted_text)

            page.fill("#pgHistIdInput", "hist-e2e-000-abcdef012345")
            page.click("#pgHistBtnLookup")
            page.wait_for_selector("#pgHistList .pg-hist-row[data-task-id='hist-e2e-000-abcdef012345']")
            self.assertIn("历史测试提示词 #0", page.locator("#pgHistList").inner_text())
        finally:
            ctx.close()

    def test_02_themes_and_1100x660_no_overflow(self):
        ctx, page = self._new_page()
        try:
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.click("#v1TabHistory")
            page.wait_for_selector("#pgHistList .pg-hist-row")

            row_bgs = {}
            for theme in ("dark", "light"):
                page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
                if theme == "light" and "dark" in row_bgs:
                    page.wait_for_function(
                        "(prev) => getComputedStyle(document.querySelector('#pgHistList .pg-hist-row')).backgroundColor !== prev",
                        arg=row_bgs["dark"],
                        timeout=3000,
                    )
                metrics = page.evaluate(
                    """() => {
                      const body = document.querySelector('#v1Overlay .modal-body');
                      const row = document.querySelector('#pgHistList .pg-hist-row');
                      return {
                        noHorizontalOverflow: body.scrollWidth <= body.clientWidth + 2,
                        rowBg: getComputedStyle(row).backgroundColor,
                      };
                    }"""
                )
                self.assertTrue(metrics["noHorizontalOverflow"], f"{theme} 历史面板在 1100x660 下存在横向溢出")
                row_bgs[theme] = metrics["rowBg"]
            self.assertNotEqual(row_bgs["dark"], row_bgs["light"])
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
