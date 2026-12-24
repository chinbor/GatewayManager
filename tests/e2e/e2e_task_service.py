"""真实 HTTP、线程池与 SQLite，模拟模型边界，无外部调用。"""
import json
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import app
from core import v1_gateway as g
from core.task_queue import TaskQueue


class TaskApiTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.multiple(g, _TASKS={}, _TASK_DB_READY=False, _DIRTY={},
                                        _TASK_DB_PATH=str(Path(tmp) / "tasks.db"),
                                        _QUEUE=TaskQueue(1), _DB_HEALTH={"ready": False, "errors": 0}))
        self.enterContext(patch.object(app, "_v1_auth_required", return_value=True))
        self.enterContext(patch.dict(app._SETTINGS, v1_api_key="mock-key"))
        self.enterContext(patch.object(g, "resolve_model_candidates", return_value=[("s", "m", {})]))
        self.enterContext(patch.object(g.model_health, "observe_outcome"))
        self.upstream = self.enterContext(patch.object(g, "_execute", return_value={"ok":True,"images":["dummy"]}))
        srv = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), app.ManagerRequestHandler))
        self.base = f"http://127.0.0.1:{srv.server_port}"
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(self.drain)

    def drain(self):
        g.control_queue("clear_pending")
        with g._WAKE:
            g._WAKE.notify_all()
            monitor = g._MONITOR
        if monitor:
            monitor.join(4)
            self.assertFalse(monitor.is_alive())

    def request(self, path, body=None, key=""):
        req = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(),
            headers={"Authorization":"Bearer mock-key","Content-Type":"application/json",
                     "X-Task-Priority":"1","X-Client-Id":"studio","Idempotency-Key":key})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_parallel_replay_conflict_restart(self):
        def post(prompt):
            return self.request("/v1/images/tasks", {"model":"m","prompt":prompt}, "shot1")
        with ThreadPoolExecutor(4) as pool:
            replies = list(pool.map(post, ["x"]*4))
        self.assertEqual({r[0] for r in replies}, {200})
        self.assertEqual(len({r[1]["id"] for r in replies}), 1)
        self.assertEqual(post("other")[0], 409)
        self.drain()
        g._TASK_DB_READY = False
        g._TASKS.clear()
        self.assertEqual(post("x")[1]["status"], "succeeded")
        self.assertEqual(self.upstream.call_count, 1)

    def test_pause_limit_cancel_resume(self):
        control = "/api/v1-gateway/queue"
        g._QUEUE.capacity = 2
        self.assertTrue(self.request(control, {"action":"pause"})[1]["queue"]["paused"])
        ids = []
        for path in ("/v1/audio/tasks", "/v1/videos"):
            ids.append(self.request(path, {"model":"m","prompt":"x"})[1]["id"])
        self.assertEqual(self.request("/v1/videos", {"model":"m","prompt":"x"})[0], 429)
        self.assertEqual(self.request(control, {"action":"cancel","ids":ids})[1]["results"],
                         dict.fromkeys(ids, True))
        self.upstream.assert_not_called()
        tid = self.request("/v1/images/tasks", {"model":"m","prompt":"x"})[1]["id"]
        self.request(control, {"action":"resume"})
        for _ in range(40):
            if self.request("/v1/images/tasks/"+tid)[1]["status"] == "succeeded":
                break
            time.sleep(.05)
        else:
            self.fail("队列恢复后未完成")
        self.assertEqual(self.upstream.call_count, 1)

    def test_stop_inflight_prevents_more_images(self):
        for mode in ("timeout", "cancel"):
            with self.subTest(mode=mode):
                entered, release = threading.Event(), threading.Event()
                def delayed(*args, **kwargs):
                    entered.set()
                    release.wait(3)
                    return {"ok":True, "images":["dummy"]}
                self.upstream.reset_mock()
                self.upstream.side_effect = delayed
                tid = self.request("/v1/images/tasks", {"model":"m","prompt":"x","n":3})[1]["id"]
                self.assertTrue(entered.wait(3))
                if mode == "cancel":
                    self.request("/v1/tasks/" + tid + "/cancel", {})
                else:
                    with g._TASK_LOCK:
                        g._TASKS[tid]["started_at"] -= g._TASK_TIMEOUT_SEC + 1
                release.set()
                self.drain()
                result = self.request("/v1/images/tasks/" + tid)[1]
                self.assertEqual(result["status"], "cancelled" if mode == "cancel" else "failed")
                self.assertEqual(self.upstream.call_count, 1)

    def test_storage_failure_rejects_then_recovers(self):
        with patch.object(g.v1_task_store, "persist_task", side_effect=OSError), self.assertLogs(level="ERROR"):
            self.assertEqual(self.request("/v1/videos", {"model":"m","prompt":"x"})[0], 503)
        self.upstream.assert_not_called()
        self.assertFalse(self.request("/api/v1-gateway/tasks")[1]["queue"]["database"]["ready"])
        self.assertEqual(self.request("/v1/videos", {"model":"m","prompt":"x"})[0], 200)
        self.drain()
        self.assertTrue(self.request("/api/v1-gateway/tasks")[1]["queue"]["database"]["ready"])
