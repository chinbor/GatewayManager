# -*- coding: utf-8 -*-
"""Grok 同账号自动续登：Web SSO 失效时用该账号自己的独立环境静默重登，并同步 Build。"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable

from core.grok_accounts import GrokAccounts
from core.grok_web_login import manager, profiles_root

_LOCK = threading.Lock()
_COOLDOWN_SEC = 1800.0
_POLL_TRIES = 8
_POLL_WAIT = 1.5


def _state_path() -> str:
    return os.path.join(profiles_root(), "heal.json")


def _read_state() -> dict[str, Any]:
    path = _state_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(data: dict[str, Any]) -> None:
    os.makedirs(profiles_root(), exist_ok=True)
    path = _state_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def heal_if_needed(credentials: Callable[[bool], dict[str, str]] | None) -> dict[str, Any]:
    if not credentials:
        return {"ok": False, "healed": 0}
    login = credentials(True)
    if not login:
        return {"ok": False, "healed": 0}
    if not _LOCK.acquire(blocking=False):
        return {"ok": True, "healed": 0, "busy": True}
    try:
        return _heal(login)
    finally:
        _LOCK.release()


def _heal(login: dict[str, str]) -> dict[str, Any]:
    client = GrokAccounts()
    if not client.dispatch("login", login).get("ok"):
        return {"ok": False, "healed": 0}
    if manager().login_in_progress():
        client.dispatch("logout", {})
        return {"ok": True, "healed": 0, "busy": True}
    listed = client.dispatch("list", {})
    accounts = listed.get("raw_accounts") if listed.get("ok") else []
    healed = 0
    now = time.time()
    state = _read_state()
    stamps = state.get("last_attempt") if isinstance(state.get("last_attempt"), dict) else {}
    for item in accounts or []:
        if not isinstance(item, dict) or item.get("provider") != "web":
            continue
        web_id = str(item.get("id") or "")
        if not web_id or not item.get("needs_reauth"):
            continue
        if not manager().has_profile(web_id) or manager().browser_open(web_id):
            continue
        last = float(stamps.get(web_id) or 0)
        if now - last < _COOLDOWN_SEC:
            continue
        stamps[web_id] = now
        if _heal_one(client, web_id):
            healed += 1
    state["last_attempt"] = stamps
    _write_state(state)
    client.dispatch("logout", {})
    return {"ok": True, "healed": healed}


def _heal_one(client: GrokAccounts, web_id: str) -> bool:
    started = manager().start(web_id, headless=True)
    session_id = str(started.get("session_id") or "")
    if not started.get("ok") or not session_id:
        return False
    token = ""
    try:
        for _ in range(_POLL_TRIES):
            time.sleep(_POLL_WAIT)
            polled = manager().poll(session_id)
            if polled.get("status") == "captured":
                token = str(polled.get("sso") or "").strip()
                break
            if polled.get("status") == "expired" or not polled.get("ok"):
                break
        if not token:
            return False
        imported = client.dispatch("import", {"provider": "web", "sso": token})
        if not imported.get("ok"):
            return False
        client._convert_web_to_build(web_id)
        manager().bind(session_id, web_id)
        return True
    finally:
        manager().cancel(session_id)
        token = ""
