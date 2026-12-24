# -*- coding: utf-8 -*-
"""Grok Web 按账号隔离的独立浏览器登录：只在本机采集 SSO，不把 Cookie 回传给页面。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from typing import Any

from core.account_sync import _cdp_collect_cookies, _pick_free_port, find_profile_browser, find_system_chrome
from core.config import GATEWAYS_DIR

GROK_WEB_LOGIN_URL = "https://grok.com/"
_SSO_NAMES = ("sso", "sso-rw")
_HOST_MARKERS = ("grok.com", "x.ai")
_SESSION_TTL = 900.0
_ACCOUNT_RE = re.compile(r"^[1-9][0-9]{0,19}$")
_PROFILE_RE = re.compile(r"^(pending-[a-f0-9]{32}|acc-[1-9][0-9]{0,19})$")


def extract_sso_token(cookies: list[dict[str, Any]] | None) -> str:
    ranked: dict[str, str] = {}
    for item in cookies or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        value = str(item.get("value") or "").strip()
        domain = str(item.get("domain") or "").strip().lower()
        if name not in _SSO_NAMES or not value:
            continue
        if domain and not any(marker in domain for marker in _HOST_MARKERS):
            continue
        ranked[name] = value
    return ranked.get("sso") or ranked.get("sso-rw") or ""


def profiles_root() -> str:
    override = os.environ.get("PRISMGATE_GROK_PROFILES", "").strip()
    if override:
        return override
    return os.path.join(GATEWAYS_DIR, "Grok2API", "data", "web-profiles")


class GrokWebLogin:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def start(self, account_id: str = "", headless: bool = False, extra_urls: list[str] | None = None) -> dict[str, Any]:
        chrome = find_system_chrome()
        if not chrome:
            return {"ok": False, "error": "未找到 Chrome 或 Edge，无法打开网页登录"}
        self._gc()
        wanted = str(account_id or "").strip()
        if wanted and not _ACCOUNT_RE.match(wanted):
            return {"ok": False, "error": "账号参数无效"}
        urls = [GROK_WEB_LOGIN_URL]
        for item in extra_urls or []:
            url = str(item or "").strip()
            if url.startswith("https://") and url not in urls:
                urls.append(url)
        if not wanted:
            pending = self._pending_session()
            if pending:
                self._focus_session(pending, urls)
                return {
                    "ok": True,
                    "session_id": pending["session_id"],
                    "status": "pending",
                    "account_id": str(pending.get("account_id") or ""),
                    "reused": True,
                }
        profile_name = self._profile_name_for(wanted)
        existing = self._session_for_profile(profile_name)
        if existing:
            self._focus_session(existing, urls)
            return {
                "ok": True,
                "session_id": existing["session_id"],
                "status": "pending",
                "account_id": wanted or str(existing.get("account_id") or ""),
                "reused": True,
            }
        profile = os.path.join(profiles_root(), profile_name)
        os.makedirs(profile, exist_ok=True)
        alive, existing_port = find_profile_browser(profile)
        if alive and existing_port:
            session_id = uuid.uuid4().hex
            with self._lock:
                self._sessions[session_id] = {
                    "session_id": session_id,
                    "proc": None,
                    "port": existing_port,
                    "profile": profile,
                    "profile_name": profile_name,
                    "account_id": wanted,
                    "started_at": time.time(),
                }
            self._focus_session(self._sessions[session_id], urls)
            return {
                "ok": True,
                "session_id": session_id,
                "status": "pending",
                "account_id": wanted,
                "reused": True,
            }
        launched = self._launch(chrome, profile, profile_name, wanted, urls, headless)
        return launched

    def poll(self, session_id: str) -> dict[str, Any]:
        session = self._get(session_id)
        if not session:
            return {"ok": False, "error": "网页登录会话无效或已过期"}
        if not self._browser_alive(session):
            time.sleep(0.6)
            if not self._browser_alive(session):
                self.cancel(session_id)
                return {"ok": True, "status": "expired"}
        try:
            cookies = _cdp_collect_cookies(int(session["port"]))
        except Exception:
            return {"ok": True, "status": "pending"}
        token = extract_sso_token(cookies)
        if not token:
            return {"ok": True, "status": "pending"}
        return {
            "ok": True,
            "status": "captured",
            "sso": token,
            "account_id": str(session.get("account_id") or ""),
        }

    def open_url(self, account_id: str, url: str) -> dict[str, Any]:
        wanted = str(account_id or "").strip()
        target = str(url or "").strip()
        if not _ACCOUNT_RE.match(wanted) or not target.startswith("https://"):
            return {"ok": False, "error": "无法打开 Build 授权页"}
        chrome = find_system_chrome()
        if not chrome:
            return {"ok": False, "error": "未找到 Chrome 或 Edge，无法打开 Build 授权页"}
        profile_name = self._profile_name_for(wanted)
        profile = os.path.join(profiles_root(), profile_name)
        os.makedirs(profile, exist_ok=True)
        existing = self._session_for_profile(profile_name)
        if existing:
            self._focus_session(existing, [target])
            return {"ok": True, "session_id": existing["session_id"], "reused": True}
        alive, existing_port = find_profile_browser(profile)
        if alive and existing_port:
            session = {
                "session_id": uuid.uuid4().hex,
                "proc": None,
                "port": existing_port,
                "profile": profile,
                "profile_name": profile_name,
                "account_id": wanted,
                "started_at": time.time(),
            }
            with self._lock:
                self._sessions[session["session_id"]] = session
            self._focus_session(session, [target])
            return {"ok": True, "session_id": session["session_id"], "reused": True}
        launched = self._launch(chrome, profile, profile_name, wanted, [target], False)
        if not launched.get("ok"):
            return launched
        return {"ok": True, "session_id": launched.get("session_id"), "reused": False}

    def bind(self, session_id: str, account_id: str, keep_open: bool = False) -> dict[str, Any]:
        wanted = str(account_id or "").strip()
        if not _ACCOUNT_RE.match(wanted):
            return {"ok": False, "error": "账号参数无效"}
        if keep_open:
            session = self._get(session_id)
            if not session:
                self._write_index(wanted, f"acc-{wanted}")
                return {"ok": True, "account_id": wanted}
            session["account_id"] = wanted
            profile_name = str(session.get("profile_name") or "")
            if _PROFILE_RE.match(profile_name):
                self._write_index(wanted, profile_name)
            return {"ok": True, "account_id": wanted, "kept_open": True}
        session = self._pop(session_id)
        if not session:
            self._write_index(wanted, f"acc-{wanted}")
            return {"ok": True, "account_id": wanted}
        self._stop(session)
        source = str(session.get("profile") or "")
        target_name = f"acc-{wanted}"
        target = os.path.join(profiles_root(), target_name)
        if source and os.path.isdir(source) and os.path.abspath(source) != os.path.abspath(target):
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)
            try:
                os.replace(source, target)
            except OSError:
                target = source
                target_name = os.path.basename(source)
        self._write_index(wanted, target_name if _PROFILE_RE.match(target_name) else f"acc-{wanted}")
        self.finalize_profile(wanted)
        return {"ok": True, "account_id": wanted}

    def finalize_profile(self, account_id: str) -> str:
        wanted = str(account_id or "").strip()
        if not _ACCOUNT_RE.match(wanted):
            return ""
        target_name = f"acc-{wanted}"
        current = self._read_index().get(wanted) or target_name
        if current == target_name:
            if os.path.isdir(os.path.join(profiles_root(), target_name)):
                self._write_index(wanted, target_name)
            return target_name
        if self.browser_open(wanted):
            return current
        source = os.path.join(profiles_root(), current)
        target = os.path.join(profiles_root(), target_name)
        if os.path.isdir(source):
            if os.path.isdir(target) and os.path.abspath(source) != os.path.abspath(target):
                shutil.rmtree(target, ignore_errors=True)
            try:
                os.replace(source, target)
                current = target_name
            except OSError:
                return current
        elif os.path.isdir(target):
            current = target_name
        if _PROFILE_RE.match(current):
            self._write_index(wanted, current)
        return current

    def cleanup_stale_profiles(self, active_ids: list[str] | None = None) -> dict[str, Any]:
        root = profiles_root()
        os.makedirs(root, exist_ok=True)
        active = {str(item or "").strip() for item in (active_ids or []) if _ACCOUNT_RE.match(str(item or "").strip())}
        busy = self.login_in_progress()
        renamed = 0
        removed = 0
        for account_id in sorted(active):
            before = self._read_index().get(account_id)
            after = self.finalize_profile(account_id)
            if before and after and before != after:
                renamed += 1
        index = self._read_index()
        stale_ids = [account_id for account_id in index if account_id not in active]
        for account_id in stale_ids:
            index.pop(account_id, None)
        if stale_ids:
            path = self._index_path()
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"accounts": index}, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp, path)
        keep = set(index.values())
        keep.update(f"acc-{account_id}" for account_id in active)
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            name = str(session.get("profile_name") or "")
            if name:
                keep.add(name)
        try:
            names = os.listdir(root)
        except OSError:
            names = []
        for name in names:
            if name in ("index.json", "heal.json") or name.endswith(".tmp"):
                continue
            path = os.path.join(root, name)
            if not os.path.isdir(path):
                continue
            if name in keep:
                continue
            if busy and name.startswith("pending-"):
                continue
            if not (_PROFILE_RE.match(name) or name.startswith("acc-") or len(name) >= 16):
                continue
            shutil.rmtree(path, ignore_errors=True)
            if not os.path.isdir(path):
                removed += 1
        return {"ok": True, "renamed": renamed, "removed": removed}

    def remember(self, session_id: str, **fields: Any) -> None:
        session = self._get(session_id)
        if not session:
            return
        session.update(fields)

    def snapshot(self, session_id: str) -> dict[str, Any]:
        session = self._get(session_id)
        return dict(session) if session else {}

    def cancel(self, session_id: str) -> dict[str, Any]:
        session = self._pop(session_id)
        if session:
            self._stop(session)
        return {"ok": True, "status": "cancelled"}

    def login_in_progress(self) -> bool:
        self._gc()
        with self._lock:
            return bool(self._sessions)

    def cancel_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            self._stop(session)

    def forget_profile(self, account_id: str) -> None:
        wanted = str(account_id or "").strip()
        if not _ACCOUNT_RE.match(wanted):
            return
        profile_name = self._profile_name_for(wanted)
        session = self._session_for_profile(profile_name)
        if session:
            self.cancel(str(session.get("session_id") or ""))
        data = self._read_index()
        if wanted in data:
            data.pop(wanted, None)
            path = self._index_path()
            tmp = path + ".tmp"
            os.makedirs(profiles_root(), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"accounts": data}, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp, path)
        for name in {profile_name, f"acc-{wanted}"}:
            target = os.path.join(profiles_root(), name)
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)

    def has_profile(self, account_id: str) -> bool:
        name = self._read_index().get(str(account_id or "").strip())
        if not name:
            name = f"acc-{account_id}"
        return os.path.isdir(os.path.join(profiles_root(), name))

    def browser_open(self, account_id: str) -> bool:
        wanted = str(account_id or "").strip()
        profile_name = self._profile_name_for(wanted) if wanted else ""
        session = self._session_for_profile(profile_name)
        if not session:
            return False
        return self._browser_alive(session)

    def _launch(
        self,
        chrome: str,
        profile: str,
        profile_name: str,
        account_id: str,
        urls: list[str] | str,
        headless: bool,
    ) -> dict[str, Any]:
        port = _pick_free_port()
        cmd = [
            chrome,
            f"--user-data-dir={profile}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-mode",
            "--remote-allow-origins=*",
        ]
        if headless:
            cmd.extend(["--headless=new", "--disable-gpu"])
        for url in ([urls] if isinstance(urls, str) else list(urls or [])):
            if url:
                cmd.append(url)
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return {"ok": False, "error": "启动登录浏览器失败"}
        session_id = uuid.uuid4().hex
        with self._lock:
            self._sessions[session_id] = {
                "session_id": session_id,
                "proc": proc,
                "port": port,
                "profile": profile,
                "profile_name": profile_name,
                "account_id": account_id,
                "started_at": time.time(),
            }
        return {"ok": True, "session_id": session_id, "status": "pending", "account_id": account_id}

    def _browser_alive(self, session: dict[str, Any] | None) -> bool:
        if not session:
            return False
        proc = session.get("proc")
        if proc is None or proc.poll() is None:
            profile = str(session.get("profile") or "")
            if proc is None and profile:
                alive, port = find_profile_browser(profile)
                if alive and port:
                    session["port"] = port
                if alive:
                    return True
                debug_port = int(session.get("port") or 0)
                return debug_port > 0 and self._cdp_alive(debug_port)
            return True
        profile = str(session.get("profile") or "")
        if profile:
            alive, port = find_profile_browser(profile)
            if alive:
                if port:
                    session["port"] = port
                return True
        port = int(session.get("port") or 0)
        if port > 0 and self._cdp_alive(port):
            return True
        return False

    @staticmethod
    def _cdp_alive(port: int) -> bool:
        try:
            import urllib.request

            with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/json/version", timeout=1.5) as resp:
                return int(getattr(resp, "status", 200) or 200) == 200
        except Exception:
            return False

    def _focus_session(self, session: dict[str, Any], urls: list[str] | str) -> None:
        chrome = find_system_chrome()
        profile = str(session.get("profile") or "")
        if not chrome or not profile:
            return
        cmd = [chrome, f"--user-data-dir={profile}"]
        for url in ([urls] if isinstance(urls, str) else list(urls or [])):
            if url:
                cmd.append(url)
        try:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return

    def _profile_name_for(self, account_id: str) -> str:
        if account_id:
            mapped = self._read_index().get(account_id)
            if mapped and _PROFILE_RE.match(mapped):
                return mapped
            return f"acc-{account_id}"
        return f"pending-{uuid.uuid4().hex}"

    def _pending_session(self) -> dict[str, Any] | None:
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            profile_name = str(session.get("profile_name") or "")
            if not profile_name.startswith("pending-"):
                continue
            if session.get("account_id"):
                continue
            if not self._browser_alive(session):
                continue
            return dict(session)
        return None

    def _session_for_profile(self, profile_name: str) -> dict[str, Any] | None:
        with self._lock:
            for session in self._sessions.values():
                if session.get("profile_name") != profile_name:
                    continue
                if not self._browser_alive(session):
                    continue
                return dict(session)
        return None

    def _index_path(self) -> str:
        return os.path.join(profiles_root(), "index.json")

    def _read_index(self) -> dict[str, str]:
        path = self._index_path()
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError, UnicodeError):
            return {}
        accounts = data.get("accounts") if isinstance(data, dict) else {}
        if not isinstance(accounts, dict):
            return {}
        cleaned: dict[str, str] = {}
        for key, value in accounts.items():
            account_id = str(key or "").strip()
            profile = str(value or "").strip()
            if _ACCOUNT_RE.match(account_id) and _PROFILE_RE.match(profile):
                cleaned[account_id] = profile
        return cleaned

    def _write_index(self, account_id: str, profile_name: str) -> None:
        os.makedirs(profiles_root(), exist_ok=True)
        data = self._read_index()
        data[account_id] = profile_name
        path = self._index_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"accounts": data}, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)

    def _get(self, session_id: str) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        with self._lock:
            session = self._sessions.get(sid)
            if not session:
                return None
            if time.time() - float(session.get("started_at") or 0) > _SESSION_TTL:
                self._sessions.pop(sid, None)
            else:
                return session
        if session:
            self._stop(session)
        return None

    def _pop(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._sessions.pop(str(session_id or "").strip(), None)

    def _gc(self) -> None:
        now = time.time()
        expired: list[dict[str, Any]] = []
        with self._lock:
            for sid, session in list(self._sessions.items()):
                dead = not self._browser_alive(session)
                if dead or now - float(session.get("started_at") or 0) > _SESSION_TTL:
                    expired.append(self._sessions.pop(sid))
        for session in expired:
            self._stop(session)

    @staticmethod
    def _stop(session: dict[str, Any]) -> None:
        port = int(session.get("port") or 0)
        if port > 0:
            try:
                from core.account_sync import _cdp_close_browser

                _cdp_close_browser(port)
            except Exception:
                pass
        proc = session.get("proc")
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass


_MANAGER = GrokWebLogin()


def manager() -> GrokWebLogin:
    return _MANAGER
