# -*- coding: utf-8 -*-
"""/v1 异步任务 SQLite 轻量持久化层（显式关闭连接，兼容 Windows 文件锁）。"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any


def init_task_db(db_path: str, tasks_dict: dict[str, dict[str, Any]], limit: int = 200) -> None:
    """初始化任务表，将上次重启中断的遗留任务标为 failed，并回载近期历史任务。"""
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS v1_tasks (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                model TEXT NOT NULL,
                service TEXT NOT NULL,
                prompt TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                error TEXT DEFAULT '',
                text TEXT DEFAULT '',
                video_media_id TEXT DEFAULT '',
                failover INTEGER DEFAULT 0,
                media_json TEXT DEFAULT '{}'
            )
            """
        )
        conn.execute(
            "UPDATE v1_tasks SET status='failed', error='网关管理器已重启，任务中断', updated_at=? WHERE status IN ('queued','processing')",
            (time.time(),),
        )
        conn.commit()
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM v1_tasks ORDER BY created_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        for r in rows:
            try:
                media = json.loads(r["media_json"] or "{}")
            except Exception:
                media = {}
            tasks_dict.setdefault(
                r["id"],
                {
                    "id": r["id"],
                    "kind": r["kind"],
                    "status": r["status"],
                    "model": r["model"],
                    "service": r["service"],
                    "prompt": r["prompt"],
                    "created_at": float(r["created_at"] or 0),
                    "updated_at": float(r["updated_at"] or 0),
                    "error": r["error"] or "",
                    "text": r["text"] or "",
                    "video_media_id": r["video_media_id"] or "",
                    "failover": bool(r["failover"]),
                    "media": media if isinstance(media, dict) else {},
                },
            )
    finally:
        conn.close()


def persist_task(db_path: str, task: dict[str, Any]) -> None:
    """将任务状态轻量落盘，忽略超大内联 data URL 防止数据库膨胀。"""
    raw_media = task.get("media") or {}
    compact_media: dict[str, list[str]] = {}
    for k in ("images", "videos", "audios"):
        vals = raw_media.get(k) or []
        compact_media[k] = [
            u for u in vals if isinstance(u, str) and not (u.startswith("data:") and len(u) > 256_000)
        ]
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO v1_tasks
            (id, kind, status, model, service, prompt, created_at, updated_at, error, text, video_media_id, failover, media_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(task.get("id") or ""),
                str(task.get("kind") or "image"),
                str(task.get("status") or "queued"),
                str(task.get("model") or ""),
                str(task.get("service") or ""),
                str(task.get("prompt") or "")[:200],
                float(task.get("created_at") or time.time()),
                float(task.get("updated_at") or time.time()),
                str(task.get("error") or "")[:500],
                str(task.get("text") or "")[:1000],
                str(task.get("video_media_id") or ""),
                1 if task.get("failover") else 0,
                json.dumps(compact_media, ensure_ascii=False),
            ),
        )
        conn.commit()
    finally:
        conn.close()
