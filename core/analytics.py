# -*- coding: utf-8 -*-
"""基于 v1_tasks SQLite 历史表的真实统计分析聚合。

原则：
- 只汇总已落盘的真实任务记录，不编造指标；
- 费用字段不伪造节省金额，未知项统一说明；
- SQLite 连接使用 try/finally 显式 close()。
"""
from __future__ import annotations

import collections
import re
import sqlite3
import time
from datetime import datetime
from typing import Any


def _normalize_error_bucket(err: str) -> str:
    text = str(err or "").strip()
    if not text:
        return "未知错误"
    # 归一化长 ID、数字串和多余空白，便于聚合排行
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\b[0-9a-f]{16,}\b", "<id>", text, flags=re.IGNORECASE)
    return text[:120]


def _bucket_stats() -> dict[str, int]:
    return {"total": 0, "succeeded": 0, "failed": 0, "cancelled": 0, "other": 0}


def _record_status(bucket: dict[str, int], status: str) -> None:
    bucket["total"] += 1
    st = str(status or "").strip().lower()
    if st == "succeeded":
        bucket["succeeded"] += 1
    elif st == "failed":
        bucket["failed"] += 1
    elif st == "cancelled":
        bucket["cancelled"] += 1
    else:
        bucket["other"] += 1


def _finalize_bucket(bucket: dict[str, int]) -> dict[str, Any]:
    total = bucket["total"]
    ok = bucket["succeeded"]
    done = ok + bucket["failed"]
    rate = round((ok / done) * 100.0, 1) if done > 0 else None
    return {**bucket, "success_rate": rate}


def get_task_analytics(db_path: str, days: int = 30) -> dict[str, Any]:
    """返回指定时间窗口内的任务统计分析报告。"""
    window_days = max(1, min(365, int(days or 30)))
    now = time.time()
    today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    cutoff_7d = now - 7 * 86400
    cutoff_30d = now - 30 * 86400
    cutoff_win = now - window_days * 86400

    summary_today = _bucket_stats()
    summary_7d = _bucket_stats()
    summary_30d = _bucket_stats()
    window_summary = _bucket_stats()
    by_kind: dict[str, int] = collections.Counter()
    by_gateway: dict[str, dict[str, int]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    error_counts: dict[str, int] = collections.Counter()
    failover_succeeded = 0

    conn = sqlite3.connect(db_path, timeout=3)
    try:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v1_tasks'"
        ).fetchone()
        if exists:
            rows = conn.execute(
                """
                SELECT kind, status, model, service, created_at, updated_at, error, failover
                FROM v1_tasks
                WHERE created_at >= ?
                """,
                (min(cutoff_30d, cutoff_win),),
            ).fetchall()
            for r in rows:
                created = float(r["created_at"] or 0)
                updated = float(r["updated_at"] or 0)
                status = str(r["status"] or "")
                kind = str(r["kind"] or "unknown")
                service = str(r["service"] or "unknown")
                model = str(r["model"] or "unknown")
                failover = bool(r["failover"])

                if created >= today_start:
                    _record_status(summary_today, status)
                if created >= cutoff_7d:
                    _record_status(summary_7d, status)
                if created >= cutoff_30d:
                    _record_status(summary_30d, status)
                if created < cutoff_win:
                    continue

                _record_status(window_summary, status)
                by_kind[kind] += 1
                gw_b = by_gateway.setdefault(service, _bucket_stats())
                _record_status(gw_b, status)

                mkey = f"{service}/{model}"
                m_b = by_model.setdefault(
                    mkey,
                    {"service": service, "model": model, "stats": _bucket_stats(), "dur_sum": 0.0, "dur_count": 0},
                )
                _record_status(m_b["stats"], status)
                if status in ("succeeded", "failed") and updated >= created > 0:
                    m_b["dur_sum"] += updated - created
                    m_b["dur_count"] += 1

                if status == "succeeded" and failover:
                    failover_succeeded += 1
                if status == "failed":
                    error_counts[_normalize_error_bucket(str(r["error"] or ""))] += 1
    finally:
        conn.close()

    top_models = []
    for m_b in sorted(by_model.values(), key=lambda x: x["stats"]["total"], reverse=True)[:15]:
        avg_sec = round(m_b["dur_sum"] / m_b["dur_count"], 2) if m_b["dur_count"] > 0 else None
        top_models.append({
            "service": m_b["service"],
            "model": m_b["model"],
            **_finalize_bucket(m_b["stats"]),
            "avg_duration_sec": avg_sec,
        })

    top_errors = [
        {"error": msg, "count": cnt}
        for msg, cnt in sorted(error_counts.items(), key=lambda kv: kv[1], reverse=True)[:10]
    ]

    return {
        "window_days": window_days,
        "summary": {
            "today": _finalize_bucket(summary_today),
            "last_7d": _finalize_bucket(summary_7d),
            "last_30d": _finalize_bucket(summary_30d),
            "window": _finalize_bucket(window_summary),
        },
        "by_kind": dict(by_kind),
        "by_gateway": {k: _finalize_bucket(v) for k, v in sorted(by_gateway.items())},
        "top_models": top_models,
        "top_errors": top_errors,
        "failover_succeeded": failover_succeeded,
        "cost_status": "unknown",
        "cost_note": "上游账号配额与积分价格未提供实时账单，此处不估算节省金额。",
    }
