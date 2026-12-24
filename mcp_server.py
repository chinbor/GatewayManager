# -*- coding: utf-8 -*-
"""
GatewayManager 本机轻量 MCP Server（零第三方依赖，纯标准库 JSON-RPC 2.0 over stdio）。

用法：在任意支持 MCP 的本机 Agent（Claude Code / Cursor / Codex / T3 Code 等）中注册：
  command: python
  args: ["/path/to/GatewayManager/mcp_server.py"]

暴露工具：
- list_models: 查询本机聚合网关可用模型（含能力分类、梯队与 auto/* 路由）
- generate_image: 文生图 / 图生图（自动轮询完成；大内联图自动落盘返回本地路径防撑爆上下文）
- generate_video: 文生视频 / 图生视频 / 多图主体参考 / 视频续写延长
- generate_music: 文生音乐 / BGM 作曲（大音频自动落盘返回路径）
- text_to_speech: 文本转语音配音（TTS，大音频自动落盘返回路径）
- transcribe_audio: 音频语音转写（ASR，支持传本地文件路径）
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

MANAGER_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_URL = os.environ.get("GM_BASE_URL", "http://127.0.0.1:18999").rstrip("/")
DEFAULT_MEDIA_DIR = os.path.join(tempfile.gettempdir(), "gm_mcp_media")

_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "audio/wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
}


def _load_api_key() -> str:
    env_k = os.environ.get("GM_API_KEY", "").strip()
    if env_k:
        return env_k
    settings_path = os.path.join(MANAGER_DIR, "data", "settings.json")
    if not os.path.isfile(settings_path):
        settings_path = os.path.join(MANAGER_DIR, "settings.json")
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, encoding="utf-8") as f:
                return str(json.load(f).get("v1_api_key") or "").strip()
        except Exception:
            pass
    return ""


def _req_json(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 60.0) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    key = _load_api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        err_txt = e.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"HTTP {e.code}: {err_txt}") from e


def _save_data_url(data_url: str, save_path: str = "", idx: int = 0) -> str | None:
    if not isinstance(data_url, str) or not data_url.startswith("data:") or ";base64," not in data_url:
        return None
    hdr, b64 = data_url.split(";base64,", 1)
    mime = hdr[5:].split(";", 1)[0].strip().lower()
    ext = _MIME_EXT.get(mime) or mimetypes.guess_extension(mime) or ".bin"
    try:
        raw = base64.b64decode(b64)
    except Exception:
        return None
    if save_path:
        base, cur_ext = os.path.splitext(save_path)
        if idx == 0:
            target = save_path if cur_ext else (save_path + ext)
        else:
            target = f"{base}_{idx + 1}{cur_ext or ext}"
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    else:
        os.makedirs(DEFAULT_MEDIA_DIR, exist_ok=True)
        target = os.path.join(DEFAULT_MEDIA_DIR, f"gm_{int(time.time())}_{uuid.uuid4().hex[:6]}{ext}")
    with open(target, "wb") as f:
        f.write(raw)
    return target


def _materialize_large_media(result: dict[str, Any], save_path: str = "", inline_limit: int = 8192) -> dict[str, Any]:
    """将结果中过大的 data URL 落盘为本地文件，避免撑爆调用方 Agent 上下文。"""
    if not isinstance(result, dict):
        return result
    out = dict(result)
    saved_files: list[str] = []
    file_idx = 0
    for field in ("images", "videos", "audios"):
        vals = out.get(field)
        if not isinstance(vals, list):
            continue
        new_vals: list[str] = []
        for item in vals:
            if isinstance(item, str) and item.startswith("data:") and (save_path or len(item) > inline_limit):
                saved = _save_data_url(item, save_path=save_path, idx=file_idx)
                if saved:
                    saved_files.append(saved)
                    new_vals.append(saved)
                    file_idx += 1
                    continue
            new_vals.append(item)
        out[field] = new_vals

    # 同步清理重复的 data / audio_url 大内联字段
    if saved_files:
        out["saved_files"] = saved_files
        if isinstance(out.get("data"), list):
            out["data"] = []
        if isinstance(out.get("audio_url"), str) and out["audio_url"].startswith("data:") and len(out["audio_url"]) > inline_limit:
            out["audio_url"] = saved_files[0]
    return out


def _submit_and_poll(submit_path: str, poll_prefix: str, payload: dict[str, Any], max_wait: float = 360.0) -> dict[str, Any]:
    created = _req_json("POST", submit_path, payload, timeout=30.0)
    tid = created.get("id")
    if not tid:
        raise RuntimeError(f"未返回任务 ID: {created}")
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        st = _req_json("GET", f"{poll_prefix}/{tid}", timeout=20.0)
        status = st.get("status")
        if status in ("succeeded", "failed", "cancelled"):
            return st
        time.sleep(2.5)
    raise RuntimeError(f"任务 {tid} 轮询超时（>{int(max_wait)}s）")


TOOLS = [
    {
        "name": "list_models",
        "description": "查询本机 PrismGate 聚合网关当前可用模型，按能力分类与梯队返回（推荐优先使用 auto/* 别名）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": ["all", "text", "image", "video", "music", "audio"], "default": "all"},
                "only_recommended": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "generate_image",
        "description": "调用本机 PrismGate 生成图片（文生图/图生图），默认使用 auto/image-best；大图自动落盘返回本地路径。",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string"},
                "model": {"type": "string", "default": "auto/image-best"},
                "aspect_ratio": {"type": "string", "description": "如 16:9 / 9:16 / 1:1"},
                "images": {"type": "array", "items": {"type": "string"}, "description": "可选参考图 URL 或 data URL"},
                "negative_prompt": {"type": "string"},
                "n": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1},
                "save_path": {"type": "string", "description": "可选输出文件路径（不填时大图自动保存到临时目录）"},
            },
        },
    },
    {
        "name": "generate_video",
        "description": "调用本机 PrismGate 生成视频（文生/图生/多图参考/延长），默认使用 auto/video-best。",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string"},
                "model": {"type": "string", "default": "auto/video-best"},
                "aspect_ratio": {"type": "string"},
                "duration": {"type": "string"},
                "images": {"type": "array", "items": {"type": "string"}},
                "video_media_id": {"type": "string", "description": "视频延长模型必填的源视频 mediaGenerationId"},
                "save_path": {"type": "string", "description": "可选输出文件路径"},
            },
        },
    },
    {
        "name": "generate_music",
        "description": "调用本机 PrismGate 生成音乐/BGM，默认使用 auto/music-best。",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string"},
                "model": {"type": "string", "default": "auto/music-best"},
                "save_path": {"type": "string", "description": "可选输出音频路径"},
            },
        },
    },
    {
        "name": "text_to_speech",
        "description": "调用本机 PrismGate 语音合成配音（TTS），默认使用 auto/tts-best。",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string"},
                "model": {"type": "string", "default": "auto/tts-best"},
                "voice": {"type": "string"},
                "save_path": {"type": "string", "description": "可选输出音频路径"},
            },
        },
    },
    {
        "name": "transcribe_audio",
        "description": "调用本机 PrismGate 将本地音频文件转写为文字（ASR）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "本机音频文件绝对路径（支持 wav/mp3/m4a/ogg/webm）"},
                "audio_base64": {"type": "string", "description": "可选：直接传 base64 或 data URL"},
                "model": {"type": "string", "default": "gemini-transcribe-1"},
                "prompt": {"type": "string", "description": "可选转写提示词"},
            },
        },
    },
    {
        "name": "get_capabilities",
        "description": "查询本机 PrismGate 模型能力档案与支持的路由策略。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "route_preview",
        "description": "预检指定模型别名在某路由策略下的选中节点与原因。",
        "inputSchema": {
            "type": "object",
            "required": ["model"],
            "properties": {
                "model": {"type": "string"},
                "strategy": {"type": "string", "enum": ["balanced", "free", "fast", "quality", "stable", "cost"], "default": "balanced"},
            },
        },
    },
    {
        "name": "get_analytics",
        "description": "查询本机 PrismGate 近 N 天真实任务统计分析。",
        "inputSchema": {
            "type": "object",
            "properties": {"days": {"type": "integer", "default": 30}},
        },
    },
    {
        "name": "get_task",
        "description": "按 ID 和模态查询本机 PrismGate 异步任务状态。",
        "inputSchema": {
            "type": "object",
            "required": ["task_id"],
            "properties": {
                "task_id": {"type": "string"},
                "kind": {"type": "string", "enum": ["image", "video", "audio"], "default": "image"},
            },
        },
    },
    {
        "name": "cancel_task",
        "description": "请求取消本机排队或运行中的异步任务。",
        "inputSchema": {
            "type": "object",
            "required": ["task_id"],
            "properties": {"task_id": {"type": "string"}},
        },
    },
]


def _handle_tool_call(name: str, args: dict[str, Any]) -> Any:
    if name == "list_models":
        cat = str(args.get("category") or "all")
        only_rec = bool(args.get("only_recommended", True))
        models = _req_json("GET", "/v1/models").get("data") or []
        out = []
        for m in models:
            if cat != "all" and m.get("category") != cat:
                continue
            if only_rec and not (m.get("recommended") or m.get("is_alias")):
                continue
            out.append({
                "id": m.get("id"),
                "category": m.get("category"),
                "sub_category": m.get("sub_category_label"),
                "tier": m.get("tier"),
                "gateway": m.get("gateway_name") or m.get("gateway"),
                "tags": m.get("tags"),
                "use_case": m.get("use_case"),
                "supported_params": m.get("supported_params"),
            })
        return {"count": len(out), "models": out}

    if name == "generate_image":
        payload = {
            "model": args.get("model") or "auto/image-best",
            "prompt": args["prompt"],
            "n": int(args.get("n") or 1),
        }
        for k in ("aspect_ratio", "images", "negative_prompt"):
            if args.get(k):
                payload[k] = args[k]
        res = _submit_and_poll("/v1/images/tasks", "/v1/images/tasks", payload, max_wait=240.0)
        return _materialize_large_media(res, save_path=str(args.get("save_path") or ""))

    if name == "generate_video":
        payload = {
            "model": args.get("model") or "auto/video-best",
            "prompt": args["prompt"],
        }
        for k in ("aspect_ratio", "duration", "images", "video_media_id"):
            if args.get(k):
                payload[k] = args[k]
        res = _submit_and_poll("/v1/videos", "/v1/videos", payload, max_wait=480.0)
        return _materialize_large_media(res, save_path=str(args.get("save_path") or ""))

    if name == "generate_music":
        payload = {
            "model": args.get("model") or "auto/music-best",
            "prompt": args["prompt"],
        }
        res = _submit_and_poll("/v1/audio/tasks", "/v1/audio/tasks", payload, max_wait=240.0)
        return _materialize_large_media(res, save_path=str(args.get("save_path") or ""))

    if name == "text_to_speech":
        payload = {
            "model": args.get("model") or "auto/tts-best",
            "prompt": args["prompt"],
        }
        if args.get("voice"):
            payload["voice"] = args["voice"]
        res = _submit_and_poll("/v1/audio/tasks", "/v1/audio/tasks", payload, max_wait=120.0)
        return _materialize_large_media(res, save_path=str(args.get("save_path") or ""))

    if name == "get_capabilities":
        return _req_json("GET", "/api/v1-gateway/capabilities")

    if name == "route_preview":
        model = urllib.parse.quote(str(args.get("model") or ""), safe="")
        strat = urllib.parse.quote(str(args.get("strategy") or "balanced"), safe="")
        return _req_json("GET", f"/api/v1-gateway/route-preview?model={model}&strategy={strat}")

    if name == "get_analytics":
        days = int(args.get("days") or 30)
        return _req_json("GET", f"/api/v1-gateway/analytics?days={days}")

    if name == "get_task":
        tid = urllib.parse.quote(str(args.get("task_id") or ""), safe="")
        kind = str(args.get("kind") or "image")
        ep = "/v1/videos" if kind == "video" else ("/v1/audio/tasks" if kind == "audio" else "/v1/images/tasks")
        return _req_json("GET", f"{ep}/{tid}")

    if name == "cancel_task":
        tid = str(args.get("task_id") or "").strip()
        return _req_json("POST", "/api/v1-gateway/tasks/cancel", {"id": tid})

    if name == "transcribe_audio":
        file_path = str(args.get("file_path") or "").strip()
        audio_b64 = str(args.get("audio_base64") or "").strip()
        mime = "audio/mpeg"
        if file_path:
            if not os.path.isfile(file_path):
                raise RuntimeError(f"音频文件不存在: {file_path}")
            guessed, _ = mimetypes.guess_type(file_path)
            if guessed:
                mime = guessed
            with open(file_path, "rb") as f:
                audio_b64 = f"data:{mime};base64," + base64.b64encode(f.read()).decode("ascii")
        if not audio_b64:
            raise RuntimeError("请提供 file_path 或 audio_base64")
        payload = {
            "model": args.get("model") or "gemini-transcribe-1",
            "file": audio_b64,
            "content_type": mime,
        }
        if args.get("prompt"):
            payload["prompt"] = str(args["prompt"])
        return _req_json("POST", "/v1/audio/transcriptions", payload, timeout=120.0)

    raise RuntimeError(f"Unknown tool: {name}")


def _write_msg(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        req_id = req.get("id")
        method = req.get("method")
        if method == "initialize":
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "gateway-manager-local", "version": "1.2.0"},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = req.get("params") or {}
            try:
                res = _handle_tool_call(str(params.get("name") or ""), params.get("arguments") or {})
                _write_msg({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]},
                })
            except Exception as exc:
                _write_msg({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"isError": True, "content": [{"type": "text", "text": str(exc)}]},
                })
        elif req_id is not None:
            _write_msg({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


if __name__ == "__main__":
    main()
