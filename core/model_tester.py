from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
import re
import time
import urllib.parse
import uuid
import wave
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from core import model_health
from core.model_catalog import classify_model_meta


_VIDEO_HTTP_TIMEOUT_SEC = 900
_CHAT_HTTP_TIMEOUT_SEC = 360


# 异步生成可在轮询前停止，避免把函数对象塞入请求体或日志。
active_check = ContextVar("active_check", default=None)


def _http_json(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        if resp.status >= 400:
            raise _LocalHttpError(resp.status, resp.reason or "", raw[:400], method)
        return json.loads(raw)
    finally:
        conn.close()


class _LocalHttpError(Exception):
    def __init__(self, status: int, reason: str, detail: str, method: str = "POST") -> None:
        self.method = method
        super().__init__(detail or reason)
        self.status = status
        self.reason = reason
        self.detail = detail


def _extract_media_from_text(full_text: str) -> tuple[list[str], list[str], list[str], str]:
    out_imgs: list[str] = []
    out_vids: list[str] = []
    out_auds: list[str] = []
    out_imgs += re.findall(r"!\[[^\]]*\]\((https?://[^)\s]+|data:image/[^)\s]+)\)", full_text)
    out_imgs += re.findall(r"<img[^>]+src=['\"]([^'\"]+)['\"]", full_text, re.I)
    out_imgs += re.findall(r"(data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+)", full_text)
    out_vids += re.findall(r"<video[^>]+src=['\"]([^'\"]+)['\"]", full_text, re.I)
    out_vids += re.findall(r"(https?://[^\s)\"']+\.(?:mp4|webm|mov)(?:\?[^\s)\"']*)?)", full_text, re.I)
    out_vids += re.findall(r"(data:video/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+)", full_text)
    raw_aud_uris: list[str] = []
    raw_aud_uris += re.findall(r"<audio[^>]+src=['\"]([^'\"]+)['\"]", full_text, re.I)
    raw_aud_uris += re.findall(r"(https?://[^\s)\"']+\.(?:mp3|wav|ogg|m4a|flac)(?:\?[^\s)\"']*)?)", full_text, re.I)
    raw_aud_uris += re.findall(r"(data:audio/[^)\"'\s]+;base64,[A-Za-z0-9+/=]+)", full_text)
    raw_aud_uris += re.findall(r"(data:audio/[^)\"']+?;base64,[A-Za-z0-9+/=]+)", full_text)
    for aud_uri in dict.fromkeys(raw_aud_uris):
        if "audio/l16" in aud_uri.lower() or "audio/pcm" in aud_uri.lower():
            try:
                header_part, b64_part = aud_uri.split(";base64,", 1)
                rate_m = re.search(r"rate=(\d+)", header_part)
                ch_m = re.search(r"channels=(\d+)", header_part)
                sr = int(rate_m.group(1)) if rate_m else 24000
                ch = int(ch_m.group(1)) if ch_m else 1
                pcm_bytes = base64.b64decode(b64_part)
                buf = io.BytesIO()
                with wave.open(buf, "wb") as wf:
                    wf.setnchannels(ch)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm_bytes)
                out_auds.append("data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode("ascii"))
            except Exception:
                out_auds.append(aud_uri)
        else:
            out_auds.append(aud_uri)

    display_text = re.sub(
        r"data:(image|video|audio)/[^;\"')]+(?:;[^;\"')]+)*;base64,[A-Za-z0-9+/=]{120,}",
        lambda m: f"[已渲染内联 {m.group(1)} 媒体，base64 长度 {len(m.group(0))} 字符]",
        full_text,
    )
    return (
        list(dict.fromkeys(out_imgs)),
        list(dict.fromkeys(out_auds)),
        list(dict.fromkeys(out_vids)),
        display_text,
    )


def _run_model_test(
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    check = active_check.get()
    service_id = payload.get("service_id") or payload.get("id") or ""
    model = (payload.get("model") or "").strip()
    prompt = (payload.get("prompt") or "").strip()
    images: list[str] = payload.get("images") or []
    aspect_ratio = (payload.get("aspect_ratio") or "").strip()
    duration_str = (payload.get("duration") or "").strip()
    resolution = (payload.get("resolution") or "").strip()
    quality = (payload.get("quality") or "").strip()
    negative_prompt = (payload.get("negative_prompt") or "").strip()
    voice = (payload.get("voice") or "").strip()
    temperature_val = payload.get("temperature")
    video_media_id = (payload.get("video_media_id") or "").strip()
    source_videos: list[str] = [str(v).strip() for v in (payload.get("source_videos") or []) if str(v).strip()]
    raw_n = payload.get("n")
    try:
        n_val = max(1, min(4, int(raw_n))) if raw_n is not None else 1
    except Exception:
        n_val = 1
    protocol = (payload.get("protocol") or "auto").strip()

    svc = next((s for s in services if s["id"] == service_id), None)
    if not svc:
        return {"ok": False, "error": "未知网关"}
    if not model:
        return {"ok": False, "error": "请选择模型"}
    if not prompt:
        return {"ok": False, "error": "请输入测试提示词"}

    meta = classify_model_meta(service_id, model)
    if meta.get("min_images", 0) > len(images):
        return {
            "ok": False,
            "error": f"当前模型 ({model}) 为 {meta['badge']}，至少需要上传 {meta['min_images']} 张参考图！",
        }
    if meta.get("requires_video_id") and not video_media_id:
        return {
            "ok": False,
            "error": f"当前模型 ({model}) 为视频延长模型，请填写源视频的 mediaGenerationId！",
        }

    port = int(svc["port"])
    key = get_api_key(service_id)
    t0 = time.time()

    if protocol == "auto":
        protocol = (meta.get("protocols") or ["chat_completions"])[0]

    try:
        if service_id == "grok2api" or protocol == "grok_media":
            from core import grok_adapter

            if not key:
                return {"ok": False, "error": "Grok 未配置 PRISMGATE_GROK_API_KEY，默认禁用"}
            try:
                qualified = grok_adapter.qualify_model(model)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            published = {item["id"] for item in grok_adapter.list_models(port, key)}
            if qualified not in published:
                probe = grok_adapter.probe_account(port)
                detail = str(probe.get("detail") or probe.get("summary") or "当前没有可调用的 Grok 模型")
                return {"ok": False, "error": f"Grok 模型不可调用：{detail}"}
            payload = dict(payload)
            payload["model"] = qualified
            return grok_adapter.run_model(payload, port, key, check_active=active_check.get())

        if protocol == "gemini_native":
            path = f"/v1beta/models/{urllib.parse.quote(model)}:generateContent"
            headers = {"Content-Type": "application/json"}
            if key:
                headers["x-goog-api-key"] = key
                headers["Authorization"] = f"Bearer {key}"
            parts_req: list[dict[str, Any]] = [{"text": prompt}]
            for data_url in images:
                if data_url.startswith("data:") and ";base64," in data_url:
                    head, b64 = data_url.split(";base64,", 1)
                    mime = head[5:] or "image/jpeg"
                    parts_req.append({"inlineData": {"mimeType": mime, "data": b64}})
            body: dict[str, Any] = {"contents": [{"parts": parts_req}]}
            if aspect_ratio:
                body["generationConfig"] = {"imageConfig": {"aspectRatio": aspect_ratio}}
            data = _http_json(port, "POST", path, headers, body, timeout=240)
            out_imgs, out_txts = [], []
            for cand in data.get("candidates") or []:
                for part in (cand.get("content") or {}).get("parts") or []:
                    if "inlineData" in part:
                        mime = part["inlineData"].get("mimeType", "image/jpeg")
                        b64 = part["inlineData"].get("data", "")
                        if b64:
                            out_imgs.append(f"data:{mime};base64,{b64}")
                    elif "text" in part:
                        out_txts.append(part["text"])
            return {
                "ok": True,
                "elapsed_sec": round(time.time() - t0, 2),
                "text": "\n".join(out_txts) or f"Gemini 原生接口成功返回 {len(out_imgs)} 张图片",
                "images": out_imgs,
                "audios": [],
                "videos": [],
            }

        if protocol == "vids_media":
            headers = {"Content-Type": "application/json", "Idempotency-Key": uuid.uuid4().hex}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            poll_headers = {"Authorization": f"Bearer {key}"} if key else {}

            def _fetch_vids_binary(rel_or_abs: str) -> bytes:
                p_url = rel_or_abs
                if p_url.startswith("http://") or p_url.startswith("https://"):
                    p_url = urllib.parse.urlparse(p_url).path or p_url
                conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=120)
                try:
                    conn.request("GET", p_url, headers=poll_headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                    if resp.status >= 400:
                        raise _LocalHttpError(resp.status, resp.reason or "", raw.decode("utf-8", "replace")[:300], "GET")
                    return raw
                finally:
                    conn.close()

            def _strip_data_b64(u: str) -> str:
                if u.startswith("data:") and ";base64," in u:
                    return u.split(";base64,", 1)[1]
                return u

            if "image" in model.lower():
                body = {"model": model, "prompt": prompt, "n": n_val, "response_format": "b64_json"}
                if aspect_ratio in ("1:1", "16:9", "9:16"):
                    body["aspect_ratio"] = aspect_ratio
                data = _http_json(port, "POST", "/v1/images/generations", headers, body, timeout=300)
                out_imgs = [
                    it.get("url") or f"data:image/jpeg;base64,{it['b64_json']}"
                    for it in (data.get("data") or [])
                    if it.get("url") or it.get("b64_json")
                ]
                return {
                    "ok": True,
                    "elapsed_sec": round(time.time() - t0, 2),
                    "text": f"Vids2API 生图完成（{len(out_imgs)} 张）",
                    "images": out_imgs,
                    "audios": [],
                    "videos": [],
                }

            if "speech" in model.lower() or "tts" in model.lower():
                conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=300)
                try:
                    s_body = json.dumps({"model": model, "input": prompt, "voice": voice or "Puck"}).encode("utf-8")
                    conn.request("POST", "/v1/audio/speech", body=s_body, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                    if resp.status >= 400:
                        raise _LocalHttpError(resp.status, resp.reason or "", raw.decode("utf-8", "replace")[:300])
                    if resp.status == 200 and raw[:4] == b"RIFF":
                        wav_b64 = base64.b64encode(raw).decode("ascii")
                        return {
                            "ok": True,
                            "elapsed_sec": round(time.time() - t0, 2),
                            "text": "Vids2API 语音合成完成",
                            "images": [],
                            "audios": [f"data:audio/wav;base64,{wav_b64}"],
                            "videos": [],
                        }
                    # 202 异步收据轮询
                    rec = json.loads(raw.decode("utf-8", "replace"))
                    gid = ((rec.get("error") or {}).get("vids_receipt") or {}).get("id") or rec.get("id")
                    while gid and (time.time() - t0) < 300:
                        time.sleep(2)
                        if check and not check():
                            return {"ok": False, "stopped": True}
                        st_d = _http_json(port, "GET", f"/v1/vids/generations/{urllib.parse.quote(str(gid))}", poll_headers, timeout=15)
                        st = str(st_d.get("status") or "").lower()
                        if st == "completed":
                            wav_raw = _fetch_vids_binary(f"/v1/vids/generations/{gid}/content")
                            wav_b64 = base64.b64encode(wav_raw).decode("ascii")
                            return {
                                "ok": True,
                                "elapsed_sec": round(time.time() - t0, 2),
                                "text": "Vids2API 语音合成完成",
                                "images": [],
                                "audios": [f"data:audio/wav;base64,{wav_b64}"],
                                "videos": [],
                            }
                        if st in ("failed", "error"):
                            return {"ok": False, "elapsed_sec": round(time.time() - t0, 2), "error": f"Vids2API 语音失败: {st_d}"}
                    return {"ok": False, "elapsed_sec": round(time.time() - t0, 2), "outcome_unknown": True, "error": "Vids2API 语音合成超时"}
                finally:
                    conn.close()

            # vids-video
            is_portrait = aspect_ratio in ("9:16", "3:4")
            is_1080 = "1080" in (resolution or "").lower()
            v_size = ("1080x1920" if is_1080 else "720x1280") if is_portrait else ("1920x1080" if is_1080 else "1280x720")
            secs = 5
            if duration_str and duration_str.isdigit():
                secs = max(3, min(15, int(duration_str)))
            v_body: dict[str, Any] = {"model": model, "prompt": prompt, "seconds": secs, "size": v_size}
            if video_media_id:
                v_body["mode"] = "extend"
                v_body["source_id"] = video_media_id
            elif len(images) > 1:
                v_body["mode"] = "ingredients"
                v_body["images_base64"] = [_strip_data_b64(u) for u in images]
            elif len(images) == 1:
                v_body["mode"] = "animate"
                v_body["image_base64"] = _strip_data_b64(images[0])
            else:
                v_body["mode"] = "text"

            v_data = _http_json(port, "POST", "/v1/videos", headers, v_body, timeout=_VIDEO_HTTP_TIMEOUT_SEC)
            vid_id = str(v_data.get("id") or "")
            content_url = str(v_data.get("content_url") or "")
            status_v = str(v_data.get("status") or "").lower()
            while status_v != "completed" and vid_id and (time.time() - t0) < _VIDEO_HTTP_TIMEOUT_SEC:
                if status_v in ("failed", "error", "cancelled"):
                    return {"ok": False, "elapsed_sec": round(time.time() - t0, 2), "error": f"Vids2API 视频失败: {v_data}"}
                time.sleep(3)
                if check and not check():
                    return {"ok": False, "stopped": True}
                v_data = _http_json(port, "GET", f"/v1/videos/{urllib.parse.quote(vid_id)}", poll_headers, timeout=15)
                status_v = str(v_data.get("status") or "").lower()
                content_url = str(v_data.get("content_url") or content_url)
            if status_v != "completed" or not content_url:
                return {"ok": False, "elapsed_sec": round(time.time() - t0, 2), "outcome_unknown": True, "error": f"Vids2API 视频未完成: {v_data}"}
            mp4_bytes = _fetch_vids_binary(content_url)
            mp4_b64 = base64.b64encode(mp4_bytes).decode("ascii")
            return {
                "ok": True,
                "elapsed_sec": round(time.time() - t0, 2),
                "text": f"Vids2API 视频生成完成（{secs}s · {v_size}）",
                "images": [],
                "audios": [],
                "videos": [f"data:video/mp4;base64,{mp4_b64}"],
                "video_media_id": vid_id,
            }

        if protocol == "openai_images":
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            body = {"model": model, "prompt": prompt, "n": n_val}
            if aspect_ratio:
                body["aspect_ratio"] = aspect_ratio
            if images:
                body["images"] = images
            data = _http_json(port, "POST", "/v1/images/generations", headers, body, timeout=300)
            out_imgs = [
                it.get("url") or f"data:image/png;base64,{it['b64_json']}"
                for it in (data.get("data") or [])
                if it.get("url") or it.get("b64_json")
            ]
            return {
                "ok": True,
                "elapsed_sec": round(time.time() - t0, 2),
                "text": f"生图完成（模式: {'图生图' if images else '文生图'}{', 比例: ' + aspect_ratio if aspect_ratio else ''}）",
                "images": out_imgs,
                "audios": [],
                "videos": [],
            }

        if protocol == "openai_videos":
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            body = {"model": model, "prompt": prompt}
            if aspect_ratio:
                body["aspect_ratio"] = aspect_ratio
            if resolution:
                body["resolution"] = resolution
            if quality:
                body["quality"] = quality
            if duration_str and duration_str.isdigit():
                body["duration"] = int(duration_str)
            if images:
                body["images"] = images
            data = _http_json(port, "POST", "/v1/videos", headers, body, timeout=_VIDEO_HTTP_TIMEOUT_SEC)

            video_url = data.get("video_url") or data.get("url")
            if not video_url and isinstance(data.get("data"), list) and data["data"]:
                video_url = data["data"][0].get("url")
            task_id = data.get("id") or data.get("task_id")

            poll_headers = {"Authorization": f"Bearer {key}"} if key else {}
            while not video_url and task_id and (time.time() - t0) < _VIDEO_HTTP_TIMEOUT_SEC:
                time.sleep(3)
                if check and not check():
                    return {"ok": False, "stopped": True}
                pdata = _http_json(
                    port,
                    "GET",
                    f"/v1/videos/{urllib.parse.quote(str(task_id))}",
                    poll_headers,
                    timeout=15,
                )
                st = (pdata.get("status") or "").lower()
                if st in ("failed", "error", "cancelled"):
                    return {"ok": False, "elapsed_sec": round(time.time() - t0, 2), "error": f"视频任务失败: {pdata}"}
                video_url = pdata.get("video_url") or pdata.get("url")
                if not video_url and isinstance(pdata.get("data"), list) and pdata["data"]:
                    video_url = pdata["data"][0].get("url")

            if task_id and not video_url:
                return {"ok": False, "outcome_unknown": True, "error": "视频查询超时"}
            return {
                "ok": True,
                "elapsed_sec": round(time.time() - t0, 2),
                "text": f"视频生成完成: {video_url or ''}",
                "images": [],
                "audios": [],
                "videos": [video_url] if video_url else [],
            }

        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"

        final_prompt = prompt
        if negative_prompt and "negative prompt" not in final_prompt.lower():
            final_prompt = f"{final_prompt}\nNegative prompt: {negative_prompt}"
        if voice and meta.get("category") == "audio":
            final_prompt = f"[Voice: {voice}] {final_prompt}"
        if aspect_ratio and service_id in ("aistudio2api", "gemini2api", "flow2api"):
            final_prompt = f"{final_prompt} (aspect ratio {aspect_ratio})"
        if resolution and service_id in ("aistudio2api", "gemini2api", "flow2api"):
            final_prompt = f"{final_prompt} (resolution {resolution})"
        if quality and service_id in ("aistudio2api", "gemini2api", "flow2api"):
            final_prompt = f"{final_prompt} (quality {quality})"

        content_items: list[dict[str, Any]] = [{"type": "text", "text": final_prompt}]
        for data_url in images:
            content_items.append({"type": "image_url", "image_url": {"url": data_url}})
        if video_media_id and service_id == "flow2api" and "extend" in model.lower():
            content_items.append({"type": "image_url", "image_url": {"url": f"extend://{video_media_id}"}})

        msg_content: Any = final_prompt if len(content_items) == 1 else content_items
        use_stream = service_id in ("flow2api", "flowmusic2api")
        if service_id == "flow2api" and source_videos:
            # 对齐 Flow2API PR #214：Omni 视频编辑通过 Gemini 兼容 contents 的 inlineData 传入源视频
            gemini_parts: list[dict[str, Any]] = [{"text": final_prompt}]
            for sv in source_videos:
                if sv.startswith("data:") and ";base64," in sv:
                    head, b64 = sv.split(";base64,", 1)
                    mime = head[5:].split(";", 1)[0].strip() or "video/mp4"
                    gemini_parts.append({"inlineData": {"mimeType": mime, "data": b64}})
            for data_url in images:
                if data_url.startswith("data:") and ";base64," in data_url:
                    head, b64 = data_url.split(";base64,", 1)
                    mime = head[5:].split(";", 1)[0].strip() or "image/jpeg"
                    gemini_parts.append({"inlineData": {"mimeType": mime, "data": b64}})
            body = {
                "model": model,
                "contents": [{"role": "user", "parts": gemini_parts}],
                "stream": use_stream,
            }
        else:
            body = {
                "model": model,
                "messages": [{"role": "user", "content": msg_content}],
                "stream": use_stream,
            }
        if service_id == "flow2api" and meta.get("category") == "image" and n_val > 1:
            # 对齐 Flow2API PR #217：原生支持单次生成多张图片变体（1~4）
            body["n"] = n_val
        if temperature_val is not None and str(temperature_val) != "":
            with contextlib.suppress(ValueError):
                body["temperature"] = float(temperature_val)

        parts_text: list[str] = []
        reasoning_text: list[str] = []
        extra_auds: list[str] = []
        chat_timeout = _VIDEO_HTTP_TIMEOUT_SEC if meta.get("category") == "video" else _CHAT_HTTP_TIMEOUT_SEC
        if use_stream:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=chat_timeout)
            try:
                conn.request("POST", "/v1/chat/completions", body=json.dumps(body).encode("utf-8"), headers=headers)
                resp = conn.getresponse()
                if resp.status >= 400:
                    raise _LocalHttpError(resp.status, resp.reason or "", resp.read().decode("utf-8", "replace")[:400])
                while True:
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    ds = line[5:].strip()
                    if ds == "[DONE]":
                        break
                    with contextlib.suppress(json.JSONDecodeError):
                        chunk = json.loads(ds)
                        if chunk.get("error"):
                            return {"ok": False, "error": str(chunk["error"]), "elapsed_sec": round(time.time() - t0, 2)}
                        delta = ((chunk.get("choices") or [{}])[0]).get("delta") or {}
                        if delta.get("reasoning_content"):
                            reasoning_text.append(delta["reasoning_content"])
                        if delta.get("content"):
                            parts_text.append(delta["content"])
            finally:
                conn.close()
        else:
            data = _http_json(port, "POST", "/v1/chat/completions", headers, body, timeout=chat_timeout)
            if data.get("error"):
                return {"ok": False, "error": str(data["error"])}
            msg = ((data.get("choices") or [{}])[0]).get("message") or {}
            if isinstance(msg.get("audio"), dict) and msg["audio"].get("data"):
                extra_auds.append("data:audio/mpeg;base64," + str(msg["audio"]["data"]).strip())
            if msg.get("content"):
                if isinstance(msg["content"], str):
                    parts_text.append(msg["content"])
                elif isinstance(msg["content"], list):
                    for p in msg["content"]:
                        if isinstance(p, dict) and p.get("text"):
                            parts_text.append(p["text"])

        full_text = "".join(parts_text).strip() or "".join(reasoning_text).strip()
        out_imgs, out_auds, out_vids, display_text = _extract_media_from_text(full_text)
        if extra_auds:
            out_auds = list(dict.fromkeys(extra_auds + out_auds))

        # 提取 Flow2API 视频生成的 mediaGenerationId，供后续视频续写延长（*-extend）复用
        extracted_vid_id = ""
        m_vid_id = re.search(
            r"(?:mediaGenerationId|video_media_id|media_id)\s*[:=]\s*['\"]?([A-Za-z0-9_-]{12,})['\"]?",
            full_text + "\n" + "".join(reasoning_text),
            re.I,
        )
        if m_vid_id:
            extracted_vid_id = m_vid_id.group(1).strip()
        if not extracted_vid_id and out_vids:
            for vu in out_vids:
                m_uuid = re.search(r"/video/([0-9a-f-]{36})", str(vu), re.I)
                if m_uuid:
                    extracted_vid_id = m_uuid.group(1)
                    break

        if full_text.startswith("[错误:") and not out_imgs and not out_vids and not out_auds:
            return {
                "ok": False,
                "elapsed_sec": round(time.time() - t0, 2),
                "error": full_text,
            }

        res_obj: dict[str, Any] = {
            "ok": True,
            "elapsed_sec": round(time.time() - t0, 2),
            "text": display_text,
            "images": out_imgs,
            "audios": out_auds,
            "videos": out_vids,
        }
        if extracted_vid_id:
            res_obj["video_media_id"] = extracted_vid_id
        return res_obj
    except _LocalHttpError as he:
        return {"ok": False, "status": he.status, "outcome_unknown": he.method != "POST" or he.status in (408, 504), "elapsed_sec": round(time.time() - t0, 2), "error": f"HTTP {he.status}: {he.detail or he.reason}"}
    except Exception as e:
        return {"ok": False, "outcome_unknown": True, "elapsed_sec": round(time.time() - t0, 2), "error": str(e)}


def run_model_test(
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    service = payload.get("service_id") or payload.get("id") or ""
    model = (payload.get("model") or "").strip()
    meta = classify_model_meta(service, model)
    images = payload.get("images") or []
    if not model or not (payload.get("prompt") or "").strip():
        return {"ok": False, "error": "请选择模型并填写提示词"}
    if not any(s["id"] == service for s in services):
        return {"ok": False, "error": "未知网关"}
    if len(images) < meta.get("min_images", 0) or len(images) > meta.get("max_images", 0):
        return {"ok": False, "error": f"该模型需要 {meta.get('min_images', 0)}~{meta.get('max_images', 0)} 张参考图"}
    if meta.get("requires_video_id") and not payload.get("video_media_id"):
        return {"ok": False, "error": "视频延长模型需要源视频 Media ID"}
    if payload.get("protocol", "auto") not in ["auto", *meta["protocols"]]:
        return {"ok": False, "error": "当前模型不支持所选协议"}
    result = model_health.validate_result(meta["category"], _run_model_test(payload, services, get_api_key))
    check = active_check.get()
    if result.get("stopped") or (check and not check()):
        return result
    result["health"] = model_health.record(service, model, payload, result)
    return result
