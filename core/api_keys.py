# -*- coding: utf-8 -*-
"""多客户端 API Key 轻管理模块。

安全原则：
- 数据库仅保存 Key 的 SHA-256 哈希与脱敏前缀，不明文落盘；
- 明文 Key 仅在创建当次返回一次；
- 使用 secrets.compare_digest 比对哈希，SQLite 连接显式 close()。
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
import uuid
from typing import Any


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS api_keys (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            client_id TEXT DEFAULT '',
            key_prefix TEXT NOT NULL,
            key_hash TEXT NOT NULL UNIQUE,
            revoked INTEGER DEFAULT 0,
            created_at REAL NOT NULL,
            last_used_at REAL DEFAULT 0
        )
        """
    )


def create_key(db_path: str, *, name: str, client_id: str = "") -> dict[str, Any]:
    """创建新的客户端子 API Key，明文仅在此次返回值中出现。"""
    clean_name = str(name or "").strip()[:80]
    clean_client = str(client_id or "").strip()[:128]
    if not clean_name:
        raise ValueError("API Key 名称不能为空")
    raw_key = f"pgk-{secrets.token_urlsafe(24)}"
    key_id = uuid.uuid4().hex[:16]
    prefix = raw_key[:10] + "..."
    key_hash = _hash_key(raw_key)
    now = time.time()

    conn = sqlite3.connect(db_path, timeout=3)
    try:
        _ensure_schema(conn)
        conn.execute(
            """
            INSERT INTO api_keys (id, name, client_id, key_prefix, key_hash, revoked, created_at, last_used_at)
            VALUES (?, ?, ?, ?, ?, 0, ?, 0)
            """,
            (key_id, clean_name, clean_client, prefix, key_hash, now),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "id": key_id,
        "name": clean_name,
        "client_id": clean_client,
        "key_prefix": prefix,
        "api_key": raw_key,
        "revoked": False,
        "created_at": now,
    }


def list_keys(db_path: str) -> list[dict[str, Any]]:
    """列出已创建的所有子 API Key（仅脱敏元数据，不含明文与哈希）。"""
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='api_keys'"
        ).fetchone()
        if not exists:
            return []
        rows = conn.execute(
            "SELECT id, name, client_id, key_prefix, revoked, created_at, last_used_at FROM api_keys ORDER BY created_at DESC"
        ).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "client_id": r["client_id"] or "",
                "key_prefix": r["key_prefix"],
                "revoked": bool(r["revoked"]),
                "created_at": float(r["created_at"] or 0),
                "last_used_at": float(r["last_used_at"] or 0),
            }
            for r in rows
        ]
    finally:
        conn.close()


def revoke_key(db_path: str, key_id: str) -> bool:
    """吊销指定 ID 的子 API Key，返回是否命中有效记录。"""
    kid = str(key_id or "").strip()
    if not kid:
        return False
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        _ensure_schema(conn)
        cur = conn.execute("UPDATE api_keys SET revoked=1 WHERE id=? AND revoked=0", (kid,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def verify_key(db_path: str, token: str) -> dict[str, Any] | None:
    """校验子 API Key；命中有效未吊销记录时更新 last_used_at 并返回元数据。"""
    raw = str(token or "").strip()
    if not raw.startswith("pgk-"):
        return None
    target_hash = _hash_key(raw)
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='api_keys'"
        ).fetchone()
        if not exists:
            return None
        row = conn.execute(
            "SELECT id, name, client_id, key_hash, revoked FROM api_keys WHERE key_hash=?",
            (target_hash,),
        ).fetchone()
        if not row or bool(row["revoked"]):
            return None
        if not secrets.compare_digest(str(row["key_hash"]), target_hash):
            return None
        conn.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (time.time(), row["id"]))
        conn.commit()
        return {"id": row["id"], "name": row["name"], "client_id": row["client_id"] or ""}
    except sqlite3.Error:
        return None
    finally:
        conn.close()
