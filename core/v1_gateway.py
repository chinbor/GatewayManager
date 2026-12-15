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
import collections
import http.client
import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from core import model_catalog, model_health, model_tester

_TASK_LOCK = threading.Lock()
_TASKS: dict[str, dict[str, Any]] = {}
_MAX_TASKS = 500

# 异步任务并发上限：避免一次提交几十个任务把下游网关打爆或耗尽本机资源。
_MAX_CONCURRENT_TASKS = int(os.environ.get("GM_V1_MAX_CONCURRENT", "4") or 4)
# 单个任务最长处理时间；超时标记失败，防止线程被永远占住。
_TASK_TIMEOUT_SEC = float(os.environ.get("GM_V1_TASK_TIMEOUT", "900") or 900)
_EXECUTOR = ThreadPoolExecutor(max_workers=_MAX_CONCURRENT_TASKS, thread_name_prefix="gm-v1-task")

# 模型索引缓存：resolve_model 每次遍历全部网关模型会重复触发模型列表读取，
# 这里缓存 id -> [(service_id, desc), ...]，TTL 与 model_catalog 的缓存对齐。
_INDEX_LOCK = threading.Lock()
_MODEL_INDEX: dict[str, tuple[str, str]] = {}
_MODEL_CANDIDATES: dict[str, list[tuple[str, str]]] = {}
_MODEL_INDEX_AT = 0.0
_MODEL_INDEX_TTL = 20.0

# 聚合网关调用统计（内存态）
_METRICS_LOCK = threading.Lock()
_METRICS_TOTAL = 0
_METRICS_OK = 0
_METRICS_FAIL = 0
_METRICS_LATENCY_SUM = 0.0
_METRICS_BY_GATEWAY: dict[str, dict[str, int]] = {}
_METRICS_BY_MODEL: dict[str, dict[str, int]] = {}
_RECENT_CALLS: collections.deque[dict[str, Any]] = collections.deque(maxlen=80)
_EVENT_HOOK: Callable[[str], None] | None = None


def set_event_hook(fn: Callable[[str], None] | None) -> None:
    global _EVENT_HOOK
    _EVENT_HOOK = fn


def record_metric(
    endpoint: str,
    service_id: str,
    model: str,
    ok: bool,
    status: int,
    elapsed_ms: float,
    stream: bool = False,
    failover: bool = False,
    error: str = "",
) -> None:
    global _METRICS_TOTAL, _METRICS_OK, _METRICS_FAIL, _METRICS_LATENCY_SUM
    ts = time.strftime("%H:%M:%S")
    with _METRICS_LOCK:
        _METRICS_TOTAL += 1
        if ok:
            _METRICS_OK += 1
        else:
            _METRICS_FAIL += 1
        _METRICS_LATENCY_SUM += max(0.0, float(elapsed_ms))
        if service_id:
            gw = _METRICS_BY_GATEWAY.setdefault(service_id, {"total": 0, "ok": 0, "fail": 0})
            gw["total"] += 1
            gw["ok" if ok else "fail"] += 1
        if model:
            md = _METRICS_BY_MODEL.setdefault(model, {"total": 0, "ok": 0, "fail": 0})
            md["total"] += 1
            md["ok" if ok else "fail"] += 1
        _RECENT_CALLS.appendleft({
            "time": ts,
            "endpoint": endpoint,
            "service": service_id,
            "model": model,
            "ok": ok,
            "status": status,
            "elapsed_ms": round(elapsed_ms, 1),
            "stream": stream,
            "failover": failover,
            "error": error[:160] if error else "",
        })
    hook = _EVENT_HOOK
    if hook is not None:
        tag = "OK" if ok else f"ERR({status})"
        fo = " [failover]" if failover else ""
        st = " [stream]" if stream else ""
        err_s = f" - {error[:100]}" if error else ""
        try:
            hook(f"[v1] {endpoint} {service_id}/{model} {tag} {elapsed_ms:.0f}ms{st}{fo}{err_s}")
        except Exception:
            pass


def get_stats() -> dict[str, Any]:
    with _METRICS_LOCK:
        total = _METRICS_TOTAL
        ok = _METRICS_OK
        fail = _METRICS_FAIL
        avg_ms = round(_METRICS_LATENCY_SUM / total, 1) if total > 0 else 0.0
        success_rate = round((ok / total) * 100.0, 1) if total > 0 else 100.0
        by_gw = {k: dict(v) for k, v in _METRICS_BY_GATEWAY.items()}
        by_model = dict(
            sorted(_METRICS_BY_MODEL.items(), key=lambda kv: kv[1]["total"], reverse=True)[:15]
        )
        recent = list(_RECENT_CALLS)[:40]
    with _TASK_LOCK:
        active_tasks = sum(1 for t in _TASKS.values() if t["status"] in ("queued", "processing"))
        total_tasks = len(_TASKS)
    return {
        "total": total,
        "ok": ok,
        "fail": fail,
        "success_rate": success_rate,
        "avg_latency_ms": avg_ms,
        "by_gateway": by_gw,
        "top_models": by_model,
        "recent": recent,
        "active_tasks": active_tasks,
        "total_tasks": total_tasks,
    }


def reset_stats() -> None:
    global _METRICS_TOTAL, _METRICS_OK, _METRICS_FAIL, _METRICS_LATENCY_SUM
    with _METRICS_LOCK:
        _METRICS_TOTAL = 0
        _METRICS_OK = 0
        _METRICS_FAIL = 0
        _METRICS_LATENCY_SUM = 0.0
        _METRICS_BY_GATEWAY.clear()
        _METRICS_BY_MODEL.clear()
        _RECENT_CALLS.clear()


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


def _build_model_index(
    services: list[dict[str, Any]], get_api_key: Callable[[str], str]
) -> tuple[dict[str, tuple[str, str]], dict[str, list[tuple[str, str]]]]:
    """构建 model_id -> 首个网关 与 model_id -> 全部候选网关列表。"""
    index: dict[str, tuple[str, str]] = {}
    candidates: dict[str, list[tuple[str, str]]] = {}
    for svc in services:
        listing = model_catalog.list_service_models(svc["id"], services, get_api_key)
        for m in listing.get("models") or []:
            pair = (svc["id"], m.get("desc", ""))
            index.setdefault(m["id"], pair)
            cands = candidates.setdefault(m["id"], [])
            if all(existing_sid != svc["id"] for existing_sid, _ in cands):
                cands.append(pair)
    return index, candidates


def _get_model_index(services: list[dict[str, Any]], get_api_key: Callable[[str], str]) -> dict[str, tuple[str, str]]:
    global _MODEL_INDEX, _MODEL_CANDIDATES, _MODEL_INDEX_AT
    now = time.time()
    with _INDEX_LOCK:
        if _MODEL_INDEX and (now - _MODEL_INDEX_AT) < _MODEL_INDEX_TTL:
            return _MODEL_INDEX
    index, candidates = _build_model_index(services, get_api_key)
    with _INDEX_LOCK:
        # 空索引通常意味着网关暂时不可达，不缓存，下次请求重建。
        if index:
            _MODEL_INDEX = index
            _MODEL_CANDIDATES = candidates
            _MODEL_INDEX_AT = now
        else:
            _MODEL_INDEX = {}
            _MODEL_CANDIDATES = {}
            _MODEL_INDEX_AT = 0.0
    return index


def _get_model_candidates_map(
    services: list[dict[str, Any]], get_api_key: Callable[[str], str]
) -> dict[str, list[tuple[str, str]]]:
    _get_model_index(services, get_api_key)
    with _INDEX_LOCK:
        return {k: list(v) for k, v in _MODEL_CANDIDATES.items()}


def invalidate_model_index() -> None:
    """清空模型索引缓存（网关启停或模型目录刷新后调用）。"""
    global _MODEL_INDEX_AT
    with _INDEX_LOCK:
        _MODEL_INDEX_AT = 0.0


def _health_rank(service_id: str, model_id: str, health_ledger: dict[str, Any]) -> int:
    scopes = health_ledger.get(f"{service_id}/{model_id}")
    if not scopes:
        return 1
    summary = model_health.summarize(scopes)
    return {
        "passed": 0,
        "untested": 1,
        "stale": 2,
        "partial": 3,
        "failed": 10,
    }.get(summary.get("status", "untested"), 1)


def resolve_model_candidates(
    model_ref: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    runtime_cache: dict[str, dict[str, Any]] | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """把公开模型引用解析为按健康度排序的候选列表 [(service_id, model_id, meta), ...]。"""
    ref = (model_ref or "").strip()
    if not ref:
        raise V1Error(400, "model is required")

    if "/" in ref:
        sid, _, mid = ref.partition("/")
        if any(s["id"] == sid for s in services):
            if not mid:
                raise V1Error(400, f"invalid model reference: {ref}")
            return [(sid, mid, model_catalog.classify_model_meta(sid, mid))]

    cands = _get_model_candidates_map(services, get_api_key).get(ref)
    if not cands:
        raise V1Error(404, f"unknown model: {ref}")

    health_ledger = model_health.read() if len(cands) > 1 else {}

    def _sort_key(item: tuple[int, tuple[str, str]]) -> tuple[int, int, int]:
        orig_idx, (sid, _desc) = item
        offline_penalty = 0
        if runtime_cache is not None and sid in runtime_cache:
            if not (runtime_cache.get(sid) or {}).get("running"):
                offline_penalty = 100
        h_rank = _health_rank(sid, ref, health_ledger) if health_ledger else 0
        return (offline_penalty, h_rank, orig_idx)

    ordered = [pair for _idx, pair in sorted(enumerate(cands), key=_sort_key)]
    return [(sid, ref, model_catalog.classify_model_meta(sid, ref, desc)) for sid, desc in ordered]


def resolve_model(
    model_ref: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> tuple[str, str, dict[str, Any]]:
    """把公开模型引用解析为 (service_id, model_id, meta)。"""
    return resolve_model_candidates(model_ref, services, get_api_key)[0]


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


def _svc_port(services: list[dict[str, Any]], service_id: str) -> int | None:
    svc = next((s for s in services if s.get("id") == service_id), None)
    return int(svc["port"]) if svc and svc.get("port") else None


def _upstream_chat_passthrough(
    service_id: str,
    port: int,
    model_id: str,
    payload: dict[str, Any],
    api_key: str,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """透明代理 OpenAI /v1/chat/completions：保留完整 messages/tools/参数，支持真流式 SSE。"""
    fwd = dict(payload)
    fwd["model"] = model_id
    is_stream = bool(fwd.get("stream"))
    raw_body = json.dumps(fwd, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if is_stream else "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST", "/v1/chat/completions", body=raw_body, headers=headers)
        resp = conn.getresponse()
    except Exception as exc:
        try:
            conn.close()
        except Exception:
            pass
        return {"ok": False, "retryable": True, "status": 502, "error": f"上游连接失败({service_id}): {exc}"}

    status = resp.status
    ctype = (resp.getheader("Content-Type") or "").lower()

    if status >= 400:
        err_bytes = resp.read()
        conn.close()
        err_text = err_bytes.decode("utf-8", "replace").strip()
        retryable = status in (429, 500, 502, 503, 504)
        try:
            parsed_err = json.loads(err_text)
        except Exception:
            parsed_err = _error_body(err_text[:400] or f"HTTP {status}")
        return {
            "ok": False,
            "retryable": retryable,
            "status": status,
            "body": parsed_err,
            "error": err_text[:200] or f"HTTP {status}",
        }

    if is_stream and "text/event-stream" in ctype:
        def _iter_chunks():
            try:
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    yield chunk
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        return {
            "ok": True,
            "status": 200,
            "stream_iter": _iter_chunks,
            "content_type": resp.getheader("Content-Type") or "text/event-stream; charset=utf-8",
        }

    body_bytes = resp.read()
    conn.close()
    try:
        parsed = json.loads(body_bytes.decode("utf-8", "replace"))
        if isinstance(parsed, dict):
            parsed.setdefault("gateway", {"service": service_id})
        return {"ok": True, "status": status, "body": parsed}
    except Exception as exc:
        return {"ok": False, "retryable": False, "status": 502, "error": f"上游响应非 JSON: {exc}"}


def proxy_chat_completions(
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    runtime_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """聚合层 /v1/chat/completions 入口：文本模型真透传+真流式+健康路由+自动故障回退；媒体模型走兼容管道。"""
    t0 = time.monotonic()
    model_ref = str(payload.get("model") or "").strip()
    is_stream = bool(payload.get("stream"))
    try:
        candidates = resolve_model_candidates(model_ref, services, get_api_key, runtime_cache=runtime_cache)
    except V1Error as e:
        record_metric("/v1/chat/completions", "", model_ref, False, e.status, (time.monotonic() - t0) * 1000, stream=is_stream, error=e.message)
        return {"body": _error_body(e.message), "status": e.status}

    last_err: dict[str, Any] = {"body": _error_body("所有候选网关均不可用"), "status": 502}
    for idx, (service_id, model_id, meta) in enumerate(candidates):
        is_failover = idx > 0
        cat = str(meta.get("category") or "text")
        port = _svc_port(services, service_id)

        # 文本模型且目标网关端口已知：走透明直通（保留完整 messages/tools/参数与真流式 SSE）
        if cat == "text" and port is not None:
            api_key = get_api_key(service_id)
            res = _upstream_chat_passthrough(service_id, port, model_id, payload, api_key)
            if res.get("ok"):
                if res.get("stream_iter"):
                    orig_iter = res["stream_iter"]

                    def _tracked_iter(
                        _iter_fn=orig_iter,
                        _sid=service_id,
                        _mid=model_id,
                        _t0=t0,
                        _fo=is_failover,
                    ):
                        ok_flag = True
                        err_msg = ""
                        try:
                            yield from _iter_fn()
                        except Exception as exc:
                            ok_flag = False
                            err_msg = str(exc)
                            raise
                        finally:
                            record_metric(
                                "/v1/chat/completions",
                                _sid,
                                _mid,
                                ok_flag,
                                200 if ok_flag else 502,
                                (time.monotonic() - _t0) * 1000,
                                stream=True,
                                failover=_fo,
                                error=err_msg,
                            )

                    return {
                        "status": 200,
                        "stream_iter": _tracked_iter,
                        "content_type": res.get("content_type") or "text/event-stream; charset=utf-8",
                        "gateway": service_id,
                    }
                body = res.get("body")
                if isinstance(body, dict):
                    body["gateway"] = {"service": service_id, "failover": is_failover}
                record_metric(
                    "/v1/chat/completions",
                    service_id,
                    model_id,
                    True,
                    int(res.get("status", 200)),
                    (time.monotonic() - t0) * 1000,
                    stream=False,
                    failover=is_failover,
                )
                return {"status": int(res.get("status", 200)), "body": body}

            err_msg = str(res.get("error") or "上游失败")
            last_err = {
                "body": res.get("body") or _error_body(err_msg),
                "status": int(res.get("status", 502)),
            }
            if res.get("retryable") and idx + 1 < len(candidates):
                continue
            record_metric(
                "/v1/chat/completions",
                service_id,
                model_id,
                False,
                last_err["status"],
                (time.monotonic() - t0) * 1000,
                stream=is_stream,
                failover=is_failover,
                error=err_msg,
            )
            return last_err

        # 非文本（生图/视频/音乐/音频）走原有媒体兼容管道，同时支持多网关回退
        sub_payload = dict(payload)
        sub_payload["model"] = f"{service_id}/{model_id}"
        res = chat_completions(sub_payload, services, get_api_key)
        if res.get("status", 500) < 400:
            if isinstance(res.get("body"), dict):
                res["body"]["gateway"] = {"service": service_id, "failover": is_failover}
            record_metric(
                "/v1/chat/completions",
                service_id,
                model_id,
                True,
                int(res.get("status", 200)),
                (time.monotonic() - t0) * 1000,
                stream=is_stream,
                failover=is_failover,
            )
            return res
        err_msg = str(((res.get("body") or {}).get("error") or {}).get("message") or "生成失败")
        last_err = res
        if idx + 1 < len(candidates):
            continue
        record_metric(
            "/v1/chat/completions",
            service_id,
            model_id,
            False,
            int(res.get("status", 502)),
            (time.monotonic() - t0) * 1000,
            stream=is_stream,
            failover=is_failover,
            error=err_msg,
        )
        return last_err

    return last_err


def images_generations(
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    runtime_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    model_ref = str(payload.get("model") or "").strip()
    try:
        candidates = resolve_model_candidates(model_ref, services, get_api_key, runtime_cache=runtime_cache)
    except V1Error as e:
        record_metric("/v1/images/generations", "", model_ref, False, e.status, (time.monotonic() - t0) * 1000, error=e.message)
        return {"body": _error_body(e.message), "status": e.status}

    prompt = str(payload.get("prompt") or "").strip()
    images = _normalize_images(payload)
    aspect_ratio = str(payload.get("aspect_ratio") or payload.get("size") or "").strip()

    last_err = "生图失败"
    for idx, (service_id, model, _meta) in enumerate(candidates):
        result = _execute(service_id, model, prompt, images, aspect_ratio, "", services, get_api_key)
        if result.get("ok"):
            out_images = result.get("images") or []
            record_metric("/v1/images/generations", service_id, model, True, 200, (time.monotonic() - t0) * 1000, failover=idx > 0)
            return {
                "body": {
                    "created": int(time.time()),
                    "data": [_media_url_to_item(u) for u in out_images],
                    "gateway": {"service": service_id, "failover": idx > 0},
                    "gateway_media": {"images": out_images, "videos": [], "audios": []},
                },
                "status": 200,
            }
        last_err = str(result.get("error") or "生图失败")
        if idx + 1 < len(candidates):
            continue
        record_metric("/v1/images/generations", service_id, model, False, 502, (time.monotonic() - t0) * 1000, failover=idx > 0, error=last_err)
    return {"body": _error_body(last_err), "status": 502}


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
    t0 = time.monotonic()
    with _TASK_LOCK:
        task = _TASKS.get(task_id)
        if task is None or task.get("status") == "cancelled":
            return
        task["status"] = "processing"
        task["started_at"] = time.time()
        task["updated_at"] = time.time()
    result = None
    try:
        result = _execute(service_id, model, prompt, images, aspect_ratio, duration, services, get_api_key)
    except Exception as exc:  # 兜底：非预期异常也不能让任务永远卡在 processing
        result = {"ok": False, "error": f"internal error: {exc}"}
    elapsed_ms = (time.monotonic() - t0) * 1000
    with _TASK_LOCK:
        task = _TASKS.get(task_id)
        if task is None or task.get("status") == "cancelled":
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
    record_metric(
        f"/v1/{kind}/task",
        service_id,
        model,
        bool(result.get("ok")),
        200 if result.get("ok") else 502,
        elapsed_ms,
        error="" if result.get("ok") else str(result.get("error") or "生成失败"),
    )


def _prune_tasks_locked() -> None:
    if len(_TASKS) <= _MAX_TASKS:
        return
    finished = sorted(
        (t for t in _TASKS.values() if t["status"] in ("succeeded", "failed", "cancelled")),
        key=lambda t: t.get("updated_at", 0),
    )
    drop = len(_TASKS) - _MAX_TASKS
    for t in finished[:drop]:
        _TASKS.pop(t["id"], None)


def list_tasks(limit: int = 50) -> list[dict[str, Any]]:
    with _TASK_LOCK:
        now = time.time()
        items = sorted(_TASKS.values(), key=lambda t: t.get("created_at", 0), reverse=True)[:limit]
        out: list[dict[str, Any]] = []
        for task in items:
            if task["status"] in ("queued", "processing"):
                started = task.get("started_at") or task.get("created_at") or 0
                if started and (now - started) > _TASK_TIMEOUT_SEC:
                    task["status"] = "failed"
                    task["error"] = f"任务超时（超过 {int(_TASK_TIMEOUT_SEC)} 秒未完成）"
                    task["updated_at"] = now
            pub = _task_public(task, str(task.get("kind") or "image"))
            pub["prompt_preview"] = str(task.get("prompt") or "")[:80]
            out.append(pub)
        return out


def cancel_task(task_id: str) -> tuple[bool, str]:
    with _TASK_LOCK:
        task = _TASKS.get(str(task_id))
        if task is None:
            return False, "任务不存在"
        if task["status"] not in ("queued", "processing"):
            return False, f"任务当前状态为 {task['status']}，无法取消"
        task["status"] = "cancelled"
        task["error"] = "用户已取消"
        task["updated_at"] = time.time()
        return True, "任务已标记取消"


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
            "prompt": prompt[:200],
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
