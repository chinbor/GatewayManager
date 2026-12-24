# -*- coding: utf-8 -*-
"""/v1 异步任务 SQLite 轻量持久化层（显式关闭连接，兼容 Windows 文件锁）。"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any

_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("requested_model", "TEXT DEFAULT ''"),
    ("attempts_json", "TEXT DEFAULT '[]'"),
    ("request_json", "TEXT DEFAULT ''"),
)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """确保任务表、兼容迁移列及时间分页索引就绪。"""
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
            media_json TEXT DEFAULT '{}',
            requested_model TEXT DEFAULT '',
            attempts_json TEXT DEFAULT '[]',
            request_json TEXT DEFAULT ''
        )
        """
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS request_keys (
        key_hash TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, task_id TEXT NOT NULL UNIQUE
    )""")
    existing = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(v1_tasks)").fetchall()
        if len(row) > 1
    }
    for col_name, col_def in _EXTRA_COLUMNS:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE v1_tasks ADD COLUMN {col_name} {col_def}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_v1_tasks_created_id ON v1_tasks (created_at DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_v1_tasks_status_created ON v1_tasks (status, created_at DESC)"
    )


def _row_to_task_dict(r: sqlite3.Row) -> dict[str, Any]:
    try:
        media = json.loads(r["media_json"] or "{}")
    except Exception:
        media = {}
    try:
        attempts = json.loads(r["attempts_json"] or "[]")
    except Exception:
        attempts = []
    request_snapshot: dict[str, Any] | None = None
    raw_req = r["request_json"] or ""
    if raw_req:
        try:
            parsed_req = json.loads(raw_req)
            if isinstance(parsed_req, dict):
                request_snapshot = parsed_req
        except Exception:
            request_snapshot = None

    task: dict[str, Any] = {
        "id": r["id"],
        "kind": r["kind"],
        "status": r["status"],
        "model": r["model"],
        "requested_model": r["requested_model"] or "",
        "service": r["service"],
        "prompt": r["prompt"],
        "created_at": float(r["created_at"] or 0),
        "updated_at": float(r["updated_at"] or 0),
        "error": r["error"] or "",
        "text": r["text"] or "",
        "video_media_id": r["video_media_id"] or "",
        "failover": bool(r["failover"]),
        "media": media if isinstance(media, dict) else {},
        "attempts": attempts if isinstance(attempts, list) else [],
    }
    if request_snapshot is not None:
        task["request_snapshot"] = request_snapshot
    return task


def init_task_db(db_path: str, tasks_dict: dict[str, dict[str, Any]], limit: int = 200) -> None:
    """初始化任务表，将上次重启中断的遗留任务标为 failed，并回载近期历史任务。"""
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        _ensure_schema(conn)
        conn.execute(
            "UPDATE v1_tasks SET status='failed', error='网关管理器已重启，任务中断', updated_at=? WHERE status IN ('queued','processing')",
            (time.time(),),
        )
        conn.commit()
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM v1_tasks ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        for r in rows:
            tasks_dict.setdefault(r["id"], _row_to_task_dict(r))
    finally:
        conn.close()


def _sanitize_attempts(raw_attempts: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_attempts, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_attempts[:12]:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "service": str(item.get("service") or "")[:64],
                "model": str(item.get("model") or "")[:128],
                "ok": bool(item.get("ok")),
                "error": str(item.get("error") or "")[:200],
            }
        )
    return out


def persist_task(db_path: str, task: dict[str, Any]) -> None:
    """将任务状态轻量落盘，忽略超大内联 data URL 防止数据库膨胀。"""
    raw_media = task.get("media") or {}
    compact_media: dict[str, list[str]] = {}
    for k in ("images", "videos", "audios"):
        vals = raw_media.get(k) or []
        compact_media[k] = [
            u for u in vals if isinstance(u, str) and not (u.startswith("data:") and len(u) > 256_000)
        ]

    attempts_json = json.dumps(_sanitize_attempts(task.get("attempts")), ensure_ascii=False)
    raw_snapshot = task.get("request_snapshot")
    request_json = ""
    if isinstance(raw_snapshot, dict) and raw_snapshot:
        try:
            encoded = json.dumps(raw_snapshot, ensure_ascii=False)
            if len(encoded) <= 32_768:
                request_json = encoded
        except Exception:
            request_json = ""

    conn = sqlite3.connect(db_path, timeout=3)
    try:
        _ensure_schema(conn)
        if task.get("_new_key"):
            conn.execute("INSERT INTO request_keys VALUES (?, ?, ?)",
                         (*task["_new_key"], task["id"]))
        conn.execute(
            """
            INSERT OR REPLACE INTO v1_tasks
            (id, kind, status, model, service, prompt, created_at, updated_at, error, text, video_media_id, failover, media_json, requested_model, attempts_json, request_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                str(task.get("requested_model") or "")[:160],
                attempts_json,
                request_json,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_task_by_id(db_path: str, task_id: str) -> dict[str, Any] | None:
    """按完整任务 ID 从 SQLite 精确读取单条任务详情。"""
    tid = str(task_id or "").strip()
    if not tid or not db_path or not os.path.exists(db_path):
        return None
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        _ensure_schema(conn)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM v1_tasks WHERE id = ? LIMIT 1", (tid,)).fetchone()
        if row is None:
            return None
        return _row_to_task_dict(row)
    finally:
        conn.close()


def query_tasks_page(
    db_path: str,
    *,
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
    """按时间倒序分页读取任务轻摘要（不加载 media_json / text / request_json 正文）。"""
    safe_limit = max(1, min(100, int(limit or 20)))
    safe_offset = max(0, int(offset or 0))
    if not db_path or not os.path.exists(db_path):
        return {"items": [], "total": 0, "has_more": False, "next_cursor": None}

    filter_clauses: list[str] = []
    filter_params: list[Any] = []

    st = str(status or "").strip().lower()
    if st == "active":
        filter_clauses.append("status IN ('queued', 'processing')")
    elif st == "done":
        filter_clauses.append("status IN ('succeeded', 'cancelled')")
    elif st in ("queued", "processing", "succeeded", "failed", "cancelled"):
        filter_clauses.append("status = ?")
        filter_params.append(st)

    kd = str(kind or "").strip().lower()
    if kd in ("image", "video", "audio"):
        filter_clauses.append("kind = ?")
        filter_params.append(kd)

    svc = str(service or "").strip().lower()
    if svc:
        filter_clauses.append("LOWER(service) = ?")
        filter_params.append(svc)

    if since_ts is not None:
        filter_clauses.append("created_at >= ?")
        filter_params.append(float(since_ts))
    if until_ts is not None:
        filter_clauses.append("created_at <= ?")
        filter_params.append(float(until_ts))

    page_clauses = list(filter_clauses)
    page_params = list(filter_params)
    use_cursor = before_ts is not None
    if use_cursor:
        bid = str(before_id or "").strip()
        if bid:
            page_clauses.append("(created_at < ? OR (created_at = ? AND id < ?))")
            page_params.extend([float(before_ts), float(before_ts), bid])
        else:
            page_clauses.append("created_at < ?")
            page_params.append(float(before_ts))

    where_filter = ("WHERE " + " AND ".join(filter_clauses)) if filter_clauses else ""
    where_page = ("WHERE " + " AND ".join(page_clauses)) if page_clauses else ""

    conn = sqlite3.connect(db_path, timeout=3)
    try:
        _ensure_schema(conn)
        conn.row_factory = sqlite3.Row
        total_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM v1_tasks {where_filter}",
            tuple(filter_params),
        ).fetchone()
        total = int(total_row["cnt"]) if total_row is not None else 0

        sql = (
            "SELECT id, kind, status, model, requested_model, service, prompt, "
            "created_at, updated_at, error, failover, "
            "CASE WHEN request_json IS NOT NULL AND request_json != '' THEN 1 ELSE 0 END AS has_request_snapshot "
            f"FROM v1_tasks {where_page} "
            "ORDER BY created_at DESC, id DESC LIMIT ?"
        )
        exec_params = list(page_params) + [safe_limit + 1]
        if not use_cursor and safe_offset > 0:
            sql += " OFFSET ?"
            exec_params.append(safe_offset)

        rows = conn.execute(sql, tuple(exec_params)).fetchall()
        has_more = len(rows) > safe_limit
        sliced = rows[:safe_limit]
        items: list[dict[str, Any]] = []
        for r in sliced:
            items.append(
                {
                    "id": r["id"],
                    "kind": r["kind"],
                    "status": r["status"],
                    "model": r["model"],
                    "requested_model": r["requested_model"] or "",
                    "service": r["service"],
                    "prompt": r["prompt"] or "",
                    "created_at": float(r["created_at"] or 0),
                    "updated_at": float(r["updated_at"] or 0),
                    "error": r["error"] or "",
                    "failover": bool(r["failover"]),
                    "has_request_snapshot": bool(r["has_request_snapshot"]),
                }
            )
        next_cursor = None
        if has_more and items:
            last = items[-1]
            next_cursor = {"before_ts": last["created_at"], "before_id": last["id"]}
        return {
            "items": items,
            "total": total,
            "has_more": has_more,
            "next_cursor": next_cursor,
        }
    finally:
        conn.close()


def find_request(db_path, key_hash):
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute("""SELECT t.*, k.fingerprint FROM request_keys k
                              JOIN v1_tasks t ON t.id=k.task_id WHERE k.key_hash=?""",
                           (key_hash,)).fetchone()
        return (row["fingerprint"], _row_to_task_dict(row)) if row else None
    finally:
        conn.close()
