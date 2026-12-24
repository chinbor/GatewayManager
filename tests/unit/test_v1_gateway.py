# -*- coding: utf-8 -*-
"""core/v1_gateway 单元测试：模型聚合、路由解析、chat/images 端点、异步任务。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import model_catalog, model_health, v1_gateway

SERVICES = [
    {"id": "aistudio2api", "port": 2048, "default_test_model": "gemini-3.5-flash-lite"},
    {"id": "muse2api", "port": 18610, "default_test_model": "muse-image"},
]


class FakeResp:
    def __init__(self, status: int, body: dict):
        self.status = status
        self.reason = "OK"
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw


class FakeConn:
    """模拟上游 GET /v1/models。"""

    body_by_port: dict[int, dict] = {}

    def __init__(self, host, port, timeout=None):
        self.port = port

    def request(self, method, path, headers=None):
        return None

    def getresponse(self):
        return FakeResp(200, FakeConn.body_by_port.get(self.port, {"data": []}))

    def close(self):
        return None


class V1GatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.enterContext(patch.multiple(v1_gateway, _TASKS={}, _TASK_DB_READY=False,
                                         _TASK_DB_PATH=str(Path(self.temp.name) / "tasks.db")))
        self.health_patch = patch.object(model_health, "PATH", str(Path(self.temp.name) / "health.json"))
        self.health_patch.start()
        with model_catalog._MODELS_CACHE_LOCK:
            model_catalog._MODELS_CACHE.clear()
        # 聚合层新增了模型索引缓存，跨用例需一并清空，否则会读到上个用例的网关映射。
        v1_gateway.invalidate_model_index()
        FakeConn.body_by_port = {
            2048: {"data": [{"id": "gemini-3.5-flash-lite"}, {"id": "gemini-3.5-pro-image"}]},
            18610: {"data": [{"id": "muse-image"}, {"id": "muse-video"}, {"id": "gemini-3.5-flash-lite"}]},
        }

    def tearDown(self):
        self.health_patch.stop()
        self.temp.cleanup()

    # ---------- 模型聚合与解析 ----------

    def test_aggregate_models_dedupes_and_publishes_alias(self):
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            res = v1_gateway.aggregate_models(SERVICES, lambda _id: "k")
        ids = [m["id"] for m in res["data"]]
        # 裸重名 id 只保留首个（aistudio2api），muse2api 的重名发布为别名
        self.assertEqual(ids.count("gemini-3.5-flash-lite"), 1)
        self.assertIn("muse2api/gemini-3.5-flash-lite", ids)
        self.assertIn("muse-image", ids)
        by_id = {m["id"]: m for m in res["data"]}
        self.assertEqual(by_id["muse-image"]["category"], "image")
        self.assertEqual(by_id["muse-image"]["owned_by"], "muse2api")

    def test_resolve_model_by_bare_id_and_alias(self):
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            sid, mid, meta = v1_gateway.resolve_model("muse-image", SERVICES, lambda _id: "k")
            self.assertEqual((sid, mid), ("muse2api", "muse-image"))
            self.assertEqual(meta["category"], "image")
            sid, mid, meta = v1_gateway.resolve_model("muse2api/gemini-3.5-flash-lite", SERVICES, lambda _id: "k")
            self.assertEqual((sid, mid), ("muse2api", "gemini-3.5-flash-lite"))

    def test_resolve_model_unknown_raises_404(self):
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            with self.assertRaises(v1_gateway.V1Error) as cm:
                v1_gateway.resolve_model("no-such-model", SERVICES, lambda _id: "k")
        self.assertEqual(cm.exception.status, 404)

    def test_resolve_model_empty_raises_400(self):
        with self.assertRaises(v1_gateway.V1Error) as cm:
            v1_gateway.resolve_model("", SERVICES, lambda _id: "k")
        self.assertEqual(cm.exception.status, 400)

    def test_aggregate_models_includes_capability_profile_and_auto_aliases(self):
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            res = v1_gateway.aggregate_models(SERVICES, lambda _id: "k")
        by_id = {m["id"]: m for m in res["data"]}
        self.assertIn("auto/chat-fast", by_id)
        self.assertTrue(by_id["auto/chat-fast"]["is_alias"])
        self.assertEqual(by_id["auto/chat-fast"]["category"], "text")
        m_img = by_id["muse-image"]
        self.assertEqual(m_img["sub_category"], "gen_edit")
        self.assertIn(m_img["tier"], ("S", "A", "B", "Legacy"))
        self.assertTrue(m_img["use_case"])
        self.assertIsInstance(m_img["tags"], list)

    def test_resolve_auto_alias_respects_priority_and_offline_failover(self):
        FakeConn.body_by_port = {
            2048: {"data": [{"id": "gemini-3.8-flash"}, {"id": "gemini-3.5-flash-lite"}]},
            18610: {"data": [{"id": "muse-spark"}]},
        }
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            cands = v1_gateway.resolve_model_candidates(
                "auto/chat-fast",
                SERVICES,
                lambda _id: "k",
                runtime_cache={"aistudio2api": {"running": True}, "muse2api": {"running": True}},
            )
            self.assertEqual((cands[0][0], cands[0][1]), ("aistudio2api", "gemini-3.8-flash"))

            # 当 aistudio2api 离线时，自动故障转移到 muse2api/muse-spark
            cands_offline = v1_gateway.resolve_model_candidates(
                "auto/chat-fast",
                SERVICES,
                lambda _id: "k",
                runtime_cache={"aistudio2api": {"running": False}, "muse2api": {"running": True}},
            )
            self.assertEqual((cands_offline[0][0], cands_offline[0][1]), ("muse2api", "muse-spark"))

    def test_normalize_media_params_size_frames_and_validation(self):
        meta_img = model_catalog.classify_model_meta("muse2api", "muse-image-2.0")
        p = v1_gateway.normalize_media_params(
            {
                "prompt": "a cat",
                "size": "1920x1080",
                "first_frame": "data:image/png;base64,AA",
                "last_frame": "data:image/png;base64,BB",
                "n": 2,
                "resolution": "1080p",
                "quality": "hd",
            },
            meta_img,
            "image",
        )
        self.assertEqual(p["aspect_ratio"], "16:9")
        self.assertEqual(p["images"], ["data:image/png;base64,AA", "data:image/png;base64,BB"])
        self.assertEqual(p["n"], 2)
        self.assertEqual(p["resolution"], "1080p")

        meta_ext = model_catalog.classify_model_meta("flow2api", "omni-1.2-flash-extend")
        with self.assertRaises(v1_gateway.V1Error) as cm:
            v1_gateway.normalize_media_params({"prompt": "continue"}, meta_ext, "video")
        self.assertEqual(cm.exception.status, 400)

    def test_auto_excluded_live_and_gif_models(self):
        FakeConn.body_by_port = {
            2048: {"data": [{"id": "gemini-4-neon"}, {"id": "gemini-live-1"}, {"id": "gemini-live-duplex-1"}]},
            18610: {"data": [{"id": "muse-image-2.0"}, {"id": "gemini-gif"}]},
        }
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            res = v1_gateway.aggregate_models(SERVICES, lambda _id: "k")
        ids = {m["id"] for m in res["data"]}
        self.assertIn("gemini-4-neon", ids)
        self.assertNotIn("gemini-live-1", ids)
        self.assertNotIn("gemini-live-duplex-1", ids)
        self.assertNotIn("gemini-gif", ids)

    def test_create_task_failover_across_candidates(self):
        FakeConn.body_by_port = {
            2048: {"data": [{"id": "gemini-nano-banana-3"}]},
            18610: {"data": [{"id": "muse-image-2.0"}]},
        }
        calls = []

        def fake_exec(service_id, model, *a, **kw):
            calls.append((service_id, model))
            if service_id == "aistudio2api":
                return {"ok": False, "status": 503, "error": "upstream overloaded"}
            return {"ok": True, "images": ["data:image/png;base64,AAAA"], "videos": [], "audios": [], "text": ""}

        with (
            patch("core.model_catalog.http.client.HTTPConnection", FakeConn),
            patch.object(v1_gateway, "_execute", side_effect=fake_exec),
            patch.object(v1_gateway, "_persist_task"),
        ):
            created = v1_gateway.create_task("image", {"model": "auto/image-best", "prompt": "a dog"}, SERVICES, lambda _id: "k")
            self.assertEqual(created["status"], 200)
            tid = created["body"]["id"]
            for _ in range(40):
                st = v1_gateway.get_task(tid, "image")
                if st["status"] in ("succeeded", "failed"):
                    break
                import time as _t
                _t.sleep(0.05)
            self.assertEqual(st["status"], "succeeded")
            self.assertTrue(st.get("failover"))
            self.assertEqual(calls, [("aistudio2api", "gemini-nano-banana-3"), ("muse2api", "muse-image-2.0")])

    def test_audio_speech_returns_audio_bytes(self):
        FakeConn.body_by_port = {
            2048: {"data": [{"id": "gemini-3.8-flash-tts"}]},
            18610: {"data": []},
        }
        with (
            patch("core.model_catalog.http.client.HTTPConnection", FakeConn),
            patch.object(v1_gateway, "_execute", return_value={"ok": True, "audios": ["data:audio/mpeg;base64,SUQzAw=="]}),
        ):
            res = v1_gateway.audio_speech({"model": "auto/tts-best", "input": "hello"}, SERVICES, lambda _id: "k")
            self.assertEqual(res["status"], 200)
            self.assertTrue(res["raw_bytes"].startswith(b"ID3"))

    # ---------- messages 摊平 ----------

    def test_flatten_messages_text_and_images(self):
        messages = [
            {"role": "system", "content": "you are helpful"},
            {"role": "user", "content": [
                {"type": "text", "text": "画一只猫"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
            ]},
        ]
        prompt, images = v1_gateway.flatten_messages(messages)
        self.assertIn("you are helpful", prompt)
        self.assertIn("画一只猫", prompt)
        self.assertEqual(images, ["data:image/png;base64,AAA"])

    # ---------- chat_completions ----------

    def test_chat_completions_non_stream_routes_media(self):
        fake_result = {"ok": True, "text": "done", "images": ["http://x/img.png"], "videos": [], "audios": []}
        with patch.object(v1_gateway.model_tester, "run_model_test", return_value=fake_result):
            res = v1_gateway.chat_completions(
                {"model": "muse-image", "messages": [{"role": "user", "content": "画猫"}]},
                SERVICES,
                lambda _id: "k",
            )
        self.assertEqual(res["status"], 200)
        body = res["body"]
        self.assertEqual(body["object"], "chat.completion")
        self.assertIn("![image](http://x/img.png)", body["choices"][0]["message"]["content"])
        self.assertEqual(body["gateway"]["service"], "muse2api")

    def test_chat_completions_stream_builds_sse(self):
        fake_result = {"ok": True, "text": "hi", "images": [], "videos": [], "audios": []}
        with patch.object(v1_gateway.model_tester, "run_model_test", return_value=fake_result):
            res = v1_gateway.chat_completions(
                {"model": "aistudio2api/gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                SERVICES,
                lambda _id: "k",
            )
        self.assertEqual(res["status"], 200)
        self.assertIn("sse", res)
        self.assertEqual(res["sse"][-1], "data: [DONE]")
        data_chunks = [json.loads(line[6:]) for line in res["sse"][:-1]]
        self.assertEqual(data_chunks[0]["choices"][0]["delta"]["role"], "assistant")
        self.assertEqual(data_chunks[1]["choices"][0]["delta"]["content"], "hi")
        self.assertEqual(data_chunks[2]["choices"][0]["finish_reason"], "stop")

    def test_chat_completions_unknown_model_returns_404_body(self):
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            res = v1_gateway.chat_completions(
                {"model": "nope", "messages": [{"role": "user", "content": "x"}]},
                SERVICES,
                lambda _id: "k",
            )
        self.assertEqual(res["status"], 404)
        self.assertIn("error", res["body"])

    def test_chat_completions_upstream_failure_returns_502(self):
        with patch.object(
            v1_gateway.model_tester,
            "run_model_test",
            return_value={"ok": False, "error": "HTTP 500: boom"},
        ):
            res = v1_gateway.chat_completions(
                {"model": "muse-image", "messages": [{"role": "user", "content": "x"}]},
                SERVICES,
                lambda _id: "k",
            )
        self.assertEqual(res["status"], 502)
        self.assertIn("boom", res["body"]["error"]["message"])

    # ---------- images_generations ----------

    def test_images_generations_returns_openai_shape(self):
        fake_result = {"ok": True, "images": ["http://x/a.png", "data:image/png;base64,BBB"]}
        with patch.object(v1_gateway.model_tester, "run_model_test", return_value=fake_result):
            res = v1_gateway.images_generations(
                {"model": "muse-image", "prompt": "a cat", "size": "16:9"},
                SERVICES,
                lambda _id: "k",
            )
        body = res["body"]
        self.assertEqual(body["data"][0], {"url": "http://x/a.png"})
        self.assertEqual(body["data"][1], {"b64_json": "BBB"})

    def test_images_generations_normalizes_images_field(self):
        captured = {}

        def fake_run(payload, services, get_key):
            captured.update(payload)
            return {"ok": True, "images": ["http://x/a.png"]}

        with patch.object(v1_gateway.model_tester, "run_model_test", side_effect=fake_run):
            v1_gateway.images_generations(
                {"model": "muse-image", "prompt": "a", "images": ["data:image/png;base64,REF1", "data:image/png;base64,REF2"]},
                SERVICES,
                lambda _id: "k",
            )
        self.assertEqual(captured["images"], ["data:image/png;base64,REF1", "data:image/png;base64,REF2"])
        self.assertEqual(captured["service_id"], "muse2api")

    # ---------- 异步任务 ----------

    def test_create_task_and_poll_success(self):
        fake_result = {"ok": True, "text": "ok", "videos": ["http://x/v.mp4"], "images": [], "audios": []}

        def slow_run(payload, services, get_key):
            import time as _t
            _t.sleep(0.05)
            return fake_result

        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn), patch.object(
            v1_gateway.model_tester, "run_model_test", side_effect=slow_run
        ):
            res = v1_gateway.create_task("video", {"model": "muse-video", "prompt": "跑"}, SERVICES, lambda _id: "k")
            self.assertEqual(res["status"], 200)
            task_id = res["body"]["id"]
            self.assertEqual(res["body"]["status"], "queued")

            polled = v1_gateway.get_task(task_id, "video")
            self.assertIn(polled["status"], ("queued", "processing", "succeeded"))
            import time as _t
            for _ in range(50):
                polled = v1_gateway.get_task(task_id, "video")
                if polled["status"] == "succeeded":
                    break
                _t.sleep(0.05)
            self.assertEqual(polled["status"], "succeeded")
            self.assertEqual(polled["video_url"], "http://x/v.mp4")
            self.assertEqual(polled["data"], [{"url": "http://x/v.mp4"}])

    def test_create_task_failure_records_error(self):
        with patch.object(
            v1_gateway.model_tester,
            "run_model_test",
            return_value={"ok": False, "error": "boom"},
        ):
            res = v1_gateway.create_task("image", {"model": "muse-image", "prompt": "x"}, SERVICES, lambda _id: "k")
            task_id = res["body"]["id"]
            import time as _t
            for _ in range(50):
                polled = v1_gateway.get_task(task_id, "image")
                if polled["status"] == "failed":
                    break
                _t.sleep(0.05)
            self.assertEqual(polled["status"], "failed")
            self.assertEqual(polled["error"], "boom")

    def test_get_task_unknown_404(self):
        with self.assertRaises(v1_gateway.V1Error) as cm:
            v1_gateway.get_task("missing", "image")
        self.assertEqual(cm.exception.status, 404)

    def test_create_task_invalid_model_returns_error_body(self):
        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            res = v1_gateway.create_task("image", {"model": "nope", "prompt": "x"}, SERVICES, lambda _id: "k")
        self.assertEqual(res["status"], 404)

    # ---------- 任务上限清理 ----------

    def test_prune_tasks_drops_finished(self):
        v1_gateway._TASKS.clear()
        old = v1_gateway._MAX_TASKS
        try:
            v1_gateway._MAX_TASKS = 2
            for i in range(3):
                tid = f"t{i}"
                v1_gateway._TASKS[tid] = {"id": tid, "status": "succeeded", "updated_at": i, "media": {}}
            with v1_gateway._TASK_LOCK:
                v1_gateway._prune_tasks_locked()
            self.assertEqual(len(v1_gateway._TASKS), 2)
            self.assertNotIn("t0", v1_gateway._TASKS)
        finally:
            v1_gateway._MAX_TASKS = old
            v1_gateway._TASKS.clear()

    # ---------- 回归：P1 修复与边界校验 ----------

    def test_flatten_messages_rejects_non_array(self):
        with self.assertRaises(v1_gateway.V1Error) as cm:
            v1_gateway.flatten_messages(123)
        self.assertEqual(cm.exception.status, 400)
        prompt, images = v1_gateway.flatten_messages(None)
        self.assertEqual((prompt, images), ("", []))

    def test_run_task_exception_marks_failed(self):
        v1_gateway._TASKS.clear()
        try:
            tid = "boom"
            v1_gateway._TASKS[tid] = {"id": tid, "status": "queued", "updated_at": 0.0}
            with patch("core.v1_gateway._execute", side_effect=RuntimeError("upstream exploded")):
                v1_gateway._run_task(
                tid,
                "image",
                [("svc", "model", {})],
                {"prompt": "p", "images": [], "aspect_ratio": "", "duration": "", "video_media_id": "", "keep_url": False, "max_audios": 0, "n": 1},
                SERVICES,
                lambda _id: "k",
            )
            task = v1_gateway._TASKS[tid]
            self.assertEqual(task["status"], "failed")
            self.assertIn("upstream exploded", task["error"])
        finally:
            v1_gateway._TASKS.clear()

    def test_task_public_includes_typed_lists(self):
        v1_gateway._TASKS.clear()
        try:
            tid = "typed"
            v1_gateway._TASKS[tid] = {
                "id": tid,
                "status": "succeeded",
                "updated_at": 0.0,
                "media": {"images": ["http://x/a.webp"], "videos": ["http://x/v.mp4"], "audios": []},
                "text": "",
            }
            pub = v1_gateway.get_task(tid, "video")
            self.assertEqual(pub["images"], ["http://x/a.webp"])
            self.assertEqual(pub["videos"], ["http://x/v.mp4"])
            self.assertEqual(pub["data"], [{"url": "http://x/a.webp"}, {"url": "http://x/v.mp4"}])
        finally:
            v1_gateway._TASKS.clear()

    def test_lifecycle_error_classification_and_circuit_breaker(self):
        mh = v1_gateway.model_health
        self.assertEqual(mh.classify_error(400, "DEPRECATED_MODEL_KEY"), "deprecated")
        self.assertEqual(mh.classify_error(404, "model not found"), "deprecated")
        self.assertEqual(mh.classify_error(500, "PUBLIC_ERROR_MODEL_ACCESS_DENIED"), "requires_pro")
        self.assertEqual(mh.classify_error(429, "rate limit exceeded"), "transient")

        # 短熔断应把故障模型排到候选末尾，成功后自动恢复
        mh.observe_outcome("aistudio2api", "gemini-3.5-flash-lite", False, 429, "rate limit")
        self.assertTrue(mh.is_circuit_open("aistudio2api", "gemini-3.5-flash-lite"))
        try:
            with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
                cands = v1_gateway.resolve_model_candidates("gemini-3.5-flash-lite", SERVICES, lambda _id: "k")
            self.assertGreaterEqual(len(cands), 2)
            self.assertNotEqual(cands[0][0], "aistudio2api")
            self.assertEqual(cands[-1][0], "aistudio2api")
        finally:
            mh.observe_outcome("aistudio2api", "gemini-3.5-flash-lite", True, 200)
            self.assertFalse(mh.is_circuit_open("aistudio2api", "gemini-3.5-flash-lite"))


if __name__ == "__main__":
    unittest.main()
