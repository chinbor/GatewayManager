import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import model_catalog, model_health, model_tester


class FakeResp:
    def __init__(self, status: int, body: dict):
        self.status = status
        self.reason = "OK"
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw


class ModelCatalogAndTesterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.health_patch = patch.object(model_health, "PATH", str(Path(self.temp.name) / "health.json"))
        self.health_patch.start()
        with model_catalog._MODELS_CACHE_LOCK:
            model_catalog._MODELS_CACHE.clear()

    def tearDown(self):
        self.health_patch.stop()
        self.temp.cleanup()

    def test_list_service_models_uses_short_cache_and_force_refresh(self):
        services = [{"id": "aistudio2api", "port": 2048, "default_test_model": "gemini-2.5-flash"}]
        calls = []

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                calls.append((host, port))

            def request(self, method, path, headers=None):
                return None

            def getresponse(self):
                return FakeResp(200, {"data": [{"id": "gemini-2.5-flash"}]})

            def close(self):
                return None

        with patch("core.model_catalog.http.client.HTTPConnection", FakeConn):
            res1 = model_catalog.list_service_models("aistudio2api", services, lambda _id: "k")
            res2 = model_catalog.list_service_models("aistudio2api", services, lambda _id: "k")
            res3 = model_catalog.list_service_models("aistudio2api", services, lambda _id: "k", force_refresh=True)

        self.assertTrue(res1["ok"])
        self.assertEqual(res2["counts"]["text"], 1)
        self.assertEqual(res3["counts"]["all"], 1)
        self.assertEqual(len(calls), 2)

    def test_gemini_native_extracts_inline_image(self):
        services = [{"id": "flow2api", "port": 8000}]
        calls = []

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                pass

            def request(self, method, path, body=None, headers=None):
                calls.append((path, json.loads(body or b"{}")))

            def getresponse(self):
                return FakeResp(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {"text": "done"},
                                        {"inlineData": {"mimeType": "image/png", "data": "QUJD"}},
                                    ]
                                }
                            }
                        ]
                    },
                )

            def close(self):
                return None

        with patch("core.model_tester.http.client.HTTPConnection", FakeConn):
            res = model_tester.run_model_test(
                {
                    "id": "flow2api",
                    "model": "gemini-3.1-flash-image-landscape",
                    "prompt": "rainy street",
                    "protocol": "gemini_native",
                    "aspect_ratio": "16:9",
                },
                services,
                lambda _id: "k",
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["images"], ["data:image/png;base64,QUJD"])
        self.assertIn("16:9", json.dumps(calls[0][1]))

    def test_openai_videos_polls_task_until_ready(self):
        services = [{"id": "muse2api", "port": 8001}]
        responses = [
            FakeResp(200, {"id": "task_123"}),
            FakeResp(200, {"status": "processing"}),
            FakeResp(200, {"status": "succeeded", "video_url": "http://localhost/out.mp4"}),
        ]

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                pass

            def request(self, method, path, body=None, headers=None):
                pass

            def getresponse(self):
                return responses.pop(0)

            def close(self):
                return None

        with (
            patch("core.model_tester.http.client.HTTPConnection", FakeConn),
            patch("core.model_tester.time.sleep", return_value=None),
        ):
            res = model_tester.run_model_test(
                {"id": "muse2api", "model": "muse-video", "prompt": "london rain", "protocol": "openai_videos"},
                services,
                lambda _id: "k",
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["videos"], ["http://localhost/out.mp4"])

    def test_extract_media_wraps_l16_pcm_to_wav(self):
        pcm_b64 = base64.b64encode(b"\x00\x00\x01\x00").decode("ascii")
        text = f'<audio src="data:audio/L16;rate=24000;channels=1;base64,{pcm_b64}"></audio>'
        _, audios, _, _ = model_tester._extract_media_from_text(text)
        self.assertEqual(len(audios), 1)
        self.assertTrue(audios[0].startswith("data:audio/wav;base64,"))
        wav_bytes = base64.b64decode(audios[0].split(",", 1)[1])
        self.assertTrue(wav_bytes.startswith(b"RIFF"))

    def test_flow_video_extracts_uuid_video_media_id(self):
        services = [{"id": "flow2api", "port": 8009}]
        sse_lines = [
            b'data: {"choices":[{"delta":{"content":"<video src=\'https://flow-content.google/video/53599ef4-de77-4b2e-921b-1909bad774ab?Expires=1\'></video>"}}]}\n',
            b"data: [DONE]\n",
            b"",
        ]

        class FakeStreamResp:
            status = 200
            reason = "OK"

            def readline(self):
                return sse_lines.pop(0) if sse_lines else b""

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                pass

            def request(self, method, path, body=None, headers=None):
                pass

            def getresponse(self):
                return FakeStreamResp()

            def close(self):
                pass

        with patch("core.model_tester.http.client.HTTPConnection", FakeConn):
            res = model_tester._run_model_test(
                {"service_id": "flow2api", "model": "omni-1.2-flash", "prompt": "ocean"},
                services,
                lambda _: "k",
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res.get("video_media_id"), "53599ef4-de77-4b2e-921b-1909bad774ab")


if __name__ == "__main__":
    unittest.main()
