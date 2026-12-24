# -*- coding: utf-8 -*-
"""
统一后台凭据管理与本机免密自动登录代理。

支持 7 个网关：
- Grok2API (:8010): 本机管理员 SQLite bcrypt，独立于订阅账号和客户端密钥
- Vids2API (:8687): 本机免密代理 (:18993)
- AIStudio2API (:2048): .env (ADMIN_AUTH_ENABLED / ADMIN_USERNAME / ADMIN_PASSWORD)
- Gemini2API   (:8007): .env (ADMIN_AUTH_ENABLED / ADMIN_USERNAME / ADMIN_PASSWORD)
- FlowMusic2API(:8008): SQLite admin_config (bcrypt) + .env + 本机免密代理 (:18992)
- Flow2API     (:8009): SQLite admin_config + config/setting.toml + 本机免密代理 (:18991)
- Muse2API    (:18610): .env (MUSE2API_KEY)，单独管理，默认不随统一密码覆盖
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from core.config import gateway_path

try:
    import bcrypt  # type: ignore
except ImportError:  # pragma: no cover
    bcrypt = None  # type: ignore

PROXY_TARGETS: dict[str, dict[str, Any]] = {
    "flow2api": {
        "proxy_port": 18991,
        "upstream_port": 8009,
        "manage_path": "/manage",
        "login_path": "/api/login",
    },
    "flowmusic2api": {
        "proxy_port": 18992,
        "upstream_port": 8008,
        "manage_path": "/manage",
        "login_path": "/api/login",
    },
    "vids2api": {
        "proxy_port": 18993,
        "upstream_port": 8687,
        "manage_path": "/manage",
        "login_path": "/api/login",
    },
}


# ==================== .env 与 TOML 辅助读写 ====================


def _read_env_map(path: str) -> dict[str, str]:
    result: dict[str, str] = {}
    if not os.path.isfile(path):
        return result
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
                    v = v[1:-1]
                result[k] = v
    except OSError:
        pass
    return result


def _upsert_env_file(path: str, updates: dict[str, str]) -> bool:
    """更新 .env 中的键值，保留注释与顺序；有实际改动返回 True。"""
    if not updates:
        return False
    lines: list[str] = []
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    changed = False
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in remaining:
                new_val = remaining.pop(key)
                formatted = f"{key}={new_val}"
                if line != formatted:
                    changed = True
                new_lines.append(formatted)
                continue
        new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")
        changed = True

    if changed:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(new_lines) + "\n")
    return changed


def _update_flow2api_toml(toml_path: str, username: str | None, password: str | None) -> bool:
    """更新 Flow2API/config/setting.toml 中 [admin] 段的 username / password。"""
    if not os.path.isfile(toml_path) or (username is None and password is None):
        return False
    with open(toml_path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    in_admin = False
    changed = False
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_admin = stripped.lower() == "[admin]"
            out.append(line)
            continue
        if in_admin:
            if username is not None and re.match(r"^username\s*=", stripped):
                new_line = f'username = {json.dumps(username, ensure_ascii=False)}'
                if line != new_line:
                    changed = True
                out.append(new_line)
                continue
            if password is not None and re.match(r"^password\s*=", stripped):
                new_line = f'password = {json.dumps(password, ensure_ascii=False)}'
                if line != new_line:
                    changed = True
                out.append(new_line)
                continue
        out.append(line)

    if changed:
        with open(toml_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out) + "\n")
    return changed


def _mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}****{s[-4:]}"


# ==================== 状态读取 ====================


def _grok_db(workspace_dir):
    return gateway_path(workspace_dir, "Grok2API", "data", "backend.db")


def _grok_admin(conn):
    rows = conn.execute("SELECT id, username, password_hash FROM admins LIMIT 2").fetchall()
    if len(rows) != 1:
        raise ValueError("Grok2API 管理员记录不唯一，未同步")
    return rows[0]


def grok_admin_state(workspace_dir, cfg):
    db = _grok_db(workspace_dir)
    row = {"id": "grok2api", "name": "Grok2API", "username": cfg.get("username") or "admin",
           "mode": "首次启动后同步", "auth_enabled": True, "has_password": False, "synced": False}
    if not os.path.isfile(db):
        return row
    try:
        conn = sqlite3.connect(db, timeout=2)
        try:
            _, name, stored = _grok_admin(conn)
        finally:
            conn.close()
        pwd = cfg.get("password") or ""
        synced = bool(bcrypt and pwd and name == row["username"] and bcrypt.checkpw(pwd.encode(), stored.encode()))
        row.update(username=name, has_password=bool(stored), synced=synced,
                   mode=("统一凭据 · 托管免登录" if cfg.get("auto_login_enabled", True) else "统一凭据登录")
                   if synced else "待同步统一凭据")
    except (sqlite3.Error, ValueError):
        row["mode"] = "无法核对后台凭据"
    return row


def sync_grok_admin(workspace_dir, cfg, previous="", current=""):
    """只更新本机单管理员记录，验证原密码后在同一事务撤销旧管理会话。"""
    db = _grok_db(workspace_dir)
    password = str(cfg.get("password") or "")
    name = str(cfg.get("username") or "admin").strip() or "admin"
    if not password or not os.path.isfile(db):
        return False
    if bcrypt is None:
        raise ValueError("缺少 bcrypt，无法同步 Grok2API")
    target = password.encode()
    if not 8 <= len(target) <= 72:
        raise ValueError("Grok2API 要求统一密码的 UTF-8 长度为 8 至 72 字节")
    conn = sqlite3.connect(db, timeout=4)
    try:
        admin_id, old_name, stored = _grok_admin(conn)
        matches = bcrypt.checkpw(target, stored.encode())
        if matches and old_name == name:
            return False
        candidates = [current, previous]
        if not matches and old_name == "admin":
            # 仅识别随包启动脚本生成的初始密码，不修改配置中的加密密钥。
            try:
                with open(os.path.join(os.path.dirname(db), "config.yaml"), encoding="utf-8-sig") as f:
                    seed = re.search(r'(?m)^bootstrapAdmin:\n  username: "admin"\n  password: "([^"]+)"', f.read())
                if seed:
                    candidates.append(seed[1])
            except OSError:
                pass
        if not matches and not any(p and p != password and len(p.encode()) <= 72 and
                                   bcrypt.checkpw(p.encode(), stored.encode()) for p in candidates):
            raise ValueError("Grok2API 已单独改密，请填写当前 Grok 后台密码后重新同步")
        new_hash = stored if matches else bcrypt.hashpw(target, bcrypt.gensalt(rounds=10)).decode()
        with conn:
            changed = conn.execute(
                "UPDATE admins SET username=?,password_hash=?,updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND username=? AND password_hash=?", (name, new_hash, admin_id, old_name, stored))
            if changed.rowcount != 1:
                raise ValueError("Grok2API 管理员信息已变化，请重新保存")
            conn.execute("DELETE FROM admin_sessions WHERE admin_id=?", (admin_id,))
        return True
    finally:
        conn.close()


def get_admin_auth_state(workspace_dir: str, settings: dict[str, Any]) -> dict[str, Any]:
    cfg = settings.get("admin_auth") or {}
    local_no_auth = bool(cfg.get("local_no_auth", True))
    auto_login_enabled = bool(cfg.get("auto_login_enabled", True))
    unified_username = str(cfg.get("username") or "admin").strip() or "admin"
    has_unified_password = bool(cfg.get("password"))

    # 1. AIStudio2API
    ai_env = _read_env_map(gateway_path(workspace_dir, "AIStudio2API", ".env"))
    ai_auth_on = ai_env.get("ADMIN_AUTH_ENABLED", "false").lower() == "true"

    # 2. Gemini2API
    gm_env = _read_env_map(gateway_path(workspace_dir, "Gemini2API", ".env"))
    gm_auth_on = gm_env.get("ADMIN_AUTH_ENABLED", "false").lower() == "true"

    # 3. FlowMusic2API
    fm_env = _read_env_map(gateway_path(workspace_dir, "FlowMusic2API", ".env"))
    fm_user = fm_env.get("FLOWMUSIC_ADMIN_USER") or "admin"
    fm_has_pwd = bool(fm_env.get("FLOWMUSIC_ADMIN_PASSWORD"))
    fm_db = gateway_path(workspace_dir, "FlowMusic2API", "data", "flowmusic2api.db")
    if os.path.isfile(fm_db):
        try:
            conn = sqlite3.connect(fm_db, timeout=3)
            try:
                row = conn.execute("SELECT username, password_hash FROM admin_config LIMIT 1").fetchone()
                if row:
                    fm_user = str(row[0] or fm_user)
                    fm_has_pwd = bool(row[1])
            finally:
                conn.close()
        except Exception:
            pass

    # 4. Flow2API
    f2_user = "admin"
    f2_has_pwd = False
    f2_db = gateway_path(workspace_dir, "Flow2API", "data", "flow.db")
    if os.path.isfile(f2_db):
        try:
            conn = sqlite3.connect(f2_db, timeout=3)
            try:
                row = conn.execute("SELECT username, password FROM admin_config LIMIT 1").fetchone()
                if row:
                    f2_user = str(row[0] or "admin")
                    f2_has_pwd = bool(row[1])
            finally:
                conn.close()
        except Exception:
            pass

    # 5. Vids2API
    vids_user = "admin"
    vids_has_pwd = False
    vids_db = gateway_path(workspace_dir, "Vids2API", "data", "vids2api.db")
    if os.path.isfile(vids_db):
        try:
            conn = sqlite3.connect(vids_db, timeout=3)
            try:
                row = conn.execute("SELECT username, password FROM admin_config LIMIT 1").fetchone()
                if row:
                    vids_user = str(row[0] or "admin")
                    vids_has_pwd = bool(row[1])
            finally:
                conn.close()
        except Exception:
            pass

    # 6. Muse2API
    mu_env = _read_env_map(gateway_path(workspace_dir, "muse2api", ".env"))
    mu_key = mu_env.get("MUSE2API_KEY", "")

    return {
        "unified_username": unified_username,
        "has_unified_password": has_unified_password,
        "local_no_auth": local_no_auth,
        "auto_login_enabled": auto_login_enabled,
        "muse_key_masked": _mask_secret(mu_key),
        "muse_has_key": bool(mu_key),
        "gateways": [
            {
                "id": "aistudio2api",
                "name": "AIStudio2API",
                "mode": "本机免登录" if not ai_auth_on else "账号密码登录",
                "username": ai_env.get("ADMIN_USERNAME") or "admin",
                "has_password": bool(ai_env.get("ADMIN_PASSWORD")),
                "auth_enabled": ai_auth_on,
            },
            {
                "id": "gemini2api",
                "name": "Gemini2API",
                "mode": "本机免登录" if not gm_auth_on else "账号密码登录",
                "username": gm_env.get("ADMIN_USERNAME") or "admin",
                "has_password": bool(gm_env.get("ADMIN_PASSWORD")),
                "auth_enabled": gm_auth_on,
            },
            {
                "id": "flowmusic2api",
                "name": "FlowMusic2API",
                "mode": "管家自动免密 (:18992)" if auto_login_enabled else "账号密码登录",
                "username": fm_user,
                "has_password": fm_has_pwd,
                "auth_enabled": True,
            },
            {
                "id": "flow2api",
                "name": "Flow2API",
                "mode": "管家自动免密 (:18991)" if auto_login_enabled else "账号密码登录",
                "username": f2_user,
                "has_password": f2_has_pwd,
                "auth_enabled": True,
            },
            {
                "id": "vids2api",
                "name": "Vids2API",
                "mode": "管家自动免密 (:18993)" if auto_login_enabled else "账号密码登录",
                "username": vids_user,
                "has_password": vids_has_pwd,
                "auth_enabled": True,
            },
            {
                "id": "muse2api",
                "name": "Muse2API",
                "mode": "独立密钥 (浏览器永久记住)",
                "username": "-",
                "has_password": bool(mu_key),
                "auth_enabled": bool(mu_key),
                "key_masked": _mask_secret(mu_key),
            },
            grok_admin_state(workspace_dir, cfg),
        ],
    }


# ==================== 统一写入与应用 ====================


def apply_admin_auth_settings(
    workspace_dir: str,
    settings: dict[str, Any],
    payload: dict[str, Any],
    restart_fn: Callable[[str], tuple[bool, str]] | None = None,
    proxy_manager: "AdminProxyManager | None" = None,
) -> tuple[bool, str, list[str]]:
    """保存并同步后台凭据与免登录策略。返回 (ok, summary, restarted_ids)。"""
    cur = dict(settings.get("admin_auth") or {})
    previous = str(cur.get("password") or "")
    username = str(payload.get("username") or cur.get("username") or "admin").strip() or "admin"
    new_password = str(payload.get("password") or "")
    local_no_auth = bool(payload.get("local_no_auth", cur.get("local_no_auth", True)))
    auto_login_enabled = bool(payload.get("auto_login_enabled", cur.get("auto_login_enabled", True)))
    muse_key = str(payload.get("muse_key") or "").strip()

    cur["username"] = username
    if new_password:
        cur["password"] = new_password
    cur["local_no_auth"] = local_no_auth
    cur["auto_login_enabled"] = auto_login_enabled
    try:
        grok_changed = sync_grok_admin(workspace_dir, cur, previous, str(payload.get("grok_current_password") or ""))
    except ValueError as exc:
        return False, str(exc), []
    except sqlite3.Error:
        return False, "无法同步 Grok2API 管理员，请检查本机数据库", []
    settings["admin_auth"] = cur

    needs_restart: list[str] = []
    notes: list[str] = []
    if grok_changed:
        notes.append("Grok2API 已同步统一后台凭据")

    # 1 & 2. AIStudio2API & Gemini2API (.env)
    auth_enabled_str = "false" if local_no_auth else "true"
    for sid, folder in (("aistudio2api", "AIStudio2API"), ("gemini2api", "Gemini2API")):
        env_path = gateway_path(workspace_dir, folder, ".env")
        upd: dict[str, str] = {
            "ADMIN_AUTH_ENABLED": auth_enabled_str,
            "ADMIN_USERNAME": username,
        }
        if new_password:
            upd["ADMIN_PASSWORD"] = new_password
        if _upsert_env_file(env_path, upd):
            needs_restart.append(sid)

    # 3. FlowMusic2API (SQLite bcrypt + .env)
    fm_env_path = gateway_path(workspace_dir, "FlowMusic2API", ".env")
    fm_env_upd: dict[str, str] = {"FLOWMUSIC_ADMIN_USER": username}
    if new_password:
        fm_env_upd["FLOWMUSIC_ADMIN_PASSWORD"] = new_password
    _upsert_env_file(fm_env_path, fm_env_upd)

    fm_db = gateway_path(workspace_dir, "FlowMusic2API", "data", "flowmusic2api.db")
    if os.path.isfile(fm_db):
        try:
            conn = sqlite3.connect(fm_db, timeout=5)
            try:
                if new_password:
                    if bcrypt is None:
                        return False, "缺少 bcrypt 库，无法写入 FlowMusic2API 密码哈希", []
                    hashed = bcrypt.hashpw(new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
                    conn.execute(
                        "UPDATE admin_config SET username = ?, password_hash = ?, updated_at = CURRENT_TIMESTAMP",
                        (username, hashed),
                    )
                else:
                    conn.execute(
                        "UPDATE admin_config SET username = ?, updated_at = CURRENT_TIMESTAMP",
                        (username,),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            return False, f"更新 FlowMusic2API 数据库失败: {e}", []

    # 4. Flow2API (SQLite + setting.toml)
    f2_db = gateway_path(workspace_dir, "Flow2API", "data", "flow.db")
    f2_changed = False
    if os.path.isfile(f2_db):
        try:
            conn = sqlite3.connect(f2_db, timeout=5)
            try:
                row = conn.execute("SELECT username, password FROM admin_config LIMIT 1").fetchone()
                old_u = str(row[0]) if row else ""
                old_p = str(row[1]) if row else ""
                target_p = new_password if new_password else old_p
                if old_u != username or (new_password and old_p != new_password):
                    conn.execute(
                        "UPDATE admin_config SET username = ?, password = ?, updated_at = CURRENT_TIMESTAMP",
                        (username, target_p),
                    )
                    conn.commit()
                    f2_changed = True
            finally:
                conn.close()
        except Exception as e:
            return False, f"更新 Flow2API 数据库失败: {e}", []

    f2_toml = gateway_path(workspace_dir, "Flow2API", "config", "setting.toml")
    if _update_flow2api_toml(f2_toml, username, new_password if new_password else None):
        f2_changed = True
    if f2_changed:
        needs_restart.append("flow2api")

    # 5. Vids2API (SQLite + setting.toml)
    vids_db = gateway_path(workspace_dir, "Vids2API", "data", "vids2api.db")
    vids_changed = False
    if os.path.isfile(vids_db):
        try:
            conn = sqlite3.connect(vids_db, timeout=5)
            try:
                row = conn.execute("SELECT username, password FROM admin_config LIMIT 1").fetchone()
                old_u = str(row[0]) if row else ""
                old_p = str(row[1]) if row else ""
                target_p = new_password if new_password else old_p
                if old_u != username or (new_password and old_p != new_password):
                    conn.execute(
                        "UPDATE admin_config SET username = ?, password = ?, updated_at = CURRENT_TIMESTAMP",
                        (username, target_p),
                    )
                    conn.commit()
                    vids_changed = True
            finally:
                conn.close()
        except Exception as e:
            return False, f"更新 Vids2API 数据库失败: {e}", []

    vids_toml = gateway_path(workspace_dir, "Vids2API", "config", "setting.toml")
    if _update_flow2api_toml(vids_toml, username, new_password if new_password else None):
        vids_changed = True
    if vids_changed:
        needs_restart.append("vids2api")

    # 6. Muse2API (仅当用户显式填写独立密钥时更新)
    if muse_key:
        mu_env_path = gateway_path(workspace_dir, "muse2api", ".env")
        if _upsert_env_file(mu_env_path, {"MUSE2API_KEY": muse_key}):
            needs_restart.append("muse2api")
            notes.append("Muse2API 密钥已更新")

    if proxy_manager is not None:
        proxy_manager.invalidate_all()

    restarted: list[str] = []
    failed_restarts: list[str] = []
    if restart_fn and needs_restart:
        for sid in needs_restart:
            ok_r, msg_r = restart_fn(sid)
            if ok_r:
                restarted.append(sid)
            else:
                failed_restarts.append(f"{sid}: {msg_r}")

    parts = ["后台凭据与免登录设置已保存"]
    if new_password:
        parts.append("已同步更新后台密码")
    if local_no_auth:
        parts.append("AIStudio/Gemini 已设为本机免登录")
    else:
        parts.append("AIStudio/Gemini 已开启账号密码登录")
    if notes:
        parts.extend(notes)
    if restarted:
        parts.append(f"已重启生效: {', '.join(restarted)}")
    if failed_restarts:
        parts.append(f"重启提示: {'; '.join(failed_restarts)}")
    return True, "；".join(parts), restarted


# ==================== 本机免密自动登录代理 ====================


class AdminProxyManager:
    """为 Flow2API (:18991) 和 FlowMusic2API (:18992) 提供本机免密登录反向代理。"""

    def __init__(self, workspace_dir: str, settings_getter: Callable[[], dict[str, Any]]) -> None:
        self.workspace_dir = workspace_dir
        self.settings_getter = settings_getter
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, str]] = {}
        self._servers: dict[str, ThreadingHTTPServer] = {}

    def start(self) -> None:
        for sid, info in PROXY_TARGETS.items():
            if sid in self._servers:
                continue
            try:
                handler_cls = self._make_handler(sid, info)
                srv = ThreadingHTTPServer(("127.0.0.1", int(info["proxy_port"])), handler_cls)
                srv.daemon_threads = True
                self._servers[sid] = srv
                threading.Thread(
                    target=srv.serve_forever,
                    name=f"admin-proxy-{sid}",
                    daemon=True,
                ).start()
            except OSError:
                # 端口占用时不阻塞管家主进程
                pass

    def stop(self) -> None:
        for srv in list(self._servers.values()):
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        self._servers.clear()

    def invalidate(self, sid: str) -> None:
        with self._lock:
            self._sessions.pop(sid, None)

    def invalidate_all(self) -> None:
        with self._lock:
            self._sessions.clear()

    def get_effective_admin_url(self, sid: str, default_url: str) -> str:
        cfg = (self.settings_getter() or {}).get("admin_auth") or {}
        if not bool(cfg.get("auto_login_enabled", True)):
            return default_url
        info = PROXY_TARGETS.get(sid)
        if not info or sid not in self._servers:
            return default_url
        return f"http://127.0.0.1:{info['proxy_port']}{info['manage_path']}"

    def _resolve_credentials(self, sid: str) -> tuple[str, str]:
        cfg = (self.settings_getter() or {}).get("admin_auth") or {}
        u = str(cfg.get("username") or "").strip()
        p = str(cfg.get("password") or "")
        if sid == "vids2api":
            vids_db = gateway_path(self.workspace_dir, "Vids2API", "data", "vids2api.db")
            if os.path.isfile(vids_db):
                try:
                    conn = sqlite3.connect(vids_db, timeout=3)
                    try:
                        row = conn.execute("SELECT username, password FROM admin_config LIMIT 1").fetchone()
                        if row and row[0] and row[1]:
                            return str(row[0]), str(row[1])
                    finally:
                        conn.close()
                except Exception:
                    pass
        if u and p:
            return u, p
        if sid == "flow2api":
            f2_db = gateway_path(self.workspace_dir, "Flow2API", "data", "flow.db")
            if os.path.isfile(f2_db):
                try:
                    conn = sqlite3.connect(f2_db, timeout=3)
                    try:
                        row = conn.execute("SELECT username, password FROM admin_config LIMIT 1").fetchone()
                        if row and row[0] and row[1]:
                            return str(row[0]), str(row[1])
                    finally:
                        conn.close()
                except Exception:
                    pass
        if sid == "flowmusic2api":
            fm_env = _read_env_map(gateway_path(self.workspace_dir, "FlowMusic2API", ".env"))
            eu = fm_env.get("FLOWMUSIC_ADMIN_USER") or "admin"
            ep = fm_env.get("FLOWMUSIC_ADMIN_PASSWORD") or ""
            if ep:
                return eu, ep
        return u or "admin", p

    def _mint_flowmusic_token(self) -> str:
        """回退方案：使用 FlowMusic2API .env 中的 JWT Secret 本地签发无状态管理员 Token。"""
        fm_env = _read_env_map(gateway_path(self.workspace_dir, "FlowMusic2API", ".env"))
        secret = fm_env.get("FLOWMUSIC_ADMIN_JWT_SECRET") or "flowmusic2api-dev-secret"
        username = fm_env.get("FLOWMUSIC_ADMIN_USER") or "admin"
        exp = int(time.time()) + 86400 * 30
        payload = f"{username.strip()}:{exp}"
        sig = base64.urlsafe_b64encode(
            hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        return base64.urlsafe_b64encode(f"{payload}:{sig}".encode("utf-8")).decode("ascii").rstrip("=")

    def _ensure_session(self, sid: str, force_refresh: bool = False) -> dict[str, str]:
        with self._lock:
            cached = self._sessions.get(sid)
            if cached and not force_refresh:
                return dict(cached)

        info = PROXY_TARGETS[sid]
        username, password = self._resolve_credentials(sid)
        token = ""
        cookie_pairs: list[str] = []

        if username and password:
            url = f"http://127.0.0.1:{info['upstream_port']}{info['login_path']}"
            body = json.dumps({"username": username, "password": password}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(req, timeout=8) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(raw)
                    if isinstance(data, dict) and data.get("token"):
                        token = str(data["token"])
                    for sc in resp.headers.get_all("Set-Cookie") or []:
                        kv = sc.split(";", 1)[0].strip()
                        if kv:
                            cookie_pairs.append(kv)
            except Exception:
                pass

        if not token and sid == "flowmusic2api":
            token = self._mint_flowmusic_token()

        sess = {"token": token, "cookie": "; ".join(cookie_pairs)}
        if token or cookie_pairs:
            with self._lock:
                self._sessions[sid] = sess
        return sess

    def _make_handler(self, sid: str, info: dict[str, Any]) -> type[BaseHTTPRequestHandler]:
        mgr = self
        upstream_port = int(info["upstream_port"])
        manage_path = str(info["manage_path"])

        class _ProxyHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _forward(self) -> None:
                path = self.path or "/"
                # 访问根或 /login 时自动直达管理页
                if path in ("/login", "/login/"):
                    sess = mgr._ensure_session(sid)
                    if sess.get("token") or sess.get("cookie"):
                        self.send_response(302)
                        self.send_header("Location", manage_path)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return

                content_len = int(self.headers.get("Content-Length") or 0)
                req_body = self.rfile.read(content_len) if content_len > 0 else None

                is_login_api = path.startswith("/api/login") or path.startswith("/api/admin/login")
                sess = {} if is_login_api else mgr._ensure_session(sid)

                status, resp_headers, resp_body = self._do_upstream_request(path, req_body, sess)

                # 上游返回 401（例如 Flow2API 刚重启导致内存 token 清空）时自动重登并重试一次
                if status == 401 and not is_login_api:
                    sess = mgr._ensure_session(sid, force_refresh=True)
                    if sess.get("token") or sess.get("cookie"):
                        status, resp_headers, resp_body = self._do_upstream_request(path, req_body, sess)

                ctype = ""
                for k, v in resp_headers:
                    if k.lower() == "content-type":
                        ctype = v.lower()
                        break

                # 对 HTML 页面注入 localStorage adminToken，确保前端直接处于登录态
                if "text/html" in ctype and sess.get("token"):
                    try:
                        html_text = resp_body.decode("utf-8")
                        inject = (
                            "<script>try{"
                            f"localStorage.setItem('adminToken',{json.dumps(sess['token'])});"
                            "}catch(e){}</script>"
                        )
                        if "</head>" in html_text:
                            html_text = html_text.replace("</head>", inject + "</head>", 1)
                        else:
                            html_text = inject + html_text
                        resp_body = html_text.encode("utf-8")
                    except Exception:
                        pass

                self.send_response(status)
                has_set_cookie = False
                for k, v in resp_headers:
                    kl = k.lower()
                    if kl in ("transfer-encoding", "connection", "content-length", "content-encoding"):
                        continue
                    if kl == "set-cookie":
                        has_set_cookie = True
                    self.send_header(k, v)

                if "text/html" in ctype and sess.get("cookie") and not has_set_cookie:
                    for pair in sess["cookie"].split(";"):
                        p = pair.strip()
                        if p:
                            self.send_header("Set-Cookie", f"{p}; Path=/; SameSite=Lax")

                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD" and resp_body:
                    self.wfile.write(resp_body)

            def _do_upstream_request(
                self,
                path: str,
                req_body: bytes | None,
                sess: dict[str, str],
            ) -> tuple[int, list[tuple[str, str]], bytes]:
                fwd_headers: dict[str, str] = {}
                for k, v in self.headers.items():
                    kl = k.lower()
                    if kl in ("host", "connection", "accept-encoding", "content-length"):
                        continue
                    fwd_headers[k] = v
                fwd_headers["Host"] = f"127.0.0.1:{upstream_port}"
                fwd_headers["Accept-Encoding"] = "identity"
                if sess.get("token"):
                    fwd_headers["Authorization"] = f"Bearer {sess['token']}"
                if sess.get("cookie"):
                    existing_cookie = fwd_headers.get("Cookie", "").strip()
                    if existing_cookie and sess["cookie"] not in existing_cookie:
                        fwd_headers["Cookie"] = f"{sess['cookie']}; {existing_cookie}"
                    else:
                        fwd_headers["Cookie"] = sess["cookie"]

                conn = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=60)
                try:
                    conn.request(self.command, path, body=req_body, headers=fwd_headers)
                    resp = conn.getresponse()
                    data = resp.read()
                    return resp.status, list(resp.getheaders()), data
                except Exception as e:
                    msg = f"PrismGate 免密代理连接上游 {sid} (:{upstream_port}) 失败: {e}".encode("utf-8")
                    return 502, [("Content-Type", "text/plain; charset=utf-8")], msg
                finally:
                    conn.close()

            def do_GET(self) -> None:
                self._forward()

            def do_POST(self) -> None:
                self._forward()

            def do_PUT(self) -> None:
                self._forward()

            def do_PATCH(self) -> None:
                self._forward()

            def do_DELETE(self) -> None:
                self._forward()

            def do_HEAD(self) -> None:
                self._forward()

            def do_OPTIONS(self) -> None:
                self._forward()

        return _ProxyHandler
