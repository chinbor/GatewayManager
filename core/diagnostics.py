# -*- coding: utf-8 -*-
"""一键脱敏诊断包生成。

用于 Issue 反馈与本地排障：
- 仅包含版本、系统环境、服务运行状态、队列/数据库健康、熔断摘要与脱敏错误；
- 严禁包含 API Key、Cookie、Token、邮箱、账号数据库或原始创作提示词。
"""
from __future__ import annotations

import platform
import re
import sys
import time
from typing import Any

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"((?:api[_-]?key|token|secret|password|cookie|authorization)\s*[=:]\s*)([^\s&\",;]+)",
    re.IGNORECASE,
)


def redact_text(value: str, max_len: int = 220) -> str:
    """对任意错误或状态文本做邮箱、Bearer、常见凭据键值对脱敏。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = _EMAIL_RE.sub("<email>", text)
    text = _BEARER_RE.sub(r"\1<redacted>", text)
    text = _KV_SECRET_RE.sub(r"\1<redacted>", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_\-]{8,}\b", "<key>", text)
    return text[:max_len]


def build_diagnostic_bundle(
    *,
    services: list[dict[str, Any]],
    runtime_cache: dict[str, dict[str, Any]],
    queue_state: dict[str, Any],
    lifecycle_snapshot: dict[str, Any],
    recent_calls: list[dict[str, Any]] | None = None,
    manager_port: int = 18999,
) -> dict[str, Any]:
    """生成可直接导出分享的脱敏诊断报告 JSON。"""
    gw_status = []
    for s in services:
        sid = str(s.get("id") or "")
        rt = runtime_cache.get(sid) or {}
        gw_status.append({
            "id": sid,
            "port": s.get("port"),
            "running": bool(rt.get("running", False)),
            "manual_stop": bool(rt.get("manual_stop", False)),
        })

    circuits = []
    for c in (lifecycle_snapshot.get("circuits") or [])[:20]:
        circuits.append({
            "service": str(c.get("service") or ""),
            "model": str(c.get("model") or ""),
            "remaining_sec": int(c.get("remaining_sec") or 0),
            "streak": int(c.get("streak") or 0),
            "reason": redact_text(str(c.get("reason") or "")),
        })

    lifecycle_counts: dict[str, int] = {}
    for entry in (lifecycle_snapshot.get("models") or {}).values():
        if isinstance(entry, dict):
            st = str(entry.get("state") or "unknown")
            lifecycle_counts[st] = lifecycle_counts.get(st, 0) + 1

    recent_errors = []
    for item in (recent_calls or []):
        if item.get("ok"):
            continue
        recent_errors.append({
            "time": str(item.get("time") or ""),
            "endpoint": str(item.get("endpoint") or ""),
            "service": str(item.get("service") or ""),
            "model": str(item.get("model") or ""),
            "status": item.get("status"),
            "error": redact_text(str(item.get("error") or "")),
        })
        if len(recent_errors) >= 20:
            break

    return {
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "environment": {
            "os": platform.platform(),
            "python": sys.version.split()[0],
            "manager_port": int(manager_port),
        },
        "gateways": gw_status,
        "queue": queue_state,
        "lifecycle_summary": lifecycle_counts,
        "active_circuits": circuits,
        "recent_errors": recent_errors,
        "redaction_policy": "已排除 API Key、Cookie、Token、邮箱、账号数据库与原始提示词。",
    }
