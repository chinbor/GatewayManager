# -*- coding: utf-8 -*-
"""新增能力单元测试：Colab 总 CU、等级规范化与预警、/v1 透传/真流式/故障回退/监控任务、日志管理器。"""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import account_probe, colab_client, log_manager, model_catalog, model_health, v1_gateway

SERVICES = [
    {"id": "aistudio2api", "name": "AIStudio2API", "port": 2048, "default_test_model": "gemini-3.5-flash-lite"},
    {"id": "gemini2api", "name": "Gemini2API", "port": 8007, "default_test_model": "gemini-3.5-flash-lite"},
]


class _FakeStreamResp:
    def __init__(self, status: int, chunks: list[bytes], content_type: str = "text/event-stream; charset=utf-8"):
        self.status = status
        self._chunks = list(chunks)
        self._ctype = content_type

    def getheader(self, name: str, default: str = "") -> str:
        if name.lower() == "content-type":
            return self._ctype
        return default

    def read(self, _n: int = -1) -> bytes:
        if _n == -1:
            data = b"".join(self._chunks)
            self._chunks.clear()
            return data
        return self._chunks.pop(0) if self._chunks else b""


class EnhancementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.enterContext(patch.multiple(v1_gateway, _TASKS={}, _TASK_DB_READY=False,
                                         _TASK_DB_PATH=str(Path(self.temp.name) / "tasks.db")))
        self.health_patch = patch.object(model_health, "PATH", str(Path(self.temp.name) / "health.json"))
        self.health_patch.start()
        with model_catalog._MODELS_CACHE_LOCK:
            model_catalog._MODELS_CACHE.clear()
        v1_gateway.invalidate_model_index()
        v1_gateway.reset_stats()

    def tearDown(self):
        self.health_patch.stop()
        self.temp.cleanup()

    # ---------- P0: Colab 总 CU 汇总 ----------

    def test_colab_sums_compute_units_across_all_accounts(self):
        c = colab_client.ColabClient(
            manager_dir=self.temp.name,
            workspace_dir=self.temp.name,
            proxy_url="http://127.0.0.1:7897",
            emails_getter=lambda: ["a@gmail.com", "b@gmail.com"],
        )
        c._per_account["a@gmail.com"] = {"compute_units": "0.00 CU", "active_sessions": 0}
        c._per_account["b@gmail.com"] = {"compute_units": "202.71 CU", "active_sessions": 0}
        with patch.object(c, "_find_cli", return_value="colab"), patch.object(c, "_has_account_auth", return_value=True):
            st = c.get_fast_state(email="a@gmail.com")
        self.assertEqual(st["total_compute_units"], 202.71)
        self.assertEqual(st["total_cu_text"], "202.71 CU")
        self.assertIn("202.71 CU", st["summary"])
        self.assertIn("b@gmail.com(202.71 CU)", st["detail"])

    # ---------- P0/P2: 等级规范化 + 预警 + 深度巡检 ----------

    def test_tier_label_normalizes_starter(self):
        self.assertEqual(account_probe._normalize_tier_label("starter"), "Starter")
        self.assertEqual(
            account_probe._format_tier_summary(["plus", "starter", "starter", "starter"]),
            "1Plus/3Starter",
        )

    def test_threshold_alerts_deduplicated(self):
        alerts: list[tuple[str, str]] = []
        svcs = [
            {"id": "flow2api", "name": "Flow2API"},
            {"id": "gemini2api", "name": "Gemini2API"},
        ]
        rt = {"flow2api": {"running": True}, "gemini2api": {"running": True}}
        acc_cache: dict = {}
        last_alert: dict = {}

        with patch.object(account_probe, "_get_google_tier_map", return_value={}), \
             patch.object(account_probe, "_probe_flow2api", return_value={"state": "ok", "summary": "ok", "detail": "", "credits": 120}), \
             patch.object(account_probe, "_probe_gemini2api", return_value={"state": "ok", "summary": "ok", "detail": "", "min_days": 3.5}):
            account_probe.refresh_accounts_once(
                svcs, self.temp.name, rt, acc_cache, last_alert, lambda _: "", lambda t, m: alerts.append((t, m)),
                low_credit_warn=200, cookie_expire_warn_days=7,
            )
            # 第二次相同状态不应重复弹窗
            account_probe.refresh_accounts_once(
                svcs, self.temp.name, rt, acc_cache, last_alert, lambda _: "", lambda t, m: alerts.append((t, m)),
                low_credit_warn=200, cookie_expire_warn_days=7,
            )

        self.assertEqual(len(alerts), 2)
        self.assertIn("剩余积分偏低", alerts[0][0])
        self.assertIn("Cookie 即将过期", alerts[1][0])

    # ---------- P1: /v1 真透传、真流式、故障回退与监控 ----------

    def test_v1_proxy_chat_passthrough_and_failover(self):
        calls: list[tuple[int, dict]] = []

        class _MockConn:
            def __init__(self, _host, port, timeout=None):
                self.port = port

            def request(self, _method, _path, body=None, headers=None):
                calls.append((self.port, json.loads(body.decode("utf-8"))))

            def getresponse(self):
                if self.port == 2048:
                    return _FakeStreamResp(429, [b'{"error":{"message":"rate limited"}}'], "application/json")
                resp_body = json.dumps({
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
                }).encode("utf-8")
                return _FakeStreamResp(200, [resp_body], "application/json")

            def close(self):
                return None

        with patch.object(
            v1_gateway,
            "resolve_model_candidates",
            return_value=[
                ("aistudio2api", "gemini-3.5-flash-lite", {"category": "text"}),
                ("gemini2api", "gemini-3.5-flash-lite", {"category": "text"}),
            ],
        ), patch("core.v1_gateway.http.client.HTTPConnection", _MockConn):
            res = v1_gateway.proxy_chat_completions(
                {
                    "model": "gemini-3.5-flash-lite",
                    "messages": [
                        {"role": "system", "content": "sys"},
                        {"role": "user", "content": "hi"},
                    ],
                    "temperature": 0.2,
                },
                SERVICES,
                lambda _id: "k",
            )

        self.assertEqual(res["status"], 200)
        self.assertEqual([c[0] for c in calls], [2048, 8007])
        # 确认 system 角色和 temperature 完整透传
        self.assertEqual(calls[1][1]["messages"][0]["role"], "system")
        self.assertEqual(calls[1][1]["temperature"], 0.2)
        self.assertEqual(res["body"]["usage"]["total_tokens"], 17)
        self.assertTrue(res["body"]["gateway"]["failover"])
        st = v1_gateway.get_stats()
        self.assertEqual(st["total"], 1)
        self.assertEqual(st["ok"], 1)
        self.assertTrue(st["recent"][0]["failover"])

    def test_v1_proxy_chat_true_sse_stream(self):
        sse_chunks = [
            b'data: {"choices":[{"delta":{"content":"hel"}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n',
            b'data: [DONE]\n\n',
        ]

        class _StreamConn:
            def __init__(self, _host, _port, timeout=None):
                pass

            def request(self, _method, _path, body=None, headers=None):
                pass

            def getresponse(self):
                return _FakeStreamResp(200, sse_chunks, "text/event-stream; charset=utf-8")

            def close(self):
                pass

        with patch.object(
            v1_gateway,
            "resolve_model_candidates",
            return_value=[("aistudio2api", "gemini-3.5-flash-lite", {"category": "text"})],
        ), patch("core.v1_gateway.http.client.HTTPConnection", _StreamConn):
            res = v1_gateway.proxy_chat_completions(
                {"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                SERVICES,
                lambda _id: "k",
            )
            self.assertEqual(res["status"], 200)
            out = list(res["stream_iter"]())

        self.assertEqual(out, sse_chunks)
        st = v1_gateway.get_stats()
        self.assertEqual(st["ok"], 1)
        self.assertTrue(st["recent"][0]["stream"])

    def test_v1_task_list_and_cancel(self):
        now = time.time()
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS["t-cancel-1"] = {
                "id": "t-cancel-1",
                "status": "queued",
                "kind": "image",
                "model": "muse-image",
                "service": "muse2api",
                "prompt": "a cat",
                "created_at": now,
                "updated_at": now,
            }
        try:
            tasks = v1_gateway.list_tasks()
            self.assertTrue(any(t["id"] == "t-cancel-1" for t in tasks))
            ok, _msg = v1_gateway.cancel_task("t-cancel-1")
            self.assertTrue(ok)
            self.assertEqual(v1_gateway._TASKS["t-cancel-1"]["status"], "cancelled")
        finally:
            with v1_gateway._TASK_LOCK:
                v1_gateway._TASKS.pop("t-cancel-1", None)

    # ---------- P2: 日志管理器 ----------

    def test_log_manager_ring_buffer(self):
        log_manager.append_event("测试事件 123", "INFO")
        res = log_manager.read_service_logs("manager", SERVICES, self.temp.name)
        self.assertTrue(res["ok"])
        self.assertIn("测试事件 123", res["text"])


if __name__ == "__main__":
    unittest.main()
