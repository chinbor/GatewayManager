# -*- coding: utf-8 -*-
"""Colab 开源语音克隆 Worker（基于 F5-TTS）。

用于补齐 5 个闭源 2API 网关缺少的“参考音频声音克隆”能力，通过 GatewayManager
标准 `/v1/audio/speech` 端点（model="colab/voice-clone" 或传入 reference_audio）按需在
Colab GPU 上执行推理并返回标准 audio/wav 二进制流。
"""
from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

_MARKER_START = "__GM_CLONE_WAV_B64_START__"
_MARKER_END = "__GM_CLONE_WAV_B64_END__"

_COLAB_CLIENT: Any = None


def set_colab_client(client: Any) -> None:
    global _COLAB_CLIENT
    _COLAB_CLIENT = client


def get_colab_client() -> Any:
    return _COLAB_CLIENT


def _load_reference_audio_b64(ref: str) -> tuple[str, str]:
    """将参考音频（data URL 或本机路径）解析为 (b64_str, ext)。"""
    raw = (ref or "").strip()
    if not raw:
        raise ValueError("reference_audio 不能为空（支持 data:audio/...;base64,... 或本机音频文件路径）")
    if raw.startswith("data:") and ";base64," in raw:
        hdr, b64 = raw.split(";base64,", 1)
        mime = hdr[5:].split(";", 1)[0].strip().lower()
        ext = ".mp3" if "mpeg" in mime or "mp3" in mime else (".ogg" if "ogg" in mime else ".wav")
        # 校验合法 base64
        base64.b64decode(b64[:64] + "===") if len(b64) < 64 else base64.b64decode(b64)
        return b64.strip(), ext
    if os.path.isfile(raw):
        ext = os.path.splitext(raw)[1].lower() or ".wav"
        with open(raw, "rb") as f:
            data = f.read(15 * 1024 * 1024)
        if not data:
            raise ValueError(f"参考音频文件为空: {raw}")
        return base64.b64encode(data).decode("ascii"), ext
    raise ValueError("reference_audio 必须是有效的 data URL 或本机存在的音频文件路径")


def build_f5tts_script(text: str, ref_b64: str, ref_ext: str, ref_text: str = "") -> str:
    """构造自包含的 Colab F5-TTS 语音克隆脚本。"""
    cfg = json.dumps(
        {"text": text, "ref_b64": ref_b64, "ref_ext": ref_ext, "ref_text": ref_text},
        ensure_ascii=False,
    )
    return f"""import base64, json, os, subprocess, sys, tempfile

cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import f5_tts  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "f5-tts", "soundfile"])

with tempfile.TemporaryDirectory() as td:
    ref_path = os.path.join(td, "ref" + cfg["ref_ext"])
    out_path = os.path.join(td, "out.wav")
    with open(ref_path, "wb") as f:
        f.write(base64.b64decode(cfg["ref_b64"]))
    cmd = [
        "f5-tts_infer-cli",
        "--model", "F5TTS_v1_Base",
        "--ref_audio", ref_path,
        "--gen_text", cfg["text"],
        "--output_dir", td,
        "--output_file", "out.wav",
    ]
    if cfg.get("ref_text"):
        cmd.extend(["--ref_text", cfg["ref_text"]])
    subprocess.check_call(cmd)
    if not os.path.isfile(out_path):
        raise RuntimeError("F5-TTS did not generate out.wav")
    with open(out_path, "rb") as f:
        wav_b64 = base64.b64encode(f.read()).decode("ascii")
    print("{_MARKER_START}" + wav_b64 + "{_MARKER_END}")
"""


def extract_wav_bytes_from_output(output: str) -> bytes | None:
    m = re.search(rf"{re.escape(_MARKER_START)}([A-Za-z0-9+/=\s]+){re.escape(_MARKER_END)}", output or "")
    if not m:
        return None
    b64 = re.sub(r"\s+", "", m.group(1))
    try:
        raw = base64.b64decode(b64)
        return raw if len(raw) > 128 else None
    except Exception:
        return None


def synthesize_voice_clone(
    text: str,
    reference_audio: str,
    reference_text: str = "",
    gpu: str = "T4",
    email: str = "",
    timeout: float = 300.0,
) -> dict[str, Any]:
    """调用 ColabClient 在远程 GPU 上执行开源语音克隆，返回 {ok, raw_bytes, content_type, error}。"""
    client = _COLAB_CLIENT
    if client is None:
        return {"ok": False, "status": 503, "error": "Colab 算力客户端未初始化，请先在管家控制台完成 Colab 授权"}
    try:
        ref_b64, ref_ext = _load_reference_audio_b64(reference_audio)
    except ValueError as exc:
        return {"ok": False, "status": 400, "error": str(exc)}

    script = build_f5tts_script(text=text, ref_b64=ref_b64, ref_ext=ref_ext, ref_text=reference_text)
    res = client.run_script(script, gpu=gpu or "T4", timeout=timeout, email=email)
    if not res.get("ok"):
        return {"ok": False, "status": 502, "error": str(res.get("error") or "Colab 语音克隆执行失败")}

    wav_bytes = extract_wav_bytes_from_output(str(res.get("output") or ""))
    if not wav_bytes:
        return {"ok": False, "status": 502, "error": "Colab 脚本已完成，但未解析到输出的 WAV 音频数据"}
    return {"ok": True, "status": 200, "raw_bytes": wav_bytes, "content_type": "audio/wav"}
