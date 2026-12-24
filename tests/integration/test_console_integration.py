"""控制台真实 HTTP 路由与静态资源契约，不访问上游。"""
import json
import re
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import app
from core import v1_gateway, v1_task_store


class ConsoleIntegrationTests(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.ManagerRequestHandler)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, path):
        with self.opener.open(self.base + path, timeout=4) as response:
            return response.headers.get_content_type(), response.read()

    def test_dashboard_status_distinguishes_aliases_and_manual_stops(self):
        sid = app.SERVICES[0]["id"]
        rows = [{"category": "text"}, {"category": "image"}, {"is_alias": True}]
        with (
            patch.object(app, "_MODEL_SUMMARY_CACHE", {}),
            patch.object(app, "_RUNTIME_CACHE", {}),
            patch.object(app, "_USER_STOPPED", {sid}),
            patch.object(app, "_is_autostart_enabled", return_value=False),
            patch.object(app.v1_gateway, "aggregate_models", return_value={"data": rows}),
        ):
            app._refresh_model_summary_once(force=True)
            data = json.loads(self.get("/api/status")[1])
        self.assertEqual(data["model_total"], 2)
        self.assertEqual(data["model_alias_count"], 1)
        self.assertEqual(data["models_by_category"], {"text": 1, "image": 1})
        self.assertEqual([s["id"] for s in data["services"] if s["user_stopped"]], [sid])

    def test_history_http_after_restart(self):
        with tempfile.TemporaryDirectory() as temp, (
            patch.object(v1_gateway, "_TASK_DB_PATH", str(Path(temp) / "history.db"))
        ), patch.object(v1_gateway, "_TASKS", {}), patch.object(v1_gateway, "_TASK_DB_READY", False):
            v1_gateway._init_task_db()
            v1_task_store.persist_task(v1_gateway._TASK_DB_PATH, {
                "id": "test-queued", "kind": "image", "status": "queued", "model": "demo",
                "service": "flow2api", "prompt": "test", "created_at": 1, "updated_at": 1,
            })
            v1_gateway._TASK_DB_READY = False
            base = "/api/v1-gateway/history"
            rows = json.loads(self.get(base + "?id=test-queued")[1])["tasks"]
            self.assertEqual(rows[0]["status"], "failed")
            self.assertNotIn("retry_preview", rows[0])
            detail = json.loads(self.get(base + "/test-queued")[1])["task"]
            self.assertIn("重启", detail["error"])
            self.assertFalse(detail["retry_preview"]["can_retry"])

    def test_history_initialization_is_serialized(self):
        first = threading.Event()
        release = threading.Event()

        def recover(*_):
            first.set()
            release.wait(2)

        with patch.object(v1_gateway, "_TASK_DB_READY", False), patch.object(
            v1_task_store, "init_task_db", side_effect=recover
        ) as init:
            workers = [threading.Thread(target=v1_gateway._init_task_db) for _ in range(2)]
            workers[0].start()
            self.assertTrue(first.wait(2))
            workers[1].start()
            release.set()
            for worker in workers:
                worker.join(3)
                self.assertFalse(worker.is_alive())
            init.assert_called_once()

    def test_account_retry_never_falls_back_to_sync_all(self):
        def submit(payload):
            req = urllib.request.Request(
                self.base + "/api/account-sync/sync", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
            )
            with self.opener.open(req, timeout=5) as response:
                return json.load(response)["ok"]

        with patch.object(app, "_ACCOUNT_SYNC") as sync, patch.object(app, "get_fast_status", return_value={}):
            sync.list_state.return_value = {}
            sync.retry_failed_targets.return_value = (True, "ok")
            sync.sync_account.return_value = (True, "ok")
            data = {"email": "mock@example.invalid", "targets": ["flow2api"]}
            self.assertFalse(submit(data))
            self.assertTrue(submit(dict(data, only_failed=True)))
            sync.retry_failed_targets.assert_called_once_with(data["email"], targets=data["targets"])
            sync.sync_account.assert_not_called()
            self.assertTrue(submit({"email": data["email"]}))
            sync.sync_account.assert_called_once_with(data["email"], is_auto_heal=False)

    def test_dashboard_loads_versioned_scripts_and_styles(self):
        html = self.get("/")[1].decode()
        paths = re.findall(r'(?:src|href)="(/[^"]+\.(?:js|css)\?v=[^"]+)"', html)
        assets = [path.split("?")[0] for path in paths]
        self.assertIn("/app.js", assets)
        self.assertIn("/style.css", assets)
        for module in ("history", "access", "model_details"):
            self.assertIn(f"/{module}.css", assets)
            self.assertLess(assets.index("/app.js"), assets.index(f"/{module}.js"))
        self.assertEqual(len(set(assets)), len(assets))
        for path, asset in zip(paths, assets):
            with self.subTest(asset=asset):
                mime, content = self.get(path)
                self.assertEqual(mime, "application/javascript" if asset.endswith(".js") else "text/css")
                self.assertEqual(content, (Path(app.UI_DIR) / asset[1:]).read_bytes())
