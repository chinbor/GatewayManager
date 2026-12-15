# -*- coding: utf-8 -*-
"""日志管理模块：服务日志读取/裁剪 + 管家自身事件环形日志。"""
from __future__ import annotations

import collections
import glob
import os
import threading
import time
from typing import Any

_LOG_LOCK = threading.Lock()
_MANAGER_EVENTS: collections.deque[str] = collections.deque(maxlen=300)


def append_event(message: str, level: str = "INFO") -> None:
    """记录一条管家运行事件（用于前端「管家日志」控制台查看）。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    lvl = str(level or "INFO").upper()
    line = f"[{ts}] [{lvl}] {message}"
    with _LOG_LOCK:
        _MANAGER_EVENTS.append(line)


def read_manager_logs(max_lines: int = 200) -> dict[str, Any]:
    with _LOG_LOCK:
        lines = list(_MANAGER_EVENTS)[-max_lines:]
    if not lines:
        return {"ok": True, "text": "=== GatewayManager 事件日志 ===\n暂无事件记录。"}
    return {"ok": True, "text": "=== GatewayManager 事件日志 ===\n" + "\n".join(lines)}


def all_service_log_paths(services: list[dict[str, Any]], workspace_dir: str) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for svc in services:
        for rel in svc.get("log_files", []):
            p = os.path.join(workspace_dir, rel)
            if os.path.isfile(p) and p not in seen:
                seen.add(p)
                paths.append(p)
        if svc.get("log_glob"):
            for p in glob.glob(os.path.join(workspace_dir, svc["log_glob"])):
                if os.path.isfile(p) and p not in seen:
                    seen.add(p)
                    paths.append(p)
    return paths


def rotate_logs(
    services: list[dict[str, Any]],
    workspace_dir: str,
    max_mb: float = 20.0,
    force_trim: bool = False,
) -> tuple[int, float, float]:
    """扫描所有网关日志文件并截断超限日志，返回 (裁剪文件数, 释放MB, 当前总MB)。"""
    limit_mb = 0.5 if force_trim else float(max_mb or 20.0)
    keep_lines = 2000 if force_trim else 5000
    trimmed_files = 0
    saved_bytes = 0
    total_bytes = 0

    for fpath in all_service_log_paths(services, workspace_dir):
        try:
            sz = os.path.getsize(fpath)
            if sz > limit_mb * 1024 * 1024:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-keep_lines:]
                with open(fpath, "w", encoding="utf-8", errors="replace") as f:
                    f.writelines(lines)
                new_sz = os.path.getsize(fpath)
                saved_bytes += max(0, sz - new_sz)
                trimmed_files += 1
                total_bytes += new_sz
            else:
                total_bytes += sz
        except Exception:
            pass

    total_mb = round(total_bytes / (1024 * 1024), 2)
    saved_mb = round(saved_bytes / (1024 * 1024), 2)
    return trimmed_files, saved_mb, total_mb


def read_service_logs(
    service_id: str,
    services: list[dict[str, Any]],
    workspace_dir: str,
    max_lines: int = 120,
) -> dict[str, Any]:
    if service_id == "manager":
        return read_manager_logs(max_lines=max_lines)

    svc = next((s for s in services if s["id"] == service_id), None)
    if not svc:
        return {"ok": False, "text": "未知服务"}

    files: list[str] = []
    for rel in svc.get("log_files", []):
        p = os.path.join(workspace_dir, rel)
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            files.append(p)
    if svc.get("log_glob"):
        matched = sorted(
            glob.glob(os.path.join(workspace_dir, svc["log_glob"])),
            key=os.path.getmtime,
            reverse=True,
        )
        for p in matched[:2]:
            if os.path.isfile(p) and os.path.getsize(p) > 0:
                files.append(p)

    if not files:
        return {"ok": True, "text": "暂无非空日志。"}

    chunks: list[str] = []
    for fpath in files[:2]:
        rel = os.path.relpath(fpath, workspace_dir)
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-max_lines:]
            chunks.append(f"=== {rel} ===\n" + "".join(lines))
        except Exception as e:
            chunks.append(f"=== {rel} 读取错误: {e} ===")
    return {"ok": True, "text": "\n\n".join(chunks)}
