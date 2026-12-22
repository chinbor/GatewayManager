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
import secrets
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

from core import account_probe, account_sync, admin_auth, colab_client, colab_voice_clone, health_check_runner, log_manager, model_catalog, model_health, model_tester, preflight, updater, v1_gateway
from core.config import APP_DIR, BUNDLE_DIR, gateway_path, load_services

MANAGER_DIR = APP_DIR
WORKSPACE_DIR = MANAGER_DIR
UI_DIR = os.path.join(BUNDLE_DIR, "ui") if os.path.isdir(os.path.join(BUNDLE_DIR, "ui")) else os.path.join(MANAGER_DIR, "ui")
LOGO_ICO_PATH = os.path.join(BUNDLE_DIR, "logo.ico") if os.path.isfile(os.path.join(BUNDLE_DIR, "logo.ico")) else os.path.join(MANAGER_DIR, "logo.ico")
LOGO_PNG_PATH = os.path.join(BUNDLE_DIR, "logo.png") if os.path.isfile(os.path.join(BUNDLE_DIR, "logo.png")) else os.path.join(MANAGER_DIR, "logo.png")
STARTUP_DIR = os.path.join(
    os.environ.get("APPDATA", ""),
    r"Microsoft\Windows\Start Menu\Programs\Startup",
)
POWERSHELL_EXE = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"),
    r"System32\WindowsPowerShell\v1.0\powershell.exe",
)
PROXY_URL = os.environ.get("GM_PROXY_URL", "http://127.0.0.1:7897").strip()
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
_MODEL_SUMMARY_CACHE: dict[str, Any] = {"total": 0, "by_category": {}, "updated_at": 0.0}

SETTINGS_PATH = os.path.join(MANAGER_DIR, "settings.json")
_SETTINGS: dict[str, Any] = {
    "watchdog_enabled": True,
    "notify_enabled": True,
    "log_max_mb": 20.0,
    # 阈值预警与定时检查配置
    "low_credit_warn": 200,
    "cookie_expire_warn_days": 7,
    "colab_idle_stop_minutes": 30,
    "auto_update_check_hours": 24,
    # 聚合网关（/v1）鉴权：require_v1_auth 为 False 时保持旧行为（不校验）
    "require_v1_auth": True,
    "v1_api_key": "",
    # 异步任务并发上限（运行时可通过面板修改）
    "v1_max_concurrent": 4,
    # 5 个网关后台统一凭据与免登录设置
    "admin_auth": {
        "username": "admin",
        "password": "",
        "local_no_auth": True,
        "auto_login_enabled": True,
    },
}

v1_gateway.set_event_hook(lambda msg: log_manager.append_event(msg, "V1"))

_ADMIN_PROXY = admin_auth.AdminProxyManager(WORKSPACE_DIR, lambda: _SETTINGS)


def _get_gateway_admin_token(sid: str) -> str:
    return _ADMIN_PROXY._ensure_session(sid).get("token", "")


def _on_after_account_sync() -> None:
    try:
        _refresh_accounts_once()
    except Exception:
        pass


_ACCOUNT_SYNC = account_sync.AccountSyncManager(
    manager_dir=MANAGER_DIR,
    workspace_dir=WORKSPACE_DIR,
    default_proxy_url=PROXY_URL,
    admin_token_getter=_get_gateway_admin_token,
    on_after_sync=_on_after_account_sync,
    on_event=lambda msg, lvl="INFO": log_manager.append_event(msg, lvl),
    account_cache_getter=lambda: _ACCOUNT_CACHE,
)

_COLAB_CLIENT = colab_client.ColabClient(
    manager_dir=MANAGER_DIR,
    workspace_dir=WORKSPACE_DIR,
    proxy_url=PROXY_URL,
    emails_getter=lambda: [a["email"] for a in (_ACCOUNT_SYNC.list_state().get("accounts") or [])],
)
colab_voice_clone.set_colab_client(_COLAB_CLIENT)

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


def _ensure_v1_api_key() -> str:
    """保证聚合网关有一个 API Key；首次启动自动生成。"""
    key = str(_SETTINGS.get("v1_api_key") or "").strip()
    if key:
        return key
    key = "gm_" + secrets.token_hex(24)
    _SETTINGS["v1_api_key"] = key
    _save_settings()
    return key


def _regenerate_v1_api_key() -> str:
    key = "gm_" + secrets.token_hex(24)
    _SETTINGS["v1_api_key"] = key
    _save_settings()
    return key


def _v1_auth_required() -> bool:
    return bool(_SETTINGS.get("require_v1_auth", True)) and bool(str(_SETTINGS.get("v1_api_key") or "").strip())


def _v1_gateway_info() -> dict[str, Any]:
    """面板展示用：聚合网关地址、密钥、端点与模型统计。"""
    key = _ensure_v1_api_key()
    base = f"http://127.0.0.1:{SERVER_PORT}"
    try:
        all_models = v1_gateway.aggregate_models(SERVICES, _get_service_api_key).get("data") or []
        models = [m for m in all_models if not m.get("is_alias")]
    except Exception:
        models = []
    by_cat: dict[str, int] = {}
    by_gateway: dict[str, int] = {}
    for m in models:
        cat = str(m.get("category") or "unknown")
        by_cat[cat] = by_cat.get(cat, 0) + 1
        gw = str(m.get("gateway") or "unknown")
        by_gateway[gw] = by_gateway.get(gw, 0) + 1
    return {
        "base_url": base,
        "openai_base_url": f"{base}/v1",
        "api_key": key,
        "auth_required": _v1_auth_required(),
        "max_concurrent": int(_SETTINGS.get("v1_max_concurrent") or 4),
        "model_total": len(models),
        "models_by_category": by_cat,
        "models_by_gateway": by_gateway,
        "endpoints": [
            {"method": "GET", "path": "/v1/models", "desc": "聚合模型列表（OpenAI 格式）"},
            {"method": "POST", "path": "/v1/chat/completions", "desc": "文本对话，支持 stream"},
            {"method": "POST", "path": "/v1/images/generations", "desc": "同步生图（OpenAI images 格式）"},
            {"method": "POST", "path": "/v1/images/tasks", "desc": "异步生图，返回任务 id"},
            {"method": "GET", "path": "/v1/images/tasks/{id}", "desc": "轮询生图任务"},
            {"method": "POST", "path": "/v1/videos", "desc": "异步生视频，返回任务 id"},
            {"method": "GET", "path": "/v1/videos/{id}", "desc": "轮询视频任务"},
            {"method": "POST", "path": "/v1/audio/tasks", "desc": "异步音频/音乐任务（Lyria 等）"},
            {"method": "GET", "path": "/v1/audio/tasks/{id}", "desc": "轮询音频任务"},
            {"method": "POST", "path": "/v1/audio/speech", "desc": "OpenAI 标准语音合成（TTS，返回音频流）"},
            {"method": "POST", "path": "/v1/audio/transcriptions", "desc": "OpenAI 标准语音转写（ASR，返回文本）"},
        ],
    }


def _notify_tray(title: str, message: str) -> None:
    log_manager.append_event(f"{title}：{message}", "WARN" if "⚠" in title else "INFO")
    if not _SETTINGS.get("notify_enabled", True):
        return
    if _TRAY_ICON is not None:
        try:
            _TRAY_ICON.notify(message[:200], title[:60])
        except Exception:
            pass


def _refresh_model_summary_once(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _MODEL_SUMMARY_CACHE.get("total", 0) > 0 and (now - float(_MODEL_SUMMARY_CACHE.get("updated_at") or 0.0)) < 30.0:
        return _MODEL_SUMMARY_CACHE
    try:
        all_models = v1_gateway.aggregate_models(SERVICES, _get_service_api_key).get("data") or []
        models = [m for m in all_models if not m.get("is_alias")]
        by_cat: dict[str, int] = {}
        for m in models:
            cat = str(m.get("category") or "text")
            by_cat[cat] = by_cat.get(cat, 0) + 1
        _MODEL_SUMMARY_CACHE["total"] = len(models)
        _MODEL_SUMMARY_CACHE["by_category"] = by_cat
        _MODEL_SUMMARY_CACHE["updated_at"] = now
    except Exception:
        pass
    return _MODEL_SUMMARY_CACHE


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
        t = _read_toml_simple(gateway_path(WORKSPACE_DIR, "Flow2API", "config", "setting.toml"))
        return t.get("global.api_key") or t.get("api_key", "")
    if svc_id == "flowmusic2api":
        db_p = gateway_path(WORKSPACE_DIR, "FlowMusic2API", "data", "flowmusic2api.db")
        if os.path.exists(db_p):
            try:
                conn = sqlite3.connect(db_p)
                try:
                    row = conn.execute("SELECT api_key FROM admin_config LIMIT 1").fetchone()
                finally:
                    conn.close()
                if row and row[0]:
                    return str(row[0]).strip()
            except Exception:
                pass
        t = _read_toml_simple(gateway_path(WORKSPACE_DIR, "FlowMusic2API", "config.toml"))
        return t.get("auth.api_key") or t.get("api_key", "flowmusic2api")
    if svc_id == "muse2api":
        return _read_kv_env(r"gateways\muse2api").get("MUSE2API_KEY", "")
    if svc_id in ("aistudio2api", "gemini2api"):
        folder = r"gateways\AIStudio2API" if svc_id == "aistudio2api" else r"gateways\Gemini2API"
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
        low_credit_warn=int(_SETTINGS.get("low_credit_warn") or 0),
        cookie_expire_warn_days=float(_SETTINGS.get("cookie_expire_warn_days") or 0),
    )
    idle_min = int(_SETTINGS.get("colab_idle_stop_minutes") or 0)
    if idle_min > 0:
        for em in _COLAB_CLIENT.check_idle_auto_stop(idle_min):
            log_manager.append_event(f"[Colab] {em} 会话空闲超过 {idle_min} 分钟，已自动释放防烧 CU")
            _notify_tray("⚡ Colab 空闲自动释放", f"{em} 已空闲超过 {idle_min} 分钟，已自动停止 GPU 会话。")


def _refresh_local_versions_once() -> None:
    for svc in SERVICES:
        sid = svc["id"]
        vs = svc.get("version_source") or {}
        vtype = vs.get("type")
        cur = _VERSION_CACHE.get(sid) or {}
        local_ver = cur.get("local_version", "-")
        local_commit = cur.get("local_commit")
        built_commit = cur.get("built_commit", "")
        needs_rebuild = False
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
                    built_commit = updater.get_built_commit(repo_dir)
                    exe_abs = os.path.join(WORKSPACE_DIR, vs.get("exe_rel") or "")
                    needs_rebuild = (not os.path.isfile(exe_abs)) or (
                        not updater.commits_match(built_commit, commit)
                    )
                    if not needs_rebuild:
                        local_ver = f"编译@{commit}"
                    elif built_commit:
                        local_ver = f"编译@{built_commit[:7]}→源码@{commit}"
                    else:
                        local_ver = f"源码@{commit}(待编译)"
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

        has_upd = bool(cur.get("has_update"))
        upd_msg = cur.get("update_message", "")
        if needs_rebuild and not has_upd:
            has_upd = True
            upd_msg = f"待编译 ({local_commit})"

        _VERSION_CACHE[sid] = {
            **cur,
            "type": vtype,
            "repo": vs.get("repo"),
            "can_git_pull": vtype == "git",
            "can_align": bool(cur.get("can_align")),
            "local_version": local_ver,
            "local_commit": local_commit,
            "built_commit": built_commit,
            "needs_rebuild": needs_rebuild,
            "has_update": has_upd,
            "update_message": upd_msg,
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
    return log_manager.all_service_log_paths(SERVICES, WORKSPACE_DIR)


def _rotate_logs_if_needed(force_trim: bool = False) -> tuple[int, float]:
    """扫描所有网关日志文件，自动截断超限日志，返回 (裁剪文件数, 释放MB)。"""
    global _TOTAL_LOG_MB
    trimmed_files, saved_mb, new_total_mb = log_manager.rotate_logs(
        SERVICES,
        WORKSPACE_DIR,
        max_mb=float(_SETTINGS.get("log_max_mb") or 20.0),
        force_trim=force_trim,
    )
    if new_total_mb != _TOTAL_LOG_MB:
        _TOTAL_LOG_MB = new_total_mb
        _bump_seq()
    return trimmed_files, saved_mb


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


def _auto_check_remote_updates() -> None:
    """每日一次后台自动检查更新，有新版本时托盘提醒（不打扰、不自动拉取）。"""
    try:
        before = {sid: (v or {}).get("remote_version") for sid, v in _VERSION_CACHE.items()}
        check_remote_updates(None)
        newly = []
        for svc in SERVICES:
            sid = svc["id"]
            v = _VERSION_CACHE.get(sid) or {}
            if v.get("has_update") and v.get("remote_version") != before.get(sid):
                newly.append(f"{svc['name']} → {v.get('remote_version')}")
        if newly:
            _notify_tray("⬆ 发现新版本", "、".join(newly) + "。打开管家点击更新。")
    except Exception:
        pass


def _background_monitor_loop() -> None:
    log_manager.append_event("GatewayManager 后台监控线程启动")
    _refresh_local_versions_once()
    _refresh_runtime_once()
    _suppress_wails_tray_icons()
    last_wails_pids = tuple((_RUNTIME_CACHE.get(sid) or {}).get("pid") for sid in ("aistudio2api", "gemini2api"))
    _refresh_accounts_once()
    threading.Thread(target=lambda: _refresh_model_summary_once(force=True), daemon=True).start()
    threading.Thread(target=lambda: _COLAB_CLIENT.refresh_all_accounts(force=False), daemon=True).start()
    _rotate_logs_if_needed(force_trim=False)
    # 启动 5 分钟后首查，之后按设置项 auto_update_check_hours（默认 24h，0 为关闭）定时查更新
    _UPDATE_CHECK_TICKS = 150
    update_check_at = _UPDATE_CHECK_TICKS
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
        if tick % 20 == 0:
            threading.Thread(target=_refresh_model_summary_once, daemon=True).start()
        if tick % 30 == 0:
            f2_acc = _ACCOUNT_CACHE.get("flow2api") or {}
            fm_acc = _ACCOUNT_CACHE.get("flowmusic2api") or {}
            ai_acc = _ACCOUNT_CACHE.get("aistudio2api") or {}
            gm_acc = _ACCOUNT_CACHE.get("gemini2api") or {}
            f2_running = bool((_RUNTIME_CACHE.get("flow2api") or {}).get("running"))
            fm_running = bool((_RUNTIME_CACHE.get("flowmusic2api") or {}).get("running"))
            ai_running = bool((_RUNTIME_CACHE.get("aistudio2api") or {}).get("running"))
            gm_running = bool((_RUNTIME_CACHE.get("gemini2api") or {}).get("running"))
            bad_emails_by_service: dict[str, list[str]] = {}
            if f2_running and f2_acc.get("bad_emails"):
                bad_emails_by_service["flow2api"] = list(f2_acc["bad_emails"])
            if fm_running and fm_acc.get("bad_emails"):
                bad_emails_by_service["flowmusic2api"] = list(fm_acc["bad_emails"])
            if ai_running and ai_acc.get("bad_emails"):
                bad_emails_by_service["aistudio2api"] = list(ai_acc["bad_emails"])
            if gm_running and gm_acc.get("bad_emails"):
                bad_emails_by_service["gemini2api"] = list(gm_acc["bad_emails"])
            _ACCOUNT_SYNC.trigger_auto_heal_if_needed(
                flow2api_bad=f2_running and f2_acc.get("state") in ("warn", "err"),
                flowmusic_bad=fm_running and fm_acc.get("state") in ("warn", "err"),
                bad_emails_by_service=bad_emails_by_service,
            )
        if tick % 15 == 0:
            _rotate_logs_if_needed(force_trim=False)
        hours = float(_SETTINGS.get("auto_update_check_hours") or 0)
        if hours > 0 and tick >= update_check_at:
            update_check_at = tick + max(300, int(hours * 1800))
            threading.Thread(target=_auto_check_remote_updates, daemon=True).start()


# ======================== 启停与版本更新 ========================

def _is_port_open(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except Exception:
        return False


def _run_ps1_sync(path: str, work_dir: str, timeout: float = 20.0) -> bool:
    """同步执行一个启停脚本，返回是否无异常完成。"""
    if not os.path.exists(path):
        return False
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
                path,
            ],
            cwd=work_dir,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return True
    except Exception:
        return False


def _restart_service_sync(svc: dict[str, Any], wait_ready: float = 60.0) -> tuple[bool, str]:
    """同步重启一个网关，并等它重新监听端口。

    用于更新流程：更新完成后必须确保新代码真的跑起来。
    """
    sid = svc["id"]
    work_dir = os.path.join(WORKSPACE_DIR, svc["folder"])
    stop_abs = os.path.join(WORKSPACE_DIR, svc["stop_target"])
    start_abs = os.path.join(WORKSPACE_DIR, svc["start_target"])

    _USER_STOPPED.discard(sid)
    _PENDING_ACTION[sid] = "重启中..."
    _bump_seq()

    _run_ps1_sync(stop_abs, work_dir, timeout=20.0)
    for _ in range(40):
        if not _is_port_open(svc["port"], timeout=0.2):
            break
        time.sleep(0.25)

    if not _run_ps1_sync(start_abs, work_dir, timeout=25.0):
        _PENDING_ACTION.pop(sid, None)
        _refresh_runtime_once()
        return False, "启动脚本执行失败"

    deadline = time.time() + wait_ready
    while time.time() < deadline:
        if _is_port_open(svc["port"], timeout=0.3):
            _PENDING_ACTION.pop(sid, None)
            _refresh_runtime_once()
            model_catalog.invalidate_models_cache(sid)
            v1_gateway.invalidate_model_index()
            _bump_seq()
            return True, "已重启"
        time.sleep(0.5)

    _PENDING_ACTION.pop(sid, None)
    _refresh_runtime_once()
    return False, f"重启后 {int(wait_ready)} 秒内端口 {svc['port']} 未就绪"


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
    """内置单仓模式已停用面板一键更新，统一由每日巡检雷达与仓库迭代推进。"""
    return _VERSION_CACHE


def pull_git_update(service_id: str) -> tuple[bool, str]:
    return False, "已切换为内置单仓模式，请通过每日巡检雷达与仓库迭代统一更新"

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

        upstream_branch = vs.get("upstream_branch") or "main"
        remote_ref = f"origin/{upstream_branch}"
        try:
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
        except subprocess.CalledProcessError as e:
            if stashed:
                subprocess.run(["git", "-C", repo_dir, "stash", "pop"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            return False, f"{svc['name']} 拉取失败: {updater.tail_of_output(e)}"

        # preflight 三分类：快进 / 分叉 / 历史不相关，先诊断再动手
        diag = updater.diagnose_update(repo_dir, remote_ref)
        _VERSION_CACHE[service_id]["can_align"] = diag["kind"] in ("unrelated", "diverged")
        if diag["kind"] == "unrelated":
            if stashed:
                subprocess.run(["git", "-C", repo_dir, "stash", "pop"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            return False, f"{svc['name']} 更新受阻: {diag['detail']}。可在检测更新里点「对齐远端」按钮处理"
        if diag["kind"] == "diverged":
            ok_bk, bk = updater.backup_branch(repo_dir, label="pre-update")
            bk_note = f"已自动备份到 {bk}，" if ok_bk else ""
            if stashed:
                subprocess.run(["git", "-C", repo_dir, "stash", "pop"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            return False, f"{svc['name']} 更新受阻: {diag['detail']}。{bk_note}可先手动合并或用「对齐远端」按钮重置到远端"

        out = subprocess.check_output(
            ["git", "-C", repo_dir, "merge", "--no-edit", "--ff-only", remote_ref],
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

        # 既没有新提交、也不需要重建时，不要白白断一次连接
        built_before = updater.get_built_commit(repo_dir) if vs.get("build_kind") else ""
        needs_build = bool(vs.get("build_kind")) and built_before != cur_head
        if cur_head == prev_head and not needs_build:
            _refresh_local_versions_once()
            check_remote_updates(service_id)
            return True, f"{svc['name']} 已是本地最新（{cur_head[:7]}），无需重建与重启"

        if vs.get("build_kind"):
            effective_prev = built_before or prev_head
            force_fe = not bool(built_before)
            was_running = bool((_RUNTIME_CACHE.get(svc["id"]) or {}).get("running"))
            ok_build, msg_build = updater.build_go_gateway(
                svc,
                vs,
                repo_dir,
                WORKSPACE_DIR,
                env,
                was_running,
                control_service,
                prev_head=effective_prev,
                cur_head=cur_head,
                force_frontend=force_fe,
            )
            if not ok_build:
                _refresh_local_versions_once()
                check_remote_updates(service_id)
                return False, f"{svc['name']} 源码已同步，但{msg_build}"
        else:
            # 非 Go 项目（Python）：源码拉下来不会自动生效，必须重启进程
            was_running = bool((_RUNTIME_CACHE.get(svc["id"]) or {}).get("running"))
            if was_running:
                ok_restart, msg_restart = _restart_service_sync(svc)
                if not ok_restart:
                    _refresh_local_versions_once()
                    check_remote_updates(service_id)
                    return False, f"{svc['name']} 源码已更新，但{msg_restart}，请手动重启"

        _refresh_local_versions_once()
        check_remote_updates(service_id)
        tail = out.splitlines()[-1] if out else "OK"
        if vs.get("build_kind"):
            return True, f"{svc['name']} 更新完成并已重启：{tail}"
        if was_running:
            return True, f"{svc['name']} 更新完成并已重启：{tail}"
        return True, f"{svc['name']} 更新完成（服务未运行，下次启动生效）：{tail}"
    except subprocess.CalledProcessError as e:
        return False, f"{svc.get('name', '')} 更新失败: {updater.tail_of_output(e)}"
    except Exception as e:
        return False, f"更新失败: {e}"


def align_git_remote(service_id: str) -> tuple[bool, str]:
    """历史不相关（上游重置过仓库）时的一键对齐：内容一致才允许，先备份再对齐。"""
    svc = next((s for s in SERVICES if s["id"] == service_id), None)
    if not svc:
        return False, "未知服务"
    vs = svc.get("version_source") or {}
    if vs.get("type") != "git":
        return False, "不支持此操作"
    repo_dir = os.path.join(WORKSPACE_DIR, vs["dir_rel"])
    env = os.environ.copy()
    env["HTTP_PROXY"] = PROXY_URL
    env["HTTPS_PROXY"] = PROXY_URL
    try:
        upstream_branch = vs.get("upstream_branch") or "main"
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
    except subprocess.CalledProcessError as e:
        return False, f"fetch 失败: {updater.tail_of_output(e)}"
    ok, msg = updater.align_to_remote(repo_dir, f"origin/{upstream_branch}")
    if ok and vs.get("build_kind"):
        # 对齐后源码变了但 exe 还是旧的：复用编译链路重编译并重启，一次到底
        built_before = updater.get_built_commit(repo_dir)
        cur_head = subprocess.check_output(
            ["git", "-C", repo_dir, "rev-parse", "HEAD"],
            text=True,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).strip()
        if not updater.commits_match(built_before, cur_head):
            was_running = bool((_RUNTIME_CACHE.get(svc["id"]) or {}).get("running"))
            ok_build, msg_build = updater.build_go_gateway(
                svc,
                vs,
                repo_dir,
                WORKSPACE_DIR,
                env,
                was_running,
                control_service,
                prev_head=built_before or cur_head,
                cur_head=cur_head,
                force_frontend=not bool(built_before),
            )
            if not ok_build:
                _refresh_local_versions_once()
                check_remote_updates(service_id)
                return False, f"{svc['name']} 对齐完成，但{msg_build}"
            msg = f"{msg}；已重新编译并重启"
    elif ok and not vs.get("build_kind"):
        # 非 Go 项目：对齐后重启进程让新源码生效
        was_running = bool((_RUNTIME_CACHE.get(svc["id"]) or {}).get("running"))
        if was_running:
            ok_restart, msg_restart = _restart_service_sync(svc)
            if ok_restart:
                msg = f"{msg}；已重启生效"
            else:
                msg = f"{msg}；但{msg_restart}，请手动重启"
    _refresh_local_versions_once()
    check_remote_updates(service_id)
    prefix = f"{svc['name']} " if ok else ""
    return ok, f"{prefix}{msg}"


# ======================== 状态快照与深度过期巡检 ========================

def deep_inspect_accounts() -> tuple[bool, str]:
    """主动对 5 个网关发起在线探活 + 过期深度扫描。"""
    ok, msg = account_probe.deep_inspect_accounts(
        SERVICES,
        WORKSPACE_DIR,
        _RUNTIME_CACHE,
        _ACCOUNT_CACHE,
        _LAST_ALERT_STATE,
        _get_service_api_key,
        _notify_tray,
        _bump_seq,
        low_credit_warn=int(_SETTINGS.get("low_credit_warn") or 0),
        cookie_expire_warn_days=float(_SETTINGS.get("cookie_expire_warn_days") or 0),
    )
    idle_min = int(_SETTINGS.get("colab_idle_stop_minutes") or 0)
    if idle_min > 0:
        for em in _COLAB_CLIENT.check_idle_auto_stop(idle_min):
            log_manager.append_event(f"[Colab] {em} 会话空闲超过 {idle_min} 分钟，已自动释放防烧 CU")
            _notify_tray("⚡ Colab 空闲自动释放", f"{em} 已空闲超过 {idle_min} 分钟，已自动停止 GPU 会话。")
    log_manager.append_event(msg, "INFO" if ok else "WARN")
    return ok, msg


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
            "admin_url": _ADMIN_PROXY.get_effective_admin_url(sid, svc["admin_url"]),
            "raw_admin_url": svc["admin_url"],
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
        "low_credit_warn": int(_SETTINGS.get("low_credit_warn") or 0),
        "cookie_expire_warn_days": int(_SETTINGS.get("cookie_expire_warn_days") or 0),
        "colab_idle_stop_minutes": int(_SETTINGS.get("colab_idle_stop_minutes") or 0),
        "auto_update_check_hours": int(_SETTINGS.get("auto_update_check_hours") or 0),
        "total_log_mb": _TOTAL_LOG_MB,
        "model_total": int(_MODEL_SUMMARY_CACHE.get("total") or 0),
        "models_by_category": dict(_MODEL_SUMMARY_CACHE.get("by_category") or {}),
        "total_watchdog_restarts": sum(_WATCHDOG_RESTARTS.values()),
        "last_watchdog_event": _LAST_WATCHDOG_EVENT,
        "services": items,
        "colab": _COLAB_CLIENT.get_fast_state(),
        "timestamp": time.strftime("%H:%M:%S"),
    }


def read_service_logs(service_id: str, max_lines: int = 120) -> dict[str, Any]:
    return log_manager.read_service_logs(service_id, SERVICES, WORKSPACE_DIR, max_lines=max_lines)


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

    def _check_v1_auth(self) -> bool:
        """校验聚合网关 Bearer Key；未开启鉴权时直接放行。失败时已写回响应。"""
        if not _v1_auth_required():
            return True
        expected = str(_SETTINGS.get("v1_api_key") or "").strip()
        raw = self.headers.get("Authorization") or ""
        token = raw[7:].strip() if raw.lower().startswith("bearer ") else ""
        if not token:
            # 兼容 OpenAI 风格的 x-api-key 与 Gemini 风格 header
            token = (self.headers.get("x-api-key") or self.headers.get("x-goog-api-key") or "").strip()
        if secrets.compare_digest(token, expected):
            return True
        self._send_json(
            v1_gateway._error_body("缺少或错误的 API Key；请在管家面板的「聚合网关」区块查看", "invalid_api_key"),
            status=401,
        )
        return False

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

        if path in ("/style.css", "/app.js"):
            fpath = os.path.join(UI_DIR, path.lstrip("/"))
            ctype = "text/css; charset=utf-8" if path.endswith(".css") else "application/javascript; charset=utf-8"
            if os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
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

        if path == "/api/preflight":
            with _STATE_LOCK:
                rt_snap = dict(_RUNTIME_CACHE)
                acc_snap = dict(_ACCOUNT_CACHE)
            self._send_json(preflight.run_preflight_checks(
                app_dir=MANAGER_DIR,
                services=SERVICES,
                proxy_url=PROXY_URL,
                runtime_cache=rt_snap,
                account_cache=acc_snap,
            ))
            return

        if path == "/api/v1-gateway":
            self._send_json({"ok": True, "gateway": _v1_gateway_info()})
            return

        if path == "/api/v1-gateway/stats":
            self._send_json({"ok": True, "stats": v1_gateway.get_stats()})
            return

        if path == "/api/v1-gateway/tasks":
            self._send_json({"ok": True, "tasks": v1_gateway.list_tasks()})
            return

        if path == "/api/v1-gateway/lifecycle":
            self._send_json({
                "ok": True,
                "lifecycle": model_health.get_lifecycle_snapshot(),
                "tier_capabilities": account_probe.get_gateway_tier_capabilities(WORKSPACE_DIR),
            })
            return

        if path == "/api/admin-auth":
            self._send_json({"ok": True, "state": admin_auth.get_admin_auth_state(WORKSPACE_DIR, _SETTINGS)})
            return

        if path == "/api/account-sync":
            self._send_json({"ok": True, "state": _ACCOUNT_SYNC.list_state()})
            return

        if path == "/api/colab/status":
            qs = urllib.parse.parse_qs(parsed.query)
            force = (qs.get("refresh") or [""])[0] in ("1", "true")
            em = (qs.get("email") or [""])[0]
            if force:
                st = _COLAB_CLIENT.refresh_status(force=True, email=em) if em else _COLAB_CLIENT.refresh_all_accounts(force=True)
            else:
                st = _COLAB_CLIENT.get_fast_state(email=em)
            self._send_json({"ok": True, "colab": st})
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

        if path == "/v1/models":
            if not self._check_v1_auth():
                return
            try:
                self._send_json(v1_gateway.aggregate_models(SERVICES, _get_service_api_key))
            except Exception as exc:
                self._send_json(v1_gateway._error_body(f"aggregate models failed: {exc}"), status=500)
            return

        if path.startswith("/v1/"):
            if not self._check_v1_auth():
                return

        if path.startswith("/v1/images/tasks/") or path.startswith("/v1/videos/") or path.startswith("/v1/audio/tasks/"):
            self._handle_v1_get(path)
            return

        if path == "/api/health-sweep":
            self._send_json({"ok": True, "sweep": _SWEEP_RUNNER.status()})
            return

        self.send_error(404)

    def _handle_v1_get(self, path: str) -> None:
        m = re.match(r"^/v1/images/tasks/([^/]+)$", path)
        if m:
            try:
                self._send_json(v1_gateway.get_task(m.group(1), "image"))
            except v1_gateway.V1Error as e:
                self._send_json(v1_gateway._error_body(e.message), status=e.status)
            return

        m = re.match(r"^/v1/audio/tasks/([^/]+)$", path)
        if m:
            try:
                self._send_json(v1_gateway.get_task(m.group(1), "audio"))
            except v1_gateway.V1Error as e:
                self._send_json(v1_gateway._error_body(e.message), status=e.status)
            return
        m = re.match(r"^/v1/videos/([^/]+)$", path)
        if m:
            try:
                self._send_json(v1_gateway.get_task(m.group(1), "video"))
            except v1_gateway.V1Error as e:
                self._send_json(v1_gateway._error_body(e.message), status=e.status)
            return
        self.send_error(404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw_bytes = self.rfile.read(length) if length > 0 else b""
        content_type_hdr = str(self.headers.get("Content-Type") or "")
        if "multipart/form-data" in content_type_hdr.lower():
            payload = {}
        else:
            raw = raw_bytes.decode("utf-8", errors="replace") if raw_bytes else "{}"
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
            for k in (
                "watchdog_enabled",
                "notify_enabled",
                "log_max_mb",
                "require_v1_auth",
                "v1_max_concurrent",
                "low_credit_warn",
                "cookie_expire_warn_days",
                "colab_idle_stop_minutes",
                "auto_update_check_hours",
            ):
                if k in payload:
                    _SETTINGS[k] = payload[k]
            _save_settings()
            _bump_seq()
            log_manager.append_event("已更新守护与预警设置")
            self._send_json({"ok": True, "message": "守护设置已保存", "status": get_fast_status()})
            return

        if path == "/api/v1-gateway/tasks/cancel":
            tid = str(payload.get("id") or "").strip()
            ok, msg = v1_gateway.cancel_task(tid)
            self._send_json({"ok": ok, "message": msg, "tasks": v1_gateway.list_tasks()})
            return

        if path == "/api/v1-gateway/stats/reset":
            v1_gateway.reset_stats()
            self._send_json({"ok": True, "message": "统计已清零", "stats": v1_gateway.get_stats()})
            return

        if path == "/api/v1-gateway":
            self._send_json({"ok": True, "gateway": _v1_gateway_info()})
            return

        if path == "/api/v1-gateway/stats":
            self._send_json({"ok": True, "stats": v1_gateway.get_stats()})
            return

        if path == "/api/v1-gateway/tasks":
            self._send_json({"ok": True, "tasks": v1_gateway.list_tasks()})
            return

        if path == "/api/v1-gateway/lifecycle":
            self._send_json({
                "ok": True,
                "lifecycle": model_health.get_lifecycle_snapshot(),
                "tier_capabilities": account_probe.get_gateway_tier_capabilities(WORKSPACE_DIR),
            })
            return

        if path == "/api/admin-auth":
            def _restart_if_running(sid: str) -> tuple[bool, str]:
                svc = next((s for s in SERVICES if s["id"] == sid), None)
                if not svc:
                    return False, "未知服务"
                if not bool((_RUNTIME_CACHE.get(sid) or {}).get("running")):
                    return True, "未运行，下次启动生效"
                return _restart_service_sync(svc)

            ok, msg, _ = admin_auth.apply_admin_auth_settings(
                WORKSPACE_DIR,
                _SETTINGS,
                payload,
                restart_fn=_restart_if_running,
                proxy_manager=_ADMIN_PROXY,
            )
            _save_settings()
            _bump_seq()
            self._send_json({
                "ok": ok,
                "message": msg,
                "state": admin_auth.get_admin_auth_state(WORKSPACE_DIR, _SETTINGS),
                "status": get_fast_status(),
            })
            return

        if path == "/api/account-sync/save":
            ok, msg = _ACCOUNT_SYNC.upsert_account(payload)
            self._send_json({"ok": ok, "message": msg, "state": _ACCOUNT_SYNC.list_state()})
            return

        if path == "/api/account-sync/delete":
            ok, msg = _ACCOUNT_SYNC.delete_account(
                str(payload.get("email") or ""),
                remove_profile=bool(payload.get("remove_profile", False)),
            )
            self._send_json({"ok": ok, "message": msg, "state": _ACCOUNT_SYNC.list_state()})
            return

        if path == "/api/account-sync/login":
            ok, msg = _ACCOUNT_SYNC.open_login_browser(str(payload.get("email") or ""))
            self._send_json({"ok": ok, "message": msg, "state": _ACCOUNT_SYNC.list_state()})
            return

        if path == "/api/account-sync/sync":
            ok, msg = _ACCOUNT_SYNC.sync_account(str(payload.get("email") or ""), is_auto_heal=False)
            self._send_json({
                "ok": ok,
                "message": msg,
                "state": _ACCOUNT_SYNC.list_state(),
                "status": get_fast_status(),
            })
            return

        if path == "/api/account-sync/sync-all":
            ok, msg = _ACCOUNT_SYNC.sync_all_accounts()
            self._send_json({
                "ok": ok,
                "message": msg,
                "state": _ACCOUNT_SYNC.list_state(),
            })
            return

        if path == "/api/colab/login":
            em = str(payload.get("email") or "")
            ok, msg, auth_url = _COLAB_CLIENT.start_login(email=em)
            self._send_json({"ok": ok, "message": msg, "auth_url": auth_url, "colab": _COLAB_CLIENT.get_fast_state(email=em)})
            return

        if path == "/api/colab/auth-code":
            em = str(payload.get("email") or "")
            ok, msg = _COLAB_CLIENT.submit_auth_code(str(payload.get("code") or ""), email=em)
            self._send_json({"ok": ok, "message": msg, "colab": _COLAB_CLIENT.get_fast_state(email=em)})
            return

        if path == "/api/colab/logout":
            em = str(payload.get("email") or "")
            ok, msg = _COLAB_CLIENT.logout(email=em)
            self._send_json({"ok": ok, "message": msg, "colab": _COLAB_CLIENT.get_fast_state(email=em)})
            return

        if path == "/api/colab/stop-all":
            em = str(payload.get("email") or "")
            ok, msg = _COLAB_CLIENT.stop_all_sessions(email=em)
            self._send_json({"ok": ok, "message": msg, "colab": _COLAB_CLIENT.get_fast_state(email=em)})
            return

        if path == "/api/colab/run":
            res = _COLAB_CLIENT.run_script(
                script_code=str(payload.get("code") or ""),
                gpu=str(payload.get("gpu") or ""),
                timeout=float(payload.get("timeout") or 180.0),
                email=str(payload.get("email") or ""),
            )
            self._send_json(res)
            return

        if path == "/api/v1-gateway/key":
            # action=regenerate 重新生成；默认只返回当前 Key
            if (payload.get("action") or "") == "regenerate":
                _regenerate_v1_api_key()
                msg = "已重新生成聚合网关 API Key，旧 Key 立即失效"
            else:
                _ensure_v1_api_key()
                msg = "已获取当前 API Key"
            self._send_json({"ok": True, "message": msg, "gateway": _v1_gateway_info()})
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

        if path == "/api/version/align":
            sid = payload.get("id", "")
            ok, msg = align_git_remote(sid)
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

        if path == "/v1/chat/completions":
            if not self._check_v1_auth():
                return
            self._v1_call(
                lambda: v1_gateway.proxy_chat_completions(
                    payload, SERVICES, _get_service_api_key, runtime_cache=_RUNTIME_CACHE
                ),
                sse=True,
            )
            return

        if path == "/v1/images/generations":
            if not self._check_v1_auth():
                return
            self._v1_call(
                lambda: v1_gateway.images_generations(
                    payload, SERVICES, _get_service_api_key, runtime_cache=_RUNTIME_CACHE
                )
            )
            return

        if path == "/v1/images/tasks":
            if not self._check_v1_auth():
                return
            self._v1_call(lambda: v1_gateway.create_task("image", payload, SERVICES, _get_service_api_key, runtime_cache=_RUNTIME_CACHE))
            return

        if path == "/v1/videos":
            if not self._check_v1_auth():
                return
            self._v1_call(lambda: v1_gateway.create_task("video", payload, SERVICES, _get_service_api_key, runtime_cache=_RUNTIME_CACHE))
            return

        if path == "/v1/audio/tasks":
            if not self._check_v1_auth():
                return
            self._v1_call(lambda: v1_gateway.create_task("audio", payload, SERVICES, _get_service_api_key, runtime_cache=_RUNTIME_CACHE))
            return

        if path == "/v1/audio/speech":
            if not self._check_v1_auth():
                return
            res = v1_gateway.audio_speech(payload, SERVICES, _get_service_api_key, runtime_cache=_RUNTIME_CACHE)
            if res.get("raw_bytes"):
                raw_b = res["raw_bytes"]
                self.send_response(int(res.get("status", 200)))
                self.send_header("Content-Type", str(res.get("content_type") or "audio/mpeg"))
                self.send_header("Content-Length", str(len(raw_b)))
                self.end_headers()
                self.wfile.write(raw_b)
            else:
                self._send_json(res.get("body") or {"error": {"message": "TTS 失败"}}, status=int(res.get("status", 502)))
            return

        if path == "/v1/audio/transcriptions":
            if not self._check_v1_auth():
                return
            audio_bytes = b""
            ctype = str(payload.get("content_type") or "audio/mpeg")
            model_name = str(payload.get("model") or "gemini-transcribe-1")
            prompt_text = str(payload.get("prompt") or "")

            if "multipart/form-data" in content_type_hdr.lower() and raw_bytes:
                try:
                    from email import policy as _email_policy
                    from email.parser import BytesParser as _BytesParser

                    header_blob = f"Content-Type: {content_type_hdr}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
                    msg = _BytesParser(policy=_email_policy.default).parsebytes(header_blob + raw_bytes)
                    if msg.is_multipart():
                        for part in msg.iter_parts():
                            disp_name = part.get_param("name", header="content-disposition") or ""
                            if disp_name == "file":
                                p_bytes = part.get_payload(decode=True)
                                if isinstance(p_bytes, bytes) and p_bytes:
                                    audio_bytes = p_bytes
                                p_ct = part.get_content_type()
                                if p_ct and p_ct != "application/octet-stream":
                                    ctype = p_ct
                                else:
                                    fn = (part.get_filename() or "").lower()
                                    if fn.endswith(".wav"):
                                        ctype = "audio/wav"
                                    elif fn.endswith(".mp3"):
                                        ctype = "audio/mpeg"
                                    elif fn.endswith(".ogg"):
                                        ctype = "audio/ogg"
                                    elif fn.endswith(".m4a"):
                                        ctype = "audio/mp4"
                                    elif fn.endswith(".webm"):
                                        ctype = "audio/webm"
                            elif disp_name == "model":
                                raw_v = part.get_payload(decode=True)
                                val = (raw_v.decode("utf-8", errors="replace") if isinstance(raw_v, bytes) else str(part.get_content() or "")).strip()
                                if val:
                                    model_name = val
                            elif disp_name == "prompt":
                                raw_v = part.get_payload(decode=True)
                                prompt_text = (raw_v.decode("utf-8", errors="replace") if isinstance(raw_v, bytes) else str(part.get_content() or "")).strip()
                except Exception:
                    audio_bytes = b""
            else:
                raw_b64 = str(payload.get("audio_base64") or payload.get("file") or "").strip()
                if raw_b64:
                    if raw_b64.startswith("data:") and ";base64," in raw_b64:
                        hdr, raw_b64 = raw_b64.split(";base64,", 1)
                        ctype = hdr[5:].split(";", 1)[0].strip() or ctype
                    try:
                        import base64 as _b64
                        audio_bytes = _b64.b64decode(raw_b64)
                    except Exception:
                        audio_bytes = b""
            self._v1_call(
                lambda: v1_gateway.audio_transcriptions(
                    audio_bytes,
                    ctype,
                    model_name,
                    prompt_text,
                    SERVICES,
                    _get_service_api_key,
                    runtime_cache=_RUNTIME_CACHE,
                )
            )
            return

        if path.startswith("/v1/tasks/") and path.endswith("/cancel"):
            if not self._check_v1_auth():
                return
            tid = path[len("/v1/tasks/"):-len("/cancel")].strip("/")
            ok, msg = v1_gateway.cancel_task(tid)
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 404)
            return

        self.send_error(404)

    def _v1_call(self, fn, sse: bool = False) -> None:
        try:
            res = fn()
        except v1_gateway.V1Error as e:
            self._send_json(v1_gateway._error_body(e.message), status=e.status)
            return
        if sse and res.get("stream_iter"):
            self._send_sse_stream(res["stream_iter"], res.get("content_type") or "text/event-stream; charset=utf-8")
        elif sse and res.get("sse"):
            self._send_sse(res["sse"])
        else:
            self._send_json(res.get("body"), status=int(res.get("status", 200)))

    def _send_sse_stream(self, stream_iter, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for chunk in stream_iter():
                if chunk:
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_sse(self, sse_lines: list[str]) -> None:
        body = ("\n\n".join(sse_lines) + "\n\n").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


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
            return
        except Exception:
            pass
    try:
        webbrowser.open(f"http://127.0.0.1:{SERVER_PORT}/")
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
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("gatewaymanager.2api.desktop")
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

    _ADMIN_PROXY.start()

    server = ThreadingHTTPServer(("127.0.0.1", SERVER_PORT), ManagerRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    _start_system_tray()

    url = f"http://127.0.0.1:{SERVER_PORT}/"
    start_hidden = "--no-window" in sys.argv

    import webview
    _WEBVIEW_WINDOW = webview.create_window(
        APP_TITLE,
        url,
        width=1360,
        height=820,
        min_size=(1100, 660),
        hidden=start_hidden,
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
