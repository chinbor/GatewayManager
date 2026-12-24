# -*- coding: utf-8 -*-
"""mcp_server.py 单元测试：工具路由、参数透传、JSON-RPC stdio 协议处理。"""
import io
import json
import unittest
from unittest.mock import patch

import mcp_server


class McpServerTests(unittest.TestCase):
    def test_list_models_filters_category_and_recommended(self):
        sample = {
            "data": [
                {"id": "auto/image-best", "category": "image", "is_alias": True, "recommended": True, "tier": "S"},
                {"id": "aistudio2api/gemini-nano-banana-3", "category": "image", "recommended": True, "tier": "S"},
                {"id": "flow2api/old-img", "category": "image", "recommended": False, "tier": "Legacy"},
                {"id": "aistudio2api/lyria-4", "category": "music", "recommended": True, "tier": "S"},
            ]
        }
        with patch.object(mcp_server, "_req_json", return_value=sample):
            res = mcp_server._handle_tool_call("list_models", {"category": "image", "only_recommended": True})
        self.assertEqual(res["count"], 2)
        self.assertEqual([m["id"] for m in res["models"]], ["auto/image-best", "aistudio2api/gemini-nano-banana-3"])

        with patch.object(mcp_server, "_req_json", return_value=sample):
            res_all = mcp_server._handle_tool_call("list_models", {"category": "image", "only_recommended": False})
        self.assertEqual(res_all["count"], 3)

    def test_generate_image_and_video_submit_and_poll(self):
        calls: list[tuple[str, str, dict | None]] = []

        def fake_req(method, path, body=None, timeout=60.0):
            calls.append((method, path, body))
            if method == "POST":
                return {"id": "t-1", "status": "queued"}
            return {"id": "t-1", "status": "succeeded", "images": ["data:image/png;base64,AAA"]}

        with patch.object(mcp_server, "_req_json", side_effect=fake_req), patch("mcp_server.time.sleep"):
            out = mcp_server._handle_tool_call(
                "generate_image",
                {"prompt": "cat", "aspect_ratio": "16:9", "negative_prompt": "blur", "n": 2},
            )
        self.assertEqual(out["status"], "succeeded")
        self.assertEqual(calls[0][1], "/v1/images/tasks")
        self.assertEqual(calls[0][2]["n"], 2)
        self.assertEqual(calls[0][2]["negative_prompt"], "blur")

        calls.clear()
        with patch.object(mcp_server, "_req_json", side_effect=fake_req), patch("mcp_server.time.sleep"):
            mcp_server._handle_tool_call(
                "generate_video",
                {"prompt": "continue", "model": "omni-1.2-flash-extend", "video_media_id": "mid-123"},
            )
        self.assertEqual(calls[0][1], "/v1/videos")
        self.assertEqual(calls[0][2]["video_media_id"], "mid-123")

    def test_generate_music_and_tts_and_unknown_tool(self):
        with patch.object(mcp_server, "_submit_and_poll", return_value={"status": "succeeded"}) as mock_sp:
            mcp_server._handle_tool_call("generate_music", {"prompt": "lofi"})
            self.assertEqual(mock_sp.call_args[0][0], "/v1/audio/tasks")
            self.assertEqual(mock_sp.call_args[0][2]["model"], "auto/music-best")

            mcp_server._handle_tool_call("text_to_speech", {"prompt": "你好", "voice": "Aoede"})
            self.assertEqual(mock_sp.call_args[0][2]["voice"], "Aoede")

        with self.assertRaises(RuntimeError):
            mcp_server._handle_tool_call("not_a_tool", {})

    def test_stdio_jsonrpc_protocol_loop(self):
        reqs = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bad", "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "unknown/method"}),
        ]
        fake_in = io.StringIO("\n".join(reqs) + "\n")
        fake_out = io.StringIO()
        with patch("sys.stdin", fake_in), patch("sys.stdout", fake_out):
            mcp_server.main()

        lines = [json.loads(ln) for ln in fake_out.getvalue().strip().splitlines()]
        self.assertEqual([m["id"] for m in lines], [1, 2, 3, 4])
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "gateway-manager-local")
        self.assertEqual(len(lines[1]["result"]["tools"]), 11)
        self.assertTrue(lines[2]["result"]["isError"])
        self.assertEqual(lines[3]["error"]["code"], -32601)

    def test_materialize_large_media_saves_to_disk_and_transcribe_audio_reads_file(self):
        import base64
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            big_b64 = base64.b64encode(b"\x89PNG" + b"A" * 10000).decode("ascii")
            save_target = os.path.join(td, "out.png")
            res = mcp_server._materialize_large_media(
                {"status": "succeeded", "images": [f"data:image/png;base64,{big_b64}"], "data": [{"b64_json": big_b64}]},
                save_path=save_target,
            )
            self.assertEqual(res["saved_files"], [save_target])
            self.assertEqual(res["images"], [save_target])
            self.assertEqual(res["data"], [])
            self.assertTrue(os.path.isfile(save_target))

            wav_path = os.path.join(td, "sample.wav")
            with open(wav_path, "wb") as f:
                f.write(b"RIFF_WAV_DATA")
            with patch.object(mcp_server, "_req_json", return_value={"text": "测试转写"}) as mock_req:
                out = mcp_server._handle_tool_call("transcribe_audio", {"file_path": wav_path, "prompt": "verbatim"})
            self.assertEqual(out["text"], "测试转写")
            self.assertEqual(mock_req.call_args[0][1], "/v1/audio/transcriptions")
            self.assertTrue(mock_req.call_args[0][2]["file"].startswith("data:audio/"))


if __name__ == "__main__":
    unittest.main()
