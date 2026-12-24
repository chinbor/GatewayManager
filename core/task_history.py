# -*- coding: utf-8 -*-
"""/v1 异步任务历史查询、安全参数快照脱敏、失败日志定位与重试预览引擎。

职责边界：
- 严格脱敏与裁剪入库请求参数快照，不保存密钥、认证头、邮箱凭据或内联媒体大字段；
- 摘要与详情分离：时间分页仅返回轻摘要，单任务详情按 ID 读取并附带 retry_preview；
- 失败转日志：将网关 service 映射到控制台日志 Tab（未知或 Colab 回退至 manager）并给出过滤提示；
- 重试安全校验：缺失/不可完整恢复的参数明确告知并阻止错误重试，突出提示额度消耗与取消不等同退款。
"""
from __future__ import annotations

import re
import threading
import time
import urllib.parse
from typing import Any

from core import v1_task_store

# 允许按 kind 映射回既有 /v1 任务提交端点
KIND_TO_ENDPOINT: dict[str, str] = {
    "image": "/v1/images/tasks",
    "video": "/v1/videos",
    "audio": "/v1/audio/tasks",
}

# 主控制台底部日志抽屉支持的网关 Tab（与 ui/index.html #logTabs 对齐）
LOG_TAB_LABELS: dict[str, str] = {
    "aistudio2api": "AIStudio",
    "gemini2api": "Gemini",
    "flowmusic2api": "FlowMusic",
    "flow2api": "Flow",
    "vids2api": "Vids",
    "muse2api": "Muse",
    "grok2api": "Grok",
    "manager": "管家",
}

CANCEL_REFUND_NOTICE = "取消仅停止本机排队或等待，不等同于上游退款或返还已消耗额度。"
RETRY_COST_WARNING = "重新提交将作为全新任务发往上游网关，可能再次消耗对应平台的额度、积分或 Colab 计算单元。"

# 敏感键与敏感 URL query 关键字（双保险过滤）
_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "key",
    "secret",
    "token",
    "password",
    "passwd",
    "auth",
    "cookie",
    "credential",
    "bearer",
    "session",
    "email",
)

_SENSITIVE_QUERY_KEYS: set[str] = {
    "key",
    "api_key",
    "apikey",
    "token",
    "access_token",
    "auth",
    "authorization",
    "signature",
    "sig",
    "x-api-key",
    "x-goog-api-key",
    "password",
    "passwd",
    "secret",
    "cookie",
    "session",
    "x-amz-signature",
    "x-amz-credential",
    "x-amz-security-token",
    "googleaccessid",
}

_MAX_PROMPT_LEN = 4000
_MAX_NEG_PROMPT_LEN = 1000
_MAX_LYRICS_LEN = 2000
_MAX_URL_LEN = 1024
_MAX_DETAIL_INLINE_LEN = 256_000


def _is_sensitive_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _SENSITIVE_KEY_TOKENS)


def _classify_media_ref(raw_ref: str) -> tuple[bool, str]:
    """检查媒体引用是否可安全持久化并在重试时重放。

    仅允许短小、无凭据、无敏感 query 参数的 http(s) URL。
    data: 内联媒体、超长 URL、带鉴权参数的签名 URL 或非 http(s) 本地路径一律剥离。
    """
    val = str(raw_ref or "").strip()
    if not val:
        return False, "空媒体引用"
    low = val.lower()
    if low.startswith("data:"):
        return False, "包含内联媒体数据（data URL），未落盘存储，无法自动恢复"
    if len(val) > _MAX_URL_LEN:
        return False, "媒体引用过长（可能为内联或临时签名数据），未落盘存储，无法自动恢复"
    if not (low.startswith("http://") or low.startswith("https://")):
        return False, "包含非 HTTP(S) 媒体引用，未落盘存储，无法自动恢复"
    try:
        parsed = urllib.parse.urlparse(val)
    except Exception:
        return False, "媒体 URL 格式无效，未落盘存储"
    if parsed.username or parsed.password:
        return False, "媒体 URL 含认证凭据，已脱敏剥离，无法自动恢复"
    qs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    for k, _v in qs:
        kl = k.strip().lower()
        if kl in _SENSITIVE_QUERY_KEYS or _is_sensitive_key(kl):
            return False, "媒体 URL 含敏感鉴权参数，已脱敏剥离，无法自动恢复"
    return True, ""


def _sanitize_media_list(
    field_name: str,
    values: list[str],
    omitted_fields: list[dict[str, Any]],
) -> list[str]:
    kept: list[str] = []
    omitted_count = 0
    reasons: list[str] = []
    for item in values:
        ok, reason = _classify_media_ref(item)
        if ok:
            kept.append(str(item).strip())
        else:
            omitted_count += 1
            if reason and reason not in reasons:
                reasons.append(reason)
    if omitted_count > 0:
        omitted_fields.append(
            {
                "field": field_name,
                "count": omitted_count,
                "reason": "；".join(reasons) or "包含未落盘的媒体输入，无法自动恢复",
            }
        )
    return kept


def build_request_snapshot(
    kind: str,
    raw_payload: dict[str, Any] | None,
    normalized_params: dict[str, Any] | None,
    *,
    requested_model: str = "",
    resolved_model: str = "",
    resolved_service: str = "",
) -> dict[str, Any]:
    """为异步任务构建安全脱敏、可审计的请求参数快照（严禁保存密钥和内联媒体）。"""
    payload = raw_payload if isinstance(raw_payload, dict) else {}
    params = normalized_params if isinstance(normalized_params, dict) else {}
    norm_kind = str(kind or "").strip().lower()
    endpoint = KIND_TO_ENDPOINT.get(norm_kind, "")

    req_model = str(requested_model or payload.get("model") or resolved_model or "").strip()
    safe_params: dict[str, Any] = {}
    omitted_fields: list[dict[str, Any]] = []
    unrecoverable_reasons: list[str] = []

    if req_model:
        safe_params["model"] = req_model

    explicit_sid = str(payload.get("service_id") or "").strip()
    if explicit_sid and "/" not in req_model:
        safe_params["service_id"] = explicit_sid

    # prompt 完整保留到 _MAX_PROMPT_LEN；超长截断时明确标记不可直接完整恢复
    full_prompt = str(params.get("prompt") if "prompt" in params else (payload.get("prompt") or "")).strip()
    if full_prompt:
        if len(full_prompt) > _MAX_PROMPT_LEN:
            safe_params["prompt"] = full_prompt[:_MAX_PROMPT_LEN]
            omitted_fields.append(
                {
                    "field": "prompt",
                    "count": 1,
                    "reason": f"提示词超过 {_MAX_PROMPT_LEN} 字符，入库时已截断，无法完整恢复原始提示词",
                }
            )
        else:
            safe_params["prompt"] = full_prompt

    # 白名单标量参数
    str_limits: dict[str, int] = {
        "aspect_ratio": 32,
        "duration": 32,
        "resolution": 32,
        "quality": 32,
        "negative_prompt": _MAX_NEG_PROMPT_LEN,
        "voice": 64,
        "video_media_id": 256,
        "gpu": 32,
        "lora": 256,
        "lyrics": _MAX_LYRICS_LEN,
    }
    for fname, max_len in str_limits.items():
        val = str(params.get(fname) or "").strip()
        if not val:
            continue
        if len(val) > max_len:
            safe_params[fname] = val[:max_len]
            omitted_fields.append(
                {
                    "field": fname,
                    "count": 1,
                    "reason": f"参数 {fname} 超过 {max_len} 字符，已截断，无法完整恢复",
                }
            )
        else:
            safe_params[fname] = val

    # 仅在显式提供或非默认值时记录数值/布尔参数，保证预览清晰干净
    n_val = int(params.get("n") or 1)
    if n_val > 1:
        safe_params["n"] = n_val
    if params.get("keep_url"):
        safe_params["response_format"] = "url"
    for int_field in ("fps", "width", "height"):
        iv = int(params.get(int_field) or 0)
        if iv > 0:
            safe_params[int_field] = iv
    start_val = float(params.get("start") or 0.0)
    if start_val > 0.0:
        safe_params["start"] = start_val
    if bool(params.get("high_mem", False)):
        safe_params["high_mem"] = True
    if "upscale" in payload and not bool(params.get("upscale", True)):
        safe_params["upscale"] = False
    if bool(params.get("boomerang", False)):
        safe_params["boomerang"] = True

    # 显式检查邮箱账号参数（敏感字段不落盘，若原请求指定了邮箱则阻止静默切换账号重试）
    if str(params.get("email") or payload.get("email") or "").strip():
        omitted_fields.append(
            {
                "field": "email",
                "count": 1,
                "reason": "原请求指定了特定账号邮箱（敏感信息未落盘），为避免错用账号扣费，无法自动恢复",
            }
        )

    # 检查输入媒体字段（参考图 / 首尾帧 / 源视频 / 参考音频）
    first_f = str(payload.get("first_frame") or "").strip()
    last_f = str(payload.get("last_frame") or "").strip()
    raw_images = [str(x).strip() for x in (params.get("images") or []) if str(x).strip()]
    if first_f or last_f:
        if first_f:
            ok_f, reason_f = _classify_media_ref(first_f)
            if ok_f:
                safe_params["first_frame"] = first_f
            else:
                omitted_fields.append({"field": "first_frame", "count": 1, "reason": reason_f})
        if last_f:
            ok_l, reason_l = _classify_media_ref(last_f)
            if ok_l:
                safe_params["last_frame"] = last_f
            else:
                omitted_fields.append({"field": "last_frame", "count": 1, "reason": reason_l})
        extra_imgs = [u for u in raw_images if u != first_f and u != last_f]
        if extra_imgs:
            kept_extra = _sanitize_media_list("images", extra_imgs, omitted_fields)
            if kept_extra:
                safe_params["images"] = kept_extra
    elif raw_images:
        kept_imgs = _sanitize_media_list("images", raw_images, omitted_fields)
        if kept_imgs:
            safe_params["images"] = kept_imgs

    raw_src_vids = [str(x).strip() for x in (params.get("source_videos") or []) if str(x).strip()]
    if raw_src_vids:
        kept_vids = _sanitize_media_list("source_videos", raw_src_vids, omitted_fields)
        if kept_vids:
            safe_params["source_videos"] = kept_vids

    ref_audio = str(params.get("reference_audio") or "").strip()
    if ref_audio:
        ok_a, reason_a = _classify_media_ref(ref_audio)
        if ok_a:
            safe_params["reference_audio"] = ref_audio
        else:
            omitted_fields.append({"field": "reference_audio", "count": 1, "reason": reason_a})

    # 防止任何敏感键意外混入 safe_params
    for k in list(safe_params.keys()):
        if _is_sensitive_key(k):
            safe_params.pop(k, None)

    if not endpoint:
        unrecoverable_reasons.append(f"不支持的任务类型：{norm_kind or 'unknown'}")
    if not safe_params.get("model"):
        unrecoverable_reasons.append("缺少模型标识，无法构造重试请求")
    for om in omitted_fields:
        unrecoverable_reasons.append(f"参数 {om['field']}（{om['count']} 项）未完整保存：{om['reason']}")

    return {
        "version": 1,
        "endpoint": endpoint,
        "kind": norm_kind,
        "requested_model": req_model,
        "resolved_model": str(resolved_model or ""),
        "resolved_service": str(resolved_service or ""),
        "params": safe_params,
        "omitted_fields": omitted_fields,
        "replayable": len(unrecoverable_reasons) == 0,
        "unrecoverable_reasons": unrecoverable_reasons,
    }


def resolve_log_target(task: dict[str, Any]) -> dict[str, Any]:
    """将任务所属服务映射到控制台底部日志 Tab，并给出推荐过滤关键字。"""
    raw_service = str(task.get("service") or "").strip().lower()
    if raw_service in LOG_TAB_LABELS and raw_service != "manager":
        target_sid = raw_service
        is_fallback = False
    else:
        target_sid = "manager"
        is_fallback = True

    model = str(task.get("model") or "").strip()
    err = str(task.get("error") or "").strip()
    filter_hint = ""
    code_match = re.search(r"\b(400|401|403|404|429|500|502|503|504)\b", err)
    if model and not is_fallback:
        filter_hint = model
    elif model:
        filter_hint = model
    elif code_match:
        filter_hint = code_match.group(1)

    return {
        "service": target_sid,
        "label": LOG_TAB_LABELS.get(target_sid, "管家"),
        "source_service": raw_service,
        "is_fallback": is_fallback,
        "filter_hint": filter_hint[:64],
    }


def build_retry_preview(task: dict[str, Any]) -> dict[str, Any]:
    """为单条任务生成重试参数预览与风险/阻断校验结果。"""
    kind = str(task.get("kind") or "").strip().lower()
    status = str(task.get("status") or "").strip().lower()
    endpoint = KIND_TO_ENDPOINT.get(kind, "")
    snapshot = task.get("request_snapshot")
    blocking_reasons: list[str] = []
    missing_fields: list[dict[str, Any]] = []
    warnings: list[str] = [RETRY_COST_WARNING]

    if status == "cancelled":
        warnings.append(CANCEL_REFUND_NOTICE)
    elif status == "failed" and any(x in str(task.get("error")) for x in ("超时", "结果未知", "任务中断")):
        warnings.append("本地未能确认上游结果，请先确认原任务未生成，避免重复扣费。")
    elif status in ("queued", "processing"):
        warnings.append("原任务目前仍在进行中，继续重试会并行创建一个新任务，可能导致重复消耗额度。")

    if not endpoint:
        blocking_reasons.append(f"未知或不支持重试的任务类型：{kind or 'unknown'}")

    preview_params: dict[str, Any] = {}
    if not isinstance(snapshot, dict) or not snapshot:
        # 历史旧记录（无 request_snapshot）：给出可见信息预览，但严格禁止直接重试以防参数缺失扣费
        fallback_model = str(task.get("requested_model") or task.get("model") or "").strip()
        if fallback_model:
            preview_params["model"] = fallback_model
        if task.get("prompt"):
            preview_params["prompt"] = str(task.get("prompt") or "")
        blocking_reasons.append(
            "该历史任务缺少完整请求参数快照（可能创建于旧版本或未记录参数），为避免缺失画幅、时长或参考图导致错误扣费，已禁止直接重试。"
        )
        return {
            "can_retry": False,
            "endpoint": endpoint,
            "method": "POST",
            "payload": None,
            "preview_params": preview_params,
            "missing_fields": missing_fields,
            "blocking_reasons": blocking_reasons,
            "cost_warning": RETRY_COST_WARNING,
            "cancel_refund_warning": CANCEL_REFUND_NOTICE,
            "warnings": warnings,
        }

    raw_params = snapshot.get("params")
    if isinstance(raw_params, dict):
        for k, v in raw_params.items():
            if not _is_sensitive_key(k):
                preview_params[k] = v

    raw_omitted = snapshot.get("omitted_fields")
    if isinstance(raw_omitted, list):
        for om in raw_omitted:
            if isinstance(om, dict):
                missing_fields.append(
                    {
                        "field": str(om.get("field") or ""),
                        "count": int(om.get("count") or 1),
                        "reason": str(om.get("reason") or "参数未完整保存"),
                    }
                )

    raw_unrec = snapshot.get("unrecoverable_reasons")
    if isinstance(raw_unrec, list):
        for reason in raw_unrec:
            rs = str(reason or "").strip()
            if rs and rs not in blocking_reasons:
                blocking_reasons.append(rs)

    if snapshot.get("replayable") is False and not blocking_reasons:
        blocking_reasons.append("该任务存在无法完整恢复的请求参数，已禁止直接重试。")

    if not preview_params.get("model"):
        blocking_reasons.append("缺少模型名称，无法构造有效的 /v1 重试请求。")

    # 防御性复查预览参数里是否意外残留任何内联媒体或敏感 URL
    for media_key in ("images", "source_videos"):
        if isinstance(preview_params.get(media_key), list):
            for u in preview_params[media_key]:
                ok_u, why_u = _classify_media_ref(str(u))
                if not ok_u:
                    blocking_reasons.append(f"参数 {media_key} 校验未通过：{why_u}")
                    break
    for single_media_key in ("first_frame", "last_frame", "reference_audio"):
        if preview_params.get(single_media_key):
            ok_u, why_u = _classify_media_ref(str(preview_params[single_media_key]))
            if not ok_u:
                blocking_reasons.append(f"参数 {single_media_key} 校验未通过：{why_u}")

    if str(preview_params.get("model") or "").startswith("auto/"):
        warnings.append("该任务使用智能路由别名（auto/*），重试时将按当前健康状态自动选择可用节点。")

    can_retry = len(blocking_reasons) == 0 and bool(endpoint)
    return {
        "can_retry": can_retry,
        "endpoint": endpoint,
        "method": "POST",
        "payload": dict(preview_params) if can_retry else None,
        "preview_params": preview_params,
        "missing_fields": missing_fields,
        "blocking_reasons": blocking_reasons,
        "cost_warning": RETRY_COST_WARNING,
        "cancel_refund_warning": CANCEL_REFUND_NOTICE,
        "warnings": warnings,
    }


def _compute_duration_ms(created_at: float, updated_at: float, status: str) -> int | None:
    if created_at <= 0:
        return None
    end_ts = updated_at if status in ("succeeded", "failed", "cancelled") and updated_at >= created_at else time.time()
    return max(0, int(round((end_ts - created_at) * 1000)))


def format_task_summary(task: dict[str, Any]) -> dict[str, Any]:
    """将任务格式化为历史列表轻摘要（绝不含内联大媒体、text、attempts 或完整参数体）。"""
    status = str(task.get("status") or "unknown").lower()
    created_at = float(task.get("created_at") or 0)
    updated_at = float(task.get("updated_at") or 0)
    out: dict[str, Any] = {
        "id": str(task.get("id") or ""),
        "kind": str(task.get("kind") or "image"),
        "status": status,
        "model": str(task.get("model") or ""),
        "requested_model": str(task.get("requested_model") or ""),
        "service": str(task.get("service") or ""),
        "created_at": created_at,
        "updated_at": updated_at,
        "duration_ms": _compute_duration_ms(created_at, updated_at, status),
        "prompt_preview": str(task.get("prompt") or "")[:80],
        "failover": bool(task.get("failover")),
        "has_request_snapshot": bool(
            task.get("has_request_snapshot") or isinstance(task.get("request_snapshot"), dict)
        ),
        "log_target": resolve_log_target(task),
    }
    if status in ("failed", "cancelled"):
        out["error_preview"] = str(task.get("error") or ("用户已取消" if status == "cancelled" else "生成失败"))[:240]
    if status == "cancelled":
        out["cancel_notice"] = CANCEL_REFUND_NOTICE
    return out


def _summarize_output_media(media: Any) -> dict[str, Any]:
    """生成详情页安全的媒体输出摘要，避免将超大 base64 data URL 回传阻塞前端。"""
    src = media if isinstance(media, dict) else {}
    summary: dict[str, Any] = {"images": [], "videos": [], "audios": [], "counts": {}, "omitted_inline": 0}
    for key in ("images", "videos", "audios"):
        vals = src.get(key) or []
        if not isinstance(vals, list):
            vals = []
        summary["counts"][key] = len(vals)
        safe_items: list[dict[str, Any]] = []
        for idx, u in enumerate(vals):
            if not isinstance(u, str) or not u:
                continue
            if u.startswith("data:"):
                if len(u) > _MAX_DETAIL_INLINE_LEN:
                    summary["omitted_inline"] += 1
                    safe_items.append(
                        {
                            "index": idx,
                            "inline": True,
                            "omitted": True,
                            "size_bytes": len(u),
                            "note": "内联媒体体积较大，详情接口已省略以保护响应性能",
                        }
                    )
                else:
                    safe_items.append({"index": idx, "inline": True, "omitted": False, "url": u})
            else:
                safe_items.append({"index": idx, "inline": False, "omitted": False, "url": u})
        summary[key] = safe_items
    return summary


def format_task_detail(task: dict[str, Any]) -> dict[str, Any]:
    """将单条任务格式化为完整详情（含完整提示词、错误信息、尝试链路、日志定位与重试预览）。"""
    status = str(task.get("status") or "unknown").lower()
    created_at = float(task.get("created_at") or 0)
    updated_at = float(task.get("updated_at") or 0)
    snapshot = task.get("request_snapshot") if isinstance(task.get("request_snapshot"), dict) else None
    full_prompt = ""
    if snapshot and isinstance(snapshot.get("params"), dict) and snapshot["params"].get("prompt"):
        full_prompt = str(snapshot["params"]["prompt"])
    if not full_prompt:
        full_prompt = str(task.get("prompt") or "")

    detail: dict[str, Any] = {
        "id": str(task.get("id") or ""),
        "kind": str(task.get("kind") or "image"),
        "status": status,
        "model": str(task.get("model") or ""),
        "requested_model": str(task.get("requested_model") or (snapshot.get("requested_model") if snapshot else "") or ""),
        "service": str(task.get("service") or ""),
        "created_at": created_at,
        "updated_at": updated_at,
        "duration_ms": _compute_duration_ms(created_at, updated_at, status),
        "prompt": full_prompt,
        "error": str(task.get("error") or ""),
        "text": str(task.get("text") or "")[:4000],
        "video_media_id": str(task.get("video_media_id") or ""),
        "failover": bool(task.get("failover")),
        "attempts": list(task.get("attempts") or []),
        "media_summary": _summarize_output_media(task.get("media")),
        "log_target": resolve_log_target(task),
        "cancel_notice": CANCEL_REFUND_NOTICE if status == "cancelled" else "",
        "retry_preview": build_retry_preview(task),
    }
    return detail


def _parse_optional_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except Exception:
        return None


def _parse_int(val: Any, default: int) -> int:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except Exception:
        return default


def _sync_live_timeouts(
    db_path: str,
    tasks_dict: dict[str, dict[str, Any]],
    task_lock: threading.Lock,
    timeout_sec: float,
) -> dict[str, dict[str, Any]]:
    """同步检查内存中仍在运行任务的超时，并返回内存任务浅拷贝字典。"""
    now = time.time()
    snapshot: dict[str, dict[str, Any]] = {}
    with task_lock:
        for tid, task in tasks_dict.items():
            if task.get("status") in ("queued", "processing"):
                started = float(task.get("started_at") or task.get("created_at") or 0)
                if started and timeout_sec > 0 and (now - started) > timeout_sec:
                    task["status"] = "failed"
                    task["error"] = f"任务超时（超过 {int(timeout_sec)} 秒未完成）"
                    task["updated_at"] = now
                    v1_task_store.persist_task(db_path, task)
            snapshot[tid] = dict(task)
    return snapshot


def query_history_page(
    db_path: str,
    tasks_dict: dict[str, dict[str, Any]],
    task_lock: threading.Lock,
    *,
    task_id: str = "",
    limit: int = 20,
    before_ts: float | None = None,
    before_id: str = "",
    offset: int = 0,
    status: str = "",
    kind: str = "",
    service: str = "",
    since_ts: float | None = None,
    until_ts: float | None = None,
    timeout_sec: float = 1080.0,
) -> dict[str, Any]:
    """查询任务历史：支持按完整 ID 精确查找，或按时间倒序分页返回轻摘要。"""
    live_map = _sync_live_timeouts(db_path, tasks_dict, task_lock, timeout_sec)
    exact_id = str(task_id or "").strip()
    if exact_id:
        found = live_map.get(exact_id)
        if found is None:
            found = v1_task_store.get_task_by_id(db_path, exact_id)
        if found is None:
            return {
                "ok": True,
                "mode": "id",
                "query_id": exact_id,
                "found": False,
                "tasks": [],
                "total": 0,
                "has_more": False,
                "next_cursor": None,
            }
        return {
            "ok": True,
            "mode": "id",
            "query_id": exact_id,
            "found": True,
            "tasks": [format_task_summary(found)],
            "total": 1,
            "has_more": False,
            "next_cursor": None,
        }

    page = v1_task_store.query_tasks_page(
        db_path,
        limit=limit,
        before_ts=before_ts,
        before_id=before_id,
        offset=offset,
        status=status,
        kind=kind,
        service=service,
        since_ts=since_ts,
        until_ts=until_ts,
    )
    items: list[dict[str, Any]] = []
    for row in page["items"]:
        live = live_map.get(row["id"])
        merged = live if live is not None else row
        items.append(format_task_summary(merged))

    return {
        "ok": True,
        "mode": "page",
        "tasks": items,
        "total": int(page["total"]),
        "limit": max(1, min(100, int(limit or 20))),
        "has_more": bool(page["has_more"]),
        "next_cursor": page["next_cursor"],
    }


def get_task_detail(
    db_path: str,
    tasks_dict: dict[str, dict[str, Any]],
    task_lock: threading.Lock,
    task_id: str,
    *,
    timeout_sec: float = 1080.0,
) -> tuple[int, dict[str, Any]]:
    """按完整任务 ID 读取单条详情（优先内存最新态，未命中回查 SQLite 全量历史）。"""
    tid = str(task_id or "").strip()
    if not tid:
        return 400, {"ok": False, "message": "缺少任务 ID"}
    live_map = _sync_live_timeouts(db_path, tasks_dict, task_lock, timeout_sec)
    found = live_map.get(tid)
    if found is None:
        found = v1_task_store.get_task_by_id(db_path, tid)
    if found is None:
        return 404, {"ok": False, "message": f"未找到任务 ID：{tid}"}
    return 200, {"ok": True, "task": format_task_detail(found)}


def handle_history_get(
    path: str,
    query: str,
    db_path: str,
    tasks_dict: dict[str, dict[str, Any]],
    task_lock: threading.Lock,
    *,
    timeout_sec: float = 1080.0,
) -> tuple[int, dict[str, Any]] | None:
    """统一 HTTP GET 分发器，供 app.py 极简挂载。

    路由约定：
    - GET /api/v1-gateway/history
      支持 query 参数：id, limit, before_ts, before_id, offset, status, kind, service, since_ts, until_ts
    - GET /api/v1-gateway/history/{task_id}
      按完整 ID 返回单条任务详情（含 retry_preview 与 log_target）
    """
    if path == "/api/v1-gateway/history":
        qs = urllib.parse.parse_qs(query or "")
        first = lambda k: (qs.get(k) or [""])[0]
        res = query_history_page(
            db_path,
            tasks_dict,
            task_lock,
            task_id=first("id"),
            limit=_parse_int(first("limit"), 20),
            before_ts=_parse_optional_float(first("before_ts")),
            before_id=first("before_id"),
            offset=_parse_int(first("offset"), 0),
            status=first("status"),
            kind=first("kind"),
            service=first("service"),
            since_ts=_parse_optional_float(first("since_ts")),
            until_ts=_parse_optional_float(first("until_ts")),
            timeout_sec=timeout_sec,
        )
        return 200, res

    if path.startswith("/api/v1-gateway/history/"):
        raw_tid = path[len("/api/v1-gateway/history/"):].strip("/")
        if not raw_tid or "/" in raw_tid:
            return 404, {"ok": False, "message": "无效的历史任务路径"}
        tid = urllib.parse.unquote(raw_tid)
        return get_task_detail(db_path, tasks_dict, task_lock, tid, timeout_sec=timeout_sec)

    return None
