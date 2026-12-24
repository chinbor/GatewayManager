from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from core import model_health

_MODELS_CACHE_LOCK = threading.Lock()
_MODELS_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
_MODELS_CACHE_TTL = 20.0


def invalidate_models_cache(service_id: str | None = None) -> None:
    """清空单个或全部网关的模型列表缓存（网关重启或更新后立即生效）。"""
    with _MODELS_CACHE_LOCK:
        if service_id:
            _MODELS_CACHE.pop(service_id, None)
        else:
            _MODELS_CACHE.clear()


def _classify_model_meta(service_id: str, model_id: str, desc: str = "") -> dict[str, Any]:
    """
    为每个模型返回精确的模态分类与支持的参数配置：
    category: "image" | "video" | "music" | "audio" | "text"
    """
    mid = model_id.lower()

    # 0. Vids2API（Google Vids 免打码生图/视频/语音网关）
    if service_id == "vids2api":
        if "image" in mid:
            return {
                "id": model_id,
                "desc": desc or "Google Vids 免打码图像模型（支持文生图与编辑）",
                "category": "image",
                "category_label": "图片模型",
                "badge": "文生图 + 编辑",
                "modes_supported": ["文生图 (1~4张)", "图生图编辑"],
                "supports_images": True,
                "min_images": 0,
                "max_images": 1,
                "supports_aspect_ratio": True,
                "aspect_ratios": ["1:1", "16:9", "9:16"],
                "default_aspect_ratio": "1:1",
                "supports_duration": False,
                "durations": [],
                "requires_video_id": False,
                "protocols": ["vids_media"],
                "default_prompt": "一只穿着宇航服的橘猫在月球表面喝咖啡，电影级柔和光影",
            }
        if "speech" in mid or "tts" in mid:
            return {
                "id": model_id,
                "desc": desc or "Google Vids 30 声线 TTS 语音合成（英文）",
                "category": "audio",
                "category_label": "音频 / 语音",
                "badge": "30 声线 TTS",
                "modes_supported": ["英文文本转 WAV 语音"],
                "supports_images": False,
                "min_images": 0,
                "max_images": 0,
                "supports_aspect_ratio": False,
                "aspect_ratios": [],
                "supports_duration": False,
                "durations": [],
                "requires_video_id": False,
                "protocols": ["vids_media"],
                "default_prompt": "Hello from PrismGate and Google Vids.",
            }
        return {
            "id": model_id,
            "desc": desc or "Google Vids 免打码视频模型（3~15秒，720p/1080p，6种模式）",
            "category": "video",
            "category_label": "视频模型",
            "badge": "文/图/多参考/延长/1080p",
            "modes_supported": ["文生视频 (text)", "图生视频 (animate)", "多素材合成 (ingredients)", "视频延长 (extend)"],
            "supports_images": True,
            "min_images": 0,
            "max_images": 4,
            "supports_aspect_ratio": True,
            "aspect_ratios": ["16:9", "9:16"],
            "default_aspect_ratio": "16:9",
            "supports_duration": True,
            "durations": ["3", "5", "8", "10", "15"],
            "default_duration": "5",
            "requires_video_id": False,
            "protocols": ["vids_media"],
            "default_prompt": "海边日落时分，镜头缓缓拉远，海浪轻拍金色沙滩，电影级自然光影",
        }

    # 1. Flow2API 生图/生视频模型
    if service_id == "flow2api":
        if any(k in mid for k in ("image", "imagen", "banana", "svg", "layers", "segments")):
            return {
                "id": model_id,
                "desc": desc or "Google Flow 图像模型",
                "category": "image",
                "category_label": "图片模型",
                "badge": "文生图 + 图生图",
                "modes_supported": ["文生图 (不传图)", "图生图/融合改图 (传 1~5 张参考图)"],
                "supports_images": True,
                "min_images": 0,
                "max_images": 5,
                "image_hint": "可选上传 1~5 张参考图：不传图为「文生图」，上传参考图自动切换为「图生图 / 多图融合」",
                "aspect_ratios": [],
                "durations": [],
                "requires_video_id": False,
                "protocols": ["chat_completions", "gemini_native"],
                "default_prompt": "watercolor illustration of a cozy rainy street in London, warm café lights",
            }
        if ("_i2v" in mid or "-i2v" in mid) or "interpolation" in mid:
            return {
                "id": model_id,
                "desc": desc or "Veo 3.1 图生视频 / 首尾帧模型",
                "category": "video",
                "category_label": "视频模型",
                "badge": "图生视频 / 首尾帧 (I2V)",
                "modes_supported": ["单图首帧生视频 (传 1 张图)", "首尾帧插值生视频 (传 2 张图：首帧+尾帧)"],
                "supports_images": True,
                "min_images": 1,
                "max_images": 2,
                "image_hint": "必选上传 1~2 张图：传 1 张作为首帧图生视频，传 2 张分别作为首帧与尾帧过渡",
                "aspect_ratios": [],
                "durations": [],
                "requires_video_id": False,
                "protocols": ["chat_completions"],
                "default_prompt": "gentle camera push in, raindrops rippling on the wet cobblestones, cinematic motion",
            }
        if "extend" in mid:
            return {
                "id": model_id,
                "desc": desc or "Flow 视频续写延长模型",
                "category": "video",
                "category_label": "视频模型",
                "badge": "视频续写延长 (Extend)",
                "modes_supported": ["基于源视频 mediaGenerationId 延长镜头"],
                "supports_images": False,
                "min_images": 0,
                "max_images": 0,
                "image_hint": "",
                "aspect_ratios": [],
                "durations": [],
                "requires_video_id": True,
                "protocols": ["chat_completions"],
                "default_prompt": "continue the camera movement smoothly forward",
            }
        if ("_r2v" in mid or "-r2v" in mid) or "omni" in mid:
            is_omni = "omni" in mid
            modes = ["文生视频 (不传图)", "多图主体参考视频 (传 1~3 张参考图)"]
            if is_omni:
                modes.append("Omni 视频编辑 (传源视频 source_video)")
            return {
                "id": model_id,
                "desc": desc or "多图参考 / 文生视频模型",
                "category": "video",
                "category_label": "视频模型",
                "badge": "文生视频 + 多图参考 + 视频编辑" if is_omni else "文生视频 + 多图参考 (R2V)",
                "modes_supported": modes,
                "supports_images": True,
                "min_images": 0,
                "max_images": 3,
                "image_hint": "可选上传 1~3 张主体/角色参考图：不传图为文生视频，传图为保持角色/画风一致的多图参考生视频",
                "aspect_ratios": [],
                "durations": [],
                "requires_video_id": False,
                "protocols": ["chat_completions"],
                "default_prompt": "a hand-drawn character walking across a rainy London bridge with a black umbrella",
            }
        return {
            "id": model_id,
            "desc": desc or "Veo 3.1 纯文生视频模型",
            "category": "video",
            "category_label": "视频模型",
            "badge": "纯文生视频 (T2V)",
            "modes_supported": ["纯文本生成视频 (T2V)"],
            "supports_images": False,
            "min_images": 0,
            "max_images": 0,
            "image_hint": "",
            "aspect_ratios": [],
            "durations": [],
            "requires_video_id": False,
            "protocols": ["chat_completions"],
            "default_prompt": "cinematic wide shot of a double-decker red bus driving through rainy London at dusk",
        }

    # 1b. Grok2API（独立账号，模型名固定 Web/ Build/ Console/ 前缀）
    if service_id == "grok2api":
        from core.grok_adapter import split_model

        _channel, bare = split_model(model_id)
        mid_g = (bare or model_id).lower()
        channel_label = _channel or "未指定渠道"
        if "stt" in mid_g or "transcribe" in mid_g:
            return {
                "id": model_id,
                "desc": desc or f"Grok {channel_label} 语音转写",
                "category": "audio",
                "category_label": "音频 / 语音",
                "badge": "ASR 转写",
                "modes_supported": ["上传短音频转写为文本"],
                "supports_images": False,
                "min_images": 0,
                "max_images": 0,
                "supports_aspect_ratio": False,
                "aspect_ratios": [],
                "supports_duration": False,
                "durations": [],
                "requires_video_id": False,
                "protocols": ["grok_media"],
                "default_prompt": "",
            }
        if "voice" in mid_g or "tts" in mid_g:
            return {
                "id": model_id,
                "desc": desc or f"Grok {channel_label} 语音合成",
                "category": "audio",
                "category_label": "音频 / 语音",
                "badge": "TTS 配音",
                "modes_supported": ["文本转语音"],
                "supports_images": False,
                "min_images": 0,
                "max_images": 0,
                "supports_aspect_ratio": False,
                "aspect_ratios": [],
                "supports_duration": False,
                "durations": [],
                "requires_video_id": False,
                "protocols": ["grok_media"],
                "default_prompt": "你好，这是一段 Grok 语音合成测试。",
            }
        if "image" in mid_g:
            is_edit = "edit" in mid_g
            return {
                "id": model_id,
                "desc": desc or f"Grok {channel_label} 图像模型",
                "category": "image",
                "category_label": "图片模型",
                "badge": "改图" if is_edit else "文生图 + 改图",
                "modes_supported": ["图生图编辑 (必须传参考图)"] if is_edit else ["文生图 (不传图)", "图生图编辑 (传参考图)"],
                "supports_images": True,
                "min_images": 1 if is_edit else 0,
                "max_images": 4,
                "image_hint": "改图必须上传参考图" if is_edit else "不传图为文生图，传图走 /v1/images/edits",
                "supports_aspect_ratio": True,
                "aspect_ratios": ["1:1", "16:9", "9:16", "4:3", "3:4"],
                "default_aspect_ratio": "1:1",
                "supports_duration": False,
                "durations": [],
                "requires_video_id": False,
                "protocols": ["grok_media"],
                "default_prompt": "一只穿着宇航服的橘猫坐在月球表面喝咖啡",
            }
        if "video" in mid_g:
            return {
                "id": model_id,
                "desc": desc or f"Grok {channel_label} 视频模型",
                "category": "video",
                "category_label": "视频模型",
                "badge": "文/图/多参考视频",
                "modes_supported": ["文生视频", "图生视频", "多参考图视频"],
                "supports_images": True,
                "min_images": 0,
                "max_images": 4,
                "image_hint": "不传图为文生视频，传 1 张为图生视频，多张为参考图视频",
                "supports_aspect_ratio": True,
                "aspect_ratios": ["16:9", "9:16", "1:1"],
                "default_aspect_ratio": "16:9",
                "supports_duration": True,
                "durations": ["5", "8", "10"],
                "default_duration": "5",
                "requires_video_id": False,
                "protocols": ["grok_media"],
                "default_prompt": "海边日落，镜头缓缓拉远，电影级自然光影",
            }
        return {
            "id": model_id,
            "desc": desc or f"Grok {channel_label} 对话模型",
            "category": "text",
            "category_label": "文本模型",
            "badge": "文本对话 + 流式",
            "modes_supported": ["文本/代码对话", "多模态看图问答"],
            "supports_images": True,
            "min_images": 0,
            "max_images": 4,
            "image_hint": "可选上传图片进行看图问答",
            "aspect_ratios": [],
            "durations": [],
            "supports_temperature": True,
            "requires_video_id": False,
            "protocols": ["chat_completions"],
            "default_prompt": "请用一句话回复 TEST_OK。",
        }

    # 2. Muse2API
    if service_id == "muse2api":
        if "image" in mid:
            return {
                "id": model_id,
                "desc": desc or "Muse Image 文生图 / 图生图",
                "category": "image",
                "category_label": "图片模型",
                "badge": "文生图 + 图生图",
                "modes_supported": ["文生图 (不传图)", "图生图/参考改图 (传 1~4 张图)", "自定义宽高比 (16:9 / 9:16 / 1:1 / 4:3 / 3:4)"],
                "supports_images": True,
                "min_images": 0,
                "max_images": 4,
                "image_hint": "可选上传 1~4 张参考图：不传图为文生图，传图为参考改图/风格迁移",
                "aspect_ratios": ["", "16:9", "9:16", "1:1", "4:3", "3:4"],
                "durations": [],
                "requires_video_id": False,
                "protocols": ["openai_images"],
                "default_prompt": "2D hand-drawn watercolor illustration of a gentleman under an umbrella in London rain",
            }
        if "video" in mid:
            return {
                "id": model_id,
                "desc": desc or "Muse Video 文生视频 / 图生视频",
                "category": "video",
                "category_label": "视频模型",
                "badge": "文生视频 + 图生视频",
                "modes_supported": ["文生视频 (不传图)", "图生视频 (传首帧/参考图)", "自定义宽高比 & 时长 (5s/10s)"],
                "supports_images": True,
                "min_images": 0,
                "max_images": 2,
                "image_hint": "可选上传 1~2 张参考图：不传图为文生视频，传图为图生视频",
                "aspect_ratios": ["", "16:9", "9:16", "1:1"],
                "durations": ["", "5", "10"],
                "requires_video_id": False,
                "protocols": ["openai_videos"],
                "default_prompt": "gentle rain falling over a cozy London bookshop window, warm light inside, 2D animation",
            }
        return {
            "id": model_id,
            "desc": desc or "Muse Spark 文本 / 多模态对话",
            "category": "text",
            "category_label": "文本模型",
            "badge": "文本对话 + 多模态识图",
            "modes_supported": ["文本/代码对话", "多模态看图问答 (传参考图)"],
            "supports_images": True,
            "min_images": 0,
            "max_images": 4,
            "image_hint": "可选上传图片进行多模态看图分析/问答",
            "aspect_ratios": [],
            "durations": [],
            "supports_temperature": True,
            "requires_video_id": False,
            "protocols": ["chat_completions"],
            "default_prompt": "请用一句话回复 TEST_OK 并说明你当前的模型身份。",
        }

    # 3. FlowMusic2API
    if service_id == "flowmusic2api":
        return {
            "id": model_id,
            "desc": desc or "Google Lyria 音乐生成模型",
            "category": "music",
            "category_label": "音乐模型",
            "badge": "文生音乐",
            "modes_supported": ["输入风格/配器/情绪/歌词描述；时长与格式由上游决定"],
            "supports_images": False,
            "min_images": 0,
            "max_images": 0,
            "image_hint": "",
            "aspect_ratios": [],
            "durations": [],
            "requires_video_id": False,
            "protocols": ["chat_completions"],
            "default_prompt": "Relaxing rainy night jazz piano and upright bass in a cozy London cafe, instrumental, warm lo-fi",
        }

    # 4. AIStudio2API & Gemini2API
    if "image" in mid or "banana" in mid or "gif" in mid:
        is_gif = "gif" in mid
        return {
            "id": model_id,
            "desc": desc or ("Gemini 动图 GIF 生成模型" if is_gif else "Gemini 图像生成与编辑模型"),
            "category": "image",
            "category_label": "图片模型",
            "badge": "动图 GIF" if is_gif else "文生图 + 图生图",
            "modes_supported": ["文生图 (不传图)", "图生图/图像编辑 (上传参考图)"],
            "supports_images": True,
            "min_images": 0,
            "max_images": 4,
            "image_hint": "可选上传参考图：不传图为文生图，上传图片可进行连续改图/风格参考",
            "aspect_ratios": ["", "16:9", "9:16", "1:1", "4:3", "3:4"],
            "durations": [],
            "requires_video_id": False,
            "protocols": ["chat_completions"],
            "default_prompt": "watercolor illustration of a cozy rainy street in London",
        }

    if "video" in mid or "omni" in mid:
        return {
            "id": model_id,
            "desc": desc or "Gemini 视频生成模型",
            "category": "video",
            "category_label": "视频模型",
            "badge": "文生视频 + 图生视频",
            "modes_supported": ["文生视频 (不传图)", "图生视频 (上传参考图)"],
            "supports_images": True,
            "min_images": 0,
            "max_images": 2,
            "image_hint": "可选上传参考图进行图生视频",
            "aspect_ratios": [],
            "durations": [],
            "requires_video_id": False,
            "protocols": ["chat_completions"],
            "default_prompt": "cinematic shot of raindrops on a window overlooking Big Ben at dusk",
        }

    if "lyria" in mid or "music" in mid or "tts" in mid:
        is_tts = "tts" in mid
        return {
            "id": model_id,
            "desc": desc or ("语音合成模型" if is_tts else "音乐生成模型"),
            "category": "audio" if is_tts else "music",
            "category_label": "语音 / TTS" if is_tts else "音乐作曲",
            "badge": "语音合成 (TTS)" if is_tts else "AI 音乐生成",
            "modes_supported": ["文本转语音朗读" if is_tts else "文本生成音乐音频"],
            "supports_images": False,
            "min_images": 0,
            "max_images": 0,
            "image_hint": "",
            "aspect_ratios": [],
            "durations": [],
            "requires_video_id": False,
            "protocols": ["chat_completions"],
            "default_prompt": "你好，这是一段语音合成测试。" if is_tts else "Upbeat acoustic guitar and violin folk melody",
        }

    is_search = "-search" in mid
    return {
        "id": model_id,
        "desc": desc or "Gemini 文本与多模态对话模型",
        "category": "text",
        "category_label": "文本模型",
        "badge": "联网搜索对话" if is_search else "文本对话 + 多模态识图",
        "modes_supported": ["文本问答/推理" + (" (自动谷歌搜索)" if is_search else ""), "多模态看图问答 (上传图片)"],
        "supports_images": True,
        "min_images": 0,
        "max_images": 4,
        "image_hint": "可选上传 1~4 张图片进行多模态识图问答",
        "aspect_ratios": [],
        "durations": [],
        "supports_temperature": True,
        "requires_video_id": False,
        "protocols": ["chat_completions"],
        "default_prompt": "请用一句话回复 TEST_OK。",
    }


def classify_model_meta(service_id: str, model_id: str, desc: str = "") -> dict[str, Any]:
    meta = _classify_model_meta(service_id, model_id, desc)
    mid = model_id.lower()
    if meta["category"] == "video":
        meta["subtype"] = (
            "extend"
            if "extend" in mid
            else "i2v"
            if "i2v" in mid or "interpolation" in mid
            else "r2v"
            if "r2v" in mid or "omni" in mid
            else "t2v_i2v"
            if meta["supports_images"]
            else "t2v"
        )
    meta["parameter_note"] = "参数支持依据当前适配器声明，生成结果仍需验收。"
    if service_id == "flow2api" and ("veo-3.1-lite" in mid or ("veo-3.1" in mid and ("-4s-" in mid or "-6s-" in mid))):
        meta["parameter_note"] = "Pro 账号对该变体通常会返回 MODEL_ACCESS_DENIED，建议改用 omni-1.2-flash 系列。"
    if service_id in ("aistudio2api", "gemini2api") and meta["category"] == "image":
        meta["parameter_note"] = "画幅比例通过提示词传递，不保证精确尺寸。"
    if service_id == "muse2api" and meta["category"] == "video":
        meta["durations"] = []
        meta["parameter_note"] = "实测请求5秒返回10秒，暂不提供自定义时长；以实际输出为准。"
        meta["modes_supported"] = ["文生视频", "参考图生视频", "画幅比例"]
    _enrich_capability_profile(service_id, model_id, meta)
    return meta


_TIER_META: dict[str, tuple[str, int]] = {
    "S": ("S 旗舰主力", 0),
    "A": ("A 均衡推荐", 1),
    "B": ("B 极速轻量", 2),
    "Legacy": ("Legacy 旧代兜底", 3),
}


def _enrich_capability_profile(service_id: str, model_id: str, meta: dict[str, Any]) -> None:
    """为模型补充二级细分能力、能力梯队、特性标签与一句话选型说明。"""
    mid = model_id.lower()
    cat = meta.get("category", "text")
    tags: list[str] = []

    # 额度/成本标签与结构化费用类型（仅对已知内置网关声明，未知网关留空由展示层标「未知」）
    if service_id in ("flow2api", "flowmusic2api"):
        tags.append("耗积分")
        cost_type = "credits"
        cost_label = "耗积分（Google Flow 积分）"
    elif service_id == "vids2api":
        tags.append("免积分")
        tags.append("Vids配额")
        cost_type = "account_quota"
        cost_label = "免积分（Vids 账号配额）"
    elif service_id in ("aistudio2api", "gemini2api", "muse2api"):
        tags.append("免积分")
        cost_type = "free_quota"
        cost_label = "免积分（账号配额）"
    elif service_id == "grok2api":
        tags.append("Grok订阅")
        cost_type = "account_quota"
        cost_label = "Grok 订阅配额（未实测费用前不视为免费）"
    else:
        cost_type = "unknown"
        cost_label = "未知"

    sub_cat = "general"
    sub_label = "通用能力"
    tier = "A"
    use_case = meta.get("desc") or ""

    if cat == "text":
        if "transcribe" in mid:
            sub_cat, sub_label = "transcribe", "语音转写 (ASR)"
            tier = "S" if "3.5" in mid or "transcribe-1" in mid else "A"
            tags.append("音频转文字")
            use_case = "高精度语音/音频转文字，适合会议纪要与字幕提取"
        elif "live" in mid or "decision" in mid:
            sub_cat, sub_label = "live_realtime", "实时交互 / 决策"
            tier = "A"
            tags.append("实时/路由")
            use_case = "实时双向交互或智能决策路由专用模型"
        elif "-search" in mid:
            sub_cat, sub_label = "web_search", "联网实时搜索"
            tags.append("联网搜索")
            if any(k in mid for k in ("gemini-4-", "3.1-pro", "pro-latest")):
                tier = "S"
                use_case = "旗舰推理 + Google 实时联网，适合深度调研与事实核查"
            elif any(k in mid for k in ("2.5", "2.0", "1.5")):
                tier = "Legacy"
                use_case = "旧代联网搜索模型，建议改用 gemini-4 或 3.8 系列"
            elif "lite" in mid:
                tier = "B"
                use_case = "轻量联网检索，适合高频快查最新资讯"
            else:
                tier = "A"
                use_case = "均衡联网搜索对话，兼顾速度与最新信息检索"
        elif any(k in mid for k in ("gemini-4-neon", "gemini-4-hydrogen", "3.1-pro", "muse-spark")):
            sub_cat, sub_label = "flagship_reasoning", "旗舰深度推理"
            tier = "S"
            tags.extend(["深度推理", "多模态识图"])
            if "neon" in mid:
                use_case = "综合智力与代码能力顶尖，复杂任务默认首选"
            elif "hydrogen" in mid:
                use_case = "旗舰级长上下文与逻辑分析，适合复杂规划与写作"
            elif "muse-spark" in mid:
                use_case = "Muse 旗舰对话与多模态识图，适合创意与中文文案"
            else:
                use_case = "高精度复杂推理与专业分析，适合高质量脚本生成"
        elif any(k in mid for k in ("2.5", "2.0", "1.5")):
            sub_cat, sub_label = "fast_chat", "日常极速对话"
            tier = "Legacy"
            tags.append("旧代兼容")
            use_case = "上一代文本模型，仅用于兼容旧配置，建议升级 3.8/4 系列"
        elif "lite" in mid:
            sub_cat, sub_label = "fast_chat", "日常极速对话"
            tier = "B"
            tags.extend(["低延迟", "高并发"])
            use_case = "响应最快、额度最省，适合批量分类、翻译与摘要"
        else:
            sub_cat, sub_label = "fast_chat", "日常极速对话"
            tier = "A"
            tags.extend(["速度质量均衡", "多模态识图"])
            use_case = "速度与质量平衡，日常对话、批量提示词扩写主力"

    elif cat == "image":
        if any(k in mid for k in ("svg", "layers", "segments")):
            sub_cat, sub_label = "design_tools", "矢量 / 图层工具"
            tier = "A"
            tags.append("设计辅助")
            if "svg" in mid:
                use_case = "直接生成可编辑 SVG 矢量图标与插画"
            elif "layers" in mid:
                use_case = "将图片拆分为前景/背景可编辑图层"
            else:
                use_case = "智能抠图与图像区域分割"
        elif "gif" in mid:
            sub_cat, sub_label = "gif", "动图 GIF"
            tier = "B"
            tags.append("动态表情/预览")
            use_case = "快速生成轻量 GIF 动图与短循环动画"
        elif "-search" in mid:
            sub_cat, sub_label = "search_image", "联网参考生图"
            tier = "A" if ("banana-3" in mid or "3-pro" in mid or "3.1-flash" in mid) else "Legacy"
            tags.extend(["联网参考", "支持参考图"])
            use_case = "先联网检索真实参考再出图，适合时事/真实地标人物"
        else:
            sub_cat, sub_label = "gen_edit", "通用文生图 / 图生图"
            tags.append("支持参考图")
            if any(k in mid for k in ("banana-3", "3-pro-image", "3.0-pro-image", "muse-image-2.0")):
                tier = "S"
                tags.append("高画质")
                if "banana-3" in mid:
                    use_case = "最新代旗舰生图/改图，构图与文字渲染表现顶尖"
                elif "muse-image-2.0" in mid:
                    use_case = "Muse 2.0 旗舰画质，擅长插画风格与多图参考改图"
                else:
                    use_case = "Pro 级高细节写实与复杂提示词遵循，适合精修出图"
            elif "3.1-flash-lite" in mid:
                tier = "B"
                tags.append("极速出图")
                use_case = "极速轻量生图，适合快速抽卡与分镜草图"
            elif "3.1-flash-image" in mid:
                tier = "A"
                tags.append("高性价比")
                use_case = "出图快、画质稳，适合批量分镜与日常图生图"
            elif service_id == "vids2api":
                tier = "A"
                tags.append("免打码")
                use_case = "Google Vids 免打码生图与图像编辑，支持 1 张参考图"
            else:
                tier = "Legacy"
                tags.append("旧代兼容")
                use_case = "旧代生图模型，建议优先选用 banana-3 / 3.1-flash-image / muse-image-2.0"

    elif cat == "video":
        if "extend" in mid:
            sub_cat, sub_label = "extend", "视频续写延长"
            tier = "A"
            tags.append("需源视频ID")
            use_case = "基于已有视频片段无缝续写延长镜头时长"
        elif "omni" in mid or "r2v" in mid:
            sub_cat, sub_label = "r2v_omni", "多图主体参考视频"
            tier = "S"
            tags.extend(["角色一致", "多图参考"])
            use_case = "支持多张主体/角色参考图，适合连续剧情分镜"
        elif any(k in mid for k in ("veo-3.1-quality", "muse-video-2.0")):
            sub_cat, sub_label = "t2v_i2v", "文/图生视频"
            tier = "S"
            tags.append("高画质成片")
            if "veo-3.1-quality" in mid:
                use_case = "Veo 3.1 最高画质档位，适合最终成片镜头输出"
            else:
                use_case = "Muse 2.0 视频主力，动态自然且免 Flow 积分"
        elif any(k in mid for k in ("veo-3.1-fast", "gemini-video")):
            sub_cat, sub_label = "t2v_i2v", "文/图生视频"
            tier = "A"
            tags.append("快速出片")
            use_case = "速度与画质均衡，日常批量生视频主力"
        elif service_id == "vids2api":
            sub_cat, sub_label = "t2v_i2v", "文/图生视频"
            tier = "A"
            tags.extend(["免打码", "多模式"])
            use_case = "Google Vids 免打码视频模型，支持 3~15 秒文/图/多参考/延长生成"
        elif "lite" in mid:
            sub_cat, sub_label = "t2v_i2v", "文/图生视频"
            tier = "B"
            tags.append("轻量预览")
            use_case = "轻量低消耗档位（注：部分 Pro 账号可能无权限）"
        else:
            sub_cat, sub_label = "t2v_i2v", "文/图生视频"
            tier = "Legacy"
            tags.append("旧代兼容")
            use_case = "旧代视频模型，建议改用 muse-video-2.0 / veo-3.1 / omni-1.2"

    elif cat == "music":
        if "fast" in mid or "clip" in mid:
            sub_cat, sub_label = "fast_music", "极速草稿 / 短片段"
            tier = "B" if "clip" in mid or mid == "lyria-fast" else "A"
            tags.append("快速出曲")
            use_case = "生成更快，适合 BGM 灵感试听与短片段配乐"
        elif any(k in mid for k in ("lyria-4", "lyria-pro", "gemini-music")):
            sub_cat, sub_label = "full_music", "完整高质量作曲"
            tier = "S"
            tags.append("高音质完整曲")
            use_case = "最新代高音质编曲与人声，适合正式 BGM 与完整歌曲"
        elif "lyria-3.5" in mid or mid == "lyria":
            sub_cat, sub_label = "full_music", "完整高质量作曲"
            tier = "A"
            tags.append("均衡作曲")
            use_case = "稳定均衡的 AI 作曲主力"
        else:
            sub_cat, sub_label = "full_music", "完整高质量作曲"
            tier = "Legacy"
            tags.append("旧代兼容")
            use_case = "旧代音乐模型，建议优先使用 lyria-4"

    elif cat == "audio":
        sub_cat, sub_label = "tts", "语音合成配音 (TTS)"
        tags.append("自然配音")
        if any(k in mid for k in ("3.8-flash-tts", "2.5-pro-preview-tts")):
            tier = "S"
            use_case = "情感与停顿最自然，适合视频旁白与角色配音"
        elif any(k in mid for k in ("3.8-flash-lite-tts", "3.1-flash-tts")):
            tier = "A"
            use_case = "高性价比快速配音，适合批量字幕朗读"
        elif service_id == "vids2api":
            tier = "A"
            tags.append("30声线")
            use_case = "Google Vids 30 声线英文 TTS 语音合成（输出 WAV）"
        else:
            tier = "B"
            use_case = "轻量语音合成，适合短提示音与快速测试"

    tier_label, tier_rank = _TIER_META.get(tier, ("A 均衡推荐", 1))
    recommended = tier == "S" or (tier == "A" and sub_cat not in ("web_search", "search_image", "extend"))
    meta["sub_category"] = sub_cat
    meta["sub_category_label"] = sub_label
    meta["tier"] = tier
    meta["tier_label"] = tier_label
    meta["tier_rank"] = tier_rank
    meta["recommended"] = recommended
    meta["tags"] = tags
    meta["use_case"] = use_case
    meta["cost_type"] = cost_type
    meta["cost_label"] = cost_label

    clean_ratios = [str(x).strip() for x in (meta.get("aspect_ratios") or []) if str(x).strip()]
    clean_durations = [str(x).strip() for x in (meta.get("durations") or []) if str(x).strip()]
    if cat == "image":
        endpoint = "/v1/images/tasks"
    elif cat == "video":
        endpoint = "/v1/videos"
    elif cat in ("music", "audio"):
        endpoint = "/v1/audio/tasks"
    elif cat == "text" and sub_cat == "transcribe":
        endpoint = "/v1/audio/transcriptions"
    else:
        endpoint = "/v1/chat/completions"

    sp: dict[str, Any] = {
        "endpoint": endpoint,
        "aspect_ratios": clean_ratios,
        "durations": clean_durations,
        "min_images": int(meta.get("min_images", 0)),
        "max_images": int(meta.get("max_images", 0)),
        "requires_video_id": bool(meta.get("requires_video_id", False)),
        "supports_source_video": bool(service_id == "flow2api" and cat == "video" and "omni" in mid and "extend" not in mid),
        "supports_first_last_frame": bool(cat == "video" and int(meta.get("max_images", 0)) >= 2),
        "supports_audio": bool(cat in ("audio", "music") or (cat == "video" and ("veo-3" in mid or "omni" in mid))),
        "supports_n": cat in ("image", "audio", "music"),
        "supports_negative_prompt": cat in ("image", "video"),
        "supports_resolution": cat in ("image", "video"),
        "supports_voice": cat == "audio",
        "supports_temperature": bool(meta.get("supports_temperature", False)),
        "parameter_note": str(meta.get("parameter_note") or ""),
    }
    if meta.get("default_duration"):
        sp["default_duration"] = str(meta["default_duration"])
    meta["supported_params"] = sp


def list_service_models(
    service_id: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    force_refresh: bool = False,
) -> dict[str, Any]:
    svc = next((s for s in services if s["id"] == service_id), None)
    if not svc:
        return {"ok": False, "models": [], "counts": {}}

    raw_models: list[dict[str, str]] = []
    now = time.monotonic()
    if not force_refresh:
        with _MODELS_CACHE_LOCK:
            cached = _MODELS_CACHE.get(service_id)
            if cached and (now - cached[0]) < _MODELS_CACHE_TTL:
                raw_models = [dict(x) for x in cached[1]]

    if not raw_models:
        if service_id == "grok2api":
            from core import grok_adapter

            raw_models = grok_adapter.list_models(int(svc["port"]), get_api_key(service_id))
            if raw_models:
                with _MODELS_CACHE_LOCK:
                    _MODELS_CACHE[service_id] = (time.monotonic(), [dict(x) for x in raw_models])
            else:
                raw_models = []
        else:
            key = get_api_key(service_id)
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            conn: http.client.HTTPConnection | None = None
            try:
                conn = http.client.HTTPConnection("127.0.0.1", int(svc["port"]), timeout=4)
                conn.request("GET", "/v1/models", headers=headers)
                resp = conn.getresponse()
                if resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status}")
                data = json.loads(resp.read().decode("utf-8", "replace"))
                for m in data.get("data") or []:
                    if m.get("id"):
                        raw_models.append({"id": m["id"], "desc": m.get("description") or ""})
                if raw_models:
                    with _MODELS_CACHE_LOCK:
                        _MODELS_CACHE[service_id] = (time.monotonic(), [dict(x) for x in raw_models])
            except Exception:
                def_m = svc.get("default_test_model", "")
                if def_m:
                    raw_models.append({"id": def_m, "desc": "默认模型"})
            finally:
                if conn is not None:
                    conn.close()

    enriched = [classify_model_meta(service_id, m["id"], m["desc"]) for m in raw_models]
    health = model_health.read()
    for m in enriched:
        m["health"] = model_health.summarize(health.get(f"{service_id}/{m['id']}", {}))
    counts = {
        "all": len(enriched),
        "text": sum(1 for x in enriched if x["category"] == "text"),
        "image": sum(1 for x in enriched if x["category"] == "image"),
        "video": sum(1 for x in enriched if x["category"] == "video"),
        "music": sum(1 for x in enriched if x["category"] == "music"),
        "audio": sum(1 for x in enriched if x["category"] == "audio"),
    }
    return {
        "ok": True,
        "models": enriched,
        "counts": counts,
        "default_model": (
            (enriched[0]["id"] if enriched else "")
            if service_id == "grok2api"
            else (svc.get("default_test_model") or (enriched[0]["id"] if enriched else ""))
        ),
    }
