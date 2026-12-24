import base64
import unittest

from core import colab_voice_clone, v1_gateway


class _FakeColabClient:
    def __init__(self, wav_bytes: bytes | None = None, ok: bool = True, error: str = ""):
        self.wav_bytes = wav_bytes or (b"RIFF" + b"\x00" * 200)
        self.ok = ok
        self.error = error
        self.last_call = None

    def run_script(self, script_code: str, gpu: str = "", timeout: float = 180.0, email: str = ""):
        self.last_call = {"script": script_code, "gpu": gpu, "timeout": timeout, "email": email}
        if not self.ok:
            return {"ok": False, "error": self.error or "colab error"}
        b64 = base64.b64encode(self.wav_bytes).decode("ascii")
        return {
            "ok": True,
            "output": f"info...\n{colab_voice_clone._MARKER_START}{b64}{colab_voice_clone._MARKER_END}\ndone",
        }


class ColabVoiceCloneTests(unittest.TestCase):
    def tearDown(self):
        colab_voice_clone.set_colab_client(None)

    def test_audio_speech_routes_voice_clone_and_returns_wav(self):
        fake_wav = b"RIFF" + b"WAVEfmt " + b"\x01" * 256
        fake = _FakeColabClient(wav_bytes=fake_wav)
        colab_voice_clone.set_colab_client(fake)

        ref_data_url = "data:audio/wav;base64," + base64.b64encode(b"RIFF" + b"\x00" * 64).decode("ascii")
        res = v1_gateway.audio_speech(
            {
                "model": "colab/voice-clone",
                "input": "你好，这是克隆声线测试。",
                "reference_audio": ref_data_url,
                "reference_text": "参考文本",
                "gpu": "L4",
            },
            services=[],
            get_api_key=lambda _: "",
        )
        self.assertEqual(res["status"], 200)
        self.assertEqual(res["content_type"], "audio/wav")
        self.assertEqual(res["raw_bytes"], fake_wav)
        self.assertEqual(fake.last_call["gpu"], "L4")
        self.assertIn("f5-tts_infer-cli", fake.last_call["script"])

    def test_audio_speech_voice_clone_requires_reference_audio(self):
        colab_voice_clone.set_colab_client(_FakeColabClient())
        res = v1_gateway.audio_speech(
            {"model": "colab/voice-clone", "input": "缺少参考音频"},
            services=[],
            get_api_key=lambda _: "",
        )
        self.assertEqual(res["status"], 400)
        self.assertIn("reference_audio", res["body"]["error"]["message"])


if __name__ == "__main__":
    unittest.main()
