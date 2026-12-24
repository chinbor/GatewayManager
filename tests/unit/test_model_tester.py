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

    def test_flow_image_forwards_multi_variant_n_and_omni_source_video(self):
        import json
        from core import model_catalog, v1_gateway

        # 1. 模型目录能力与下架提示校验
        omni_meta = model_catalog.classify_model_meta("flow2api", "omni-1.2-flash")
        self.assertTrue(omni_meta["supported_params"]["supports_source_video"])
        lite_meta = model_catalog.classify_model_meta("flow2api", "veo-3.1-lite")
        self.assertNotIn("veo-3.1-fast", lite_meta["parameter_note"])

        # 2. v1_gateway 参数归一化支持 source_video
        norm = v1_gateway.normalize_media_params(
            {"prompt": "replace sky", "source_video": "data:video/mp4;base64,AAAA"},
            omni_meta,
            "video",
        )
        self.assertEqual(norm["source_videos"], ["data:video/mp4;base64,AAAA"])

        # 3. model_tester 对 Flow2API 生图 n>1 与 Omni source_videos 透传格式校验
        services = [{"id": "flow2api", "port": 8009}]
        captured_bodies = []

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                self._lines = [
                    b'data: {"choices":[{"delta":{"content":"![img](https://example.com/1.png)\\n![img](https://example.com/2.png)"}}]}\n',
                    b"data: [DONE]\n",
                    b"",
                ]

            def request(self, method, path, body=None, headers=None):
                captured_bodies.append(json.loads(body.decode("utf-8")))

            def getresponse(self):
                lines = self._lines

                class Resp:
                    status = 200
                    reason = "OK"

                    def readline(self):
                        return lines.pop(0) if lines else b""

                return Resp()

            def close(self):
                pass

        with patch("core.model_tester.http.client.HTTPConnection", FakeConn):
            img_res = model_tester._run_model_test(
                {"service_id": "flow2api", "model": "nano-banana-3", "prompt": "cat", "n": 3},
                services,
                lambda _: "k",
            )
            vid_res = model_tester._run_model_test(
                {
                    "service_id": "flow2api",
                    "model": "omni-1.2-flash",
                    "prompt": "make it night",
                    "source_videos": ["data:video/mp4;base64,AAAA"],
                },
                services,
                lambda _: "k",
            )
        self.assertTrue(img_res["ok"])
        self.assertEqual(captured_bodies[0].get("n"), 3)
        self.assertTrue(vid_res["ok"])
        self.assertIn("contents", captured_bodies[1])
        parts = captured_bodies[1]["contents"][0]["parts"]
        self.assertTrue(any(p.get("inlineData", {}).get("mimeType") == "video/mp4" for p in parts))

    def test_video_requests_use_extended_timeout_aligned_with_muse_v1_6_19(self):
        from core import v1_gateway

        self.assertGreaterEqual(v1_gateway._TASK_TIMEOUT_SEC, 1080)

        captured_timeouts = []

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                captured_timeouts.append((port, timeout))
                self._port = port
                self._lines = [
                    b'data: {"choices":[{"delta":{"content":"[video](https://example.com/v.mp4)"}}]}\n',
                    b"data: [DONE]\n",
                    b"",
                ]

            def request(self, method, path, body=None, headers=None):
                self._path = path

            def getresponse(self):
                lines = self._lines
                port = self._port

                class Resp:
                    status = 200
                    reason = "OK"

                    def read(self):
                        if port == 18610:
                            return b'{"video_url":"https://example.com/muse.mp4"}'
                        return b'{"choices":[{"message":{"content":"hi"}}]}'

                    def readline(self):
                        return lines.pop(0) if lines else b""

                return Resp()

            def close(self):
                pass

        services = [
            {"id": "muse2api", "port": 18610},
            {"id": "flow2api", "port": 8009},
            {"id": "aistudio2api", "port": 2048},
        ]
        with patch("core.model_tester.http.client.HTTPConnection", FakeConn):
            r1 = model_tester._run_model_test(
                {"service_id": "muse2api", "model": "muse-video-2.0", "prompt": "city"},
                services,
                lambda _: "k",
            )
            r2 = model_tester._run_model_test(
                {"service_id": "flow2api", "model": "omni-1.2-flash", "prompt": "city"},
                services,
                lambda _: "k",
            )
            r3 = model_tester._run_model_test(
                {"service_id": "aistudio2api", "model": "gemini-3.8-flash", "prompt": "hi"},
                services,
                lambda _: "k",
            )
        self.assertTrue(r1["ok"] and r2["ok"] and r3["ok"])
        self.assertEqual(captured_timeouts[0], (18610, 900))
        self.assertEqual(captured_timeouts[1], (8009, 900))
        self.assertEqual(captured_timeouts[2], (2048, 360))


if __name__ == "__main__":
    unittest.main()
