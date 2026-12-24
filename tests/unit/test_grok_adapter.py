# -*- coding: utf-8 -*-
"""Grok2API 适配离线测试：假上游覆盖目录、渠道、多模态与失败边界。"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from core import grok_adapter, model_catalog, model_tester


class _FakeGrokHandler(BaseHTTPRequestHandler):
    ready = False
    models_status = 200
    models = [
        {"id": "grok-chat-fast"},
        {"id": "grok-imagine-image-lite"},
        {"id": "grok-imagine-image"},
        {"id": "grok-imagine-image-2.0"},
        {"id": "grok-imagine-image-edit"},
        {"id": "grok-imagine-video"},
        {"id": "grok-4.5"},
        {"id": "grok-stt"},
        {"id": "grok-voice-latest"},
        {"id": "grok-imagine-music"},
    ]
    last_path = ""
    last_body = b""
    video_polls = 0

    def log_message(self, format, *args):
        return

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _auth_ok(self):
        return self.headers.get("Authorization") == "Bearer test-grok-key"

    def do_GET(self):
        type(self).last_path = self.path
        if self.path == "/healthz":
            self._json(200, {"ok": True})
            return
        if self.path == "/readyz":
            if type(self).ready:
                self._json(200, {"ready": True, "state": "ready"})
            else:
                self._json(503, {"ready": False, "state": "not_ready"})
            return
        if self.path == "/v1/models":
            if not self._auth_ok():
                self._json(401, {"error": {"message": "unauthorized"}})
                return
            self._json(int(getattr(type(self), "models_status", 200) or 200), {"object": "list", "data": type(self).models})
            return
        if self.path.startswith("/v1/videos/") and self.path.endswith("/content"):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.end_headers()
            self.wfile.write(b"fake-mp4")
            return
        if self.path.startswith("/v1/videos/"):
            type(self).video_polls += 1
            if type(self).video_polls < 2:
                self._json(200, {"status": "pending", "progress": 10})
            else:
                self._json(200, {"status": "done", "video": {"url": self.path + "/content"}})
            return
        if self.path.startswith("/v1/media/images/"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(b"\x89PNG\r\n")
            return
        self._json(404, {"error": "missing"})

    def do_POST(self):
        type(self).last_path = self.path
        type(self).last_body = self._read()
        if not self._auth_ok():
            self._json(401, {"error": {"message": "unauthorized"}})
            return
        if self.path == "/v1/chat/completions":
            self._json(200, {"choices": [{"message": {"content": "pong"}}]})
            return
        if self.path == "/v1/images/generations":
            self._json(200, {"data": [{"url": "/v1/media/images/img1"}]})
            return
        if self.path == "/v1/images/edits":
            payload = json.loads(type(self).last_body.decode("utf-8"))
            if not payload.get("images"):
                self._json(400, {"error": {"message": "missing image"}})
                return
            self._json(200, {"data": [{"b64_json": "aGVsbG8="}]})
            return
        if self.path in ("/v1/videos/generations", "/v1/videos/edits", "/v1/videos/extensions"):
            type(self).video_polls = 0
            self._json(200, {"request_id": "vid-1"})
            return
        if self.path == "/v1/audio/speech":
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.end_headers()
            self.wfile.write(b"ID3fake")
            return
        if self.path == "/v1/audio/transcriptions":
            self._json(200, {"text": "hello grok"})
            return
        self._json(404, {"error": "missing"})

    def _json(self, status, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class GrokAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeGrokHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _FakeGrokHandler.ready = False
        _FakeGrokHandler.video_polls = 0
        _FakeGrokHandler.models_status = 200
        self.tmpdir = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"PRISMGATE_GROK_API_KEY": "test-grok-key", "PRISMGATE_GROK_CHANNELS": "web"}, clear=False)
        self.env.start()
        self.gw = patch("core.config.GATEWAYS_DIR", self.tmpdir.name)
        self.gw.start()

    def tearDown(self):
        self.gw.stop()
        self.env.stop()
        self.tmpdir.cleanup()

    def test_health_and_empty_account_readyz(self):
        status = grok_adapter.probe_status(self.port)
        self.assertTrue(status["alive"])
        self.assertEqual(status["ready_status"], 503)
        self.assertFalse(status["ready"])
        account = grok_adapter.probe_account(self.port)
        self.assertEqual(account["state"], "warn")
        self.assertTrue("未就绪" in (account["summary"] + account["detail"]) or "空账号" in account["summary"])

    def test_unconfigured_key_disables_catalog(self):
        with tempfile.TemporaryDirectory() as tmp, patch("core.config.GATEWAYS_DIR", tmp), \
             patch.dict(os.environ, {"PRISMGATE_GROK_API_KEY": ""}, clear=False), \
             patch.object(grok_adapter, "_read_windows_user_env", return_value=""):
            self.assertFalse(grok_adapter.is_configured())
            self.assertEqual(grok_adapter.list_models(self.port, ""), [])
            account = grok_adapter.probe_account(self.port)
            self.assertIn("未配置", account["summary"])
            key = Path(tmp) / "Grok2API/data/prismgate.key"
            key.parent.mkdir(parents=True)
            key.write_text("local-test", encoding="utf-8")
            self.assertEqual(grok_adapter.api_key(), "local-test")
            os.environ["PRISMGATE_GROK_API_KEY"] = "override-test"
            self.assertEqual(grok_adapter.api_key(), "override-test")

    def test_default_web_channel_prefixes_and_hides_paid_models(self):
        models = grok_adapter.list_models(self.port, "test-grok-key")
        ids = [m["id"] for m in models]
        self.assertIn("Web/grok-chat-fast", ids)
        self.assertIn("Web/grok-imagine-image-lite", ids)
        self.assertIn("Web/grok-imagine-image", ids)
        self.assertIn("Web/grok-imagine-image-2.0", ids)
        self.assertIn("Web/grok-imagine-video", ids)
        self.assertNotIn("Console/grok-4.5", ids)
        self.assertNotIn("Console/grok-stt", ids)
        self.assertTrue(all(not mid.lower().endswith("music") for mid in ids))
        self.assertTrue(all("/" in mid for mid in ids))

    def test_console_channel_requires_explicit_enable(self):
        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "web,console"}, clear=False):
            ids = [m["id"] for m in grok_adapter.list_models(self.port, "test-grok-key")]
        self.assertIn("Console/grok-stt", ids)
        self.assertIn("Console/grok-voice-latest", ids)
        self.assertIn("Web/grok-imagine-video", ids)
        self.assertIn("Console/grok-imagine-video", ids)

    def test_unprefixed_overlap_requires_channel_prefix(self):
        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "web,console"}, clear=False):
            with self.assertRaises(ValueError):
                grok_adapter.qualify_model("grok-imagine-video")
            self.assertEqual(grok_adapter.qualify_model("Web/grok-imagine-video"), "Web/grok-imagine-video")

    def test_disabled_build_channel_is_rejected(self):
        with self.assertRaises(ValueError):
            grok_adapter.qualify_model("Build/grok-4.5")

    def test_music_and_disabled_channels_never_reach_upstream(self):
        from core import v1_gateway
        with patch("http.client.HTTPConnection") as connect:
            for name in ("Web/grok-imagine-music", "Web/grok-realtime", "Console/grok-4.7"):
                self.assertFalse(grok_adapter.run_model({"model": name}, self.port, "test")["ok"])
                res = v1_gateway._upstream_chat_passthrough("grok2api", self.port, name, {"stream": True}, "test")
                self.assertFalse(res["retryable"])
                self.assertEqual(res["status"], 400)
            res = grok_adapter.transcribe(self.port, "test", b"test", "audio/wav", "Console/grok-stt")
            self.assertEqual(res["status"], 400)
            connect.assert_not_called()

    def test_build_does_not_claim_console_speech(self):
        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "build"}):
            ids = {m["id"] for m in grok_adapter.list_models(self.port, "test-grok-key")}
        self.assertNotIn("Build/grok-stt", ids)
        self.assertNotIn("Build/grok-voice-latest", ids)

    def test_classify_grok_modalities(self):
        chat = model_catalog.classify_model_meta("grok2api", "Web/grok-chat-fast")
        image = model_catalog.classify_model_meta("grok2api", "Web/grok-imagine-image-lite")
        edit = model_catalog.classify_model_meta("grok2api", "Web/grok-imagine-image-edit")
        video = model_catalog.classify_model_meta("grok2api", "Web/grok-imagine-video")
        tts = model_catalog.classify_model_meta("grok2api", "Console/grok-voice-latest")
        stt = model_catalog.classify_model_meta("grok2api", "Console/grok-stt")
        self.assertEqual(chat["category"], "text")
        self.assertEqual(image["category"], "image")
        self.assertEqual(edit["min_images"], 1)
        self.assertEqual(video["category"], "video")
        self.assertEqual(tts["category"], "audio")
        self.assertEqual(stt["badge"], "ASR 转写")
        self.assertEqual(chat["cost_type"], "account_quota")

    def test_chat_image_edit_video_tts_asr(self):
        chat = grok_adapter.run_model({"model": "Web/grok-chat-fast", "prompt": "hi"}, self.port, "test-grok-key")
        self.assertTrue(chat["ok"], chat)
        self.assertEqual(chat["text"], "pong")

        image = grok_adapter.run_model({"model": "Web/grok-imagine-image-lite", "prompt": "cat"}, self.port, "test-grok-key")
        self.assertTrue(image["ok"], image)
        self.assertTrue(image["images"][0].startswith("data:image/png;base64,"))

        missing = grok_adapter.run_model({"model": "Web/grok-imagine-image-edit", "prompt": "edit"}, self.port, "test-grok-key")
        self.assertFalse(missing["ok"])
        self.assertIn("参考图", missing["error"])

        edited = grok_adapter.run_model(
            {"model": "Web/grok-imagine-image-edit", "prompt": "edit", "images": ["data:image/png;base64,AAAA"]},
            self.port,
            "test-grok-key",
        )
        self.assertTrue(edited["ok"], edited)
        self.assertEqual(_FakeGrokHandler.last_path, "/v1/images/edits")

        video = grok_adapter.run_model({"model": "Web/grok-imagine-video", "prompt": "sea"}, self.port, "test-grok-key")
        self.assertTrue(video["ok"], video)
        self.assertTrue(video["videos"][0].startswith("data:video/mp4;base64,"))
        self.assertEqual(video["video_media_id"], "vid-1")

        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "console"}, clear=False):
            tts = grok_adapter.run_model({"model": "Console/grok-voice-latest", "prompt": "你好"}, self.port, "test-grok-key")
            self.assertTrue(tts["ok"], tts)
            self.assertTrue(tts["audios"][0].startswith("data:audio/mpeg;base64,"))
            asr = grok_adapter.transcribe(self.port, "test-grok-key", b"RIFF", "audio/wav", "Console/grok-stt")
            self.assertTrue(asr["ok"], asr)
            self.assertEqual(asr["text"], "hello grok")

    def test_permission_error_is_not_retried_as_other_channel(self):
        result = grok_adapter.run_model({"model": "Web/grok-chat-fast", "prompt": "hi"}, self.port, "wrong-key")
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("status"), 401)

    def test_model_tester_uses_grok_adapter(self):
        services = [{"id": "grok2api", "port": self.port, "default_test_model": "Web/grok-chat-fast"}]
        result = model_tester.run_model_test(
            {"id": "grok2api", "model": "Web/grok-chat-fast", "prompt": "hi"},
            services,
            lambda _sid: "test-grok-key",
        )
        self.assertTrue(result["ok"], result)

    def test_list_service_models_does_not_invent_default_when_unconfigured(self):
        services = [{"id": "grok2api", "name": "Grok2API", "port": self.port, "default_test_model": "Web/grok-chat-fast"}]
        with patch.object(grok_adapter, "api_key", return_value=""):
            listing = model_catalog.list_service_models("grok2api", services, lambda _sid: "", force_refresh=True)
        self.assertEqual(listing["models"], [])


if __name__ == "__main__":
    unittest.main()
