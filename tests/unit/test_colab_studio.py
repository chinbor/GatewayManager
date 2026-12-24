import base64
import json
import tempfile
from pathlib import Path
import unittest
from unittest import mock

from core import colab_studio, v1_gateway


class _FakeColabClient:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls: list[dict] = []

    def run_script(
        self,
        script: str,
        gpu: str = "",
        timeout: float = 180.0,
        email: str = "",
        high_mem: bool = False,
        fallback_gpus=None,
        reuse_existing: bool = True,
    ):
        self.calls.append({
            "script": script,
            "gpu": gpu,
            "timeout": timeout,
            "email": email,
            "high_mem": high_mem,
            "fallback_gpus": tuple(fallback_gpus or ()),
            "reuse_existing": reuse_existing,
        })
        encoded = json.dumps(self.payload, ensure_ascii=False)
        return {
            "ok": True,
            "gpu_used": gpu or "CPU",
            "email": email or "paid@gmail.com",
            "output": f"running...\n{colab_studio._MARKER_START}{encoded}{colab_studio._MARKER_END}\ndone",
        }


class ColabStudioTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.multiple(v1_gateway, _TASKS={}, _TASK_DB_READY=False,
                                              _TASK_DB_PATH=str(Path(temp) / "tasks.db")))

    def tearDown(self):
        colab_studio.set_colab_client(None)

    def test_virtual_models_exposed_in_aggregate_and_resolved(self):
        models = colab_studio.list_virtual_models()
        ids = {m["id"] for m in models}
        for expected in (
            "colab/voice-clone",
            "colab/whisper-srt",
            "colab/upscale-rife",
            "colab/foley",
            "colab/stem-split",
            "colab/rmbg",
            "colab/video-to-gif",
            "colab/kokoro-tts",
            "colab/music-acestep",
            "colab/sdxl-lightning",
            "colab/ltx-video",
            "colab/talking-minimax-h3",
            "colab/talking-sonic",
        ):
            self.assertIn(expected, ids)

        agg = v1_gateway.aggregate_models([], lambda _: "")
        agg_ids = {m["id"] for m in agg["data"]}
        self.assertTrue(ids.issubset(agg_ids))

        cands = v1_gateway.resolve_model_candidates("colab/upscale-rife", [], lambda _: "")
        self.assertEqual(cands[0][0], "colab")
        self.assertEqual(cands[0][1], "colab/upscale-rife")

    def test_whisper_srt_via_audio_transcriptions_uses_cpu_by_default(self):
        fake = _FakeColabClient({
            "text": "你好世界",
            "srt": "1\n00:00:00,000 --> 00:00:01,500\n你好世界\n",
            "language": "zh",
            "segments": [{"id": 1, "start": 0.0, "end": 1.5, "text": "你好世界"}],
        })
        colab_studio.set_colab_client(fake)
        res = v1_gateway.audio_transcriptions(
            b"RIFF....WAVEfmt ",
            "audio/wav",
            "colab/whisper-srt",
            "",
            [],
            lambda _: "",
        )
        self.assertEqual(res["status"], 200)
        self.assertEqual(res["body"]["text"], "你好世界")
        self.assertIn("00:00:00,000", res["body"]["srt"])
        self.assertEqual(fake.calls[0]["gpu"], "CPU")

    def test_execute_colab_task_rmbg_upscale_foley_stem_split(self):
        tiny_png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n1234").decode("ascii")
        tiny_mp4 = "data:video/mp4;base64," + base64.b64encode(b"\x00\x00\x00\x18ftypmp42").decode("ascii")
        tiny_wav = "data:audio/wav;base64," + base64.b64encode(b"RIFF0000WAVEfmt ").decode("ascii")

        # 1. rmbg
        fake_rmbg = _FakeColabClient({"image_b64": base64.b64encode(b"PNG_OUT").decode("ascii"), "mime": "image/png"})
        colab_studio.set_colab_client(fake_rmbg)
        r1 = colab_studio.execute_colab_task("image", "colab/rmbg", {"images": [tiny_png]})
        self.assertTrue(r1["ok"])
        self.assertTrue(r1["images"][0].startswith("data:image/png;base64,"))
        self.assertEqual(fake_rmbg.calls[0]["gpu"], "T4")

        # 2. upscale-rife
        fake_up = _FakeColabClient({"video_b64": base64.b64encode(b"MP4_OUT").decode("ascii"), "mime": "video/mp4"})
        colab_studio.set_colab_client(fake_up)
        r2 = colab_studio.execute_colab_task("video", "colab/upscale-rife", {"source_videos": [tiny_mp4], "fps": 60})
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["videos"][0].startswith("data:video/mp4;base64,"))
        self.assertEqual(fake_up.calls[0]["gpu"], "T4")

        # 3. foley
        fake_foley = _FakeColabClient({"audio_b64": base64.b64encode(b"WAV_OUT").decode("ascii"), "mime": "audio/wav"})
        colab_studio.set_colab_client(fake_foley)
        r3 = colab_studio.execute_colab_task("audio", "colab/foley", {"source_videos": [tiny_mp4], "prompt": "footsteps"})
        self.assertTrue(r3["ok"])
        self.assertTrue(r3["audios"][0].startswith("data:audio/wav;base64,"))

        # 4. stem-split (CPU by default!)
        fake_stem = _FakeColabClient({
            "vocals_b64": base64.b64encode(b"VOCALS").decode("ascii"),
            "no_vocals_b64": base64.b64encode(b"BGM").decode("ascii"),
            "mime": "audio/wav",
        })
        colab_studio.set_colab_client(fake_stem)
        r4 = colab_studio.execute_colab_task("audio", "colab/stem-split", {"reference_audio": tiny_wav})
        self.assertTrue(r4["ok"])
        self.assertEqual(len(r4["audios"]), 2)
        self.assertEqual(fake_stem.calls[0]["gpu"], "CPU")

    def test_kokoro_tts_and_new_high_value_models(self):
        tiny_mp4 = "data:video/mp4;base64," + base64.b64encode(b"\x00\x00\x00\x18ftypmp42").decode("ascii")

        # 1. kokoro-tts via /v1/audio/speech (CPU default)
        fake_kokoro = _FakeColabClient({"audio_b64": base64.b64encode(b"RIFF_KOKORO_WAV").decode("ascii"), "mime": "audio/wav"})
        colab_studio.set_colab_client(fake_kokoro)
        tts = v1_gateway.audio_speech({"model": "colab/kokoro-tts", "input": "你好，这是免费 CPU 旁白测试"}, [], lambda _: "")
        self.assertEqual(tts["status"], 200)
        self.assertEqual(tts["content_type"], "audio/wav")
        self.assertEqual(tts["raw_bytes"], b"RIFF_KOKORO_WAV")
        self.assertEqual(fake_kokoro.calls[0]["gpu"], "CPU")

        # 2. video-to-gif (CPU default)
        fake_gif = _FakeColabClient({"gif_b64": base64.b64encode(b"GIF89a").decode("ascii"), "mime": "image/gif"})
        colab_studio.set_colab_client(fake_gif)
        rg = colab_studio.execute_colab_task("image", "colab/video-to-gif", {"source_videos": [tiny_mp4], "boomerang": True})
        self.assertTrue(rg["ok"])
        self.assertTrue(rg["images"][0].startswith("data:image/gif;base64,"))
        self.assertEqual(fake_gif.calls[0]["gpu"], "CPU")

        # 3. music-acestep (T4)
        fake_music = _FakeColabClient({"audio_b64": base64.b64encode(b"ACESTEP_WAV").decode("ascii"), "mime": "audio/wav"})
        colab_studio.set_colab_client(fake_music)
        rm = colab_studio.execute_colab_task("audio", "colab/music-acestep", {"prompt": "pop", "lyrics": "星辰大海"})
        self.assertTrue(rm["ok"])
        self.assertTrue(rm["audios"][0].startswith("data:audio/wav;base64,"))
        self.assertEqual(fake_music.calls[0]["gpu"], "T4")

        # 4. sdxl-lightning (T4)
        fake_img = _FakeColabClient({"image_b64": base64.b64encode(b"SDXL_PNG").decode("ascii"), "mime": "image/png"})
        colab_studio.set_colab_client(fake_img)
        ri = colab_studio.execute_colab_task("image", "colab/sdxl-lightning", {"prompt": "cyberpunk studio", "aspect_ratio": "16:9"})
        self.assertTrue(ri["ok"])
        self.assertTrue(ri["images"][0].startswith("data:image/png;base64,"))
        self.assertEqual(fake_img.calls[0]["gpu"], "T4")

        # 5. ltx-video (T4)
        fake_vid = _FakeColabClient({"video_b64": base64.b64encode(b"LTX_MP4").decode("ascii"), "mime": "video/mp4"})
        colab_studio.set_colab_client(fake_vid)
        rv = colab_studio.execute_colab_task("video", "colab/ltx-video", {"prompt": "neon rain street"})
        self.assertTrue(rv["ok"])
        self.assertTrue(rv["videos"][0].startswith("data:video/mp4;base64,"))
        self.assertEqual(fake_vid.calls[0]["gpu"], "T4")

    def test_colab_client_detects_bundled_embed_python_cli(self):
        import os, tempfile
        from core.colab_client import ColabClient

        with tempfile.TemporaryDirectory() as td:
            py_exe = os.path.join(td, "runtime", "python", "python.exe")
            pkg_dir = os.path.join(td, "runtime", "python", "Lib", "site-packages", "colab_cli")
            os.makedirs(pkg_dir, exist_ok=True)
            with open(py_exe, "wb") as f:
                f.write(b"MZ")
            client = ColabClient(manager_dir=td, workspace_dir=td)
            cmd = client._cli_cmd()
            self.assertEqual(cmd[0], py_exe)
            self.assertIn("colab_cli.cli", cmd[-1])

    def test_colab_client_pick_best_account_and_gpu_fallback(self):
        import tempfile
        from core.colab_client import ColabClient

        with tempfile.TemporaryDirectory() as td:
            client = ColabClient(
                manager_dir=td,
                workspace_dir=td,
                emails_getter=lambda: ["free@gmail.com", "paid@gmail.com"],
            )
            self.assertEqual(client._build_env().get("COLAB_CLI_ASSIGN_RETRIES"), "0")
            client._save_account_token("free@gmail.com", '{"token":"' + "a" * 30 + '"}')
            client._save_account_token("paid@gmail.com", '{"token":"' + "b" * 30 + '"}')
            client._per_account = {
                "free@gmail.com": {"compute_units": "0.00 CU"},
                "paid@gmail.com": {"compute_units": "144.33 CU"},
            }
            # 高阶 GPU 必须自动选 CU 最高的 paid@gmail.com
            self.assertEqual(client.pick_best_account(require_cu=True), "paid@gmail.com")
            self.assertEqual(client.pick_best_account(require_cu=True, preferred_email="free@gmail.com"), "free@gmail.com")

            # 1) 优先复用网页端已连好的在线 A100 会话，直接走 exec 不走 run/assign
            exec_calls: list[list[str]] = []

            def fake_run_reuse(email: str, args: list[str], timeout: float = 25.0):
                exec_calls.append(list(args))
                if args == ["sessions"]:
                    return 0, "NAME  GPU  STATUS\nweb-a100-1  A100  running\n"
                if args[0] == "exec":
                    return 0, "OK_REUSED_A100"
                return 1, "unexpected"

            with mock.patch.object(client, "_run_for_account", side_effect=fake_run_reuse):
                res_reuse = client.run_script("print('hi')", gpu="A100", reuse_existing=True)
            self.assertTrue(res_reuse["ok"])
            self.assertEqual(res_reuse["reused_session"], "web-a100-1")
            self.assertEqual(exec_calls[1][0], "exec")

            # 2) 无在线会话时：A100 503 -> L4 503 -> T4 成功，且 L4 省略 --high-mem
            invoked: list[tuple[str, list[str]]] = []

            def fake_run_for_account(email: str, args: list[str], timeout: float = 25.0):
                if args == ["sessions"]:
                    return 0, "[colab] No active sessions found on server."
                invoked.append((email, list(args)))
                if "A100" in args:
                    return 1, "503 Service Unavailable"
                if "L4" in args:
                    return 1, "Assignment request failed; 503"
                return 0, "OK_T4"

            with mock.patch.object(client, "_run_for_account", side_effect=fake_run_for_account):
                res = client.run_script(
                    "print('hi')",
                    gpu="A100",
                    high_mem=True,
                    fallback_gpus=("L4", "T4"),
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["email"], "paid@gmail.com")
            self.assertEqual(res["gpu_used"], "T4")
            self.assertEqual(len(invoked), 3)
            self.assertIn("--high-mem", invoked[0][1])  # A100 带 --high-mem
            self.assertNotIn("--high-mem", invoked[1][1])  # L4 省略 --high-mem
            self.assertIn("--high-mem", invoked[2][1])  # T4 带 --high-mem

    def test_talking_head_models_unit_and_v1_videos_e2e(self):
        import time

        tiny_png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nFAKEPNG").decode("ascii")
        tiny_wav = "data:audio/wav;base64," + base64.b64encode(b"RIFF____WAVEfmt ").decode("ascii")

        # 0. upscale-rife 脚本已升级为 spandrel RealESRGAN_x2plus（不再依赖 basicsr）
        up_script = colab_studio.build_upscale_rife_script(base64.b64encode(b"MP4").decode("ascii"))
        self.assertIn("spandrel", up_script)
        self.assertIn("RealESRGAN_x2plus.pth", up_script)
        self.assertNotIn("basicsr", up_script)

        # 1. 参数校验：缺少参考音频返回错误
        fake_h3 = _FakeColabClient({"video_b64": base64.b64encode(b"H3_MP4").decode("ascii"), "engine": "minimax-h3"})
        colab_studio.set_colab_client(fake_h3)
        bad_res = colab_studio.execute_colab_task("video", "colab/talking-minimax-h3", {"images": [tiny_png]})
        self.assertFalse(bad_res["ok"])
        self.assertIn("驱动音频", bad_res["error"])

        # 2. MiniMax-H3 单元测试（默认 A100 + high_mem=True + reuse_existing=True + /free 防 OOM + AUTOGROW）
        r_h3 = colab_studio.execute_colab_task(
            "video",
            "colab/talking-minimax-h3",
            {"images": [tiny_png], "reference_audio": tiny_wav, "prompt": "natural talking"},
        )
        self.assertTrue(r_h3["ok"])
        self.assertTrue(r_h3["videos"][0].startswith("data:video/mp4;base64,"))
        self.assertEqual(fake_h3.calls[0]["gpu"], "A100")
        self.assertTrue(fake_h3.calls[0]["high_mem"])
        self.assertTrue(fake_h3.calls[0]["reuse_existing"])
        self.assertIn('api_post("/free"', fake_h3.calls[0]["script"])
        self.assertIn("AUTOGROW", fake_h3.calls[0]["script"])

        # 3. Sonic 单元测试（默认 T4 秒开 + 内置 spandrel 2x 超分）
        fake_sn = _FakeColabClient({"video_b64": base64.b64encode(b"SONIC_MP4").decode("ascii"), "engine": "sonic+spandrel"})
        colab_studio.set_colab_client(fake_sn)
        r_sn = colab_studio.execute_colab_task(
            "video",
            "colab/talking-sonic",
            {"images": [tiny_png], "reference_audio": tiny_wav},
        )
        self.assertTrue(r_sn["ok"])
        self.assertEqual(fake_sn.calls[0]["gpu"], "T4")
        self.assertIn("spandrel", fake_sn.calls[0]["script"])

        # 4. 端到端测试：通过 v1_gateway.create_task("video", ...) + get_task 完整走完 /v1/videos 链路
        bad_req = v1_gateway.create_task(
            "video",
            {"model": "colab/talking-minimax-h3", "prompt": "no image"},
            [],
            lambda _: "",
        )
        self.assertEqual(bad_req["status"], 400)

        created = v1_gateway.create_task(
            "video",
            {
                "model": "colab/talking-sonic",
                "image": tiny_png,
                "reference_audio": tiny_wav,
                "prompt": "geek talking",
            },
            [],
            lambda _: "",
        )
        self.assertEqual(created["status"], 200)
        tid = created["body"]["id"]
        final_pub = None
        for _ in range(40):
            final_pub = v1_gateway.get_task(tid, "video")
            if final_pub["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.05)
        self.assertIsNotNone(final_pub)
        self.assertEqual(final_pub["status"], "succeeded")
        self.assertTrue(final_pub["videos"][0].startswith("data:video/mp4;base64,"))


if __name__ == "__main__":
    unittest.main()
