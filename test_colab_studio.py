import base64
import json
import unittest
from unittest import mock

from core import colab_studio, v1_gateway


class _FakeColabClient:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls: list[dict] = []

    def run_script(self, script: str, gpu: str = "", timeout: float = 180.0, email: str = ""):
        self.calls.append({"script": script, "gpu": gpu, "timeout": timeout, "email": email})
        encoded = json.dumps(self.payload, ensure_ascii=False)
        return {
            "ok": True,
            "output": f"running...\n{colab_studio._MARKER_START}{encoded}{colab_studio._MARKER_END}\ndone",
        }


class ColabStudioTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
