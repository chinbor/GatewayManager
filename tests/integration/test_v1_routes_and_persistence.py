# -*- coding: utf-8 -*-
"""v1 持久化、生图多张补齐、ASR 转写与 app.py HTTP 路由层集成单测。"""
import base64
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import app as gm_app
from core import model_catalog, model_health, v1_gateway

SERVICES = [
    {"id": "aistudio2api", "name": "AIStudio2API", "port": 2048},
    {"id": "flow2api", "name": "Flow2API", "port": 8009},
]


class V1RoutesAndPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.health_patch = patch.object(model_health, "PATH", str(Path(self.temp.name) / "health.json"))
        self.db_patch = patch.object(v1_gateway, "_TASK_DB_PATH", str(Path(self.temp.name) / "v1-tasks.db"))
        self.health_patch.start()
        self.db_patch.start()
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS.clear()
            v1_gateway._TASK_DB_READY = False
        with model_catalog._MODELS_CACHE_LOCK:
            model_catalog._MODELS_CACHE.clear()
        v1_gateway.invalidate_model_index()

    def tearDown(self):
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS.clear()
            v1_gateway._TASK_DB_READY = False
        self.db_patch.stop()
        self.health_patch.stop()
        self.temp.cleanup()

    def test_task_summary_skips_media_and_limits_errors(self):
        task = {"id": "image1", "status": "succeeded", "prompt": "例" * 100,
                "media": {"images": ["data:image/png;base64," + "A" * 600000]},
                "text": "长结果", "attempts": [{"service": "test"}]}
        v1_gateway._TASKS["image1"] = task
        with patch.object(v1_gateway, "_media_url_to_item", side_effect=AssertionError):
            row = v1_gateway.list_tasks(summary=True)[0]
        self.assertEqual(row["prompt_preview"], "例" * 80)
        self.assertTrue({"data", "images", "attempts", "text"}.isdisjoint(row))
        task.update(status="failed", error="错" * 600)
        self.assertEqual(v1_gateway.list_tasks(summary=True)[0]["error"], "错" * 500)
        self.assertEqual(v1_gateway.list_tasks()[0]["error"], "错" * 600)

    def test_http_task_summary_opt_in(self):
        url = "http://127.0.0.1:8009/tmp/v.mp4"
        v1_gateway._TASKS["vid"] = {"id": "vid", "kind": "video", "status": "succeeded",
                                     "media": {"videos": [url]}, "model": "test"}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with ThreadingHTTPServer(("127.0.0.1", 0), gm_app.ManagerRequestHandler) as srv:
            worker = threading.Thread(target=srv.serve_forever, daemon=True)
            worker.start()
            try:
                base = f"http://127.0.0.1:{srv.server_port}/api/v1-gateway/tasks"
                with opener.open(base + "?summary=1", timeout=5) as res:
                    row = json.load(res)["tasks"][0]
                self.assertEqual(row["id"], "vid")
                self.assertNotIn(url, json.dumps(row))
                with opener.open(base, timeout=5) as res:
                    self.assertEqual(json.load(res)["tasks"][0]["video_url"], url)
            finally:
                srv.shutdown()
                worker.join()

    def test_sqlite_task_persistence_and_restart_recovery(self):
        v1_gateway._init_task_db()
        done_task = {
            "id": "done1",
            "kind": "video",
            "status": "succeeded",
            "model": "omni-1.2-flash",
            "service": "flow2api",
            "prompt": "ocean waves",
            "created_at": time.time() - 5,
            "updated_at": time.time(),
            "video_media_id": "CAMaJDEyMw",
            "media": {"images": [], "videos": ["http://127.0.0.1:8009/tmp/v.mp4"], "audios": []},
        }
        inflight_task = {
            "id": "run1",
            "kind": "image",
            "status": "processing",
            "model": "nano-banana-3",
            "service": "aistudio2api",
            "prompt": "cat",
            "created_at": time.time() - 2,
            "updated_at": time.time(),
            "media": {},
        }
        v1_gateway._persist_task(done_task)
        v1_gateway._persist_task(inflight_task)

        # 模拟重启：清空内存缓存与 _TASK_DB_READY 标志
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS.clear()
            v1_gateway._TASK_DB_READY = False

        pub_done = v1_gateway.get_task("done1", "video")
        self.assertEqual(pub_done["status"], "succeeded")
        self.assertEqual(pub_done["video_media_id"], "CAMaJDEyMw")
        self.assertEqual(pub_done["video_url"], "http://127.0.0.1:8009/tmp/v.mp4")

        pub_run = v1_gateway.get_task("run1", "image")
        self.assertEqual(pub_run["status"], "failed")
        self.assertIn("重启", pub_run["error"])

    def test_images_generations_n_gt_1_collects_multiple_images(self):
        seq = iter([
            {"ok": True, "images": ["data:image/png;base64,AAA"]},
            {"ok": True, "images": ["data:image/png;base64,BBB"]},
            {"ok": True, "images": ["data:image/png;base64,CCC"]},
        ])
        with patch.object(
            v1_gateway,
            "resolve_model_candidates",
            return_value=[("aistudio2api", "gemini-nano-banana-3", {"category": "image", "max_images": 4})],
        ), patch.object(v1_gateway, "_execute", side_effect=lambda *a, **kw: next(seq)):
            res = v1_gateway.images_generations(
                {"model": "gemini-nano-banana-3", "prompt": "forest", "n": 3},
                SERVICES,
                lambda _: "k",
            )
        self.assertEqual(res["status"], 200)
        self.assertEqual(len(res["body"]["data"]), 3)
        self.assertEqual(len(res["body"]["gateway_media"]["images"]), 3)

    def test_audio_transcriptions_success_and_failover(self):
        # 空音频直接 400
        bad = v1_gateway.audio_transcriptions(b"", "audio/wav", "gemini-transcribe-1", "", SERVICES, lambda _: "k")
        self.assertEqual(bad["status"], 400)

        calls: list[str] = []

        def fake_chat(sid, port, model, payload, key):
            calls.append(sid)
            if sid == "flow2api":
                return {"ok": False, "error": "upstream 502"}
            return {"ok": True, "body": {"choices": [{"message": {"content": "你好世界"}}]}}

        with patch.object(
            v1_gateway,
            "resolve_model_candidates",
            return_value=[
                ("flow2api", "gemini-transcribe-1", {"category": "text"}),
                ("aistudio2api", "gemini-transcribe-1", {"category": "text"}),
            ],
        ), patch.object(v1_gateway, "_upstream_chat_passthrough", side_effect=fake_chat):
            res = v1_gateway.audio_transcriptions(b"RIFFWAVE", "audio/wav", "gemini-transcribe-1", "", SERVICES, lambda _: "k")
        self.assertEqual(res["status"], 200)
        self.assertEqual(res["body"]["text"], "你好世界")
        self.assertEqual(calls, ["flow2api", "aistudio2api"])

    def test_app_http_routes_auth_speech_transcription_and_cancel(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), gm_app.ManagerRequestHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with patch.dict(gm_app._SETTINGS, {"require_v1_auth": True, "v1_api_key": "test-secret"}):
                # 1. 无鉴权访问 /v1/models 应返回 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(f"http://127.0.0.1:{port}/v1/models", timeout=5)
                self.assertEqual(ctx.exception.code, 401)

                # 2. /v1/audio/speech 返回二进制音频流
                with patch.object(
                    v1_gateway,
                    "audio_speech",
                    return_value={"status": 200, "raw_bytes": b"RIFF_TEST_WAV", "content_type": "audio/wav"},
                ):
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/audio/speech",
                        data=json.dumps({"model": "auto/tts-best", "input": "hello"}).encode("utf-8"),
                        headers={"Authorization": "Bearer test-secret", "Content-Type": "application/json"},
                    )
                    with opener.open(req, timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        self.assertEqual(r.headers.get("Content-Type"), "audio/wav")
                        self.assertEqual(r.read(), b"RIFF_TEST_WAV")

                # 3. /v1/audio/transcriptions 解码 data URL 并调用后端
                with patch.object(
                    v1_gateway,
                    "audio_transcriptions",
                    return_value={"status": 200, "body": {"text": "转写成功"}},
                ) as mock_asr:
                    b64 = base64.b64encode(b"FAKE_WAV").decode("ascii")
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/audio/transcriptions",
                        data=json.dumps({"file": f"data:audio/wav;base64,{b64}"}).encode("utf-8"),
                        headers={"Authorization": "Bearer test-secret", "Content-Type": "application/json"},
                    )
                    with opener.open(req, timeout=5) as r:
                        body = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(body["text"], "转写成功")
                    self.assertEqual(mock_asr.call_args[0][0], b"FAKE_WAV")
                    self.assertEqual(mock_asr.call_args[0][1], "audio/wav")

                # 3b. /v1/audio/transcriptions 兼容标准 OpenAI multipart/form-data 上传
                with patch.object(
                    v1_gateway,
                    "audio_transcriptions",
                    return_value={"status": 200, "body": {"text": "Multipart 转写成功"}},
                ) as mock_mp:
                    boundary = "----GMTestBoundary7MA4YWxkTrZu0gW"
                    mp_body = (
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="model"\r\n\r\n'
                        f"gemini-3.5-transcribe\r\n"
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="prompt"\r\n\r\n'
                        f"请输出中文\r\n"
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="file"; filename="clip.wav"\r\n'
                        f"Content-Type: audio/wav\r\n\r\n"
                    ).encode("utf-8") + b"RIFF_MP_AUDIO_BYTES" + f"\r\n--{boundary}--\r\n".encode("utf-8")
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/audio/transcriptions",
                        data=mp_body,
                        headers={
                            "Authorization": "Bearer test-secret",
                            "Content-Type": f"multipart/form-data; boundary={boundary}",
                        },
                    )
                    with opener.open(req, timeout=5) as r:
                        mp_resp = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(mp_resp["text"], "Multipart 转写成功")
                    self.assertEqual(mock_mp.call_args[0][0], b"RIFF_MP_AUDIO_BYTES")
                    self.assertEqual(mock_mp.call_args[0][1], "audio/wav")
                    self.assertEqual(mock_mp.call_args[0][2], "gemini-3.5-transcribe")
                    self.assertEqual(mock_mp.call_args[0][3], "请输出中文")

                # 4. /v1/tasks/{id}/cancel 取消运行中任务
                with v1_gateway._TASK_LOCK:
                    v1_gateway._TASKS["cancel-me"] = {
                        "id": "cancel-me",
                        "status": "processing",
                        "kind": "video",
                        "created_at": time.time(),
                        "updated_at": time.time(),
                    }
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/v1/tasks/cancel-me/cancel",
                    data=b"{}",
                    headers={"Authorization": "Bearer test-secret", "Content-Type": "application/json"},
                )
                with opener.open(req, timeout=5) as r:
                    cbody = json.loads(r.read().decode("utf-8"))
                self.assertTrue(cbody["ok"])
                self.assertEqual(v1_gateway._TASKS["cancel-me"]["status"], "cancelled")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_e2e_flow_content_policy_400_does_not_circuit_break_or_hide_model(self):
        """端到端验证：Flow2API 返回 HTTP 400 内容策略拒绝后，模型不熔断、不隐藏，后续正常请求仍可成功。"""
        from core import model_health

        services = [{"id": "flow2api", "port": 8009}]
        fake_models = [{"id": "nano-banana-3", "category": "image", "desc": "NB3"}]
        call_count = {"n": 0}

        def fake_execute(service_id, model, prompt, *args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return {
                    "ok": False,
                    "status": 400,
                    "error": "HTTP 400: PUBLIC_ERROR_UNSAFE_GENERATION (content_policy_violation)",
                }
            return {"ok": True, "images": ["data:image/png;base64,iVBORw0KGgo="], "videos": [], "audios": [], "text": ""}

        lifecycle_file = str(Path(self.temp.name) / "e2e_policy_lifecycle.json")
        with (
            patch.object(model_health, "LIFECYCLE_PATH", lifecycle_file),
            patch.object(v1_gateway, "resolve_model_candidates", return_value=[("flow2api", "nano-banana-3", fake_models[0])]),
            patch.object(v1_gateway, "_execute", side_effect=fake_execute),
        ):
            r1 = v1_gateway.images_generations(
                {"model": "nano-banana-3", "prompt": "blocked prompt"},
                services,
                lambda _: "k",
            )
            self.assertEqual(r1["status"], 502)
            self.assertFalse(model_health.is_circuit_open("flow2api", "nano-banana-3"))
            self.assertEqual(model_health.read_lifecycle(), {})

            r2 = v1_gateway.images_generations(
                {"model": "nano-banana-3", "prompt": "a cute cat"},
                services,
                lambda _: "k",
            )
            self.assertEqual(r2["status"], 200)
            self.assertEqual(len(r2["body"]["data"]), 1)


if __name__ == "__main__":
    unittest.main()
