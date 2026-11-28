# -*- coding: utf-8 -*-
"""/v1 统一聚合层：把 5 个 2API 网关聚合成一组 OpenAI 风格端点。

端点（由 app.py 的 ManagerRequestHandler 挂载）：
- GET  /v1/models               聚合全部网关模型（OpenAI list 格式）
- POST /v1/chat/completions     文本 / 媒体统一入口（支持 stream 合成 SSE）
- POST /v1/images/generations   同步生图（OpenAI images 格式）
- POST /v1/images/tasks         异步生图任务（返回任务 id）
- GET  /v1/images/tasks/{id}    轮询生图任务
- POST /v1/videos               异步生视频任务
- GET  /v1/videos/{id}          轮询视频任务
- POST /v1/audio/tasks          异步音频 / 音乐任务（Lyria 等）
- GET  /v1/audio/tasks/{id}     轮询音频任务

模型路由约定：模型 id 全局唯一时直接使用；跨网关重名时可用
"{service_id}/{model_id}" 消歧（如 "gemini2api/gemini-3.5-flash-lite"）。
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from core import model_catalog, model_tester

_TASK_LOCK = threading.Lock()
_TASKS: dict[str, dict[str, Any]] = {}
_MAX_TASKS = 500

# 异步任务并发上限：避免一次提交几十个任务把下游网关打爆或耗尽本机资源。
_MAX_CONCURRENT_TASKS = int(os.environ.get("GM_V1_MAX_CONCURRENT", "4") or 4)
# 单个任务最长处理时间；超时标记失败，防止线程被永远占住。
_TASK_TIMEOUT_SEC = float(os.environ.get("GM_V1_TASK_TIMEOUT", "900") or 900)
_EXECUTOR = ThreadPoolExecutor(max_workers=_MAX_CONCURRENT_TASKS, thread_name_prefix="gm-v1-task")

# 模型索引缓存：resolve_model 每次遍历全部网关模型会重复触发模型列表读取，
# 这里缓存 id -> (service_id, desc)，TTL 与 model_catalog 的缓存对齐。
_INDEX_LOCK = threading.Lock()
_MODEL_INDEX: dict[str, tuple[str, str]] = {}
_MODEL_INDEX_AT = 0.0
_MODEL_INDEX_TTL = 20.0


class V1Error(Exception):
    """携带 HTTP 状态码的聚合层错误。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _error_body(message: str, err_type: str = "gateway_manager_error") -> dict[str, Any]:
    return {"error": {"message": message, "type": err_type}}


# ======================== 模型聚合与路由 ========================

def aggregate_models(
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    """聚合全部网关的模型列表为 OpenAI /v1/models 格式。

    重名模型保留首个裸 id，其余发布为 "{service_id}/{model_id}" 别名。
    """
    seen: set[str] = set()
    data: list[dict[str, Any]] = []
    for svc in services:
        listing = model_catalog.list_service_models(svc["id"], services, get_api_key)
        for m in listing.get("models") or []:
            mid = m["id"]
            pub = mid if mid not in seen else f"{svc['id']}/{mid}"
            seen.add(mid)
            data.append(
                {
                    "id": pub,
                    "object": "model",
                    "created": 0,
                    "owned_by": svc["id"],
                    "gateway": svc["id"],
                    "gateway_name": svc.get("name", ""),
                    "category": m.get("category", ""),
                    "protocols": m.get("protocols") or [],
                    "min_images": m.get("min_images", 0),
                    "max_images": m.get("max_images", 0),
                    "requires_video_id": m.get("requires_video_id", False),
                }
            )
    return {"object": "list", "data": data}


def _build_model_index(services: list[dict[str, Any]], get_api_key: Callable[[str], str]) -> dict[str, tuple[str, str]]:
    """构建 model_id -> (service_id, desc) 索引；同名模型保留首个网关。"""
    index: dict[str, tuple[str, str]] = {}
    for svc in services:
        listing = model_catalog.list_service_models(svc["id"], services, get_api_key)
        for m in listing.get("models") or []:
            index.setdefault(m["id"], (svc["id"], m.get("desc", "")))
    return index


def _get_model_index(services: list[dict[str, Any]], get_api_key: Callable[[str], str]) -> dict[str, tuple[str, str]]:
    global _MODEL_INDEX, _MODEL_INDEX_AT
    now = time.time()
    with _INDEX_LOCK:
        if _MODEL_INDEX and (now - _MODEL_INDEX_AT) < _MODEL_INDEX_TTL:
            return _MODEL_INDEX
    index = _build_model_index(services, get_api_key)
    with _INDEX_LOCK:
        # 空索引通常意味着网关暂时不可达，不缓存，下次请求重建。
        if index:
            _MODEL_INDEX = index
            _MODEL_INDEX_AT = now
        else:
            _MODEL_INDEX = {}
            _MODEL_INDEX_AT = 0.0
    return index


def invalidate_model_index() -> None:
    """清空模型索引缓存（网关启停或模型目录刷新后调用）。"""
    global _MODEL_INDEX_AT
    with _INDEX_LOCK:
        _MODEL_INDEX_AT = 0.0


def resolve_model(
    model_ref: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> tuple[str, str, dict[str, Any]]:
    """把公开模型引用解析为 (service_id, model_id, meta)。"""
    ref = (model_ref or "").strip()
    if not ref:
        raise V1Error(400, "model is required")

    if "/" in ref:
        sid, _, mid = ref.partition("/")
        if any(s["id"] == sid for s in services):
            if not mid:
                raise V1Error(400, f"invalid model reference: {ref}")
            return sid, mid, model_catalog.classify_model_meta(sid, mid)

    entry = _get_model_index(services, get_api_key).get(ref)
    if entry is not None:
        sid, desc = entry
        return sid, ref, model_catalog.classify_model_meta(sid, ref, desc)
    raise V1Error(404, f"unknown model: {ref}")


# ======================== 请求解析 ========================

def flatten_messages(messages: Any) -> tuple[str, list[str]]:
    """把 OpenAI messages 摊平为 (prompt 文本, 参考图列表)。"""
    texts: list[str] = []
    images: list[str] = []
    if messages is None:
        return "", images
    if not isinstance(messages, (list, tuple)):
        raise V1Error(400, "messages must be an array")
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and part.get("text"):
                    texts.append(str(part["text"]))
                elif part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url", "")
                    if url:
                        images.append(str(url))
    prompt = "\n".join(t for t in texts if t).strip()
    return prompt, images


def _normalize_images(payload: dict[str, Any]) -> list[str]:
    imgs = payload.get("images")
    if imgs is None:
        imgs = payload.get("image")
    if isinstance(imgs, str):
        return [imgs]
    if isinstance(imgs, list):
        return [str(x) for x in imgs if x]
    return []


def _execute(
    service_id: str,
    model: str,
    prompt: str,
    images: list[str],
    aspect_ratio: str,
    duration: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "service_id": service_id,
        "model": model,
        "prompt": prompt,
        "images": images,
        "protocol": "auto",
    }
    if aspect_ratio:
        payload["aspect_ratio"] = aspect_ratio
    if duration:
        payload["duration"] = str(duration)
    return model_tester.run_model_test(payload, services, get_api_key)


def _media_url_to_item(url: str) -> dict[str, Any]:
    if url.startswith("data:") and ";base64," in url:
        b64 = url.split(";base64,", 1)[1]
        return {"b64_json": b64}
    return {"url": url}


# ======================== 端点实现 ========================

def chat_completions(
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    """返回 {"body": dict, "status": int}，流式请求附带 "sse": [data 行]。"""
    try:
        service_id, model, _meta = resolve_model(payload.get("model", ""), services, get_api_key)
    except V1Error as e:
        return {"body": _error_body(e.message), "status": e.status}

    prompt, images = flatten_messages(payload.get("messages"))
    aspect_ratio = str(payload.get("aspect_ratio") or payload.get("size") or "").strip()
    duration = str(payload.get("duration") or "").strip()

    result = _execute(service_id, model, prompt, images, aspect_ratio, duration, services, get_api_key)
    if not result.get("ok"):
        return {"body": _error_body(str(result.get("error") or "生成失败")), "status": 502}

    media = {
        "images": result.get("images") or [],
        "videos": result.get("videos") or [],
        "audios": result.get("audios") or [],
    }
    content_parts: list[str] = []
    if result.get("text"):
        content_parts.append(str(result["text"]))
    for u in media["images"]:
        content_parts.append(f"![image]({u})")
    for u in media["videos"]:
        content_parts.append(f"[video]({u})")
    for u in media["audios"]:
        content_parts.append(f"[audio]({u})")
    content = "\n\n".join(p for p in content_parts if p)

    created = int(time.time())
    body: dict[str, Any] = {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": created,
        "model": payload.get("model", model),
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "gateway": {"service": service_id},
        "gateway_media": media,
    }

    if payload.get("stream"):
        base = {"id": body["id"], "object": "chat.completion.chunk", "created": created, "model": body["model"]}
        chunk1 = dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}])
        chunk2 = dict(base, choices=[{"index": 0, "delta": {"content": content}, "finish_reason": None}])
        chunk3 = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
        sse = [f"data: {json.dumps(c, ensure_ascii=False)}" for c in (chunk1, chunk2, chunk3)]
        sse.append("data: [DONE]")
        return {"body": body, "status": 200, "sse": sse}
    return {"body": body, "status": 200}


def images_generations(
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    try:
        service_id, model, _meta = resolve_model(payload.get("model", ""), services, get_api_key)
    except V1Error as e:
        return {"body": _error_body(e.message), "status": e.status}

    prompt = str(payload.get("prompt") or "").strip()
    images = _normalize_images(payload)
    aspect_ratio = str(payload.get("aspect_ratio") or payload.get("size") or "").strip()

    result = _execute(service_id, model, prompt, images, aspect_ratio, "", services, get_api_key)
    if not result.get("ok"):
        return {"body": _error_body(str(result.get("error") or "生图失败")), "status": 502}

    out_images = result.get("images") or []
    return {
        "body": {
            "created": int(time.time()),
            "data": [_media_url_to_item(u) for u in out_images],
            "gateway": {"service": service_id},
            "gateway_media": {"images": out_images, "videos": [], "audios": []},
        },
        "status": 200,
    }


# ======================== 异步任务（images / videos / audio 通用） ========================

def _task_public(task: dict[str, Any], kind: str) -> dict[str, Any]:
    status = task["status"]
    out: dict[str, Any] = {
        "id": task["id"],
        "status": status,
        "kind": kind,
        "model": task.get("model", ""),
        "service": task.get("service", ""),
        "created_at": task.get("created_at", 0),
        "updated_at": task.get("updated_at", 0),
    }
    if status == "succeeded":
        media = task.get("media") or {}
        urls: list[str] = []
        urls += media.get("images") or []
        urls += media.get("videos") or []
        urls += media.get("audios") or []
        out["data"] = [_media_url_to_item(u) for u in urls]
        out["images"] = media.get("images") or []
        out["videos"] = media.get("videos") or []
        out["audios"] = media.get("audios") or []
        if kind == "video":
            out["video_url"] = (media.get("videos") or [None])[0]
        if kind == "audio":
            out["audio_url"] = (media.get("audios") or [None])[0]
        out["text"] = task.get("text", "")
    elif status == "failed":
        out["error"] = task.get("error", "生成失败")
    return out


def _run_task(task_id: str, kind: str, service_id: str, model: str, prompt: str, images: list[str], aspect_ratio: str, duration: str, services: list[dict[str, Any]], get_api_key: Callable[[str], str]) -> None:
    with _TASK_LOCK:
        task = _TASKS.get(task_id)
        if task is not None:
            task["status"] = "processing"
            task["started_at"] = time.time()
            task["updated_at"] = time.time()
    result = None
    try:
        result = _execute(service_id, model, prompt, images, aspect_ratio, duration, services, get_api_key)
    except Exception as exc:  # 兜底：非预期异常也不能让任务永远卡在 processing
        result = {"ok": False, "error": f"internal error: {exc}"}
    with _TASK_LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            return
        task["updated_at"] = time.time()
        if result.get("ok"):
            task["status"] = "succeeded"
            task["media"] = {
                "images": result.get("images") or [],
                "videos": result.get("videos") or [],
                "audios": result.get("audios") or [],
            }
            task["text"] = result.get("text", "")
        else:
            task["status"] = "failed"
            task["error"] = str(result.get("error") or "生成失败")


def _prune_tasks_locked() -> None:
    if len(_TASKS) <= _MAX_TASKS:
        return
    finished = sorted(
        (t for t in _TASKS.values() if t["status"] in ("succeeded", "failed")),
        key=lambda t: t.get("updated_at", 0),
    )
    drop = len(_TASKS) - _MAX_TASKS
    for t in finished[:drop]:
        _TASKS.pop(t["id"], None)


def create_task(
    kind: str,
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    try:
        service_id, model, _meta = resolve_model(payload.get("model", ""), services, get_api_key)
    except V1Error as e:
        return {"body": _error_body(e.message), "status": e.status}

    prompt = str(payload.get("prompt") or "").strip()
    images = _normalize_images(payload)
    aspect_ratio = str(payload.get("aspect_ratio") or payload.get("size") or "").strip()
    duration = str(payload.get("duration") or "").strip()

    task_id = uuid.uuid4().hex
    with _TASK_LOCK:
        _TASKS[task_id] = {
            "id": task_id,
            "status": "queued",
            "kind": kind,
            "model": model,
            "service": service_id,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        _prune_tasks_locked()

    # 固定大小线程池：并发上限由 _MAX_CONCURRENT_TASKS 控制，
    # 超出排队的任务保持 queued，避免无限制起线程把下游网关与本机压垮。
    _EXECUTOR.submit(
        _run_task,
        task_id, kind, service_id, model, prompt, images, aspect_ratio, duration, services, get_api_key,
    )
    return {"body": {"id": task_id, "status": "queued", "model": model, "service": service_id}, "status": 200}


def get_task(task_id: str, kind: str) -> dict[str, Any]:
    with _TASK_LOCK:
        task = _TASKS.get(str(task_id))
        if task is None:
            raise V1Error(404, f"unknown task: {task_id}")
        # 超时守卫：同步生成调用无法中途打断，查询时把滞留任务判定为超时失败，
        # 避免下游卡死时任务永远停在 processing。
        if task["status"] in ("queued", "processing"):
            started = task.get("started_at") or task.get("created_at") or 0
            if started and (time.time() - started) > _TASK_TIMEOUT_SEC:
                task["status"] = "failed"
                task["error"] = f"任务超时（超过 {int(_TASK_TIMEOUT_SEC)} 秒未完成）"
                task["updated_at"] = time.time()
        return _task_public(task, kind)
