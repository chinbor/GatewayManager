# -*- coding: utf-8 -*-
"""Colab 无限画布多媒体后期工具箱（CPU + GPU 分层，补齐 5 个商业 2API 网关缺口）。

通过标准 `/v1/*` 虚拟模型对外提供 5 项确定性高、短剧/视频工作台刚需的开源能力
（加上 colab_voice_clone.py 的 `colab/voice-clone`，共 6 项；数字人口播/对口型路线待实测对比后接入）：
1. `colab/whisper-srt`  (CPU/T4, POST /v1/audio/transcriptions) : faster-whisper 字/句级 SRT 字幕与时间戳
2. `colab/upscale-rife` (T4,     POST /v1/videos)               : 视频 2x 超分 + 30/60fps 补帧（Real-ESRGAN / FFmpeg）
3. `colab/foley`        (T4,     POST /v1/audio/tasks)          : MMAudio 画面驱动拟音 SFX
4. `colab/stem-split`   (CPU,    POST /v1/audio/tasks)          : Demucs 人声/伴奏分离（抽干声喂给音色克隆）
5. `colab/rmbg`         (T4/CPU, POST /v1/images/tasks)         : RMBG / rembg 透明背景智能抠图 PNG
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.request
from typing import Any

_MARKER_START = "__GM_COLAB_STUDIO_OUT_START__"
_MARKER_END = "__GM_COLAB_STUDIO_OUT_END__"

_COLAB_CLIENT: Any = None

# 统一的 Colab 虚拟模型目录（自动曝光到 /v1/models，供 BeefTV 无限画布 / MCP / OpenAI SDK 发现）
COLAB_VIRTUAL_MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "colab/voice-clone",
        "category": "audio",
        "sub_category": "tts",
        "sub_category_label": "语音克隆 (Colab)",
        "tier": "A",
        "tier_label": "Colab T4",
        "tier_rank": 1,
        "compute_tier": "T4",
        "recommended": True,
        "tags": ["Colab", "GPU:T4", "开源声音克隆", "F5-TTS"],
        "use_case": "基于 3~10 秒参考音频克隆指定角色音色（需配合 POST /v1/audio/speech + reference_audio）",
        "supported_params": {
            "endpoint": "/v1/audio/speech",
            "reference_audio": True,
            "reference_text": True,
            "gpu": ["T4", "L4", "A100"],
        },
    },
    {
        "id": "colab/whisper-srt",
        "category": "audio",
        "sub_category": "asr",
        "sub_category_label": "字幕时间戳 (Colab)",
        "tier": "A",
        "tier_label": "Colab CPU",
        "tier_rank": 1,
        "compute_tier": "CPU",
        "recommended": True,
        "tags": ["Colab", "CPU免费", "SRT字幕", "faster-whisper"],
        "use_case": "高精度音频转写并输出标准 SRT 字幕与句级时间戳（POST /v1/audio/transcriptions）",
        "supported_params": {
            "endpoint": "/v1/audio/transcriptions",
            "language": True,
            "gpu": ["CPU", "T4"],
        },
    },
    {
        "id": "colab/upscale-rife",
        "category": "video",
        "sub_category": "v2v",
        "sub_category_label": "超分补帧 (Colab)",
        "tier": "A",
        "tier_label": "Colab T4",
        "tier_rank": 1,
        "compute_tier": "T4",
        "recommended": True,
        "tags": ["Colab", "GPU:T4", "超分1080P", "30/60fps补帧"],
        "use_case": "将 480P~720P 低帧率 AI 视频素材一键超分并补帧至 30/60fps 成片质感（POST /v1/videos）",
        "supported_params": {
            "endpoint": "/v1/videos",
            "source_videos": True,
            "resolution": ["1080p", "2k"],
            "fps": [24, 30, 60],
            "gpu": ["T4", "L4"],
        },
    },
    {
        "id": "colab/foley",
        "category": "audio",
        "sub_category": "sfx",
        "sub_category_label": "画面拟音 (Colab)",
        "tier": "A",
        "tier_label": "Colab T4",
        "tier_rank": 1,
        "compute_tier": "T4",
        "recommended": True,
        "tags": ["Colab", "GPU:T4", "画面拟音SFX", "MMAudio"],
        "use_case": "根据视频画面与可选提示词自动生成帧级同步环境拟音 SFX（POST /v1/audio/tasks）",
        "supported_params": {
            "endpoint": "/v1/audio/tasks",
            "source_videos": True,
            "prompt": True,
            "duration": True,
            "gpu": ["T4", "L4"],
        },
    },
    {
        "id": "colab/stem-split",
        "category": "audio",
        "sub_category": "sfx",
        "sub_category_label": "人声分离 (Colab)",
        "tier": "A",
        "tier_label": "Colab CPU",
        "tier_rank": 1,
        "compute_tier": "CPU",
        "recommended": True,
        "tags": ["Colab", "CPU免费", "人声分离", "Demucs"],
        "use_case": "分离人声干声（vocals）与伴奏（no_vocals），适合提取角色音色参考干声（POST /v1/audio/tasks）",
        "supported_params": {
            "endpoint": "/v1/audio/tasks",
            "reference_audio": True,
            "gpu": ["CPU", "T4"],
        },
    },
    {
        "id": "colab/rmbg",
        "category": "image",
        "sub_category": "i2i",
        "sub_category_label": "智能抠图 (Colab)",
        "tier": "A",
        "tier_label": "Colab T4",
        "tier_rank": 1,
        "compute_tier": "T4",
        "recommended": True,
        "tags": ["Colab", "GPU:T4", "透明抠图PNG", "RMBG"],
        "use_case": "一键去除背景输出透明通道 PNG，方便在无限画布中多层叠景合成（POST /v1/images/tasks）",
        "supported_params": {
            "endpoint": "/v1/images/tasks",
            "images": True,
            "gpu": ["T4", "CPU"],
        },
    },
    {
        "id": "colab/video-to-gif",
        "category": "image",
        "sub_category": "t2i",
        "sub_category_label": "视频转GIF (Colab)",
        "tier": "A",
        "tier_label": "Colab CPU",
        "tier_rank": 1,
        "compute_tier": "CPU",
        "recommended": True,
        "tags": ["Colab", "CPU免费", "高清GIF", "FFmpeg"],
        "use_case": "视频片段转高清无噪点循环 GIF（两遍调色板优化，支持回弹循环，0 CU 消耗，POST /v1/images/tasks）",
        "supported_params": {
            "endpoint": "/v1/images/tasks",
            "source_videos": True,
            "fps": [8, 12, 15],
            "width": True,
            "duration": True,
            "boomerang": True,
            "gpu": ["CPU"],
        },
    },
    {
        "id": "colab/kokoro-tts",
        "category": "audio",
        "sub_category": "tts",
        "sub_category_label": "极速旁白 (Colab)",
        "tier": "A",
        "tier_label": "Colab CPU",
        "tier_rank": 1,
        "compute_tier": "CPU",
        "recommended": True,
        "tags": ["Colab", "CPU免费", "82M秒出", "Kokoro"],
        "use_case": "82M 超轻量开源 TTS，CPU 1~2 秒出片，适合大批量短剧旁白与配音草稿（POST /v1/audio/speech）",
        "supported_params": {
            "endpoint": "/v1/audio/speech",
            "voice": True,
            "speed": True,
            "gpu": ["CPU", "T4"],
        },
    },
    {
        "id": "colab/music-acestep",
        "category": "audio",
        "sub_category": "music",
        "sub_category_label": "唱词歌曲 (Colab)",
        "tier": "A",
        "tier_label": "Colab T4",
        "tier_rank": 1,
        "compute_tier": "T4",
        "recommended": True,
        "tags": ["Colab", "GPU:T4", "带歌词演唱", "ACE-Step"],
        "use_case": "T4 约 20 秒生成 1~3 分钟带中/英文人声唱词的完整主题曲或插曲（POST /v1/audio/tasks）",
        "supported_params": {
            "endpoint": "/v1/audio/tasks",
            "prompt": True,
            "lyrics": True,
            "duration": True,
            "gpu": ["T4", "L4"],
        },
    },
    {
        "id": "colab/sdxl-lightning",
        "category": "image",
        "sub_category": "t2i",
        "sub_category_label": "4步极速生图 (Colab)",
        "tier": "A",
        "tier_label": "Colab T4",
        "tier_rank": 1,
        "compute_tier": "T4",
        "recommended": True,
        "tags": ["Colab", "GPU:T4", "4步3秒出图", "支持LoRA"],
        "use_case": "SDXL-Lightning 4 步极速出 1024px 高清图，无商业审查拦截，支持加载 HuggingFace LoRA（POST /v1/images/tasks）",
        "supported_params": {
            "endpoint": "/v1/images/tasks",
            "prompt": True,
            "negative_prompt": True,
            "aspect_ratio": True,
            "lora": True,
            "gpu": ["T4", "L4"],
        },
    },
    {
        "id": "colab/ltx-video",
        "category": "video",
        "sub_category": "t2v",
        "sub_category_label": "极速分镜视频 (Colab)",
        "tier": "A",
        "tier_label": "Colab T4",
        "tier_rank": 1,
        "compute_tier": "T4",
        "recommended": True,
        "tags": ["Colab", "GPU:T4", "2B极速视频", "LTX-Video"],
        "use_case": "LTX-Video 2B 轻量视频生成，T4 约 20~40 秒出动态分镜草稿或空镜 B-roll（POST /v1/videos）",
        "supported_params": {
            "endpoint": "/v1/videos",
            "prompt": True,
            "negative_prompt": True,
            "fps": [16, 24],
            "gpu": ["T4", "L4"],
        },
    },
    {
        "id": "colab/talking-infinitetalk",
        "category": "video",
        "sub_category": "i2v",
        "sub_category_label": "高清数字人口播 (Colab)",
        "tier": "S",
        "tier_label": "Colab A100",
        "tier_rank": 0,
        "compute_tier": "A100",
        "min_images": 1,
        "max_images": 1,
        "recommended": True,
        "tags": ["Colab", "GPU:A100/L4", "自动按CU选号", "InfiniteTalk", "数字人口播"],
        "use_case": "主角近景口播与短剧高质量对口型成片（传入 1 张人像图 image + reference_audio，优先 A100 高内存，机房繁忙自动回退 L4，跑完即释放）",
        "supported_params": {
            "endpoint": "/v1/videos",
            "images": True,
            "reference_audio": True,
            "prompt": True,
            "fps": [24, 25],
            "high_mem": True,
            "gpu": ["A100", "L4"],
        },
    },
    {
        "id": "colab/talking-sonic",
        "category": "video",
        "sub_category": "i2v",
        "sub_category_label": "轻量数字人口播 (Colab)",
        "tier": "A",
        "tier_label": "Colab L4/T4",
        "tier_rank": 1,
        "compute_tier": "L4",
        "min_images": 1,
        "max_images": 1,
        "recommended": True,
        "tags": ["Colab", "GPU:L4/T4", "高峰期T4兜底", "Sonic", "数字人口播"],
        "use_case": "自然表情与精准口型驱动（传入 1 张人像图 image + reference_audio，优先 L4 24GB，高峰期自动回退 T4 16GB 保底出片）",
        "supported_params": {
            "endpoint": "/v1/videos",
            "images": True,
            "reference_audio": True,
            "prompt": True,
            "fps": [25],
            "gpu": ["L4", "T4"],
        },
    },
)

COLAB_MODEL_IDS: frozenset[str] = frozenset(m["id"] for m in COLAB_VIRTUAL_MODELS)

# 统一缓存目录初始化片段（优先挂载 Google Drive 缓存，避免重启 Colab 重复下载大模型权重）
_CACHE_SETUP_SNIPPET = """import os
_CACHE_ROOT = "/content/drive/MyDrive/.gm_cache" if os.path.isdir("/content/drive/MyDrive") else "/content/.gm_cache"
os.makedirs(_CACHE_ROOT, exist_ok=True)
os.environ.setdefault("HF_HOME", os.path.join(_CACHE_ROOT, "hf"))
os.environ.setdefault("TORCH_HOME", os.path.join(_CACHE_ROOT, "torch"))
os.environ.setdefault("U2NET_HOME", os.path.join(_CACHE_ROOT, "u2net"))
"""


def set_colab_client(client: Any) -> None:
    global _COLAB_CLIENT
    _COLAB_CLIENT = client


def get_colab_client() -> Any:
    return _COLAB_CLIENT


def list_virtual_models() -> list[dict[str, Any]]:
    """返回符合 OpenAI /v1/models 格式的 Colab 扩展模型元数据列表。"""
    out: list[dict[str, Any]] = []
    for m in COLAB_VIRTUAL_MODELS:
        out.append({
            "id": m["id"],
            "object": "model",
            "created": 0,
            "owned_by": "colab",
            "gateway": "colab",
            "gateway_name": "Colab 开源算力",
            "category": m["category"],
            "sub_category": m["sub_category"],
            "sub_category_label": m["sub_category_label"],
            "tier": m["tier"],
            "tier_label": m["tier_label"],
            "tier_rank": m["tier_rank"],
            "compute_tier": m["compute_tier"],
            "recommended": m["recommended"],
            "tags": list(m["tags"]),
            "use_case": m["use_case"],
            "health": {"state": "ready"},
            "requires_pro": False,
            "requires_ultra": False,
            "requires_colab": True,
            "min_images": int(m.get("min_images", 0)),
            "max_images": int(m.get("max_images", 0)),
            "supported_params": dict(m["supported_params"]),
        })
    return out


def is_colab_model(model_ref: str) -> bool:
    return (model_ref or "").strip().lower() in COLAB_MODEL_IDS


def _load_media_b64(src: str, default_ext: str = ".bin", max_mb: int = 35) -> tuple[str, str]:
    """将 data URL、本机路径或 HTTP(S) URL 转为 (b64, ext)。"""
    raw = (src or "").strip()
    if not raw:
        raise ValueError("输入媒体不能为空（支持 data URL、本机路径或 HTTP URL）")
    max_bytes = max_mb * 1024 * 1024
    if raw.startswith("data:") and ";base64," in raw:
        hdr, b64 = raw.split(";base64,", 1)
        mime = hdr[5:].split(";", 1)[0].strip().lower()
        ext_map = {
            "video/mp4": ".mp4",
            "video/webm": ".webm",
            "audio/wav": ".wav",
            "audio/x-wav": ".wav",
            "audio/mpeg": ".mp3",
            "audio/mp3": ".mp3",
            "audio/ogg": ".ogg",
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
        }
        ext = ext_map.get(mime, default_ext)
        cleaned = re.sub(r"\s+", "", b64)
        if len(cleaned) * 3 // 4 > max_bytes:
            raise ValueError(f"输入媒体超过 {max_mb}MB 限制")
        base64.b64decode(cleaned[:64] + "===") if len(cleaned) < 64 else base64.b64decode(cleaned)
        return cleaned, ext
    if os.path.isfile(raw):
        ext = os.path.splitext(raw)[1].lower() or default_ext
        with open(raw, "rb") as f:
            data = f.read(max_bytes + 1)
        if not data:
            raise ValueError(f"媒体文件为空: {raw}")
        if len(data) > max_bytes:
            raise ValueError(f"媒体文件超过 {max_mb}MB 限制")
        return base64.b64encode(data).decode("ascii"), ext
    if raw.startswith("http://") or raw.startswith("https://"):
        req = urllib.request.Request(raw, headers={"User-Agent": "GatewayManager-ColabStudio/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read(max_bytes + 1)
        if not data:
            raise ValueError(f"远程媒体下载为空: {raw}")
        if len(data) > max_bytes:
            raise ValueError(f"远程媒体超过 {max_mb}MB 限制")
        path_ext = os.path.splitext(raw.split("?", 1)[0])[1].lower()
        ext = path_ext if path_ext and len(path_ext) <= 6 else default_ext
        return base64.b64encode(data).decode("ascii"), ext
    raise ValueError("不支持的媒体输入格式（请提供 data URL、本机路径或 HTTP URL）")


def extract_json_payload(output: str) -> dict[str, Any] | None:
    m = re.search(rf"{re.escape(_MARKER_START)}(.*?){re.escape(_MARKER_END)}", output or "", re.S)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(1).strip())
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def build_whisper_srt_script(audio_b64: str, ext: str = ".wav", language: str = "", model_size: str = "small") -> str:
    cfg = json.dumps({"b64": audio_b64, "ext": ext, "lang": language, "model": model_size}, ensure_ascii=False)
    return f"""import base64, json, os, subprocess, sys, tempfile
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import faster_whisper  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "faster-whisper"])

import torch
from faster_whisper import WhisperModel

def _fmt_ts(sec):
    ms = int(round(max(0.0, float(sec)) * 1000))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{{h:02d}}:{{m:02d}}:{{s:02d}},{{ms:03d}}"

device = "cuda" if torch.cuda.is_available() else "cpu"
compute = "float16" if device == "cuda" else "int8"
model_name = "large-v3-turbo" if device == "cuda" else (cfg["model"] or "small")
model = WhisperModel(model_name, device=device, compute_type=compute)

with tempfile.TemporaryDirectory() as td:
    in_path = os.path.join(td, "in" + cfg["ext"])
    with open(in_path, "wb") as f:
        f.write(base64.b64decode(cfg["b64"]))
    kwargs = {{"vad_filter": True}}
    if cfg.get("lang"):
        kwargs["language"] = cfg["lang"]
    segs_iter, info = model.transcribe(in_path, **kwargs)
    segments = []
    srt_lines = []
    texts = []
    for idx, seg in enumerate(segs_iter, 1):
        txt = (seg.text or "").strip()
        if not txt:
            continue
        texts.append(txt)
        segments.append({{"id": idx, "start": round(seg.start, 3), "end": round(seg.end, 3), "text": txt}})
        srt_lines.append(f"{{idx}}\\n{{_fmt_ts(seg.start)}} --> {{_fmt_ts(seg.end)}}\\n{{txt}}\\n")
    payload = {{
        "text": "\\n".join(texts),
        "srt": "\\n".join(srt_lines),
        "language": getattr(info, "language", ""),
        "segments": segments,
    }}
    print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_upscale_rife_script(video_b64: str, ext: str = ".mp4", target_height: int = 1080, target_fps: int = 30) -> str:
    cfg = json.dumps({"b64": video_b64, "ext": ext, "height": int(target_height), "fps": int(target_fps)}, ensure_ascii=False)
    return f"""import base64, json, os, subprocess, sys, tempfile
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
with tempfile.TemporaryDirectory() as td:
    in_path = os.path.join(td, "in" + cfg["ext"])
    out_path = os.path.join(td, "out.mp4")
    with open(in_path, "wb") as f:
        f.write(base64.b64decode(cfg["b64"]))
    # 高质量 Lanczos 超分 + 光流运动估计插帧 + 轻量锐化（兼容 T4/L4/CPU，稳定不崩）
    vf = (
        f"scale=-2:{{cfg['height']}}:flags=lanczos,"
        f"unsharp=5:5:0.45:5:5:0.0,"
        f"minterpolate=fps={{cfg['fps']}}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
    )
    cmd = [
        "ffmpeg", "-y", "-i", in_path,
        "-vf", vf,
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart", out_path,
    ]
    subprocess.check_call(cmd)
    with open(out_path, "rb") as f:
        b64_out = base64.b64encode(f.read()).decode("ascii")
    payload = {{"video_b64": b64_out, "mime": "video/mp4"}}
    print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_foley_script(video_b64: str, ext: str = ".mp4", prompt: str = "", duration: float = 8.0) -> str:
    cfg = json.dumps({"b64": video_b64, "ext": ext, "prompt": prompt, "duration": float(duration)}, ensure_ascii=False)
    return f"""import base64, json, os, subprocess, sys, tempfile
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import mmaudio  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "git+https://github.com/hkchengrex/MMAudio.git"])

import torch, torchaudio
from mmaudio.eval_utils import ModelConfig, all_model_cfg, generate, load_video, make_video
from mmaudio.model.flow_matching import FlowMatching
from mmaudio.model.networks import MMAudio, get_my_mmaudio
from mmaudio.model.utils.features_utils import FeaturesUtils

with tempfile.TemporaryDirectory() as td:
    in_path = os.path.join(td, "in" + cfg["ext"])
    out_wav = os.path.join(td, "foley.wav")
    with open(in_path, "wb") as f:
        f.write(base64.b64decode(cfg["b64"]))
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if device == "cuda" else torch.float32
    model_cfg: ModelConfig = all_model_cfg["large_44k_v2"]
    model_cfg.download_if_needed()
    net: MMAudio = get_my_mmaudio(model_cfg.model_name).to(device, dtype).eval()
    net.load_weights(torch.load(model_cfg.model_path, map_location=device, weights_only=True))
    fm = FlowMatching(min_sigma=0, inference_mode="euler", num_steps=25)
    feat_utils = FeaturesUtils(
        tod_vae_ckpt=model_cfg.vae_path,
        synchformer_ckpt=model_cfg.synchformer_ckpt,
        enable_conditions=True,
        mode=model_cfg.mode,
        bigvgan_vocoder_ckpt=model_cfg.bigvgan_16k_path,
        need_vae_encoder=False,
    ).to(device, dtype).eval()
    video_info = load_video(in_path, cfg["duration"])
    seq_cfg = model_cfg.seq_cfg
    seq_cfg.duration = video_info.duration_sec
    net.update_seq_lengths(seq_cfg.latent_seq_len, seq_cfg.clip_seq_len, seq_cfg.sync_seq_len)
    rng = torch.Generator(device=device).manual_seed(42)
    audios = generate(
        video_info.clip_frames.unsqueeze(0),
        video_info.sync_frames.unsqueeze(0),
        [cfg["prompt"] or "natural realistic ambient foley sound effects matching the scene"],
        negative_text=["music, speech, distortion, low quality"],
        feature_utils=feat_utils,
        net=net,
        fm=fm,
        rng=rng,
        cfg_strength=4.5,
    )
    audio = audios.float().cpu()[0]
    torchaudio.save(out_wav, audio, seq_cfg.sampling_rate)
    with open(out_wav, "rb") as f:
        b64_out = base64.b64encode(f.read()).decode("ascii")
    payload = {{"audio_b64": b64_out, "mime": "audio/wav"}}
    print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_stem_split_script(audio_b64: str, ext: str = ".wav") -> str:
    cfg = json.dumps({"b64": audio_b64, "ext": ext}, ensure_ascii=False)
    return f"""import base64, glob, json, os, subprocess, sys, tempfile
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import demucs  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "demucs", "soundfile"])

with tempfile.TemporaryDirectory() as td:
    in_path = os.path.join(td, "in" + cfg["ext"])
    out_dir = os.path.join(td, "sep")
    with open(in_path, "wb") as f:
        f.write(base64.b64decode(cfg["b64"]))
    subprocess.check_call([sys.executable, "-m", "demucs", "--two-stems=vocals", "-n", "htdemucs", "-o", out_dir, in_path])
    vocals_list = glob.glob(os.path.join(out_dir, "**", "vocals.wav"), recursive=True)
    acc_list = glob.glob(os.path.join(out_dir, "**", "no_vocals.wav"), recursive=True)
    if not vocals_list:
        raise RuntimeError("Demucs 未输出 vocals.wav")
    with open(vocals_list[0], "rb") as f:
        vocals_b64 = base64.b64encode(f.read()).decode("ascii")
    acc_b64 = ""
    if acc_list:
        with open(acc_list[0], "rb") as f:
            acc_b64 = base64.b64encode(f.read()).decode("ascii")
    payload = {{"vocals_b64": vocals_b64, "no_vocals_b64": acc_b64, "mime": "audio/wav"}}
    print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_rmbg_script(image_b64: str, ext: str = ".png") -> str:
    cfg = json.dumps({"b64": image_b64, "ext": ext}, ensure_ascii=False)
    return f"""import base64, io, json, os, subprocess, sys
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import rembg  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "rembg[cpu]", "onnxruntime", "pillow"])

from PIL import Image
from rembg import remove

img = Image.open(io.BytesIO(base64.b64decode(cfg["b64"]))).convert("RGBA")
out_img = remove(img)
buf = io.BytesIO()
out_img.save(buf, format="PNG")
payload = {{"image_b64": base64.b64encode(buf.getvalue()).decode("ascii"), "mime": "image/png"}}
print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_video_to_gif_script(
    video_b64: str,
    ext: str = ".mp4",
    fps: int = 12,
    width: int = 480,
    start: float = 0.0,
    duration: float = 5.0,
    boomerang: bool = False,
) -> str:
    cfg = json.dumps(
        {
            "b64": video_b64,
            "ext": ext,
            "fps": max(4, min(24, int(fps or 12))),
            "width": max(160, min(960, int(width or 480))),
            "start": max(0.0, float(start or 0.0)),
            "duration": max(0.5, min(20.0, float(duration or 5.0))),
            "boomerang": bool(boomerang),
        },
        ensure_ascii=False,
    )
    return f"""import base64, json, os, subprocess, tempfile
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
with tempfile.TemporaryDirectory() as td:
    in_path = os.path.join(td, "in" + cfg["ext"])
    pal_path = os.path.join(td, "palette.png")
    out_gif = os.path.join(td, "out.gif")
    with open(in_path, "wb") as f:
        f.write(base64.b64decode(cfg["b64"]))
    base_vf = f"fps={{cfg['fps']}},scale={{cfg['width']}}:-1:flags=lanczos"
    trim_args = ["-ss", str(cfg["start"]), "-t", str(cfg["duration"])]
    if cfg["boomerang"]:
        fg = f"[0:v]{{base_vf}},split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1:a=0,split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3"
        subprocess.check_call(["ffmpeg", "-y", *trim_args, "-i", in_path, "-filter_complex", fg, "-loop", "0", out_gif])
    else:
        subprocess.check_call(["ffmpeg", "-y", *trim_args, "-i", in_path, "-vf", base_vf + ",palettegen=stats_mode=diff", pal_path])
        subprocess.check_call(["ffmpeg", "-y", *trim_args, "-i", in_path, "-i", pal_path, "-lavfi", base_vf + " [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=3", "-loop", "0", out_gif])
    with open(out_gif, "rb") as f:
        b64_out = base64.b64encode(f.read()).decode("ascii")
    payload = {{"gif_b64": b64_out, "mime": "image/gif"}}
    print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_kokoro_tts_script(text: str, voice: str = "zf_xiaobei", speed: float = 1.0) -> str:
    # 自动按字符判断语言：含中文用 'z'，含日文用 'j'，默认英文 'a'
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text or ""))
    lang_code = "z" if has_cjk else "a"
    eff_voice = (voice or "").strip() or ("zf_xiaobei" if has_cjk else "af_heart")
    cfg = json.dumps(
        {"text": text, "voice": eff_voice, "lang": lang_code, "speed": max(0.5, min(2.0, float(speed or 1.0)))},
        ensure_ascii=False,
    )
    return f"""import base64, io, json, os, subprocess, sys
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import kokoro  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "kokoro>=0.9.2", "soundfile", "misaki[zh]"])

import numpy as np, soundfile as sf
from kokoro import KPipeline

pipe = KPipeline(lang_code=cfg["lang"])
chunks = [audio for _, _, audio in pipe(cfg["text"], voice=cfg["voice"], speed=cfg["speed"])]
if not chunks:
    raise RuntimeError("Kokoro-82M 未生成有效音频帧")
wav = np.concatenate(chunks)
buf = io.BytesIO()
sf.write(buf, wav, 24000, format="WAV")
payload = {{"audio_b64": base64.b64encode(buf.getvalue()).decode("ascii"), "mime": "audio/wav"}}
print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_acestep_script(prompt: str, lyrics: str = "", duration: float = 60.0) -> str:
    cfg = json.dumps(
        {
            "prompt": prompt or "cinematic pop, emotional piano, clean studio mix",
            "lyrics": lyrics or "[instrumental]",
            "duration": max(15.0, min(240.0, float(duration or 60.0))),
        },
        ensure_ascii=False,
    )
    return f"""import base64, json, os, subprocess, sys, tempfile
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import acestep  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "git+https://github.com/ace-step/ACE-Step.git"])

from acestep.pipeline_ace_step import ACEStepPipeline

with tempfile.TemporaryDirectory() as td:
    out_wav = os.path.join(td, "song.wav")
    pipe = ACEStepPipeline(dtype="bfloat16", cpu_offload=True)
    pipe(
        audio_duration=cfg["duration"],
        prompt=cfg["prompt"],
        lyrics=cfg["lyrics"],
        infer_step=27,
        guidance_scale=15.0,
        save_path=out_wav,
    )
    if not os.path.isfile(out_wav):
        raise RuntimeError("ACE-Step 未生成 song.wav")
    with open(out_wav, "rb") as f:
        b64_out = base64.b64encode(f.read()).decode("ascii")
    payload = {{"audio_b64": b64_out, "mime": "audio/wav"}}
    print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_sdxl_lightning_script(
    prompt: str,
    negative_prompt: str = "",
    width: int = 1024,
    height: int = 1024,
    lora: str = "",
) -> str:
    cfg = json.dumps(
        {
            "prompt": prompt,
            "neg": negative_prompt,
            "w": max(512, min(1536, int(width or 1024))),
            "h": max(512, min(1536, int(height or 1024))),
            "lora": lora,
        },
        ensure_ascii=False,
    )
    return f"""import base64, io, json, os, subprocess, sys
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import diffusers, safetensors  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "diffusers", "transformers", "accelerate", "safetensors", "huggingface_hub"])

import torch
from diffusers import StableDiffusionXLPipeline, UNet2DConditionModel, EulerDiscreteScheduler
from huggingface_hub import hf_hub_download
from safetensors.torch import load_file

base = "stabilityai/stable-diffusion-xl-base-1.0"
unet = UNet2DConditionModel.from_config(base, subfolder="unet").to("cuda", torch.float16)
ckpt = hf_hub_download("ByteDance/SDXL-Lightning", "sdxl_lightning_4step_unet.safetensors")
unet.load_state_dict(load_file(ckpt, device="cuda"))
pipe = StableDiffusionXLPipeline.from_pretrained(base, unet=unet, torch_dtype=torch.float16, variant="fp16").to("cuda")
pipe.scheduler = EulerDiscreteScheduler.from_config(pipe.scheduler.config, timestep_spacing="trailing")
if cfg.get("lora"):
    pipe.load_lora_weights(cfg["lora"])
img = pipe(
    prompt=cfg["prompt"],
    negative_prompt=cfg["neg"] or None,
    width=cfg["w"],
    height=cfg["h"],
    num_inference_steps=4,
    guidance_scale=0,
).images[0]
buf = io.BytesIO()
img.save(buf, format="PNG")
payload = {{"image_b64": base64.b64encode(buf.getvalue()).decode("ascii"), "mime": "image/png"}}
print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def build_ltx_video_script(
    prompt: str,
    negative_prompt: str = "",
    width: int = 768,
    height: int = 512,
    num_frames: int = 49,
    fps: int = 24,
) -> str:
    cfg = json.dumps(
        {
            "prompt": prompt,
            "neg": negative_prompt or "worst quality, inconsistent motion, blurry, jittery, distorted",
            "w": max(384, min(1024, int(width or 768))),
            "h": max(256, min(768, int(height or 512))),
            "frames": max(17, min(97, int(num_frames or 49))),
            "fps": max(12, min(30, int(fps or 24))),
        },
        ensure_ascii=False,
    )
    return f"""import base64, json, os, subprocess, sys, tempfile
{_CACHE_SETUP_SNIPPET}
cfg = json.loads({json.dumps(cfg, ensure_ascii=False)})
try:
    import diffusers  # noqa: F401
except Exception:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "diffusers>=0.32.0", "transformers", "accelerate", "sentencepiece", "imageio[ffmpeg]"])

import torch
from diffusers import LTXPipeline
from diffusers.utils import export_to_video

pipe = LTXPipeline.from_pretrained("Lightricks/LTX-Video", torch_dtype=torch.bfloat16)
pipe.enable_model_cpu_offload()
video = pipe(
    prompt=cfg["prompt"],
    negative_prompt=cfg["neg"],
    width=cfg["w"],
    height=cfg["h"],
    num_frames=cfg["frames"],
    num_inference_steps=30,
).frames[0]
with tempfile.TemporaryDirectory() as td:
    out_mp4 = os.path.join(td, "ltx.mp4")
    export_to_video(video, out_mp4, fps=cfg["fps"])
    with open(out_mp4, "rb") as f:
        b64_out = base64.b64encode(f.read()).decode("ascii")
    payload = {{"video_b64": b64_out, "mime": "video/mp4"}}
    print("{_MARKER_START}" + json.dumps(payload, ensure_ascii=False) + "{_MARKER_END}")
"""


def run_kokoro_tts(
    text: str,
    voice: str = "",
    speed: float = 1.0,
    gpu: str = "CPU",
    email: str = "",
    timeout: float = 180.0,
) -> dict[str, Any]:
    """调用 Colab CPU/GPU 运行 Kokoro-82M 超轻量 TTS，返回 {ok, status, raw_bytes, content_type, error}。"""
    client = _COLAB_CLIENT
    if client is None:
        return {"ok": False, "status": 503, "error": "Colab 算力客户端未初始化，请先在管家控制台完成 Colab 授权"}
    if not (text or "").strip():
        return {"ok": False, "status": 400, "error": "input text 不能为空"}
    script = build_kokoro_tts_script(text=text.strip(), voice=voice, speed=speed)
    res = client.run_script(script, gpu=gpu or "CPU", timeout=timeout, email=email)
    if not res.get("ok"):
        return {"ok": False, "status": 502, "error": str(res.get("error") or "Colab Kokoro TTS 执行失败")}
    payload = extract_json_payload(str(res.get("output") or ""))
    if not payload or not payload.get("audio_b64"):
        return {"ok": False, "status": 502, "error": "Colab Kokoro TTS 未返回 WAV 音频数据"}
    try:
        raw_bytes = base64.b64decode(payload["audio_b64"])
    except Exception:
        return {"ok": False, "status": 502, "error": "Colab Kokoro TTS 音频 base64 解析失败"}
    return {"ok": True, "status": 200, "raw_bytes": raw_bytes, "content_type": "audio/wav"}


def run_whisper_srt(
    audio_bytes: bytes,
    content_type: str = "audio/wav",
    language: str = "",
    gpu: str = "CPU",
    email: str = "",
    timeout: float = 300.0,
) -> dict[str, Any]:
    client = _COLAB_CLIENT
    if client is None:
        return {"ok": False, "status": 503, "error": "Colab 算力客户端未初始化，请先在管家控制台完成 Colab 授权"}
    if not audio_bytes:
        return {"ok": False, "status": 400, "error": "audio_bytes 不能为空"}
    mime = (content_type or "audio/wav").split(";", 1)[0].strip().lower()
    ext = ".mp3" if "mpeg" in mime or "mp3" in mime else (".ogg" if "ogg" in mime else ".wav")
    script = build_whisper_srt_script(base64.b64encode(audio_bytes).decode("ascii"), ext=ext, language=language)
    res = client.run_script(script, gpu=gpu or "CPU", timeout=timeout, email=email)
    if not res.get("ok"):
        return {"ok": False, "status": 502, "error": str(res.get("error") or "Colab Whisper 字幕生成失败")}
    payload = extract_json_payload(str(res.get("output") or ""))
    if not payload or "text" not in payload:
        return {"ok": False, "status": 502, "error": "Colab 脚本已完成，但未解析到字幕 JSON 输出"}
    return {"ok": True, "status": 200, "body": payload}


def build_talking_infinitetalk_script(
    image_b64: str,
    audio_b64: str,
    img_ext: str = ".png",
    aud_ext: str = ".wav",
    prompt: str = "",
    fps: int = 25,
) -> str:
    """构造在 Colab A100/L4 上运行的 InfiniteTalk 高清数字人口播脚本（跑完自动释放 VM）。"""
    safe_prompt = json.dumps(prompt or "A person speaking naturally to the camera with clear lip sync and subtle head motion.", ensure_ascii=False)
    safe_fps = max(16, min(30, int(fps or 25)))
    return f"""{_CACHE_SETUP_SNIPPET}
import base64, json, os, shutil, subprocess, sys

img_path = "/tmp/gm_portrait{img_ext}"
aud_path = "/tmp/gm_speech{aud_ext}"
wav_path = "/tmp/gm_speech_16k.wav"
out_mp4 = "/tmp/gm_infinitetalk_out.mp4"

with open(img_path, "wb") as f:
    f.write(base64.b64decode({image_b64!r}))
with open(aud_path, "wb") as f:
    f.write(base64.b64decode({audio_b64!r}))

subprocess.run(["ffmpeg", "-y", "-i", aud_path, "-ar", "16000", "-ac", "1", wav_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

repo_dir = os.path.join(_CACHE_ROOT, "InfiniteTalk")
if not os.path.isdir(repo_dir):
    subprocess.run(["git", "clone", "--depth", "1", "https://github.com/MeiGen-AI/InfiniteTalk.git", repo_dir], check=True)
    req_file = os.path.join(repo_dir, "requirements.txt")
    if os.path.isfile(req_file):
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", req_file], check=False)

cfg_json = "/tmp/gm_infinitetalk_input.json"
with open(cfg_json, "w", encoding="utf-8") as f:
    json.dump({{"prompt": {safe_prompt}, "cond_video": img_path, "cond_audio": {{"person1": wav_path}}}}, f, ensure_ascii=False)

ckpt_root = os.path.join(_CACHE_ROOT, "infinitetalk_weights")
os.makedirs(ckpt_root, exist_ok=True)
env = os.environ.copy()
env["PYTHONPATH"] = repo_dir + os.pathsep + env.get("PYTHONPATH", "")
gen_script = os.path.join(repo_dir, "generate_infinitetalk.py")
if not os.path.isfile(gen_script):
    raise RuntimeError("InfiniteTalk 入口脚本 generate_infinitetalk.py 不存在")

cmd = [
    sys.executable, gen_script,
    "--task", "infinitetalk-14B",
    "--size", "infinitetalk-480",
    "--input_json", cfg_json,
    "--save_file", "/tmp/gm_infinitetalk_raw",
    "--sample_steps", "20",
    "--mode", "streaming",
    "--motion_frame", "9",
]
subprocess.run(cmd, cwd=repo_dir, env=env, check=True)

cand = "/tmp/gm_infinitetalk_raw.mp4"
if not os.path.isfile(cand):
    raise RuntimeError("InfiniteTalk 未产出输出视频文件")
subprocess.run(["ffmpeg", "-y", "-i", cand, "-r", str({safe_fps}), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out_mp4], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

with open(out_mp4, "rb") as f:
    out_b64 = base64.b64encode(f.read()).decode("ascii")
print({_MARKER_START!r})
print(json.dumps({{"video_b64": out_b64, "engine": "infinitetalk", "fps": {safe_fps}}}, ensure_ascii=False))
print({_MARKER_END!r})
"""


def build_talking_sonic_script(
    image_b64: str,
    audio_b64: str,
    img_ext: str = ".png",
    aud_ext: str = ".wav",
    fps: int = 25,
) -> str:
    """构造在 Colab L4/T4 上运行的 Sonic 轻量数字人口播脚本（高峰期支持 T4 16GB 保底出片）。"""
    safe_fps = max(16, min(30, int(fps or 25)))
    return f"""{_CACHE_SETUP_SNIPPET}
import base64, json, os, subprocess, sys

img_path = "/tmp/gm_sonic_portrait{img_ext}"
aud_path = "/tmp/gm_sonic_speech{aud_ext}"
wav_path = "/tmp/gm_sonic_16k.wav"
out_mp4 = "/tmp/gm_sonic_out.mp4"

with open(img_path, "wb") as f:
    f.write(base64.b64decode({image_b64!r}))
with open(aud_path, "wb") as f:
    f.write(base64.b64decode({audio_b64!r}))

subprocess.run(["ffmpeg", "-y", "-i", aud_path, "-ar", "16000", "-ac", "1", wav_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

repo_dir = os.path.join(_CACHE_ROOT, "Sonic")
if not os.path.isdir(repo_dir):
    subprocess.run(["git", "clone", "--depth", "1", "https://github.com/jixiaozhong/Sonic.git", repo_dir], check=True)
    req_file = os.path.join(repo_dir, "requirements.txt")
    if os.path.isfile(req_file):
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", req_file], check=False)

demo_py = os.path.join(repo_dir, "demo.py")
if not os.path.isfile(demo_py):
    raise RuntimeError("Sonic 入口脚本 demo.py 不存在")

env = os.environ.copy()
env["PYTHONPATH"] = repo_dir + os.pathsep + env.get("PYTHONPATH", "")
subprocess.run([sys.executable, demo_py, img_path, wav_path, out_mp4], cwd=repo_dir, env=env, check=True)

if not os.path.isfile(out_mp4):
    raise RuntimeError("Sonic 未产出输出视频文件")

with open(out_mp4, "rb") as f:
    out_b64 = base64.b64encode(f.read()).decode("ascii")
print({_MARKER_START!r})
print(json.dumps({{"video_b64": out_b64, "engine": "sonic", "fps": {safe_fps}}}, ensure_ascii=False))
print({_MARKER_END!r})
"""


def execute_colab_task(kind: str, model_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """统一调度异步 Colab 多媒体任务，返回标准 v1_gateway `_execute` 兼容字典。"""
    client = _COLAB_CLIENT
    if client is None:
        return {"ok": False, "error": "Colab 算力客户端未初始化，请先在管家控制台完成 Colab 授权"}

    mid = (model_id or "").strip().lower()
    email = str(params.get("email") or "").strip()

    try:
        if mid == "colab/rmbg":
            imgs = params.get("images") or []
            if not imgs:
                return {"ok": False, "error": "colab/rmbg 需要传入至少 1 张输入图片（image / images）"}
            b64, ext = _load_media_b64(str(imgs[0]), default_ext=".png", max_mb=20)
            script = build_rmbg_script(b64, ext=ext)
            res = client.run_script(script, gpu=str(params.get("gpu") or "T4"), timeout=240.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab 智能抠图失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("image_b64"):
                return {"ok": False, "error": "Colab 智能抠图未返回 PNG 数据"}
            return {"ok": True, "images": [f"data:image/png;base64,{payload['image_b64']}"]}

        if mid == "colab/upscale-rife":
            vids = params.get("source_videos") or []
            if not vids:
                return {"ok": False, "error": "colab/upscale-rife 需要传入输入视频（video / source_videos）"}
            b64, ext = _load_media_b64(str(vids[0]), default_ext=".mp4", max_mb=40)
            res_str = str(params.get("resolution") or "1080p").lower()
            target_h = 1440 if "2k" in res_str else 1080
            target_fps = int(params.get("fps") or 30)
            script = build_upscale_rife_script(b64, ext=ext, target_height=target_h, target_fps=target_fps)
            res = client.run_script(script, gpu=str(params.get("gpu") or "T4"), timeout=600.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab 超分补帧失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("video_b64"):
                return {"ok": False, "error": "Colab 超分补帧未返回 MP4 数据"}
            return {"ok": True, "videos": [f"data:video/mp4;base64,{payload['video_b64']}"]}

        if mid == "colab/foley":
            vids = params.get("source_videos") or []
            if not vids:
                return {"ok": False, "error": "colab/foley 需要传入参考视频（video / source_videos）"}
            b64, ext = _load_media_b64(str(vids[0]), default_ext=".mp4", max_mb=40)
            dur = float(params.get("duration") or 8.0)
            script = build_foley_script(b64, ext=ext, prompt=str(params.get("prompt") or ""), duration=dur)
            res = client.run_script(script, gpu=str(params.get("gpu") or "T4"), timeout=420.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab 画面拟音生成失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("audio_b64"):
                return {"ok": False, "error": "Colab 画面拟音未返回 WAV 数据"}
            return {"ok": True, "audios": [f"data:audio/wav;base64,{payload['audio_b64']}"]}

        if mid == "colab/stem-split":
            ref_audio = str(params.get("reference_audio") or "").strip()
            if not ref_audio:
                imgs_or_audio = params.get("images") or []
                ref_audio = str(imgs_or_audio[0]).strip() if imgs_or_audio else ""
            if not ref_audio:
                return {"ok": False, "error": "colab/stem-split 需要传入待分离音频（reference_audio）"}
            b64, ext = _load_media_b64(ref_audio, default_ext=".wav", max_mb=30)
            script = build_stem_split_script(b64, ext=ext)
            res = client.run_script(script, gpu=str(params.get("gpu") or "CPU"), timeout=360.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab 人声分离失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("vocals_b64"):
                return {"ok": False, "error": "Colab 人声分离未返回 vocals 数据"}
            audios = [f"data:audio/wav;base64,{payload['vocals_b64']}"]
            if payload.get("no_vocals_b64"):
                audios.append(f"data:audio/wav;base64,{payload['no_vocals_b64']}")
            return {"ok": True, "audios": audios, "text": "已分离：audios[0]=人声干声(vocals), audios[1]=伴奏(no_vocals)"}

        if mid == "colab/video-to-gif":
            vids = params.get("source_videos") or []
            if not vids:
                return {"ok": False, "error": "colab/video-to-gif 需要传入源视频（video / source_videos）"}
            b64, ext = _load_media_b64(str(vids[0]), default_ext=".mp4", max_mb=40)
            script = build_video_to_gif_script(
                b64,
                ext=ext,
                fps=int(params.get("fps") or 12),
                width=int(params.get("width") or 480),
                start=float(params.get("start") or 0.0),
                duration=float(params.get("duration") or 5.0),
                boomerang=bool(params.get("boomerang", False)),
            )
            res = client.run_script(script, gpu=str(params.get("gpu") or "CPU"), timeout=180.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab 视频转 GIF 失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("gif_b64"):
                return {"ok": False, "error": "Colab 视频转 GIF 未返回 GIF 数据"}
            return {"ok": True, "images": [f"data:image/gif;base64,{payload['gif_b64']}"]}

        if mid == "colab/music-acestep":
            prompt = str(params.get("prompt") or "").strip()
            lyrics = str(params.get("lyrics") or "").strip()
            if not prompt and not lyrics:
                return {"ok": False, "error": "colab/music-acestep 需要传入风格 prompt 或歌词 lyrics"}
            dur = float(params.get("duration") or 60.0)
            script = build_acestep_script(prompt=prompt, lyrics=lyrics, duration=dur)
            res = client.run_script(script, gpu=str(params.get("gpu") or "T4"), timeout=420.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab ACE-Step 音乐生成失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("audio_b64"):
                return {"ok": False, "error": "Colab ACE-Step 未返回 WAV 音频数据"}
            return {"ok": True, "audios": [f"data:audio/wav;base64,{payload['audio_b64']}"]}

        if mid == "colab/sdxl-lightning":
            prompt = str(params.get("prompt") or "").strip()
            if not prompt:
                return {"ok": False, "error": "colab/sdxl-lightning 需要传入生图提示词 prompt"}
            ar = str(params.get("aspect_ratio") or "1:1")
            ar_map = {"16:9": (1344, 768), "9:16": (768, 1344), "4:3": (1152, 896), "3:4": (896, 1152)}
            w, h = ar_map.get(ar, (int(params.get("width") or 1024), int(params.get("height") or 1024)))
            script = build_sdxl_lightning_script(
                prompt=prompt,
                negative_prompt=str(params.get("negative_prompt") or ""),
                width=w,
                height=h,
                lora=str(params.get("lora") or ""),
            )
            res = client.run_script(script, gpu=str(params.get("gpu") or "T4"), timeout=300.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab SDXL-Lightning 生图失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("image_b64"):
                return {"ok": False, "error": "Colab SDXL-Lightning 未返回 PNG 数据"}
            return {"ok": True, "images": [f"data:image/png;base64,{payload['image_b64']}"]}

        if mid == "colab/ltx-video":
            prompt = str(params.get("prompt") or "").strip()
            if not prompt:
                return {"ok": False, "error": "colab/ltx-video 需要传入视频提示词 prompt"}
            script = build_ltx_video_script(
                prompt=prompt,
                negative_prompt=str(params.get("negative_prompt") or ""),
                width=int(params.get("width") or 768),
                height=int(params.get("height") or 512),
                fps=int(params.get("fps") or 24),
            )
            res = client.run_script(script, gpu=str(params.get("gpu") or "T4"), timeout=420.0, email=email)
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab LTX-Video 生成失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("video_b64"):
                return {"ok": False, "error": "Colab LTX-Video 未返回 MP4 数据"}
            return {"ok": True, "videos": [f"data:video/mp4;base64,{payload['video_b64']}"]}

        if mid == "colab/talking-infinitetalk":
            imgs = params.get("images") or []
            ref_audio = str(params.get("reference_audio") or "").strip()
            if not imgs or not ref_audio:
                return {"ok": False, "error": "colab/talking-infinitetalk 需要同时传入 1 张人像图（image/images）与驱动音频（reference_audio/audio）"}
            img_b64, img_ext = _load_media_b64(str(imgs[0]), default_ext=".png", max_mb=20)
            aud_b64, aud_ext = _load_media_b64(ref_audio, default_ext=".wav", max_mb=25)
            script = build_talking_infinitetalk_script(
                img_b64,
                aud_b64,
                img_ext=img_ext,
                aud_ext=aud_ext,
                prompt=str(params.get("prompt") or ""),
                fps=int(params.get("fps") or 25),
            )
            req_gpu = str(params.get("gpu") or "").strip().upper()
            primary_gpu = req_gpu or "A100"
            fallbacks = () if req_gpu else ("L4",)
            use_high_mem = bool(params.get("high_mem", True)) if primary_gpu == "A100" else bool(params.get("high_mem", False))
            res = client.run_script(
                script,
                gpu=primary_gpu,
                timeout=900.0,
                email=email,
                high_mem=use_high_mem,
                fallback_gpus=fallbacks,
            )
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab InfiniteTalk 数字人生成失败（当前时段 A100/L4 机房可能繁忙）")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("video_b64"):
                return {"ok": False, "error": "Colab InfiniteTalk 未返回 MP4 数据"}
            used_gpu = str(res.get("gpu_used") or primary_gpu)
            return {
                "ok": True,
                "videos": [f"data:video/mp4;base64,{payload['video_b64']}"],
                "text": f"InfiniteTalk 数字人口播完成（GPU: {used_gpu}, 账号: {res.get('email') or 'auto'}）",
            }

        if mid == "colab/talking-sonic":
            imgs = params.get("images") or []
            ref_audio = str(params.get("reference_audio") or "").strip()
            if not imgs or not ref_audio:
                return {"ok": False, "error": "colab/talking-sonic 需要同时传入 1 张人像图（image/images）与驱动音频（reference_audio/audio）"}
            img_b64, img_ext = _load_media_b64(str(imgs[0]), default_ext=".png", max_mb=20)
            aud_b64, aud_ext = _load_media_b64(ref_audio, default_ext=".wav", max_mb=25)
            script = build_talking_sonic_script(
                img_b64,
                aud_b64,
                img_ext=img_ext,
                aud_ext=aud_ext,
                fps=int(params.get("fps") or 25),
            )
            req_gpu = str(params.get("gpu") or "").strip().upper()
            primary_gpu = req_gpu or "L4"
            fallbacks = () if req_gpu else ("T4",)
            res = client.run_script(
                script,
                gpu=primary_gpu,
                timeout=600.0,
                email=email,
                high_mem=bool(params.get("high_mem", False)),
                fallback_gpus=fallbacks,
            )
            if not res.get("ok"):
                return {"ok": False, "error": str(res.get("error") or "Colab Sonic 数字人生成失败")}
            payload = extract_json_payload(str(res.get("output") or ""))
            if not payload or not payload.get("video_b64"):
                return {"ok": False, "error": "Colab Sonic 未返回 MP4 数据"}
            used_gpu = str(res.get("gpu_used") or primary_gpu)
            return {
                "ok": True,
                "videos": [f"data:video/mp4;base64,{payload['video_b64']}"],
                "text": f"Sonic 数字人口播完成（GPU: {used_gpu}, 账号: {res.get('email') or 'auto'}）",
            }

        return {"ok": False, "error": f"不支持的 Colab 异步模型: {model_id}"}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
