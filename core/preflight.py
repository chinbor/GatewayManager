# -*- coding: utf-8 -*-
"""首次启动与运行环境自检（纯标准库，零外部依赖）。

用于在全新 Windows 电脑上快速诊断：
1. 内置便携 Python 运行时（runtime/python/python.exe）或本地 .venv 是否就绪；
2. 内置 2API 网关的可执行文件/源码入口与启动脚本是否完整；
3. 本机 Chrome / Edge 浏览器是否安装（Google 账号一键续登依赖）；
4. 本地代理（如 127.0.0.1:7897）是否可达；
5. 关键本地端口当前占用/在线情况；
6. 配置文件与账号池初始化状态。
"""
from __future__ import annotations

import os
import shutil
import socket
import time
import urllib.parse
from typing import Any

from core.config import gateway_path

_GATEWAY_ENTRYPOINTS: dict[str, tuple[str, ...]] = {
    "aistudio2api": ("aistudio2api.exe",),
    "gemini2api": ("gemini-web2api.exe",),
    "flowmusic2api": ("flowmusic2api.exe",),
    "flow2api": ("main.py",),
    "vids2api": ("main.py",),
    "muse2api": ("app.py",),
    "grok2api": ("grok2api.exe", "frontend/dist/index.html"),
}

_GATEWAY_FOLDER_NAMES: dict[str, str] = {
    "aistudio2api": "AIStudio2API",
    "gemini2api": "Gemini2API",
    "flowmusic2api": "FlowMusic2API",
    "flow2api": "Flow2API",
    "vids2api": "Vids2API",
    "muse2api": "muse2api",
    "grok2api": "Grok2API",
}

COMMON_LOCAL_PROXIES: tuple[tuple[str, int, str], ...] = (
    ("127.0.0.1", 7897, "Clash Verge / Mihomo"),
    ("127.0.0.1", 7890, "Clash"),
    ("127.0.0.1", 10808, "v2rayN (10808)"),
    ("127.0.0.1", 10809, "v2rayN HTTP (10809)"),
)


def detect_local_proxies(timeout: float = 0.25) -> list[dict[str, Any]]:
    """探测常见本机代理端口（7897 / 7890 / 10808 / 10809）。"""
    found: list[dict[str, Any]] = []
    for host, port, label in COMMON_LOCAL_PROXIES:
        if _tcp_reachable(host, port, timeout=timeout):
            found.append({
                "url": f"http://{host}:{port}",
                "host": host,
                "port": port,
                "label": label,
            })
    return found


def resolve_python_runtime(app_dir: str, gateway_folder: str = "") -> dict[str, str]:
    """按优先级解析可用 Python 运行时：网关独立 .venv > 内置便携 runtime/python > 根目录 .venv > 系统 PATH。"""
    candidates: list[tuple[str, str]] = []
    if gateway_folder:
        candidates.append(("gateway_venv", os.path.join(gateway_folder, ".venv", "Scripts", "python.exe")))
    candidates.extend([
        ("bundled_embed", os.path.join(app_dir, "runtime", "python", "python.exe")),
        ("workspace_venv", os.path.join(app_dir, ".venv", "Scripts", "python.exe")),
    ])
    for mode, path in candidates:
        if os.path.isfile(path):
            return {"mode": mode, "path": path}
    sys_py = shutil.which("python") or shutil.which("python3") or ""
    if sys_py:
        return {"mode": "system_python", "path": sys_py}
    return {"mode": "missing", "path": ""}


def _find_browser_path() -> tuple[str, str]:
    """检测 Windows 常见 Chrome / Edge 安装路径。"""
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    candidates = [
        ("Google Chrome", os.path.join(prog_files, "Google", "Chrome", "Application", "chrome.exe")),
        ("Google Chrome", os.path.join(prog_x86, "Google", "Chrome", "Application", "chrome.exe")),
        ("Google Chrome", os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe")),
        ("Microsoft Edge", os.path.join(prog_x86, "Microsoft", "Edge", "Application", "msedge.exe")),
        ("Microsoft Edge", os.path.join(prog_files, "Microsoft", "Edge", "Application", "msedge.exe")),
    ]
    for name, path in candidates:
        if path and os.path.isfile(path):
            return name, path
    for cmd, name in (("chrome", "Google Chrome"), ("msedge", "Microsoft Edge")):
        found = shutil.which(cmd)
        if found:
            return name, found
    return "", ""


def _tcp_reachable(host: str, port: int, timeout: float = 0.6) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def run_preflight_checks(
    app_dir: str,
    services: list[dict[str, Any]],
    proxy_url: str = "",
    runtime_cache: dict[str, dict[str, Any]] | None = None,
    account_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行全量环境自检并返回结构化结果（供 /api/preflight 与首启引导使用）。"""
    checks: list[dict[str, Any]] = []
    runtime_cache = runtime_cache or {}
    account_cache = account_cache or {}

    # 1. Python 运行时检查（Flow2API / Muse2API 依赖）
    flow_dir = gateway_path(app_dir, "Flow2API")
    muse_dir = gateway_path(app_dir, "muse2api")
    flow_py = resolve_python_runtime(app_dir, flow_dir)
    muse_py = resolve_python_runtime(app_dir, muse_dir)
    if flow_py["mode"] == "missing" or muse_py["mode"] == "missing":
        checks.append({
            "id": "runtime_python",
            "name": "Python 运行时（Flow2API / Muse2API）",
            "status": "error",
            "detail": "未检测到内置便携 Python（runtime/python/python.exe）或本地 .venv，Python 网关将无法启动。",
            "hint": "请下载完整的 Windows All-in-One 发布包，或在本地创建 .venv 并安装 requirements.txt。",
        })
    elif flow_py["mode"] == "bundled_embed" or muse_py["mode"] == "bundled_embed":
        checks.append({
            "id": "runtime_python",
            "name": "Python 运行时（Flow2API / Muse2API）",
            "status": "pass",
            "detail": f"已就绪（内置便携运行时：{flow_py['path']}）",
            "hint": "",
        })
    else:
        checks.append({
            "id": "runtime_python",
            "name": "Python 运行时（Flow2API / Muse2API）",
            "status": "pass",
            "detail": f"已就绪（{flow_py['mode']} / {muse_py['mode']}）",
            "hint": "",
        })

    # 2. 内置网关完整性检查
    missing_gws: list[str] = []
    for svc in services:
        sid = str(svc.get("id") or "")
        folder_name = _GATEWAY_FOLDER_NAMES.get(sid, svc.get("name") or sid)
        gw_dir = gateway_path(app_dir, folder_name)
        entries = _GATEWAY_ENTRYPOINTS.get(sid, ())
        has_entry = any(os.path.isfile(os.path.join(gw_dir, e)) for e in entries) if entries else os.path.isdir(gw_dir)
        has_start = os.path.isfile(os.path.join(gw_dir, "启动网关.ps1"))
        if not (has_entry and has_start):
            missing_gws.append(str(svc.get("name") or sid))
    if missing_gws:
        checks.append({
            "id": "gateways_ready",
            "name": "内置 2API 网关文件",
            "status": "error",
            "detail": f"以下网关缺少可执行文件或启动脚本：{', '.join(missing_gws)}",
            "hint": "请确认解压完整，且未被杀毒软件误删 gateways/ 下的 .exe 文件。",
        })
    else:
        checks.append({
            "id": "gateways_ready",
            "name": "内置 2API 网关文件",
            "status": "pass",
            "detail": f"全部 {len(services)} 个内置网关文件与启动脚本完整。",
            "hint": "",
        })

    # 3. Chrome / Edge 浏览器检查
    browser_name, browser_path = _find_browser_path()
    if browser_path:
        checks.append({
            "id": "browser",
            "name": "Chrome / Edge 浏览器（自动续登）",
            "status": "pass",
            "detail": f"已检测到 {browser_name}",
            "hint": "",
        })
    else:
        checks.append({
            "id": "browser",
            "name": "Chrome / Edge 浏览器（自动续登）",
            "status": "warn",
            "detail": "未在常见路径检测到 Google Chrome 或 Microsoft Edge。",
            "hint": "安装 Chrome 后即可使用一键登录并自动同步 4 个 Google 网关凭据。",
        })

    # 4. 本地代理连通性检查
    if proxy_url:
        parsed = urllib.parse.urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
        p_host = parsed.hostname or "127.0.0.1"
        p_port = parsed.port or 7897
        if _tcp_reachable(p_host, p_port):
            checks.append({
                "id": "proxy",
                "name": "本地代理连通性",
                "status": "pass",
                "detail": f"本地代理可达（{p_host}:{p_port}）",
                "hint": "",
            })
        else:
            detected = detect_local_proxies()
            if detected:
                cand_str = "、".join(f"{d['url']} ({d['label']})" for d in detected[:3])
                hint = f"检测到可用本机代理：{cand_str}。请点击顶部「⚙ 设置」一键切换。"
            else:
                hint = "如本机需要代理访问 Google 服务，请先启动代理客户端，或在顶部「⚙ 设置」中修改/留空代理地址。"
            checks.append({
                "id": "proxy",
                "name": "本地代理连通性",
                "status": "warn",
                "detail": f"未检测到监听中的本地代理（{p_host}:{p_port}）。",
                "hint": hint,
                "detected_proxies": detected,
            })
    else:
        checks.append({
            "id": "proxy",
            "name": "本地代理连通性",
            "status": "pass",
            "detail": "未配置强制代理（直连模式）",
            "hint": "",
        })

    # 5. 网关端口与运行状态
    online_cnt = 0
    for svc in services:
        sid = str(svc.get("id") or "")
        rt = runtime_cache.get(sid) or {}
        if rt.get("running"):
            online_cnt += 1
        elif svc.get("port") and _tcp_reachable("127.0.0.1", int(svc["port"]), timeout=0.25):
            online_cnt += 1
    checks.append({
        "id": "ports",
        "name": "网关运行状态",
        "status": "pass" if online_cnt > 0 else "warn",
        "detail": f"当前 {online_cnt} / {len(services)} 个网关在线。",
        "hint": "" if online_cnt > 0 else "点击顶部“全部启动”或单行“启动”按钮即可拉起所需网关。",
    })

    # 6. 账号与初始化配置状态
    total_accounts = sum(int((v or {}).get("total") or 0) for v in account_cache.values() if isinstance(v, dict))
    from core.layout import location
    settings_exists = os.path.isfile(location(app_dir, "settings.json"))
    if total_accounts > 0:
        checks.append({
            "id": "setup_state",
            "name": "账号池与配置初始化",
            "status": "pass",
            "detail": f"配置已就绪，当前账号池共 {total_accounts} 个账号。",
            "hint": "",
        })
    else:
        checks.append({
            "id": "setup_state",
            "name": "账号池与配置初始化",
            "status": "warn",
            "detail": "尚未检测到已登录的网关账号（首次使用请先登录）。" if settings_exists else "首次运行，已自动生成默认配置。",
            "hint": "在下方“账号池”点击“一键登录 Google”即可同步全部 Google 网关账号。",
        })

    summary = {
        "pass": sum(1 for c in checks if c["status"] == "pass"),
        "warn": sum(1 for c in checks if c["status"] == "warn"),
        "error": sum(1 for c in checks if c["status"] == "error"),
    }
    return {
        "ok": summary["error"] == 0,
        "summary": summary,
        "checks": checks,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
