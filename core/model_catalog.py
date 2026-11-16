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


def _classify_model_meta(service_id: str, model_id: str, desc: str = "") -> dict[str, Any]:
    """
    为每个模型返回精确的模态分类与支持的参数配置：
    category: "image" | "video" | "music" | "audio" | "text"
    """
    mid = model_id.lower()

    # 1. Flow2API 生图/生视频模型
    if service_id == "flow2api":
        if "image" in mid or "imagen" in mid:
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
        if ("_r2v" in mid or "-r2v" in mid) or "omni" in mid:
            return {
                "id": model_id,
                "desc": desc or "多图参考 / 文生视频模型",
                "category": "video",
                "category_label": "视频模型",
                "badge": "文生视频 + 多图参考 (R2V)",
                "modes_supported": ["文生视频 (不传图)", "多图主体参考视频 (传 1~3 张参考图)"],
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
        if "extend" in mid:
            return {
                "id": model_id,
                "desc": desc or "Veo 3.1 视频延长模型",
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

    # 2. Muse2API
    if service_id == "muse2api":
        if mid == "muse-image":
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
        if mid == "muse-video":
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
    if "image" in mid or "banana" in mid:
        return {
            "id": model_id,
            "desc": desc or "Gemini 图像生成与编辑模型",
            "category": "image",
            "category_label": "图片模型",
            "badge": "文生图 + 图生图",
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
        meta["parameter_note"] = "Pro 账号对该变体通常会返回 MODEL_ACCESS_DENIED，建议改用 veo-3.1-fast-8s 或 omni-1.2-flash 系列。"
    if service_id in ("aistudio2api", "gemini2api") and meta["category"] == "image":
        meta["parameter_note"] = "画幅比例通过提示词传递，不保证精确尺寸。"
    if service_id == "muse2api" and meta["category"] == "video":
        meta["durations"] = []
        meta["parameter_note"] = "实测请求5秒返回10秒，暂不提供自定义时长；以实际输出为准。"
        meta["modes_supported"] = ["文生视频", "参考图生视频", "画幅比例"]
    return meta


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
        "default_model": svc.get("default_test_model") or (enriched[0]["id"] if enriched else ""),
    }
