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


if __name__ == "__main__":
    unittest.main()
