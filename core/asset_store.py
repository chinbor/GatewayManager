# -*- coding: utf-8 -*-
"""生成资产本地存储与 SQLite 轻索引。

用于将较大的生成结果（如超过 256KB 的 data: 内联图片/视频/音频）落盘至
data/assets/，并在数据库保存轻索引，避免历史记录膨胀或丢失。
"""
from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

_EXT_BY_MIME: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
}

_DATA_URL_RE = re.compile(r"^data:([a-zA-Z0-9.+/-]+);base64,(.+)$", re.DOTALL)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS generated_assets (
            id TEXT PRIMARY KEY,
            task_id TEXT DEFAULT '',
            kind TEXT NOT NULL,
            service TEXT DEFAULT '',
            model TEXT DEFAULT '',
            mime_type TEXT NOT NULL,
            file_name TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            sha256_prefix TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assets_created ON generated_assets (created_at DESC)"
    )


def save_data_url_asset(
    assets_dir: str | Path,
    db_path: str | Path,
    data_url: str,
    *,
    kind: str,
    task_id: str = "",
    service: str = "",
    model: str = "",
) -> dict[str, Any]:
    """将 base64 data URL 解码写入 assets_dir 并登记 SQLite 索引。"""
    m = _DATA_URL_RE.match(str(data_url or "").strip())
    if not m:
        raise ValueError("仅支持 base64 data URL")
    mime_type = m.group(1).lower()
    raw = base64.b64decode(m.group(2), validate=False)
    ext = _EXT_BY_MIME.get(mime_type) or mimetypes.guess_extension(mime_type) or ".bin"
    asset_id = uuid.uuid4().hex
    file_name = f"{asset_id}{ext}"

    root = Path(assets_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = (root / file_name).resolve()
    if not target.is_relative_to(root):
        raise ValueError("资产路径非法")

    tmp = target.with_suffix(ext + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, target)

    sha_prefix = hashlib.sha256(raw).hexdigest()[:16]
    created_at = time.time()
    size = len(raw)

    conn = sqlite3.connect(str(db_path), timeout=3)
    try:
        _ensure_schema(conn)
        conn.execute(
            """
            INSERT INTO generated_assets
            (id, task_id, kind, service, model, mime_type, file_name, file_size, sha256_prefix, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (asset_id, task_id, kind, service, model, mime_type, file_name, size, sha_prefix, created_at),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "id": asset_id,
        "task_id": task_id,
        "kind": kind,
        "service": service,
        "model": model,
        "mime_type": mime_type,
        "file_name": file_name,
        "file_size": size,
        "sha256_prefix": sha_prefix,
        "created_at": created_at,
    }


def list_assets(db_path: str | Path, *, limit: int = 50, kind: str = "") -> list[dict[str, Any]]:
    """分页列出最近登记的生成资产元信息。"""
    lim = max(1, min(200, int(limit or 50)))
    k = str(kind or "").strip().lower()
    conn = sqlite3.connect(str(db_path), timeout=3)
    try:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='generated_assets'"
        ).fetchone()
        if not exists:
            return []
        if k:
            rows = conn.execute(
                "SELECT * FROM generated_assets WHERE kind=? ORDER BY created_at DESC LIMIT ?",
                (k, lim),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM generated_assets ORDER BY created_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def resolve_asset_path(assets_dir: str | Path, db_path: str | Path, asset_id: str) -> tuple[Path, str] | None:
    """按 ID 安全解析本地资产文件路径与 MIME，防止路径穿越。"""
    aid = str(asset_id or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", aid):
        return None
    conn = sqlite3.connect(str(db_path), timeout=3)
    try:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='generated_assets'"
        ).fetchone()
        if not exists:
            return None
        row = conn.execute(
            "SELECT file_name, mime_type FROM generated_assets WHERE id=?",
            (aid,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    root = Path(assets_dir).resolve()
    target = (root / str(row["file_name"])).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target, str(row["mime_type"])
