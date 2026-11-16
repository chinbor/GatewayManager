# -*- coding: utf-8 -*-
"""
2Api 网关与服务管家 (GatewayManager)
专注管理本地 5 个 2API 网关服务：
- AIStudio2API (:2048)
- Gemini2API (:8007)
- FlowMusic2API (:8008)
- Flow2API (:8009)
- Muse2API (:18610)
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from core import account_probe, health_check_runner, model_catalog, model_tester, updater
from core.config import load_services

MANAGER_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_DIR = os.path.dirname(MANAGER_DIR)
UI_DIR = os.path.join(MANAGER_DIR, "ui")
LOGO_ICO_PATH = os.path.join(MANAGER_DIR, "logo.ico")
LOGO_PNG_PATH = os.path.join(MANAGER_DIR, "logo.png")
STARTUP_DIR = os.path.join(
    os.environ.get("APPDATA", ""),
    r"Microsoft\Windows\Start Menu\Programs\Startup",
)
POWERSHELL_EXE = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"),
    r"System32\WindowsPowerShell\v1.0\powershell.exe",
)
PROXY_URL = "http://127.0.0.1:7897"
APP_TITLE = "2Api 网关与服务管家"
SERVER_PORT = 18999
MANAGER_SHORTCUT_NAME = "GatewayManager.lnk"

SERVICES: list[dict[str, Any]] = load_services()
_SWEEP_RUNNER = health_check_runner.HealthSweepRunner(interval_sec=6.0)

_STATE_LOCK = threading.Lock()
_STATE_SEQ = 1
_RUNTIME_CACHE: dict[str, dict[str, Any]] = {}
_ACCOUNT_CACHE: dict[str, dict[str, Any]] = {}
_VERSION_CACHE: dict[str, dict[str, Any]] = {}
_PENDING_ACTION: dict[str, str] = {}

_USER_STOPPED: set[str] = set()
_DOWN_TICKS: dict[str, int] = {}
_WATCHDOG_RESTARTS: dict[str, int] = {}
_LAST_WATCHDOG_EVENT: str = ""
_LAST_ALERT_STATE: dict[str, str] = {}
_TOTAL_LOG_MB: float = 0.0

SETTINGS_PATH = os.path.join(MANAGER_DIR, "settings.json")
_SETTINGS: dict[str, Any] = {
    "watchdog_enabled": True,
    "notify_enabled": True,
    "log_max_mb": 20.0,
}

_WEBVIEW_WINDOW: Any = None
_TRAY_ICON: Any = None
_FORCE_EXIT = False


def _load_settings() -> None:
    if os.path.isfile(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _SETTINGS.update(data)
        except Exception:
            pass


def _save_settings() -> None:
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(_SETTINGS, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


_load_settings()


def _notify_tray(title: str, message: str) -> None:
    if not _SETTINGS.get("notify_enabled", True):
        return
    if _TRAY_ICON is not None:
        try:
            _TRAY_ICON.notify(message[:200], title[:60])
        except Exception:
            pass


def _bump_seq() -> int:
    global _STATE_SEQ
    with _STATE_LOCK:
        _STATE_SEQ += 1
        return _STATE_SEQ


# ======================== 配置读取 ========================

def _read_kv_env(folder_rel: str) -> dict[str, str]:
    env_map: dict[str, str] = {}
    env_path = os.path.join(WORKSPACE_DIR, folder_rel, ".env")
    if os.path.isfile(env_path):
        try:
            with open(env_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    env_map[k.strip()] = v.strip().strip("'\"")
        except Exception:
            pass
    return env_map


def _read_toml_simple(path: str) -> dict[str, str]:
    res: dict[str, str] = {}
    if not os.path.isfile(path):
        return res
    section = ""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith("[") and s.endswith("]"):
                    section = s[1:-1].strip()
                    continue
                if "=" in s:
                    k, v = s.split("=", 1)
                    k = k.strip()
                    v = v.split("#", 1)[0].strip().strip("'\"")
                    res[k] = v
                    if section:
                        res[f"{section}.{k}"] = v
    except Exception:
        pass
    return res


def _get_service_api_key(svc_id: str) -> str:
    if svc_id == "flow2api":
        t = _read_toml_simple(os.path.join(WORKSPACE_DIR, r"Flow2API\config\setting.toml"))
        return t.get("global.api_key") or t.get("api_key", "")
    if svc_id == "flowmusic2api":
        db_p = os.path.join(WORKSPACE_DIR, r"FlowMusic2API\data\flowmusic2api.db")
        if os.path.exists(db_p):
            try:
                conn = sqlite3.connect(db_p)
                row = conn.execute("SELECT api_key FROM admin_config LIMIT 1").fetchone()
                conn.close()
                if row and row[0]:
                    return str(row[0]).strip()
            except Exception:
                pass
        t = _read_toml_simple(os.path.join(WORKSPACE_DIR, r"FlowMusic2API\config.toml"))
        return t.get("auth.api_key") or t.get("api_key", "flowmusic2api")
    if svc_id == "muse2api":
        return _read_kv_env("muse2api").get("MUSE2API_KEY", "")
    if svc_id in ("aistudio2api", "gemini2api"):
        folder = "AIStudio2API" if svc_id == "aistudio2api" else "Gemini2API"
        kv = _read_kv_env(folder)
        for k in ("API_KEY", "AISTUDIO_API_KEY", "GEMINI_API_KEY", "AUTH_API_KEY", "KEY"):
            if kv.get(k):
                return kv[k]
        for k, v in kv.items():
            if "KEY" in k.upper() and v:
                return v
    return ""


# ======================== 开机自启 ========================

def _is_autostart_enabled(shortcut_name: str) -> bool:
    return os.path.isfile(os.path.join(STARTUP_DIR, shortcut_name))


def _set_autostart_lnk(
    shortcut_name: str,
    target_path: str,
    arguments: str,
    working_dir: str,
    enable: bool,
    icon_location: str = "",
) -> tuple[bool, str]:
    lnk_path = os.path.join(STARTUP_DIR, shortcut_name)
    if not enable:
        try:
            if os.path.isfile(lnk_path):
                os.remove(lnk_path)
            _bump_seq()
            return True, f"已关闭开机自启 ({shortcut_name})"
        except Exception as e:
            return False, f"移除自启失败: {e}"

    os.makedirs(STARTUP_DIR, exist_ok=True)
    icon_line = f"$s.IconLocation = '{icon_location.replace("'", "''")}'" if icon_location else ""
    ps_code = f"""
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut('{lnk_path.replace("'", "''")}')
$s.TargetPath = '{target_path.replace("'", "''")}'
$s.Arguments = '{arguments.replace("'", "''")}'
$s.WorkingDirectory = '{working_dir.replace("'", "''")}'
$s.WindowStyle = 7
{icon_line}
$s.Save()
"""
    try:
        subprocess.run(
            [POWERSHELL_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_code],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        _bump_seq()
        return True, f"已开启开机自启 ({shortcut_name})"
    except Exception as e:
        return False, f"创建自启失败: {e}"


def set_service_autostart(service_id: str, enable: bool) -> tuple[bool, str]:
    if service_id == "gateway_manager":
        vbs_path = os.path.join(MANAGER_DIR, "启动管理器.vbs")
        wscript = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\wscript.exe")
        return _set_autostart_lnk(
            MANAGER_SHORTCUT_NAME,
            wscript,
            f'"{vbs_path}"',
            MANAGER_DIR,
            enable,
            icon_location=LOGO_ICO_PATH if os.path.isfile(LOGO_ICO_PATH) else "",
        )

    svc = next((s for s in SERVICES if s["id"] == service_id), None)
    if not svc:
        return False, f"未知服务: {service_id}"

    target_abs = os.path.join(WORKSPACE_DIR, svc["start_target"])
    work_dir = os.path.join(WORKSPACE_DIR, svc["folder"])
    return _set_autostart_lnk(
        svc["shortcut_name"],
        POWERSHELL_EXE,
        f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{target_abs}"',
        work_dir,
        enable,
    )


def set_all_autostart(enable: bool) -> tuple[bool, str]:
    os.makedirs(STARTUP_DIR, exist_ok=True)
    if not enable:
        for svc in SERVICES:
            p = os.path.join(STARTUP_DIR, svc["shortcut_name"])
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        _bump_seq()
        return True, "已关闭全部 5 个网关的开机自启"

    lines = ["$ws = New-Object -ComObject WScript.Shell"]
    for svc in SERVICES:
        lnk_path = os.path.join(STARTUP_DIR, svc["shortcut_name"]).replace("'", "''")
        target_abs = os.path.join(WORKSPACE_DIR, svc["start_target"]).replace("'", "''")
        work_dir = os.path.join(WORKSPACE_DIR, svc["folder"]).replace("'", "''")
        pwsh = POWERSHELL_EXE.replace("'", "''")
        args = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{target_abs}"'
        lines.append(
            f"$s = $ws.CreateShortcut('{lnk_path}'); "
            f"$s.TargetPath = '{pwsh}'; "
            f"$s.Arguments = '{args}'; "
            f"$s.WorkingDirectory = '{work_dir}'; "
            f"$s.WindowStyle = 7; $s.Save()"
        )
    try:
        subprocess.run(
            [POWERSHELL_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "\n".join(lines)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        _bump_seq()
        return True, "已开启全部 5 个网关的开机自启"
    except Exception as e:
        return False, f"批量设置自启失败: {e}"


# ======================== 后台监控线程 ========================

def _refresh_runtime_once() -> None:
    port_map: dict[int, int] = {}
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "tcp"],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[3].upper() == "LISTENING":
                addr = parts[1]
                if ":" in addr:
                    try:
                        port = int(addr.rsplit(":", 1)[1])
                        pid = int(parts[4])
                        if pid > 0:
                            port_map[port] = pid
                    except ValueError:
                        pass
    except Exception:
        pass

    procs: dict[int, float] = {}
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for line in out.splitlines():
            cols = [c.strip('"') for c in line.strip().split('","')]
            if len(cols) >= 5:
                try:
                    pid = int(cols[1])
                    digits = "".join(ch for ch in cols[4] if ch.isdigit())
                    procs[pid] = round(int(digits) / 1024.0, 1) if digits else 0.0
                except ValueError:
                    pass
    except Exception:
        pass

    changed = False
    for svc in SERVICES:
        sid = svc["id"]
        pid = port_map.get(svc["port"])
        running = bool(pid)
        mem_mb = procs.get(pid, 0.0) if pid else 0.0
        new_item = {"running": running, "pid": pid, "mem_mb": mem_mb}
        if _RUNTIME_CACHE.get(sid) != new_item:
            _RUNTIME_CACHE[sid] = new_item
            changed = True
        pend = _PENDING_ACTION.get(sid)
        if (pend in ("启动中...", "自愈拉起...", "重启中...") and running) or (pend == "停止中..." and not running):
            _PENDING_ACTION.pop(sid, None)
            changed = True

    if changed:
        _bump_seq()


def _refresh_accounts_once() -> None:
    account_probe.refresh_accounts_once(
        SERVICES,
        WORKSPACE_DIR,
        _RUNTIME_CACHE,
        _ACCOUNT_CACHE,
        _LAST_ALERT_STATE,
        _get_service_api_key,
        _notify_tray,
    )


def _refresh_local_versions_once() -> None:
    for svc in SERVICES:
        sid = svc["id"]
        vs = svc.get("version_source") or {}
        vtype = vs.get("type")
        cur = _VERSION_CACHE.get(sid) or {}
        local_ver = cur.get("local_version", "-")
        local_commit = cur.get("local_commit")
        try:
            if vtype == "git":
                repo_dir = os.path.join(WORKSPACE_DIR, vs["dir_rel"])
                commit = subprocess.check_output(
                    ["git", "-C", repo_dir, "rev-parse", "--short", "HEAD"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                ).strip()
                local_commit = commit
                local_ver = f"git@{commit}"
                vjson = vs.get("version_json_rel")
                if vjson and os.path.isfile(os.path.join(WORKSPACE_DIR, vjson)):
                    with open(os.path.join(WORKSPACE_DIR, vjson), encoding="utf-8") as f:
                        vd = json.load(f)
                        if vd.get("version"):
                            local_ver = f"v{vd['version']} ({commit})"
                elif vs.get("build_kind"):
                    local_ver = f"源码@{commit}"
            elif vtype == "github_release":
                log_rel = vs.get("log_rel")
                ver = None
                if log_rel and os.path.isfile(os.path.join(WORKSPACE_DIR, log_rel)):
                    with open(os.path.join(WORKSPACE_DIR, log_rel), "r", encoding="utf-8", errors="ignore") as f:
                        ms = re.findall(r"版本=(v?\d+\.\d+\.\d+)", f.read())
                        if ms:
                            ver = ms[-1]
                if not ver:
                    readme_rel = vs.get("readme_rel")
                    if readme_rel and os.path.isfile(os.path.join(WORKSPACE_DIR, readme_rel)):
                        with open(os.path.join(WORKSPACE_DIR, readme_rel), "r", encoding="utf-8", errors="ignore") as f:
                            m = re.search(r"当前版本：(v?\d+\.\d+\.\d+)", f.read())
                            if m:
                                ver = m.group(1)
                local_ver = ver or "本地版"
        except Exception:
            pass

        _VERSION_CACHE[sid] = {
            **cur,
            "type": vtype,
            "repo": vs.get("repo"),
            "can_git_pull": vtype == "git",
            "local_version": local_ver,
            "local_commit": local_commit,
        }


def _suppress_wails_tray_icons() -> None:
    """移除 AIStudio2API / Gemini2API (Wails 打包版) 在系统托盘注册的多余图标，仅保留后台服务运行。"""
    try:
        from ctypes import wintypes

        class _NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
            ]

        target_pids = {
            int(_RUNTIME_CACHE.get(sid, {}).get("pid") or 0)
            for sid in ("aistudio2api", "gemini2api")
        } - {0}
        if not target_pids:
            return

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        HWND_MESSAGE = wintypes.HWND(-3)
        NIM_DELETE = 0x00000002
        SW_HIDE = 0

        # 1. 删除 Wails 在 HWND_MESSAGE 下注册的系统托盘图标
        child = 0
        while True:
            child = user32.FindWindowExW(HWND_MESSAGE, child, None, None)
            if not child:
                break
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(child, ctypes.byref(pid))
            if pid.value in target_pids:
                buf_cls = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(child, buf_cls, 128)
                if buf_cls.value == "WailsWebviewWindow":
                    for uid in (1, 0, 2):
                        nid = _NOTIFYICONDATAW()
                        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
                        nid.hWnd = child
                        nid.uID = uid
                        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

        # 2. 彻底隐藏 Wails 及其 msedgewebview2 子进程创建的桌面透明/最小化占位窗口
        wails_titles = {"Gemini-Web2API", "AIStudio2API", "__wails_hidden_mainthread"}
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _hide_cb(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            buf_title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf_title, 256)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if buf_title.value in wails_titles or pid.value in target_pids:
                user32.ShowWindow(hwnd, SW_HIDE)
            return True

        user32.EnumWindows(WNDENUMPROC(_hide_cb), 0)
    except Exception:
        pass


def _all_service_log_paths() -> list[str]:
    paths: list[str] = []
    for svc in SERVICES:
        for rel in svc.get("log_files", []):
            p = os.path.join(WORKSPACE_DIR, rel)
            if os.path.isfile(p) and p not in paths:
                paths.append(p)
        if svc.get("log_glob"):
            for p in glob.glob(os.path.join(WORKSPACE_DIR, svc["log_glob"])):
                if os.path.isfile(p) and p not in paths:
                    paths.append(p)
    return paths


def _rotate_logs_if_needed(force_trim: bool = False) -> tuple[int, float]:
    """扫描所有网关日志文件，自动截断超限日志，返回 (裁剪文件数, 释放MB)。"""
    global _TOTAL_LOG_MB
    max_mb = 0.5 if force_trim else float(_SETTINGS.get("log_max_mb") or 20.0)
    keep_lines = 2000 if force_trim else 5000
    trimmed_files = 0
    saved_bytes = 0
    total_bytes = 0

    for fpath in _all_service_log_paths():
        try:
            sz = os.path.getsize(fpath)
            if sz > max_mb * 1024 * 1024:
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

    new_total_mb = round(total_bytes / (1024 * 1024), 2)
    if new_total_mb != _TOTAL_LOG_MB:
        _TOTAL_LOG_MB = new_total_mb
        _bump_seq()
    return trimmed_files, round(saved_bytes / (1024 * 1024), 2)


def _check_watchdog() -> None:
    """进程守护（Watchdog）：非用户手动停止的网关意外断开连续 2 次（4 秒）时自动拉起。"""
    global _LAST_WATCHDOG_EVENT
    if not _SETTINGS.get("watchdog_enabled", True):
        return
    for svc in SERVICES:
        sid = svc["id"]
        rt = _RUNTIME_CACHE.get(sid) or {}
        if rt.get("running"):
            _DOWN_TICKS[sid] = 0
            continue
        if sid in _USER_STOPPED or _PENDING_ACTION.get(sid):
            _DOWN_TICKS[sid] = 0
            continue
        ticks = _DOWN_TICKS.get(sid, 0) + 1
        _DOWN_TICKS[sid] = ticks
        if ticks >= 2:
            _DOWN_TICKS[sid] = -4  # 冷却 8 秒等待启动完成
            _WATCHDOG_RESTARTS[sid] = _WATCHDOG_RESTARTS.get(sid, 0) + 1
            _LAST_WATCHDOG_EVENT = f"{time.strftime('%H:%M:%S')} 自动拉起 {svc['name']}"
            control_service(sid, "start", by_watchdog=True)
            _notify_tray("🛡 进程守护自动自愈", f"检测到 {svc['name']} 意外退出，已自动重新拉起。")


def _background_monitor_loop() -> None:
    _refresh_local_versions_once()
    _refresh_runtime_once()
    _suppress_wails_tray_icons()
    last_wails_pids = tuple((_RUNTIME_CACHE.get(sid) or {}).get("pid") for sid in ("aistudio2api", "gemini2api"))
    _refresh_accounts_once()
    _rotate_logs_if_needed(force_trim=False)
    tick = 0
    while not _FORCE_EXIT:
        time.sleep(2.0)
        _refresh_runtime_once()
        cur_wails_pids = tuple((_RUNTIME_CACHE.get(sid) or {}).get("pid") for sid in ("aistudio2api", "gemini2api"))
        if cur_wails_pids != last_wails_pids and any(cur_wails_pids):
            _suppress_wails_tray_icons()
        last_wails_pids = cur_wails_pids
        _check_watchdog()
        tick += 1
        if tick % 3 == 0:
            _refresh_accounts_once()
        if tick % 15 == 0:
            _rotate_logs_if_needed(force_trim=False)


# ======================== 启停与版本更新 ========================

def _is_port_open(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except Exception:
        return False


def control_service(service_id: str, action: str, by_watchdog: bool = False) -> tuple[bool, str]:
    svc = next((s for s in SERVICES if s["id"] == service_id), None)
    if not svc:
        return False, f"未知服务: {service_id}"

    work_dir = os.path.join(WORKSPACE_DIR, svc["folder"])
    if action == "restart":
        _USER_STOPPED.discard(service_id)
        _PENDING_ACTION[service_id] = "重启中..."
        _bump_seq()

        def _do_restart() -> None:
            stop_abs = os.path.join(WORKSPACE_DIR, svc["stop_target"])
            try:
                subprocess.run(
                    [
                        POWERSHELL_EXE,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-WindowStyle",
                        "Hidden",
                        "-File",
                        stop_abs,
                    ],
                    cwd=work_dir,
                    timeout=15,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except Exception:
                pass
            for _ in range(12):
                if not _is_port_open(svc["port"], timeout=0.2):
                    break
                time.sleep(0.25)
            control_service(service_id, "start", by_watchdog=False)

        threading.Thread(target=_do_restart, daemon=True).start()
        return True, f"{svc['name']} 正在重启..."

    if action == "start":
        _USER_STOPPED.discard(service_id)
        target_abs = os.path.join(WORKSPACE_DIR, svc["start_target"])
        if not os.path.exists(target_abs):
            return False, f"找不到启动脚本: {target_abs}"
        _PENDING_ACTION[service_id] = "自愈拉起..." if by_watchdog else "启动中..."
        _bump_seq()
        subprocess.Popen(
            [
                POWERSHELL_EXE,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                target_abs,
            ],
            cwd=work_dir,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return True, f"{svc['name']} 启动中..."

    if action == "stop":
        if not by_watchdog:
            _USER_STOPPED.add(service_id)
        target_abs = os.path.join(WORKSPACE_DIR, svc["stop_target"])
        _PENDING_ACTION[service_id] = "停止中..."
        _bump_seq()

        def _do_stop() -> None:
            try:
                subprocess.run(
                    [
                        POWERSHELL_EXE,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-WindowStyle",
                        "Hidden",
                        "-File",
                        target_abs,
                    ],
                    cwd=work_dir,
                    timeout=12,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except Exception:
                pass
            _refresh_runtime_once()

        threading.Thread(target=_do_stop, daemon=True).start()
        return True, f"{svc['name']} 停止中..."

    return False, f"未知操作: {action}"


def check_remote_updates(service_id: str | None = None) -> dict[str, Any]:
    _refresh_local_versions_once()
    targets = [s for s in SERVICES if (not service_id or s["id"] == service_id)]
    updated_map = updater.check_remote_updates_parallel(targets, _VERSION_CACHE, WORKSPACE_DIR, PROXY_URL)
    for sid, val in updated_map.items():
        _VERSION_CACHE[sid] = val
    _bump_seq()
    return _VERSION_CACHE


def pull_git_update(service_id: str) -> tuple[bool, str]:
    svc = next((s for s in SERVICES if s["id"] == service_id), None)
    if not svc:
        return False, "未知服务"
    vs = svc.get("version_source") or {}
    if vs.get("type") != "git":
        return False, "不支持自动更新"

    repo_dir = os.path.join(WORKSPACE_DIR, vs["dir_rel"])
    env = os.environ.copy()
    env["HTTP_PROXY"] = PROXY_URL
    env["HTTPS_PROXY"] = PROXY_URL
    try:
        prev_head = subprocess.check_output(
            ["git", "-C", repo_dir, "rev-parse", "HEAD"],
            text=True,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "-C", repo_dir, "status", "--porcelain"],
            text=True,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).strip()
        stashed = False
        if dirty:
            st_res = subprocess.run(
                ["git", "-C", repo_dir, "stash", "push", "-m", "manager-auto-stash"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            stashed = "No local changes to save" not in (st_res.stdout or "")

        upstream_branch = vs.get("upstream_branch")
        if upstream_branch:
            subprocess.check_output(
                ["git", "-C", repo_dir, "fetch", "origin", upstream_branch],
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=45,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            out = subprocess.check_output(
                ["git", "-C", repo_dir, "merge", "--no-edit", f"origin/{upstream_branch}"],
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=45,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).strip()
        else:
            out = subprocess.check_output(
                ["git", "-C", repo_dir, "pull", "--rebase=false"],
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=45,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).strip()

        if stashed:
            pop_res = subprocess.run(
                ["git", "-C", repo_dir, "stash", "pop"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if pop_res.returncode != 0:
                return False, f"{svc['name']} 拉取成功，但本地补丁恢复冲突，请检查 {vs['dir_rel']}：{pop_res.stderr.strip()[:120]}"

        cur_head = subprocess.check_output(
            ["git", "-C", repo_dir, "rev-parse", "HEAD"],
            text=True,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).strip()

        if vs.get("build_kind"):
            was_running = bool((_RUNTIME_CACHE.get(svc["id"]) or {}).get("running"))
            ok_build, msg_build = updater.build_go_gateway(
                svc,
                vs,
                repo_dir,
                WORKSPACE_DIR,
                env,
                was_running,
                control_service,
                prev_head=prev_head,
                cur_head=cur_head,
            )
            if not ok_build:
                return False, f"{svc['name']} 源码已同步，但{msg_build}"

        _refresh_local_versions_once()
        check_remote_updates(service_id)
        return True, f"{svc['name']} 更新完成: {out.splitlines()[-1] if out else 'OK'}"
    except Exception as e:
        return False, f"更新失败: {e}"


# ======================== 状态快照与深度过期巡检 ========================

def deep_inspect_accounts() -> tuple[bool, str]:
    """主动对 5 个网关发起在线探活 + 过期深度扫描。"""
    return account_probe.deep_inspect_accounts(
        SERVICES,
        WORKSPACE_DIR,
        _RUNTIME_CACHE,
        _ACCOUNT_CACHE,
        _LAST_ALERT_STATE,
        _get_service_api_key,
        _notify_tray,
        _bump_seq,
    )


def get_fast_status() -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    running_count = 0
    autostart_count = 0

    for svc in SERVICES:
        sid = svc["id"]
        rt = _RUNTIME_CACHE.get(sid) or {"running": False, "pid": None, "mem_mb": 0.0}
        running = bool(rt.get("running"))
        if running:
            running_count += 1

        autostart = _is_autostart_enabled(svc["shortcut_name"])
        if autostart:
            autostart_count += 1

        items.append({
            "id": sid,
            "name": svc["name"],
            "desc": svc["desc"],
            "port": svc["port"],
            "admin_url": svc["admin_url"],
            "running": running,
            "pending": _PENDING_ACTION.get(sid),
            "pid": rt.get("pid"),
            "mem_mb": rt.get("mem_mb", 0.0),
            "autostart": autostart,
            "watchdog_restarts": _WATCHDOG_RESTARTS.get(sid, 0),
            "account": _ACCOUNT_CACHE.get(sid) or {"state": "unknown", "summary": "检测中...", "detail": ""},
            "version": _VERSION_CACHE.get(sid) or {"local_version": "-", "update_message": ""},
        })

    return {
        "seq": _STATE_SEQ,
        "running_count": running_count,
        "total_count": len(SERVICES),
        "autostart_count": autostart_count,
        "all_autostart": autostart_count == len(SERVICES),
        "manager_autostart": _is_autostart_enabled(MANAGER_SHORTCUT_NAME),
        "watchdog_enabled": bool(_SETTINGS.get("watchdog_enabled", True)),
        "notify_enabled": bool(_SETTINGS.get("notify_enabled", True)),
        "total_log_mb": _TOTAL_LOG_MB,
        "total_watchdog_restarts": sum(_WATCHDOG_RESTARTS.values()),
        "last_watchdog_event": _LAST_WATCHDOG_EVENT,
        "services": items,
        "timestamp": time.strftime("%H:%M:%S"),
    }


def read_service_logs(service_id: str, max_lines: int = 100) -> dict[str, Any]:
    svc = next((s for s in SERVICES if s["id"] == service_id), None)
    if not svc:
        return {"ok": False, "text": "未知服务"}

    files: list[str] = []
    for rel in svc.get("log_files", []):
        p = os.path.join(WORKSPACE_DIR, rel)
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            files.append(p)
    if svc.get("log_glob"):
        matched = sorted(glob.glob(os.path.join(WORKSPACE_DIR, svc["log_glob"])), key=os.path.getmtime, reverse=True)
        for p in matched[:2]:
            if os.path.isfile(p) and os.path.getsize(p) > 0:
                files.append(p)

    if not files:
        return {"ok": True, "text": "暂无非空日志。"}

    chunks = []
    for fpath in files[:2]:
        rel = os.path.relpath(fpath, WORKSPACE_DIR)
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-max_lines:]
            chunks.append(f"=== {rel} ===\n" + "".join(lines))
        except Exception as e:
            chunks.append(f"=== {rel} 读取错误: {e} ===")
    return {"ok": True, "text": "\n\n".join(chunks)}


# ======================== 模型分类与能力元数据 / 测试执行器 ========================

def classify_model_meta(service_id: str, model_id: str, desc: str = "") -> dict[str, Any]:
    return model_catalog.classify_model_meta(service_id, model_id, desc)


def list_service_models(service_id: str) -> dict[str, Any]:
    return model_catalog.list_service_models(service_id, SERVICES, _get_service_api_key)


def run_model_test(payload: dict[str, Any]) -> dict[str, Any]:
    return model_tester.run_model_test(payload, SERVICES, _get_service_api_key)


# ======================== HTTP Handler ========================

class ManagerRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            with open(os.path.join(UI_DIR, "index.html"), "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if path in ("/logo.png", "/favicon.ico"):
            fpath = LOGO_PNG_PATH if path == "/logo.png" else LOGO_ICO_PATH
            ctype = "image/png" if path == "/logo.png" else "image/x-icon"
            if os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

        if path == "/api/status":
            self._send_json(get_fast_status())
            return

        if path == "/api/logs":
            qs = urllib.parse.parse_qs(parsed.query)
            sid = (qs.get("id") or [""])[0]
            self._send_json(read_service_logs(sid))
            return

        if path == "/api/models":
            qs = urllib.parse.parse_qs(parsed.query)
            sid = (qs.get("id") or [""])[0]
            force = (qs.get("refresh") or [""])[0] in ("1", "true")
            self._send_json(model_catalog.list_service_models(sid, SERVICES, _get_service_api_key, force_refresh=force))
            return

        if path == "/api/health-sweep":
            self._send_json({"ok": True, "sweep": _SWEEP_RUNNER.status()})
            return

        self.send_error(404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}

        if path == "/api/window/show":
            show_main_window()
            self._send_json({"ok": True})
            return

        if path == "/api/action":
            sid = payload.get("id", "")
            act = payload.get("action", "")
            ok, msg = control_service(sid, act)
            self._send_json({"ok": ok, "message": msg, "status": get_fast_status()})
            return

        if path == "/api/batch":
            act = payload.get("action", "")
            if act in ("start_all", "stop_all"):
                sub = "start" if act == "start_all" else "stop"
                for svc in SERVICES:
                    control_service(svc["id"], sub)
                msg = "已发送全部启动指令" if sub == "start" else "已发送全部停止指令"
                self._send_json({"ok": True, "message": msg, "status": get_fast_status()})
                return
            if act in ("enable_all_autostart", "disable_all_autostart"):
                ok, msg = set_all_autostart(act == "enable_all_autostart")
                self._send_json({"ok": ok, "message": msg, "status": get_fast_status()})
                return

        if path == "/api/autostart":
            sid = payload.get("id", "")
            enable = bool(payload.get("enable", False))
            ok, msg = set_service_autostart(sid, enable)
            self._send_json({"ok": ok, "message": msg, "status": get_fast_status()})
            return

        if path == "/api/settings":
            for k in ("watchdog_enabled", "notify_enabled", "log_max_mb"):
                if k in payload:
                    _SETTINGS[k] = payload[k]
            _save_settings()
            _bump_seq()
            self._send_json({"ok": True, "message": "守护设置已保存", "status": get_fast_status()})
            return

        if path == "/api/accounts/inspect":
            ok, msg = deep_inspect_accounts()
            self._send_json({"ok": ok, "message": msg, "status": get_fast_status()})
            return

        if path == "/api/logs/trim":
            cnt, saved = _rotate_logs_if_needed(force_trim=True)
            msg = f"已裁剪 {cnt} 个大日志文件，释放 {saved} MB" if cnt else f"当前日志共 {_TOTAL_LOG_MB} MB，无需裁剪"
            self._send_json({"ok": True, "message": msg, "status": get_fast_status()})
            return

        if path == "/api/version/check":
            sid = payload.get("id") or None
            check_remote_updates(sid)
            self._send_json({"ok": True, "message": "版本检查完成", "status": get_fast_status()})
            return

        if path == "/api/version/update":
            sid = payload.get("id", "")
            ok, msg = pull_git_update(sid)
            self._send_json({"ok": ok, "message": msg, "status": get_fast_status()})
            return

        if path == "/api/test-model":
            self._send_json(run_model_test(payload))
            return

        if path == "/api/health-sweep":
            interval = payload.get("interval_sec")
            ok, msg = _SWEEP_RUNNER.start(
                run_model_test,
                _RUNTIME_CACHE,
                interval_sec=float(interval) if interval is not None else None,
                on_progress=_bump_seq,
            )
            self._send_json({"ok": ok, "message": msg, "sweep": _SWEEP_RUNNER.status()})
            return

        if path == "/api/health-sweep/stop":
            ok, msg = _SWEEP_RUNNER.stop()
            self._send_json({"ok": ok, "message": msg, "sweep": _SWEEP_RUNNER.status()})
            return

        if path == "/api/open":
            target = payload.get("target", "")
            kind = payload.get("kind", "url")
            try:
                if kind == "url" and target:
                    webbrowser.open(target)
                elif kind == "startup_folder":
                    os.startfile(STARTUP_DIR)
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"ok": False, "message": str(e)}, status=500)
            return

        self.send_error(404)


# ======================== 窗口图标绑定与托盘常驻 ========================

def _load_tray_image():
    from PIL import Image
    if os.path.isfile(LOGO_PNG_PATH):
        return Image.open(LOGO_PNG_PATH).convert("RGBA")
    return Image.new("RGBA", (64, 64), (37, 99, 235, 255))


def show_main_window(*_args: Any) -> None:
    if _WEBVIEW_WINDOW is not None:
        try:
            _WEBVIEW_WINDOW.show()
            _WEBVIEW_WINDOW.restore()
        except Exception:
            pass


def quit_application(*_args: Any) -> None:
    global _FORCE_EXIT
    _FORCE_EXIT = True
    if _TRAY_ICON is not None:
        try:
            _TRAY_ICON.stop()
        except Exception:
            pass
    if _WEBVIEW_WINDOW is not None:
        try:
            _WEBVIEW_WINDOW.destroy()
        except Exception:
            pass
    os._exit(0)


def _start_system_tray() -> None:
    global _TRAY_ICON
    import pystray

    def _on_start_all(icon, item):
        for s in SERVICES:
            control_service(s["id"], "start")

    def _on_stop_all(icon, item):
        for s in SERVICES:
            control_service(s["id"], "stop")

    menu = pystray.Menu(
        pystray.MenuItem("打开主界面", show_main_window, default=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("一键启动全部网关", _on_start_all),
        pystray.MenuItem("一键停止全部网关", _on_stop_all),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("彻底退出管家", quit_application),
    )
    _TRAY_ICON = pystray.Icon("gateway_manager", _load_tray_image(), APP_TITLE, menu)
    threading.Thread(target=_TRAY_ICON.run, daemon=True).start()


def main() -> None:
    global _WEBVIEW_WINDOW

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("xiaoben.2api.gateway.manager")
    except Exception:
        pass

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", SERVER_PORT)) == 0:
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{SERVER_PORT}/api/window/show",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=2)
            except Exception:
                pass
            return

    threading.Thread(target=_background_monitor_loop, daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", SERVER_PORT), ManagerRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    _start_system_tray()

    url = f"http://127.0.0.1:{SERVER_PORT}/"
    if "--no-window" in sys.argv:
        try:
            while not _FORCE_EXIT:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return

    import webview
    _WEBVIEW_WINDOW = webview.create_window(
        APP_TITLE,
        url,
        width=1360,
        height=820,
        min_size=(1100, 660),
    )

    def _on_closing():
        if not _FORCE_EXIT:
            _WEBVIEW_WINDOW.hide()
            return False
        return True

    _WEBVIEW_WINDOW.events.closing += _on_closing
    webview.start(icon=LOGO_ICO_PATH if os.path.isfile(LOGO_ICO_PATH) else None)


if __name__ == "__main__":
    main()
