# -*- coding: utf-8 -*-
"""/v1 统一聚合层：把内置 2API 网关聚合成一组 OpenAI 风格端点。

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
import hashlib
import logging
from core import layout
from core.task_queue import Job, TaskQueue, limit
import collections
import http.client
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from core import account_probe, asset_store, colab_studio, colab_voice_clone, config as gm_config, model_catalog, model_health, model_tester, task_history, v1_task_store

# 按上游网关粒度的并发保护（如 flow2api 浏览器打码队列偏串行，限制为 1 并发自动排队）
_GATEWAY_SEMAPHORES: dict[str, threading.Semaphore] = {
    "flow2api": threading.Semaphore(int(os.environ.get("GM_V1_FLOW_CONCURRENT", "1") or 1)),
}

_TASK_LOCK = threading.RLock()
_TASKS: dict[str, dict[str, Any]] = {}
_MAX_TASKS = 500
_TASK_DB_PATH = layout.location(gm_config.APP_DIR, "v1-tasks.db")
_TASK_DB_READY = False
_TASK_DB_INIT_LOCK = threading.Lock()


def _init_task_db() -> None:
    global _TASK_DB_READY
    if _TASK_DB_READY:
        return
    # 重启恢复会将遗留的排队任务置为失败，不能与首次提交重复执行。
    with _TASK_DB_INIT_LOCK:
        if _TASK_DB_READY:
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(_TASK_DB_PATH)), exist_ok=True)
            v1_task_store.init_task_db(_TASK_DB_PATH, _TASKS)
        except Exception as exc:
            _db_error(exc)
            return
        _DB_HEALTH["ready"] = True
        _TASK_DB_READY = True
        try:
            warm_route_metrics_from_db(_TASK_DB_PATH, days=7)
        except Exception:
            pass


_DB_HEALTH = {"ready": False, "errors": 0}
_DIRTY = {}


def maintain_task_backup():
    try:
        layout.daily_db_backup(_TASK_DB_PATH)
        _DB_HEALTH["backup_ok"] = True
    except (sqlite3.Error, OSError, ValueError) as exc:
        _DB_HEALTH["backup_ok"] = False
        logging.error("任务库自动备份失败 (%s)", type(exc).__name__)


def _db_error(exc):
    _DB_HEALTH.update(ready=False, errors=_DB_HEALTH["errors"] + 1,
                      last_error=type(exc).__name__, last_error_at=time.time())
    logging.error("任务数据库异常 (%s)，请检查磁盘空间和目录权限", type(exc).__name__)


def _offload_large_media(task: dict[str, Any]) -> None:
    """将超过 256KB 的内联 data URL 自动落盘至 data/assets/ 并替换为可访问的相对路径。"""
    raw_media = task.get("media")
    if not isinstance(raw_media, dict):
        return
    assets_dir = os.path.join(os.path.dirname(os.path.abspath(_TASK_DB_PATH)), "..", "assets")
    if os.path.basename(os.path.dirname(os.path.abspath(_TASK_DB_PATH))) != "databases":
        assets_dir = os.path.join(os.path.dirname(os.path.abspath(_TASK_DB_PATH)), "assets")
    kind = str(task.get("kind") or "media")
    task_id = str(task.get("id") or "")
    service = str(task.get("service") or "")
    model = str(task.get("model") or "")
    for key in ("images", "videos", "audios"):
        vals = raw_media.get(key)
        if not isinstance(vals, list):
            continue
        new_vals: list[str] = []
        changed = False
        for u in vals:
            if isinstance(u, str) and u.startswith("data:") and len(u) > 256_000:
                try:
                    saved = asset_store.save_data_url_asset(
                        assets_dir, _TASK_DB_PATH, u,
                        kind=kind, task_id=task_id, service=service, model=model,
                    )
                    new_vals.append(f"/api/v1-gateway/assets/{saved['id']}")
                    changed = True
                    continue
                except Exception as exc:
                    logging.warning("大文件资产自动落盘失败 (%s)", type(exc).__name__)
            new_vals.append(u)
        if changed:
            raw_media[key] = new_vals


def _persist_task(task: dict[str, Any]) -> bool:
    """将任务状态轻量落盘，大尺寸内联 data URL 自动转存 data/assets/。"""
    try:
        _offload_large_media(task)
        v1_task_store.persist_task(_TASK_DB_PATH, task)
        task.pop("_new_key", None)
        _DIRTY.pop(task["id"], None)
        _DB_HEALTH["ready"] = not _DIRTY
        return True
    except Exception as exc:
        _db_error(exc)
        if task["id"] in _TASKS:
            _DIRTY[task["id"]] = task
        return False

# 异步任务并发上限：避免一次提交几十个任务把下游网关打爆或耗尽本机资源。
_MAX_CONCURRENT_TASKS = limit("GM_V1_MAX_CONCURRENT", 4)
# 单个任务最长处理时间；超时标记失败，防止线程被永远占住。
_TASK_TIMEOUT_SEC = float(os.environ.get("GM_V1_TASK_TIMEOUT", "1080") or 1080)
_QUEUE = TaskQueue(_MAX_CONCURRENT_TASKS)
_WAKE = threading.Condition(_TASK_LOCK)
_MONITOR = None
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
_METRICS_BY_ROUTE: dict[str, dict[str, Any]] = {}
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
        if service_id and model:
            rk = f"{service_id}/{model}"
            rm = _METRICS_BY_ROUTE.setdefault(rk, {"total": 0, "ok": 0, "fail": 0, "latency_sum_ms": 0.0})
            rm["total"] += 1
            rm["ok" if ok else "fail"] += 1
            rm["latency_sum_ms"] += max(0.0, float(elapsed_ms))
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


def get_route_metrics() -> dict[str, dict[str, Any]]:
    """返回各 service/model 的近期真实调用统计（无样本时不编造）。"""
    with _METRICS_LOCK:
        out: dict[str, dict[str, Any]] = {}
        for rk, rm in _METRICS_BY_ROUTE.items():
            total = int(rm["total"])
            if total <= 0:
                continue
            ok = int(rm["ok"])
            out[rk] = {
                "total": total,
                "ok": ok,
                "fail": int(rm["fail"]),
                "success_rate": round((ok / total) * 100.0, 1),
                "avg_latency_ms": round(float(rm["latency_sum_ms"]) / total, 1),
            }
        return out


def warm_route_metrics_from_db(db_path: str, days: int = 7) -> int:
    """重启后从 SQLite v1_tasks 表预热近期真实成功率与耗时（不覆盖已有内存样本）。"""
    cutoff = time.time() - max(1, int(days)) * 86400
    conn = sqlite3.connect(db_path, timeout=3)
    loaded = 0
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v1_tasks'"
        ).fetchone()
        if not exists:
            return 0
        rows = conn.execute(
            """
            SELECT service, model, status, created_at, updated_at
            FROM v1_tasks
            WHERE created_at >= ? AND status IN ('succeeded', 'failed')
            """,
            (cutoff,),
        ).fetchall()
    finally:
        conn.close()
    buckets: dict[str, dict[str, Any]] = {}
    for service, model, status, created_at, updated_at in rows:
        if not service or not model:
            continue
        rk = f"{service}/{model}"
        b = buckets.setdefault(rk, {"total": 0, "ok": 0, "fail": 0, "latency_sum_ms": 0.0})
        b["total"] += 1
        if status == "succeeded":
            b["ok"] += 1
        else:
            b["fail"] += 1
        c = float(created_at or 0)
        u = float(updated_at or 0)
        if u >= c > 0:
            b["latency_sum_ms"] += (u - c) * 1000.0
    with _METRICS_LOCK:
        for rk, b in buckets.items():
            if rk not in _METRICS_BY_ROUTE:
                _METRICS_BY_ROUTE[rk] = b
                loaded += 1
    return loaded


def reset_stats() -> None:
    global _METRICS_TOTAL, _METRICS_OK, _METRICS_FAIL, _METRICS_LATENCY_SUM
    with _METRICS_LOCK:
        _METRICS_TOTAL = 0
        _METRICS_OK = 0
        _METRICS_FAIL = 0
        _METRICS_LATENCY_SUM = 0.0
        _METRICS_BY_GATEWAY.clear()
        _METRICS_BY_MODEL.clear()
        _METRICS_BY_ROUTE.clear()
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

# 语义化场景别名：面向下游接入方，按优先级 + 在线状态 + 近期健康度自动选择并故障转移
AUTO_ALIASES: list[dict[str, Any]] = [
    {
        "id": "auto/chat-best",
        "category": "text",
        "sub_category": "flagship_reasoning",
        "sub_category_label": "旗舰深度推理",
        "tier": "S",
        "tier_label": "S 旗舰主力",
        "tier_rank": -1,
        "recommended": True,
        "tags": ["智能路由", "自动容灾", "旗舰推荐"],
        "use_case": "自动选择当前最稳的旗舰推理模型，适合复杂写作/代码/规划",
        "targets": ["gemini-4-neon", "gemini-4-hydrogen", "gemini-3.1-pro-preview", "muse-spark"],
        "protocols": ["chat_completions"],
    },
    {
        "id": "auto/chat-fast",
        "category": "text",
        "sub_category": "fast_chat",
        "sub_category_label": "日常极速对话",
        "tier": "A",
        "tier_label": "A 均衡推荐",
        "tier_rank": -1,
        "recommended": True,
        "tags": ["智能路由", "低延迟", "高频批量"],
        "use_case": "自动选择当前最快的均衡对话模型，适合高频扩写/摘要/翻译",
        "targets": ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3-flash-preview", "muse-spark"],
        "protocols": ["chat_completions"],
    },
    {
        "id": "auto/image-best",
        "category": "image",
        "sub_category": "gen_edit",
        "sub_category_label": "通用文生图 / 图生图",
        "tier": "S",
        "tier_label": "S 旗舰主力",
        "tier_rank": -1,
        "recommended": True,
        "tags": ["智能路由", "自动容灾", "支持参考图"],
        "use_case": "自动选择当前画质最高且可用的生图/改图模型（优先免积分节点）",
        "targets": ["gemini-nano-banana-3", "gemini-3.1-flash-image", "muse-image-2.0", "nano-banana-3"],
        "protocols": ["chat_completions", "openai_images"],
    },
    {
        "id": "auto/video-best",
        "category": "video",
        "sub_category": "t2v_i2v",
        "sub_category_label": "文/图生视频",
        "tier": "S",
        "tier_label": "S 旗舰主力",
        "tier_rank": -1,
        "recommended": True,
        "tags": ["智能路由", "高画质成片", "免积分优先"],
        "use_case": "自动选择当前最稳的高画质文生/图生视频模型（优先免积分节点）",
        "targets": ["gemini-omni-1.2-flash", "muse-video-2.0", "vids2api/vids-video", "gemini-video", "omni-1.2-flash", "veo-3.1-lite"],
        "protocols": ["chat_completions", "openai_videos"],
    },
    {
        "id": "auto/video-ref",
        "category": "video",
        "sub_category": "r2v_omni",
        "sub_category_label": "多图主体参考视频",
        "tier": "S",
        "tier_label": "S 旗舰主力",
        "tier_rank": -1,
        "recommended": True,
        "tags": ["智能路由", "角色一致", "多图参考", "免积分优先"],
        "use_case": "自动选择支持多图主体一致的参考生视频模型，适合连续分镜（优先免积分节点）",
        "targets": ["gemini-omni-1.2-flash", "muse-video-2.0", "vids2api/vids-video", "omni-1.2-flash"],
        "protocols": ["chat_completions", "openai_videos"],
    },
    {
        "id": "auto/music-best",
        "category": "music",
        "sub_category": "full_music",
        "sub_category_label": "完整高质量作曲",
        "tier": "S",
        "tier_label": "S 旗舰主力",
        "tier_rank": -1,
        "recommended": True,
        "tags": ["智能路由", "高音质完整曲", "免积分优先"],
        "use_case": "自动选择当前最稳的旗舰 AI 作曲模型（优先免积分节点）",
        "targets": ["lyria-4", "gemini-music", "flowmusic2api/lyria-4", "lyria-pro"],
        "protocols": ["chat_completions"],
    },
    {
        "id": "auto/tts-best",
        "category": "audio",
        "sub_category": "tts",
        "sub_category_label": "语音合成配音 (TTS)",
        "tier": "S",
        "tier_label": "S 旗舰主力",
        "tier_rank": -1,
        "recommended": True,
        "tags": ["智能路由", "自然配音"],
        "use_case": "自动选择当前最自然的语音合成配音模型",
        "targets": ["gemini-3.8-flash-tts", "gemini-2.5-pro-preview-tts", "gemini-3.8-flash-lite-tts"],
        "protocols": ["chat_completions"],
    },
]

_AUTO_ALIAS_MAP: dict[str, dict[str, Any]] = {a["id"]: a for a in AUTO_ALIASES}

# 默认在 /v1/models 隐藏的不可用/权限受限/非标准接口模型；可在 settings.json 的 v1_disabled_models 中随时覆盖或解禁
DEFAULT_DISABLED_MODELS: tuple[str, ...] = (
    # Google Flow 已废弃 / 不存在 / 权限拒绝
    "veo-3.1-fast",
    "veo-3.1-quality",
    "veo-3.1-fast-extend",
    "veo-3.1-quality-extend",
    "veo-3.1-lite-extend",
    "gemini-flow-svg",
    # 当前账号池权限不足 (403 / ACCESS_DENIED；Pro 独占生图模型改由动态 requires_pro + 分层路由治理)
    "gemini-4-carbon",
    "gemini-4-carbon-search",
    "gemini-4-carbon-build",
    "gemini-4-carbon-build-search",
    # 非标准 Chat 接口 (404 Live / Streaming / Decision)
    "gemini-3.1-flash-live-preview",
    "gemini-3.5-live-translate-preview",
    "gemini-3.5-transcribe-live",
    "gemini-3.8-live",
    "gemini-3.8-live-extended-thinking",
    "gemini-4-live-translate",
    "gemini-transcribe-live-1",
    "gemini-robotics-er-2-streaming-preview",
    "gemini-decision-1",
    "gemini-decision-2",
    # 返回 JSON 结构的特殊工具（非普通出图节点）
    "gemini-flow-layers",
    "gemini-flow-segments",
)

_DISABLED_CACHE_MTIME: float = -1.0
_DISABLED_CACHE_SET: set[str] = set()
_PINNED_CACHE_SET: set[str] = set()


def _load_model_overrides() -> tuple[set[str], set[str]]:
    """热读取 settings.json 中的 v1_disabled_models 与 v1_pinned_models。"""
    global _DISABLED_CACHE_MTIME, _DISABLED_CACHE_SET, _PINNED_CACHE_SET
    settings_path = layout.location(gm_config.APP_DIR, "settings.json")
    try:
        st = os.stat(settings_path)
        if st.st_mtime == _DISABLED_CACHE_MTIME:
            return _DISABLED_CACHE_SET, _PINNED_CACHE_SET
        with open(settings_path, encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict) and "v1_disabled_models" in cfg and isinstance(cfg["v1_disabled_models"], list):
            _DISABLED_CACHE_SET = {str(x).strip().lower() for x in cfg["v1_disabled_models"] if str(x).strip()}
        else:
            _DISABLED_CACHE_SET = {x.lower() for x in DEFAULT_DISABLED_MODELS}
        if isinstance(cfg, dict) and isinstance(cfg.get("v1_pinned_models"), list):
            _PINNED_CACHE_SET = {str(x).strip().lower() for x in cfg["v1_pinned_models"] if str(x).strip()}
        else:
            _PINNED_CACHE_SET = set()
        _DISABLED_CACHE_MTIME = st.st_mtime
        return _DISABLED_CACHE_SET, _PINNED_CACHE_SET
    except Exception:
        return {x.lower() for x in DEFAULT_DISABLED_MODELS}, set()


def _get_disabled_models() -> set[str]:
    return _load_model_overrides()[0]


def _in_model_set(service_id: str, model_id: str, pub_id: str, mset: set[str]) -> bool:
    if not mset:
        return False
    return (
        model_id.lower() in mset
        or pub_id.lower() in mset
        or f"{service_id}/{model_id}".lower() in mset
    )


def _is_model_disabled(service_id: str, model_id: str, pub_id: str, disabled: set[str]) -> bool:
    return _in_model_set(service_id, model_id, pub_id, disabled)


# 已知静态高阶专属模型（即便尚未触发 403 也能提前标记并随账号池动态显隐）
_KNOWN_PRO_MODELS: set[str] = set()
_KNOWN_ULTRA_MODELS: set[str] = {
    "gemini-3.0-pro-image",
    "flow2api/gemini-3.0-pro-image",
    "gemini-4-carbon",
    "gemini-4-carbon-search",
    "gemini-4-carbon-build",
    "gemini-4-carbon-build-search",
}

# 不兼容 HTTP /v1 文本/媒体协议的实时流与失效特型模型（除非 v1_pinned_models 强留，默认自动隐藏）
_AUTO_EXCLUDED_SUBSTRINGS: tuple[str, ...] = (
    "-live-",
    "gemini-live-",
    "gemini-gif",
    "gemini-video-gif",
)


def _is_auto_excluded(model_id: str) -> bool:
    low = (model_id or "").strip().lower()
    if low.endswith("-live"):
        return True
    return any(tok in low for tok in _AUTO_EXCLUDED_SUBSTRINGS)


def aggregate_models(
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    """聚合全部网关的模型列表为 OpenAI /v1/models 格式。

    三层动态治理优先级：
    1. 人工覆盖：v1_pinned_models（强制保留）> v1_disabled_models（强制禁用）；
    2. 动态生命周期：auto_disabled（下架/404，到期自动复探）自动隐藏；
       requires_pro / requires_ultra（订阅权限受限）按在线账号池订阅等级动态显隐；
    3. 自动上架：各 2API 网关新发布的模型自动分类曝光。
    """
    disabled, pinned = _load_model_overrides()
    lifecycle = model_health.read_lifecycle()
    now_wall = time.time()
    tier_caps = account_probe.get_gateway_tier_capabilities(
        getattr(gm_config, "WORKSPACE_DIR", ""),
        get_api_key=get_api_key,
    )
    route_metrics = get_route_metrics()
    seen: set[str] = set()
    published_ids: set[str] = set()
    data: list[dict[str, Any]] = []
    for svc in services:
        listing = model_catalog.list_service_models(svc["id"], services, get_api_key)
        gw_cap = tier_caps.get(svc["id"]) or {}
        for m in listing.get("models") or []:
            mid = m["id"]
            pub = mid if mid not in seen else f"{svc['id']}/{mid}"
            is_pinned = _in_model_set(svc["id"], mid, pub, pinned)
            if not is_pinned and (_is_model_disabled(svc["id"], mid, pub, disabled) or _is_auto_excluded(mid)):
                continue

            flow_min_tier = account_probe.infer_flow2api_min_tier(mid) if svc["id"] == "flow2api" else "free"
            lc_entry = lifecycle.get(f"{svc['id']}/{mid}") or {}
            lc_state = str(lc_entry.get("state") or "")
            is_requires_ultra = (
                lc_state == "requires_ultra"
                or flow_min_tier in ("ultra", "tier1p5")
                or mid.lower() in _KNOWN_ULTRA_MODELS
                or f"{svc['id']}/{mid}".lower() in _KNOWN_ULTRA_MODELS
            )
            is_requires_pro = is_requires_ultra or (
                lc_state == "requires_pro"
                or flow_min_tier == "pro"
                or mid.lower() in _KNOWN_PRO_MODELS
                or f"{svc['id']}/{mid}".lower() in _KNOWN_PRO_MODELS
            )
            requires_tier = (
                "tier1p5"
                if flow_min_tier == "tier1p5"
                else ("ultra" if is_requires_ultra else ("pro" if is_requires_pro else "free"))
            )
            eligible_accounts = account_probe.count_model_accounts(
                svc["id"],
                mid,
                gw_cap,
                category=str(m.get("category") or ""),
                requires_pro=is_requires_pro,
                requires_ultra=is_requires_ultra,
            )

            if not is_pinned:
                if lc_state == "auto_disabled":
                    reprobe_after = float(lc_entry.get("reprobe_after") or 0)
                    if reprobe_after == 0 or now_wall < reprobe_after:
                        continue
                if is_requires_ultra and gw_cap and not gw_cap.get("has_ultra", False):
                    continue
                if is_requires_pro and gw_cap and not gw_cap.get("has_pro", False):
                    continue

            seen.add(mid)
            published_ids.add(pub)
            published_ids.add(f"{svc['id']}/{mid}")
            tags = list(m.get("tags") or [])
            if is_requires_ultra and "需Ultra订阅" not in tags:
                tags.append("需Ultra订阅")
            elif is_requires_pro and "需Pro订阅" not in tags:
                tags.append("需Pro订阅")
            data.append(
                {
                    "id": pub,
                    "object": "model",
                    "created": 0,
                    "owned_by": svc["id"],
                    "gateway": svc["id"],
                    "gateway_name": svc.get("name", ""),
                    "category": m.get("category", ""),
                    "sub_category": m.get("sub_category", ""),
                    "sub_category_label": m.get("sub_category_label", ""),
                    "tier": m.get("tier", "A"),
                    "tier_label": m.get("tier_label", ""),
                    "tier_rank": m.get("tier_rank", 1),
                    "recommended": bool(m.get("recommended", False)),
                    "tags": tags,
                    "use_case": m.get("use_case", ""),
                    "health": m.get("health") or {},
                    "cost_type": m.get("cost_type", "unknown"),
                    "cost_label": m.get("cost_label", "未知"),
                    "metrics": route_metrics.get(f"{svc['id']}/{mid}"),
                    "available_accounts": eligible_accounts,
                    "gateway_total_accounts": gw_cap.get("account_count") if isinstance(gw_cap.get("account_count"), int) else None,
                    "requires_pro": is_requires_pro,
                    "requires_tier": requires_tier,
                    "circuit_open": model_health.is_circuit_open(svc["id"], mid),
                    "is_alias": False,
                    "protocols": m.get("protocols") or [],
                    "min_images": m.get("min_images", 0),
                    "max_images": m.get("max_images", 0),
                    "requires_video_id": m.get("requires_video_id", False),
                    "supported_params": m.get("supported_params") or {},
                }
            )

    # 发布至少命中 1 个已上线模型的 auto/* 场景路由别名（排在最前便于发现）
    alias_items: list[dict[str, Any]] = []
    for a in AUTO_ALIASES:
        active_targets = [t for t in a["targets"] if t in published_ids]
        if not active_targets:
            continue
        alias_items.append(
            {
                "id": a["id"],
                "object": "model",
                "created": 0,
                "owned_by": "auto",
                "gateway": "auto",
                "gateway_name": "智能场景路由",
                "category": a["category"],
                "sub_category": a["sub_category"],
                "sub_category_label": a["sub_category_label"],
                "tier": a["tier"],
                "tier_label": a["tier_label"],
                "tier_rank": a["tier_rank"],
                "recommended": True,
                "tags": list(a["tags"]),
                "use_case": a["use_case"],
                "targets": active_targets,
                "is_alias": True,
                "protocols": list(a["protocols"]),
                "min_images": 0,
                "max_images": 4 if a["category"] in ("image", "video", "text") else 0,
                "requires_video_id": False,
            }
        )

    # 追加 Colab 开源算力虚拟模型（补齐 5 个商业网关缺口：语音克隆 / 字幕 / 超分补帧 / 拟音 / 人声分离 / 抠图）
    for cm in colab_studio.list_virtual_models():
        cid = cm["id"]
        is_pinned = _in_model_set("colab", cid, cid, pinned)
        if not is_pinned and _is_model_disabled("colab", cid, cid, disabled):
            continue
        published_ids.add(cid)
        data.append(cm)

    return {"object": "list", "data": alias_items + data}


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


ROUTING_STRATEGIES: tuple[str, ...] = ("balanced", "free", "fast", "quality", "stable", "cost")
_COST_RANK: dict[str, int] = {
    "free_quota": 0,
    "account_quota": 1,
    "unknown": 2,
    "credits": 3,
}
_STRATEGY_LABELS: dict[str, str] = {
    "balanced": "均衡模式",
    "free": "免费优先",
    "fast": "速度优先",
    "quality": "质量优先",
    "stable": "稳定优先",
    "cost": "成本优先",
}


def normalize_routing_strategy(raw: str | None) -> str:
    value = str(raw or "").strip().lower()
    if not value:
        return "balanced"
    if value not in ROUTING_STRATEGIES:
        raise V1Error(400, f"unsupported routing_strategy: {value} (allowed: {', '.join(ROUTING_STRATEGIES)})")
    return value


def _candidate_score_key(
    strategy: str,
    offline_penalty: int,
    circuit_penalty: int,
    h_rank: int,
    prio: int,
    meta: dict[str, Any],
    metric: dict[str, Any] | None,
) -> tuple[Any, ...]:
    avail_penalty = offline_penalty + circuit_penalty
    cost_type = str(meta.get("cost_type") or "unknown")
    cost_rank = _COST_RANK.get(cost_type, 2)
    tier_rank = int(meta.get("tier_rank", 1))
    has_metric = metric is not None and int(metric.get("total") or 0) > 0
    avg_ms = float(metric["avg_latency_ms"]) if has_metric else float("inf")
    fail_rate = (100.0 - float(metric["success_rate"])) if has_metric else 50.0
    if strategy == "free":
        free_rank = 0 if cost_type in ("free_quota", "account_quota") else 1
        return (avail_penalty, free_rank, cost_rank, h_rank, prio)
    if strategy == "cost":
        return (avail_penalty, cost_rank, h_rank, prio)
    if strategy == "fast":
        return (avail_penalty, 0 if has_metric else 1, avg_ms, h_rank, prio)
    if strategy == "quality":
        return (avail_penalty, tier_rank, h_rank, prio)
    if strategy == "stable":
        return (avail_penalty, h_rank, 0 if has_metric else 1, fail_rate, prio)
    return (avail_penalty, h_rank, prio)


def resolve_model_candidates(
    model_ref: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    runtime_cache: dict[str, dict[str, Any]] | None = None,
    strategy: str | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """把公开模型引用解析为按策略与健康度排序的候选列表 [(service_id, model_id, meta), ...]。"""
    ref = (model_ref or "").strip()
    if not ref:
        raise V1Error(400, "model is required")
    strat = normalize_routing_strategy(strategy)

    if ref in _AUTO_ALIAS_MAP:
        alias_def = _AUTO_ALIAS_MAP[ref]
        cands_map = _get_model_candidates_map(services, get_api_key)
        health_ledger = model_health.read()
        route_metrics = get_route_metrics()
        collected: list[tuple[tuple[Any, ...], str, str, dict[str, Any]]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for prio, target in enumerate(alias_def["targets"]):
            if "/" in target:
                tsid, _, tmid = target.partition("/")
                if any(s["id"] == tsid for s in services) and tmid:
                    pair_list = [(tsid, "")]
                    real_mid = tmid
                else:
                    continue
            else:
                pair_list = cands_map.get(target) or []
                real_mid = target
            for sid, desc in pair_list:
                if (sid, real_mid) in seen_pairs:
                    continue
                seen_pairs.add((sid, real_mid))
                offline_penalty = 0
                if runtime_cache is not None and sid in runtime_cache:
                    if not (runtime_cache.get(sid) or {}).get("running"):
                        offline_penalty = 100
                circuit_penalty = 50 if model_health.is_circuit_open(sid, real_mid) else 0
                h_rank = _health_rank(sid, real_mid, health_ledger)
                meta = model_catalog.classify_model_meta(sid, real_mid, desc)
                metric = route_metrics.get(f"{sid}/{real_mid}")
                key = _candidate_score_key(strat, offline_penalty, circuit_penalty, h_rank, prio, meta, metric)
                collected.append((key, sid, real_mid, meta))
        if not collected:
            raise V1Error(503, f"no available target model for alias: {ref}")
        collected.sort(key=lambda x: x[0])
        return [(sid, real_mid, meta) for _, sid, real_mid, meta in collected]

    if colab_studio.is_colab_model(ref):
        norm_ref = ref.lower()
        meta = next((m for m in colab_studio.list_virtual_models() if m["id"] == norm_ref), {"id": norm_ref, "gateway": "colab"})
        return [("colab", norm_ref, meta)]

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
    route_metrics = get_route_metrics() if len(cands) > 1 else {}

    def _sort_key(item: tuple[int, tuple[str, str]]) -> tuple[Any, ...]:
        orig_idx, (sid, desc) = item
        offline_penalty = 0
        if runtime_cache is not None and sid in runtime_cache:
            if not (runtime_cache.get(sid) or {}).get("running"):
                offline_penalty = 100
        circuit_penalty = 50 if model_health.is_circuit_open(sid, ref) else 0
        h_rank = _health_rank(sid, ref, health_ledger) if health_ledger else 0
        meta = model_catalog.classify_model_meta(sid, ref, desc)
        metric = route_metrics.get(f"{sid}/{ref}")
        return _candidate_score_key(strat, offline_penalty, circuit_penalty, h_rank, orig_idx, meta, metric)

    ordered = [pair for _idx, pair in sorted(enumerate(cands), key=_sort_key)]
    return [(sid, ref, model_catalog.classify_model_meta(sid, ref, desc)) for sid, desc in ordered]


def explain_model_route(
    model_ref: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    strategy: str | None = None,
    runtime_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """返回模型路由决策说明及所有候选节点的排序原因。"""
    strat = normalize_routing_strategy(strategy)
    candidates = resolve_model_candidates(model_ref, services, get_api_key, runtime_cache=runtime_cache, strategy=strat)
    health_ledger = model_health.read()
    route_metrics = get_route_metrics()
    details: list[dict[str, Any]] = []
    skipped_offline = 0
    skipped_circuit = 0
    for sid, mid, meta in candidates:
        offline = bool(runtime_cache is not None and sid in runtime_cache and not (runtime_cache.get(sid) or {}).get("running"))
        circuit_open = model_health.is_circuit_open(sid, mid)
        if offline:
            skipped_offline += 1
        if circuit_open:
            skipped_circuit += 1
        scopes = health_ledger.get(f"{sid}/{mid}") or {}
        h_summary = model_health.summarize(scopes) if scopes else {"status": "untested", "label": "未测试"}
        metric = route_metrics.get(f"{sid}/{mid}")
        flags: list[str] = []
        if offline:
            flags.append("网关离线")
        if circuit_open:
            flags.append("短熔断中")
        details.append({
            "service": sid,
            "model": mid,
            "tier": meta.get("tier", "A"),
            "cost_type": meta.get("cost_type", "unknown"),
            "cost_label": meta.get("cost_label", "未知"),
            "health_status": h_summary.get("status", "untested"),
            "health_label": h_summary.get("label", "未测试"),
            "offline": offline,
            "circuit_open": circuit_open,
            "metrics": metric,
            "flags": flags,
        })
    selected = details[0]
    parts = [f"策略：{_STRATEGY_LABELS.get(strat, strat)}（{strat}）"]
    if skipped_offline:
        parts.append(f"降级 {skipped_offline} 个离线节点")
    if skipped_circuit:
        parts.append(f"避开 {skipped_circuit} 个熔断节点")
    sel_notes = [selected["cost_label"], f"梯队 {selected['tier']}"]
    sel_metric = selected.get("metrics")
    if sel_metric:
        sel_notes.append(f"近期成功率 {sel_metric['success_rate']}%")
        sel_notes.append(f"平均耗时 {sel_metric['avg_latency_ms']}ms")
    parts.append(f"选中 {selected['service']}/{selected['model']}（{'、'.join(sel_notes)}）")
    return {
        "requested_model": model_ref,
        "strategy": strat,
        "strategy_label": _STRATEGY_LABELS.get(strat, strat),
        "selected": selected,
        "reason": "；".join(parts),
        "candidates": details,
    }


def get_capabilities_catalog(
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> dict[str, Any]:
    """返回精简模型能力档案索引与支持的路由策略，供 PrismCanvas 等客户端动态建表。"""
    listing = aggregate_models(services, get_api_key)
    models = []
    for item in listing.get("data") or []:
        models.append({
            "id": item.get("id"),
            "gateway": item.get("gateway"),
            "category": item.get("category"),
            "sub_category": item.get("sub_category"),
            "tier": item.get("tier"),
            "recommended": bool(item.get("recommended", False)),
            "is_alias": bool(item.get("is_alias", False)),
            "cost_type": item.get("cost_type", "unknown"),
            "cost_label": item.get("cost_label", "未知"),
            "available_accounts": item.get("available_accounts"),
            "gateway_total_accounts": item.get("gateway_total_accounts"),
            "requires_pro": bool(item.get("requires_pro", False)),
            "requires_tier": item.get("requires_tier", "free"),
            "circuit_open": bool(item.get("circuit_open", False)),
            "metrics": item.get("metrics"),
            "supported_params": item.get("supported_params") or {},
            "protocols": item.get("protocols") or [],
        })
    tier_caps_raw = account_probe.get_gateway_tier_capabilities(
        getattr(gm_config, "WORKSPACE_DIR", ""),
        get_api_key=get_api_key,
    )
    tier_caps_public = {
        gw: {k: v for k, v in info.items() if k != "model_account_counts"}
        for gw, info in (tier_caps_raw or {}).items()
        if isinstance(info, dict)
    }
    return {
        "routing_strategies": [
            {"id": s, "label": _STRATEGY_LABELS.get(s, s)} for s in ROUTING_STRATEGIES
        ],
        "tier_capabilities": tier_caps_public,
        "count": len(models),
        "models": models,
    }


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
    out: list[str] = []
    if isinstance(imgs, str) and imgs.strip():
        out.append(imgs.strip())
    elif isinstance(imgs, list):
        out.extend(str(x).strip() for x in imgs if x and str(x).strip())
    # 支持首尾帧语义参数（first_frame / last_frame）自动组装到 images
    first_f = str(payload.get("first_frame") or "").strip()
    last_f = str(payload.get("last_frame") or "").strip()
    if first_f and first_f not in out:
        out.insert(0, first_f)
    if last_f and last_f not in out:
        out.append(last_f)
    return out


def _normalize_source_videos(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("source_videos")
    if raw is None:
        raw = payload.get("source_video")
    out: list[str] = []
    if isinstance(raw, str) and raw.strip():
        out.append(raw.strip())
    elif isinstance(raw, list):
        out.extend(str(x).strip() for x in raw if x and str(x).strip())
    return out


def _normalize_aspect_ratio(raw: str) -> str:
    """将 OpenAI 像素尺寸（如 1920x1080 / 1024x1792）归一化为标准宽高比（16:9 / 9:16）。"""
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if ":" in s:
        return s
    m = re.match(r"^(\d{2,5})\s*[x*]\s*(\d{2,5})$", s)
    if not m:
        return raw.strip()
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return ""
    ratio = w / h
    known = [
        ("1:1", 1.0),
        ("16:9", 16 / 9),
        ("9:16", 9 / 16),
        ("4:3", 4 / 3),
        ("3:4", 3 / 4),
        ("3:2", 3 / 2),
        ("2:3", 2 / 3),
        ("21:9", 21 / 9),
    ]
    best = min(known, key=lambda kv: abs(kv[1] - ratio))
    if abs(best[1] - ratio) <= 0.12:
        return best[0]
    g = math.gcd(w, h)
    return f"{w // g}:{h // g}"


def normalize_media_params(
    payload: dict[str, Any],
    meta: dict[str, Any],
    kind: str,
    is_alias: bool = False,
) -> dict[str, Any]:
    """统一归一化并前置校验媒体生成参数（兼容 OpenAI 与 BeefTV 参数约定）。"""
    prompt = str(payload.get("prompt") or "").strip()
    images = _normalize_images(payload)
    source_videos = _normalize_source_videos(payload)
    raw_ar = str(payload.get("aspect_ratio") or payload.get("size") or "").strip()
    aspect_ratio = _normalize_aspect_ratio(raw_ar)
    duration = str(payload.get("duration") or "").strip()
    resolution = str(payload.get("resolution") or "").strip()
    quality = str(payload.get("quality") or "").strip()
    negative_prompt = str(payload.get("negative_prompt") or "").strip()
    voice = str(payload.get("voice") or "").strip()
    video_media_id = str(payload.get("video_media_id") or "").strip()
    keep_url = str(payload.get("response_format") or "").strip().lower() == "url"

    raw_n = payload.get("n")
    try:
        n_val = int(raw_n) if raw_n is not None and int(raw_n) > 0 else 1
    except Exception:
        n_val = 1
    n_val = max(1, min(4, n_val))

    # 前置校验（仅针对非 alias 具体模型或必填项，不合法直接 400 秒回）
    if meta.get("requires_video_id") and not video_media_id:
        raise V1Error(400, "视频延长模型必须提供源视频 video_media_id（可从上一次视频任务返回的 video_media_id 字段获取）")
    if not is_alias:
        min_imgs = int(meta.get("min_images", 0))
        max_imgs = int(meta.get("max_images", 0))
        if min_imgs > 0 and len(images) < min_imgs:
            raise V1Error(400, f"模型 {meta.get('id', '')} 至少需要 {min_imgs} 张参考图（当前 {len(images)} 张）")
        if max_imgs >= 0 and len(images) > max_imgs and (max_imgs > 0 or kind == "video"):
            if max_imgs == 0 and len(images) > 0:
                raise V1Error(400, f"模型 {meta.get('id', '')} 不支持参考图输入")
            if max_imgs > 0 and len(images) > max_imgs:
                raise V1Error(400, f"模型 {meta.get('id', '')} 最多支持 {max_imgs} 张参考图（当前 {len(images)} 张）")

    return {
        "prompt": prompt,
        "images": images,
        "source_videos": source_videos,
        "aspect_ratio": aspect_ratio,
        "duration": duration,
        "resolution": resolution,
        "quality": quality,
        "negative_prompt": negative_prompt,
        "voice": voice,
        "video_media_id": video_media_id,
        "keep_url": keep_url,
        "n": n_val,
        "max_audios": n_val if kind == "audio" else 0,
        "reference_audio": str(payload.get("reference_audio") or payload.get("audio") or "").strip(),
        "fps": int(payload.get("fps") or 0) if str(payload.get("fps") or "").isdigit() else 0,
        "gpu": str(payload.get("gpu") or "").strip(),
        "high_mem": bool(payload.get("high_mem", False)),
        "upscale": bool(payload.get("upscale", True)),
        "email": str(payload.get("email") or "").strip(),
        "lyrics": str(payload.get("lyrics") or "").strip(),
        "lora": str(payload.get("lora") or "").strip(),
        "start": float(payload.get("start") or 0.0) if payload.get("start") is not None else 0.0,
        "boomerang": bool(payload.get("boomerang", False)),
        "width": int(payload.get("width") or 0) if str(payload.get("width") or "").isdigit() else 0,
        "height": int(payload.get("height") or 0) if str(payload.get("height") or "").isdigit() else 0,
    }


def _get_media_proxy() -> str:
    env_p = os.environ.get("GM_MEDIA_PROXY")
    if env_p is not None:
        return env_p.strip()
    return str(getattr(gm_config, "PROXY_URL", "") or "").strip()


def _download_remote_bytes(url: str, timeout: float = 35.0) -> tuple[bytes, str] | None:
    """通过配置的代理（留空则直连）下载远程媒体字节，返回 (bytes, content_type)。"""
    proxy = _get_media_proxy()
    handlers: list[Any] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; PrismGate/1.0)"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            data = resp.read(30 * 1024 * 1024)  # 上限 30MB
            if data:
                return data, ctype
    except Exception:
        return None
    return None


def _sniff_image_mime(raw: bytes, header_ctype: str) -> str:
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a"):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if header_ctype.startswith("image/"):
        return header_ctype
    return "image/jpeg"


def _is_mp4_container(raw: bytes, mime: str, url: str) -> bool:
    if len(raw) >= 12 and raw[4:8] == b"ftyp":
        return True
    low_m = (mime or "").lower()
    if low_m in ("video/mp4", "audio/mp4", "audio/x-m4a", "audio/m4a"):
        return True
    return bool(re.search(r"\.(?:m4a|mp4)(\?|$)", url or "", re.I))


def _transcode_to_mp3(raw: bytes) -> bytes | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    import tempfile
    in_path = ""
    out_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".m4a", delete=False) as fin:
            fin.write(raw)
            in_path = fin.name
        out_path = in_path + ".mp3"
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", in_path, "-vn", "-acodec", "libmp3lame", "-b:a", "128k", out_path],
            capture_output=True,
            timeout=60,
            creationflags=flags,
        )
        if proc.returncode == 0 and os.path.exists(out_path):
            data = open(out_path, "rb").read()
            if len(data) > 4096:
                return data
    except Exception:
        return None
    finally:
        for p in (in_path, out_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
    return None


def _is_external_http_url(u: str) -> bool:
    low = (u or "").strip().lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return False
    return not ("://127.0.0.1" in low or "://localhost" in low)


def _localize_image_url(url: str) -> str:
    if not _is_external_http_url(url):
        return url
    fetched = _download_remote_bytes(url)
    if not fetched:
        return url
    raw, ctype = fetched
    mime = _sniff_image_mime(raw, ctype)
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _localize_audio_url(url: str) -> str:
    raw: bytes | None = None
    ctype = ""
    if _is_external_http_url(url):
        fetched = _download_remote_bytes(url)
        if not fetched:
            return url
        raw, ctype = fetched
    elif url.startswith("data:") and ";base64," in url:
        header, b64 = url.split(";base64,", 1)
        ctype = header[5:].split(";", 1)[0].strip().lower()
        if not _is_mp4_container(b"", ctype, ""):
            return url
        try:
            raw = base64.b64decode(b64)
        except Exception:
            return url
    else:
        return url

    if raw is None:
        return url

    if _is_mp4_container(raw, ctype, url):
        mp3 = _transcode_to_mp3(raw)
        if mp3:
            return f"data:audio/mpeg;base64,{base64.b64encode(mp3).decode('ascii')}"
        return f"data:audio/mp4;base64,{base64.b64encode(raw).decode('ascii')}"

    if raw.startswith(b"RIFF") and len(raw) >= 12 and raw[8:12] == b"WAVE":
        mime = "audio/wav"
    elif raw.startswith(b"ID3") or (len(raw) >= 2 and raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0):
        mime = "audio/mpeg"
    elif raw.startswith(b"OggS"):
        mime = "audio/ogg"
    elif ctype.startswith("audio/"):
        mime = ctype
    else:
        mime = "audio/mpeg"
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _normalize_result_media(result: dict[str, Any], keep_url: bool = False, max_audios: int = 0) -> dict[str, Any]:
    """跨平台媒体输出标准化：默认将外链图片/音频代下载为标准 data URL，并将 MP4/M4A 音频转为标准 MP3。"""
    if keep_url or not result.get("ok"):
        return result
    if result.get("images"):
        result["images"] = [_localize_image_url(u) for u in result["images"]]
    if result.get("audios"):
        auds = list(result["audios"])
        if max_audios > 0:
            auds = auds[:max_audios]
        result["audios"] = [_localize_audio_url(u) for u in auds]
    return result


def _execute(
    service_id: str,
    model: str,
    prompt: str,
    images: list[str],
    aspect_ratio: str,
    duration: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    video_media_id: str = "",
    keep_url: bool = False,
    max_audios: int = 0,
    resolution: str = "",
    quality: str = "",
    negative_prompt: str = "",
    voice: str = "",
    n: int = 1,
    source_videos: list[str] | None = None,
    check_active=None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "service_id": service_id,
        "model": model,
        "prompt": prompt,
        "images": images,
        "protocol": "auto",
    }
    if n and int(n) > 1:
        payload["n"] = int(n)
    if source_videos:
        payload["source_videos"] = list(source_videos)
    if aspect_ratio:
        payload["aspect_ratio"] = aspect_ratio
    if duration:
        payload["duration"] = str(duration)
    if resolution:
        payload["resolution"] = resolution
    if quality:
        payload["quality"] = quality
    if negative_prompt:
        payload["negative_prompt"] = negative_prompt
    if voice:
        payload["voice"] = voice
    if video_media_id:
        payload["video_media_id"] = str(video_media_id).strip()
    sem = _GATEWAY_SEMAPHORES.get(service_id)
    token = model_tester.active_check.set(check_active)
    try:
        with sem if sem is not None else nullcontext():
            if check_active and not check_active():
                return {"ok": False, "error": "任务已停止"}
            res = model_tester.run_model_test(payload, services, get_api_key)
    finally:
        model_tester.active_check.reset(token)
    if check_active and not check_active():
        return {"ok": False, "error": "任务已停止"}
    return _normalize_result_media(res, keep_url=keep_url, max_audios=max_audios)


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
    video_media_id = str(payload.get("video_media_id") or "").strip()
    keep_url = str(payload.get("response_format") or "").strip().lower() == "url"

    result = _execute(
        service_id, model, prompt, images, aspect_ratio, duration, services, get_api_key,
        video_media_id=video_media_id, keep_url=keep_url,
    )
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
    if service_id == "grok2api":
        from core.grok_adapter import qualify_model
        try:
            model_id = qualify_model(model_id)
        except ValueError as exc:
            return {"ok": False, "retryable": False, "status": 400, "error": str(exc)}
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
                            model_health.observe_outcome(_sid, _mid, ok_flag, 200 if ok_flag else 502, err_msg)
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
                model_health.observe_outcome(service_id, model_id, True, int(res.get("status", 200)))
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
            err_status = int(res.get("status", 502))
            model_health.observe_outcome(service_id, model_id, False, err_status, err_msg)
            last_err = {
                "body": res.get("body") or _error_body(err_msg),
                "status": err_status,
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
            model_health.observe_outcome(service_id, model_id, True, int(res.get("status", 200)))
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
        model_health.observe_outcome(service_id, model_id, False, int(res.get("status", 502)), err_msg)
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
    explicit_sid = str(payload.get("service_id") or "").strip()
    if explicit_sid and "/" not in model_ref and model_ref:
        model_ref = f"{explicit_sid}/{model_ref}"
    is_alias = model_ref in _AUTO_ALIAS_MAP
    try:
        candidates = resolve_model_candidates(model_ref, services, get_api_key, runtime_cache=runtime_cache)
    except V1Error as e:
        record_metric("/v1/images/generations", "", model_ref, False, e.status, (time.monotonic() - t0) * 1000, error=e.message)
        return {"body": _error_body(e.message), "status": e.status}

    try:
        params = normalize_media_params(payload, candidates[0][2], "image", is_alias=is_alias)
    except V1Error as e:
        record_metric("/v1/images/generations", "", model_ref, False, e.status, (time.monotonic() - t0) * 1000, error=e.message)
        return {"body": _error_body(e.message), "status": e.status}

    last_err = "生图失败"
    for idx, (service_id, model, _meta) in enumerate(candidates):
        result = _execute(
            service_id,
            model,
            params["prompt"],
            params["images"],
            params["aspect_ratio"],
            "",
            services,
            get_api_key,
            keep_url=params["keep_url"],
            resolution=params["resolution"],
            quality=params["quality"],
            negative_prompt=params["negative_prompt"],
            n=params["n"],
        )
        if result.get("ok"):
            out_images = list(result.get("images") or [])
            while len(out_images) < params["n"]:
                extra = _execute(
                    service_id,
                    model,
                    params["prompt"],
                    params["images"],
                    params["aspect_ratio"],
                    "",
                    services,
                    get_api_key,
                    keep_url=params["keep_url"],
                    resolution=params["resolution"],
                    quality=params["quality"],
                    negative_prompt=params["negative_prompt"],
                )
                if not extra.get("ok") or not extra.get("images"):
                    break
                for u in extra["images"]:
                    if len(out_images) < params["n"]:
                        out_images.append(u)
            model_health.observe_outcome(service_id, model, True, 200)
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
        model_health.observe_outcome(service_id, model, False, int(result.get("status") or 502), last_err)
        if idx + 1 < len(candidates):
            continue
        record_metric("/v1/images/generations", service_id, model, False, 502, (time.monotonic() - t0) * 1000, failover=idx > 0, error=last_err)
    return {"body": _error_body(last_err), "status": 502}


# ======================== 异步任务（images / videos / audio 通用） ========================

def _task_public(task: dict[str, Any], kind: str, *, summary: bool = False) -> dict[str, Any]:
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
    if status == "cancelled":
        out.update(cancel_scope="local", upstream_cancelled=None, message="本地已停止，未确认上游取消或退款")
    if status == "failed" and any(x in str(task.get("error")) for x in ("超时", "结果未知", "任务中断")):
        out["outcome_unknown"] = True
    if summary:
        if status == "failed":
            out["error"] = str(task.get("error") or "生成失败")[:500]
        return out
    if status == "succeeded":
        media = task.get("media") or {}
        imgs = media.get("images") or []
        vids = media.get("videos") or []
        auds = media.get("audios") or []
        # 避免超大内联 data URL 在 data / images|audios / audio_url 中重复拷贝 3 份导致 JSON 膨胀
        has_large_inline = any(isinstance(u, str) and u.startswith("data:") and len(u) > 512_000 for u in (imgs + vids + auds))
        if not has_large_inline:
            urls: list[str] = imgs + vids + auds
            out["data"] = [_media_url_to_item(u) for u in urls]
        else:
            out["data"] = []
        out["images"] = imgs
        out["videos"] = vids
        out["audios"] = auds
        if kind == "video":
            out["video_url"] = (vids or [None])[0]
            if task.get("video_media_id"):
                out["video_media_id"] = task["video_media_id"]
        if kind == "audio" and not has_large_inline:
            out["audio_url"] = (auds or [None])[0]
        if task.get("failover"):
            out["failover"] = True
        if task.get("attempts"):
            out["attempts"] = list(task["attempts"])
        out["text"] = task.get("text", "")
    elif status == "failed":
        out["error"] = task.get("error", "生成失败")
        if task.get("attempts"):
            out["attempts"] = list(task["attempts"])
    return out


def _active(tid):
    with _TASK_LOCK:
        task = _TASKS.get(tid)
        if not task or task["status"] not in ("queued", "processing"):
            return False
        start = task.get("started_at") or task.get("created_at")
        if start and _TASK_TIMEOUT_SEC > 0 and time.time() - start > _TASK_TIMEOUT_SEC:
            task.update(status="failed", error="任务超时，已停止本地调度，上游结果未知", updated_at=time.time())
            _QUEUE.pending.pop(tid, None)
            _persist_task(task)
            return False
        return True


def _monitor_queue():
    global _MONITOR
    with _WAKE:
        while _QUEUE.running or _QUEUE.pending or _DIRTY:
            _WAKE.wait(timeout=1)
            for task in list(_DIRTY.values()):
                if not _persist_task(task):
                    break
            for tid in list(_QUEUE.pending) + list(_QUEUE.running):
                if not _active(tid):
                    _QUEUE.pending.pop(tid, None)
            _dispatch()
        _MONITOR = None


def _worker(job):
    try:
        _run_task(job.task_id, *job.args)
    except Exception as exc:
        with _TASK_LOCK:
            if _active(job.task_id):
                task = _TASKS[job.task_id]
                task.update(status="failed", error=f"任务执行异常：{type(exc).__name__}", updated_at=time.time())
                _persist_task(task)
    finally:
        with _WAKE:
            _QUEUE.finish(job.task_id)
            _WAKE.notify_all()


def _dispatch():
    global _MONITOR
    if _MONITOR is None and (_QUEUE.pending or _DIRTY):
        _MONITOR = threading.Thread(target=_monitor_queue, name="task-monitor", daemon=True)
        _MONITOR.start()
    while not _DIRTY and (job := _QUEUE.take()):
        if _active(job.task_id):
            _EXECUTOR.submit(_worker, job)
        else:
            _QUEUE.finish(job.task_id)


def max_concurrent_tasks():
    return _QUEUE.workers


def queue_state():
    _refresh_tasks()
    with _TASK_LOCK:
        return {**_QUEUE.snapshot(), "database": {**_DB_HEALTH, "unsaved": len(_DIRTY)}}


def control_queue(action, ids=None):
    with _WAKE:
        if action in ("pause", "resume"):
            _QUEUE.paused = action == "pause"
        elif action == "cancel" and isinstance(ids, list) and 0 < len(ids) <= 500 and all(isinstance(i, str) for i in ids):
            return {tid: cancel_task(tid)[0] for tid in dict.fromkeys(ids)}
        elif action == "clear_pending":
            return {tid: cancel_task(tid)[0] for tid in list(_QUEUE.pending)}
        else:
            raise ValueError("无效队列操作或任务列表")
        _dispatch()
        _WAKE.notify_all()
        return {}


def _switch_route(tid, service, model):
    with _WAKE:
        job = _QUEUE.running.get(tid)
        if not job:
            return _active(tid)
        _QUEUE.routes.pop(tid, None)
        _WAKE.notify_all()
        while _active(tid):
            if _QUEUE.available(service, model, job.account):
                _QUEUE.routes[tid] = (service, model, job.account)
                return True
            _WAKE.wait(timeout=0.5)
        return False


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _replay(key, fingerprint):
    if not key:
        return None
    try:
        found = v1_task_store.find_request(_TASK_DB_PATH, key)
    except Exception as exc:
        _db_error(exc)
        return {"status": 503, "body": _error_body("任务数据库不可用")}
    if not found:
        return None
    previous, task = found
    if previous != fingerprint:
        return {"status": 409, "body": _error_body("同一幂等键不能提交不同的请求")}
    task = _TASKS.get(task["id"], task)
    return {"status": 200, "body": {**_task_public(task, task["kind"], summary=True), "replayed": True}}


def _run_task(
    task_id: str,
    kind: str,
    candidates: list[tuple[str, str, dict[str, Any]]],
    params: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
) -> None:
    t0 = time.monotonic()
    with _TASK_LOCK:
        task = _TASKS.get(task_id)
        if not _active(task_id):
            return
        if task["status"] != "queued":
            return
        task["status"] = "processing"
        task["started_at"] = time.time()
        task["updated_at"] = time.time()
        if _persist_task(task) is False:
            task.update(status="failed", error="数据库写入失败，未提交上游")
            return

    prompt = params["prompt"]
    images = params["images"]
    aspect_ratio = params["aspect_ratio"]
    duration = params["duration"]
    video_media_id = params["video_media_id"]
    keep_url = params["keep_url"]
    max_audios = params["max_audios"]
    resolution = params.get("resolution", "")
    quality = params.get("quality", "")
    negative_prompt = params.get("negative_prompt", "")
    voice = params.get("voice", "")
    source_videos = params.get("source_videos") or []
    target_n = int(params.get("n") or 1)

    attempts: list[dict[str, Any]] = []
    final_res: dict[str, Any] = {"ok": False, "error": "所有候选网关均不可用"}
    final_sid = candidates[0][0] if candidates else ""
    final_mid = candidates[0][1] if candidates else ""
    used_failover = False

    for idx, (service_id, model, _meta) in enumerate(candidates):
        if idx and not _switch_route(task_id, service_id, model):
            return
        with _TASK_LOCK:
            task = _TASKS.get(task_id)
            if not _active(task_id):
                return
            task["service"] = service_id
            task["model"] = model
            task["updated_at"] = time.time()

        final_sid, final_mid = service_id, model
        used_failover = idx > 0
        try:
            # 只对明确限流的请求退避，不重放网络超时等结果未知的调用。
            for retry in range(3):
                if not _active(task_id):
                    return
                if service_id == "colab":
                    res = colab_studio.execute_colab_task(kind, model, params)
                else:
                    res = _execute(
                        service_id, model, prompt, images, aspect_ratio, duration, services, get_api_key,
                        video_media_id=video_media_id, keep_url=keep_url, max_audios=max_audios,
                        resolution=resolution, quality=quality, negative_prompt=negative_prompt,
                        voice=voice, n=target_n if kind == "image" else 1,
                        source_videos=source_videos if kind == "video" else None,
                        check_active=lambda: _active(task_id),
                    )
                if res.get("ok") or res.get("outcome_unknown") or res.get("status") != 429 or retry == 2:
                    break
                with _WAKE:
                    _WAKE.wait_for(lambda: not _active(task_id), timeout=2 ** retry)
            # 生图且请求 n > 1 时，若上游单次仅返回 1 张则顺序补齐至 target_n 张
            if res.get("ok") and kind == "image" and target_n > 1:
                collected_imgs = list(res.get("images") or [])
                while len(collected_imgs) < target_n:
                    if not _active(task_id):
                        return
                    extra = _execute(
                        service_id,
                        model,
                        prompt,
                        images,
                        aspect_ratio,
                        duration,
                        services,
                        get_api_key,
                        keep_url=keep_url,
                        resolution=resolution,
                        quality=quality,
                        negative_prompt=negative_prompt,
                        check_active=lambda: _active(task_id),
                    )
                    if not extra.get("ok") or not extra.get("images"):
                        break
                    for u in extra["images"]:
                        if len(collected_imgs) < target_n:
                            collected_imgs.append(u)
                res["images"] = collected_imgs
        except Exception as exc:
            res = {"ok": False, "error": f"internal error: {exc}"}

        if not _active(task_id):
            return
        ok_now = bool(res.get("ok"))
        err_now = "" if ok_now else str(res.get("error") or "生成失败")
        attempts.append({"service": service_id, "model": model, "ok": ok_now, "error": err_now[:160]})
        model_health.observe_outcome(
            service_id,
            model,
            ok_now,
            int(res.get("status") or (200 if ok_now else 502)),
            err_now,
        )
        final_res = res
        if ok_now or res.get("outcome_unknown") or res.get("status") in (408, 504) or "internal error:" in err_now:
            break

    elapsed_ms = (time.monotonic() - t0) * 1000
    with _TASK_LOCK:
        task = _TASKS.get(task_id)
        if not _active(task_id):
            return
        task["updated_at"] = time.time()
        task["service"] = final_sid
        task["model"] = final_mid
        task["failover"] = used_failover
        task["attempts"] = attempts
        if final_res.get("ok"):
            task["status"] = "succeeded"
            task["media"] = {
                "images": final_res.get("images") or [],
                "videos": final_res.get("videos") or [],
                "audios": final_res.get("audios") or [],
            }
            task["text"] = final_res.get("text", "")
            if final_res.get("video_media_id"):
                task["video_media_id"] = str(final_res["video_media_id"])
        else:
            task["status"] = "failed"
            task["error"] = str(final_res.get("error") or "生成失败")
            if final_res.get("outcome_unknown") or final_res.get("status") in (408, 504):
                task["error"] = "上游结果未知，请先核对再重试：" + task["error"]
        _persist_task(task)
    record_metric(
        f"/v1/{kind}/task",
        final_sid,
        final_mid,
        bool(final_res.get("ok")),
        200 if final_res.get("ok") else 502,
        elapsed_ms,
        failover=used_failover,
        error="" if final_res.get("ok") else str(final_res.get("error") or "生成失败"),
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


def list_tasks(limit: int = 50, *, summary: bool = False) -> list[dict[str, Any]]:
    with _TASK_LOCK:
        items = sorted(_TASKS.values(), key=lambda t: t.get("created_at", 0), reverse=True)[:limit]
        out: list[dict[str, Any]] = []
        for task in items:
            _active(task["id"])
            pub = _task_public(task, str(task.get("kind") or "image"), summary=summary)
            pub["prompt_preview"] = str(task.get("prompt") or "")[:80]
            out.append(pub)
        return out


def cancel_task(task_id: str) -> tuple[bool, str]:
    _init_task_db()
    with _TASK_LOCK:
        task = _TASKS.get(str(task_id))
        if task is None:
            try:
                persisted = _lookup_task(task_id)
            except V1Error:
                return False, "任务数据库无法读取"
            if persisted is not None:
                return False, f"任务当前状态为 {persisted['status']}，无法取消"
            return False, "任务不存在"
        if not _active(task_id):
            return False, f"任务当前状态为 {task['status']}，无法取消"
        _QUEUE.pending.pop(str(task_id), None)
        _WAKE.notify_all()
        task["status"] = "cancelled"
        task["error"] = "用户已取消"
        task["updated_at"] = time.time()
        _persist_task(task)
        return True, "本地调度已取消，已发出的上游请求可能仍在运行，取消不等同于上游退款"


def create_task(
    kind: str,
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    runtime_cache: dict[str, dict[str, Any]] | None = None,
    *, idempotency_key: str = "", client: str = "", priority: int = 0, routing_strategy: str = "",
) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(priority, int) or not 0 <= priority <= 2 or len(client) > 128 or len(idempotency_key) > 200:
        return {"status": 400, "body": _error_body("无效任务参数、优先级或标识长度")}
    _init_task_db()
    key = _digest(json.dumps([client, idempotency_key])) if idempotency_key else ""
    fingerprint = _digest(json.dumps([kind, payload], sort_keys=True)) if key else ""
    with _TASK_LOCK:
        if not _TASK_DB_READY or _DIRTY:
            return {"status": 503, "body": _error_body("任务数据库未就绪，请检查存储")}
        replay = _replay(key, fingerprint)
        if replay:
            return replay
    raw_model = str(payload.get("model") or "").strip()
    explicit_sid = str(payload.get("service_id") or "").strip()
    model_ref = f"{explicit_sid}/{raw_model}" if (explicit_sid and "/" not in raw_model and raw_model) else raw_model
    is_alias = model_ref in _AUTO_ALIAS_MAP
    raw_strategy = routing_strategy or str(payload.get("routing_strategy") or "").strip()
    try:
        strategy = normalize_routing_strategy(raw_strategy)
        candidates = resolve_model_candidates(model_ref, services, get_api_key, runtime_cache=runtime_cache, strategy=strategy)
    except V1Error as e:
        return {"body": _error_body(e.message), "status": e.status}

    service_id, model, meta = candidates[0]
    routing_reason = (
        f"策略：{_STRATEGY_LABELS.get(strategy, strategy)}（{strategy}）；"
        f"选中 {service_id}/{model}（{meta.get('cost_label', '未知')}、梯队 {meta.get('tier', 'A')}）"
    )
    try:
        params = normalize_media_params(payload, meta, kind, is_alias=is_alias)
    except V1Error as e:
        return {"body": _error_body(e.message), "status": e.status}

    req_snapshot = task_history.build_request_snapshot(
        kind,
        payload,
        params,
        requested_model=model_ref or model,
        resolved_model=model,
        resolved_service=service_id,
    )
    task_id = uuid.uuid4().hex
    with _TASK_LOCK:
        replay = _replay(key, fingerprint)
        if replay:
            return replay
        if len(_QUEUE.pending) >= _QUEUE.capacity:
            return {"status": 429, "body": _error_body("等待队列已满，请稍后提交")}
        task_rec = {
            "id": task_id,
            "status": "queued",
            "kind": kind,
            "model": model,
            "requested_model": model_ref or model,
            "service": service_id,
            "routing_strategy": strategy,
            "routing_reason": routing_reason,
            "prompt": params["prompt"][:200],
            "request_snapshot": req_snapshot,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        if key:
            task_rec["_new_key"] = (key, fingerprint)
        if _DIRTY or _persist_task(task_rec) is False:
            return {"status": 503, "body": _error_body("任务写入失败，未提交上游")}
        _TASKS[task_id] = task_rec
        _prune_tasks_locked()
        account = str(params.get("email") or "").lower()
        _QUEUE.pending[task_id] = Job(task_id, _digest(client), priority, account,
                                     (kind, candidates, params, services, get_api_key), time.monotonic())
        _dispatch()
    return {
        "body": {
            "id": task_id,
            "status": "queued",
            "model": model,
            "service": service_id,
            "routing_strategy": strategy,
            "routing_reason": routing_reason,
        },
        "status": 200,
    }


def _lookup_task(task_id):
    try:
        return v1_task_store.get_task_by_id(_TASK_DB_PATH, str(task_id))
    except (sqlite3.Error, OSError) as exc:
        _db_error(exc)
        raise V1Error(503, "任务数据库无法读取") from exc


def get_task(task_id: str, kind: str) -> dict[str, Any]:
    _init_task_db()
    with _TASK_LOCK:
        task = _TASKS.get(str(task_id))
        if task is None:
            task = _lookup_task(task_id)
        if task is None:
            raise V1Error(404, f"unknown task: {task_id}")
        _active(task_id)
        return _task_public(task, kind)


def _refresh_tasks():
    _init_task_db()
    with _TASK_LOCK:
        for tid in _TASKS:
            _active(tid)


def list_task_history(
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
) -> dict[str, Any]:
    """按完整 ID 精确查询或按时间倒序分页读取任务历史轻摘要。"""
    _refresh_tasks()
    return task_history.query_history_page(
        _TASK_DB_PATH,
        _TASKS,
        _TASK_LOCK,
        task_id=task_id,
        limit=limit,
        before_ts=before_ts,
        before_id=before_id,
        offset=offset,
        status=status,
        kind=kind,
        service=service,
        since_ts=since_ts,
        until_ts=until_ts,
        timeout_sec=0,
    )


def get_task_history_detail(task_id: str) -> tuple[int, dict[str, Any]]:
    """按完整 ID 获取任务历史详情（含失败日志目标与重试参数预览）。"""
    _refresh_tasks()
    return task_history.get_task_detail(
        _TASK_DB_PATH,
        _TASKS,
        _TASK_LOCK,
        task_id,
        timeout_sec=0,
    )


def handle_history_get(path: str, query: str = "") -> tuple[int, dict[str, Any]] | None:
    """供 app.py 挂载的 /api/v1-gateway/history* HTTP GET 统一分发入口。"""
    _refresh_tasks()
    try:
        return task_history.handle_history_get(
            path, query, _TASK_DB_PATH, _TASKS, _TASK_LOCK, timeout_sec=0,
        )
    except (sqlite3.Error, OSError) as exc:
        _db_error(exc)
        return 503, {"ok": False, "message": "任务数据库无法读取"}


def audio_speech(
    payload: dict[str, Any],
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    runtime_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """OpenAI 兼容 POST /v1/audio/speech：返回二进制音频字节或错误 JSON。"""
    t0 = time.monotonic()
    text_input = str(payload.get("input") or payload.get("prompt") or "").strip()
    if not text_input:
        return {"status": 400, "body": _error_body("input is required")}
    model_ref = str(payload.get("model") or "auto/tts-best").strip()
    voice = str(payload.get("voice") or "").strip()
    ref_audio = str(payload.get("reference_audio") or "").strip()
    ref_text = str(payload.get("reference_text") or "").strip()

    # Colab Kokoro-82M 超轻量旁白路由（默认免费 CPU，1~2 秒出片）
    if model_ref.lower() in ("colab/kokoro-tts", "auto/kokoro-tts"):
        gpu = str(payload.get("gpu") or "CPU").strip()
        email = str(payload.get("email") or "").strip()
        speed = float(payload.get("speed") or 1.0)
        k_res = colab_studio.run_kokoro_tts(text=text_input, voice=voice, speed=speed, gpu=gpu, email=email)
        ok_k = bool(k_res.get("ok"))
        st_code = int(k_res.get("status") or (200 if ok_k else 502))
        record_metric(
            "/v1/audio/speech",
            "colab",
            "colab/kokoro-tts",
            ok_k,
            st_code,
            (time.monotonic() - t0) * 1000,
            error="" if ok_k else str(k_res.get("error") or ""),
        )
        if ok_k:
            return {"status": 200, "raw_bytes": k_res["raw_bytes"], "content_type": k_res.get("content_type") or "audio/wav"}
        return {"status": st_code, "body": _error_body(str(k_res.get("error") or "Kokoro TTS 失败"))}

    # Colab 开源语音克隆路由（model="colab/voice-clone"|"auto/voice-clone" 或传入 reference_audio）
    if model_ref.lower() in ("colab/voice-clone", "auto/voice-clone") or ref_audio:
        gpu = str(payload.get("gpu") or "T4").strip()
        email = str(payload.get("email") or "").strip()
        clone_res = colab_voice_clone.synthesize_voice_clone(
            text=text_input,
            reference_audio=ref_audio,
            reference_text=ref_text,
            gpu=gpu,
            email=email,
        )
        ok_clone = bool(clone_res.get("ok"))
        st_code = int(clone_res.get("status") or (200 if ok_clone else 502))
        record_metric(
            "/v1/audio/speech",
            "colab",
            "colab/voice-clone",
            ok_clone,
            st_code,
            (time.monotonic() - t0) * 1000,
            error="" if ok_clone else str(clone_res.get("error") or ""),
        )
        if ok_clone:
            return {"status": 200, "raw_bytes": clone_res["raw_bytes"], "content_type": clone_res.get("content_type") or "audio/wav"}
        return {"status": st_code, "body": _error_body(str(clone_res.get("error") or "语音克隆失败"))}
    try:
        candidates = resolve_model_candidates(model_ref, services, get_api_key, runtime_cache=runtime_cache)
    except V1Error as e:
        return {"status": e.status, "body": _error_body(e.message)}

    last_err = "TTS 生成失败"
    for idx, (service_id, model, _meta) in enumerate(candidates):
        res = _execute(
            service_id,
            model,
            text_input,
            [],
            "",
            "",
            services,
            get_api_key,
            keep_url=False,
            max_audios=1,
            voice=voice,
        )
        ok_now = bool(res.get("ok")) and bool(res.get("audios"))
        model_health.observe_outcome(service_id, model, ok_now, 200 if ok_now else 502, "" if ok_now else str(res.get("error") or ""))
        if ok_now:
            aud = str(res["audios"][0])
            raw_bytes: bytes | None = None
            ctype = "audio/mpeg"
            if aud.startswith("data:") and ";base64," in aud:
                hdr, b64 = aud.split(";base64,", 1)
                ctype = hdr[5:].split(";", 1)[0].strip() or "audio/mpeg"
                try:
                    raw_bytes = base64.b64decode(b64)
                except Exception:
                    raw_bytes = None
            elif _is_external_http_url(aud):
                fetched = _download_remote_bytes(aud)
                if fetched:
                    raw_bytes, ctype = fetched[0], fetched[1] or "audio/mpeg"
            if raw_bytes:
                record_metric("/v1/audio/speech", service_id, model, True, 200, (time.monotonic() - t0) * 1000, failover=idx > 0)
                return {"status": 200, "raw_bytes": raw_bytes, "content_type": ctype}
            last_err = "TTS 返回的音频无法解码为二进制流"
        else:
            last_err = str(res.get("error") or "TTS 生成失败")
        if idx + 1 < len(candidates):
            continue
        record_metric("/v1/audio/speech", service_id, model, False, 502, (time.monotonic() - t0) * 1000, failover=idx > 0, error=last_err)
    return {"status": 502, "body": _error_body(last_err)}


def audio_transcriptions(
    audio_bytes: bytes,
    content_type: str,
    model_ref: str,
    prompt: str,
    services: list[dict[str, Any]],
    get_api_key: Callable[[str], str],
    runtime_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """OpenAI 兼容 POST /v1/audio/transcriptions：将音频转写为文本 JSON {"text": "..."}。"""
    t0 = time.monotonic()
    if not audio_bytes:
        return {"status": 400, "body": _error_body("audio file is required")}
    ref = (model_ref or "gemini-transcribe-1").strip()
    if ref.lower() in ("colab/whisper-srt", "auto/whisper-srt"):
        w_res = colab_studio.run_whisper_srt(audio_bytes, content_type=content_type, language="")
        if w_res.get("ok"):
            body = dict(w_res.get("body") or {})
            body["gateway"] = {"service": "colab", "model": "colab/whisper-srt"}
            record_metric("/v1/audio/transcriptions", "colab", "colab/whisper-srt", True, 200, (time.monotonic() - t0) * 1000)
            return {"status": 200, "body": body}
        err_msg = str(w_res.get("error") or "Colab Whisper 字幕生成失败")
        code = int(w_res.get("status") or 502)
        record_metric("/v1/audio/transcriptions", "colab", "colab/whisper-srt", False, code, (time.monotonic() - t0) * 1000, error=err_msg)
        return {"status": code, "body": _error_body(err_msg)}
    try:
        candidates = resolve_model_candidates(ref, services, get_api_key, runtime_cache=runtime_cache)
    except V1Error as e:
        return {"status": e.status, "body": _error_body(e.message)}

    mime = (content_type or "audio/mpeg").split(";", 1)[0].strip() or "audio/mpeg"
    b64_data = base64.b64encode(audio_bytes).decode("ascii")
    data_url = f"data:{mime};base64,{b64_data}"
    inst = prompt.strip() or "请准确逐字转写这段音频内容，只输出转写文本。"

    last_err = "音频转写失败"
    for idx, (service_id, model, _meta) in enumerate(candidates):
        port = _svc_port(services, service_id)
        if port is None:
            continue
        if service_id == "grok2api":
            from core import grok_adapter

            grok_res = grok_adapter.transcribe(port, get_api_key(service_id), audio_bytes, mime, model, prompt)
            if grok_res.get("ok"):
                record_metric("/v1/audio/transcriptions", service_id, model, True, 200, (time.monotonic() - t0) * 1000, failover=idx > 0)
                return {"status": 200, "body": {"text": grok_res.get("text") or "", "gateway": {"service": service_id, "model": model}}}
            last_err = str(grok_res.get("error") or "音频转写失败")
            if idx + 1 < len(candidates):
                continue
            record_metric("/v1/audio/transcriptions", service_id, model, False, int(grok_res.get("status") or 502), (time.monotonic() - t0) * 1000, failover=idx > 0, error=last_err)
            return {"status": int(grok_res.get("status") or 502), "body": _error_body(last_err)}
        chat_payload = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": inst},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            "stream": False,
        }
        res = _upstream_chat_passthrough(service_id, port, model, chat_payload, get_api_key(service_id))
        if res.get("ok") and isinstance(res.get("body"), dict):
            msg = ((res["body"].get("choices") or [{}])[0]).get("message") or {}
            txt = str(msg.get("content") or "").strip()
            record_metric("/v1/audio/transcriptions", service_id, model, True, 200, (time.monotonic() - t0) * 1000, failover=idx > 0)
            return {"status": 200, "body": {"text": txt, "gateway": {"service": service_id, "model": model}}}
        last_err = str(res.get("error") or "音频转写失败")
        if idx + 1 < len(candidates):
            continue
        record_metric("/v1/audio/transcriptions", service_id, model, False, 502, (time.monotonic() - t0) * 1000, failover=idx > 0, error=last_err)
    return {"status": 502, "body": _error_body(last_err)}
