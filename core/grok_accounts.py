# -*- coding: utf-8 -*-
"""Grok2API 本机管理员账号会话：内存令牌、脱敏列表与设备登录。"""
from __future__ import annotations

import http.client
import json
import re
import threading
import time
import uuid
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlencode

DEFAULT_PORT = 8010
_HOST = "127.0.0.1"
_ADMIN_USERNAME = "admin"
_ACCESS_COOKIE = "grok2api_admin_access"
_REFRESH_COOKIE = "grok2api_admin_refresh"
_API = "/api/admin/v1"
_LIST_PAGE_SIZE = 200
_TIMEOUT = 30.0
_IMPORT_TIMEOUT = 180.0
_ID_RE = re.compile(r"^[1-9][0-9]{0,19}$")
_SESSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PROVIDER_MAP = {
    "web": "web",
    "build": "build",
    "console": "console",
    "grok_web": "web",
    "grok_build": "build",
    "grok_console": "console",
}
_SECRET_KEYS = (
    "password",
    "sso",
    "token",
    "accessToken",
    "refreshToken",
    "access_token",
    "refresh_token",
    "cookie",
    "authorization",
    "email",
)


def _ok(**extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": True}
    result.update(extra)
    return result


def _fail(error: str) -> dict[str, Any]:
    return {"ok": False, "error": str(error or "请求失败")}


def _as_dict(payload: Any) -> dict[str, Any]:
    return payload if isinstance(payload, dict) else {}


def _json_or_empty(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_provider(raw: Any) -> str:
    return _PROVIDER_MAP.get(str(raw or "").strip().lower(), "")


def _account_label(name: Any, email: Any) -> str:
    display = str(name or "").strip()
    address = str(email or "").strip()
    if address and display and display != address and "@" not in display:
        return f"{display} · {address}"
    if address:
        return address
    if display:
        return display
    return "未命名账号"


def _fmt_number(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _quota_text(item: dict[str, Any]) -> str:
    quota = item.get("quota")
    if not isinstance(quota, dict):
        return "—"
    remaining = _fmt_number(quota.get("remaining"))
    limit = _fmt_number(quota.get("limit"))
    unit = str(quota.get("unit") or "").strip()
    status = str(quota.get("status") or "").strip()
    if remaining or (quota.get("limitKnown") and limit):
        text = f"剩 {remaining or '0'}"
        if quota.get("limitKnown") and limit:
            text += f"/{limit}"
        if unit:
            text += f" {unit}"
        if remaining in ("", "0") and limit in ("", "0"):
            return "额度未同步"
        return text
    if status == "waitingReset":
        return "等待额度重置"
    if status == "probing":
        return "正在探测额度"
    if status:
        return status
    return "—"


def _public_account(item: dict[str, Any]) -> dict[str, Any] | None:
    account_id = str(item.get("id") or "").strip()
    provider = _normalize_provider(item.get("provider"))
    if not account_id or not provider:
        return None
    auth_status = str(item.get("authStatus") or "").strip()
    needs_reauth = auth_status == "reauthRequired"
    if needs_reauth:
        status = "expired"
    elif auth_status == "active":
        status = "ok"
    elif auth_status:
        status = auth_status
    else:
        status = "unknown"
    linked_ids: list[str] = []
    linked_providers: list[str] = []
    for peer in item.get("linkedAccounts") or []:
        if not isinstance(peer, dict):
            continue
        peer_id = str(peer.get("id") or "").strip()
        peer_provider = _normalize_provider(peer.get("provider"))
        if peer_id and peer_provider:
            linked_ids.append(peer_id)
            linked_providers.append(peer_provider)
    linked_one = str(item.get("linkedAccountId") or "").strip()
    linked_one_provider = _normalize_provider(item.get("linkedProvider"))
    if linked_one and linked_one_provider and linked_one not in linked_ids:
        linked_ids.append(linked_one)
        linked_providers.append(linked_one_provider)
    return {
        "id": account_id,
        "label": _account_label(item.get("name"), item.get("email")),
        "provider": provider,
        "status": status,
        "enabled": bool(item.get("enabled")),
        "quota": _quota_text(item),
        "needs_reauth": needs_reauth,
        "linked_ids": linked_ids,
        "linked_providers": linked_providers,
    }


_QUOTA_MODE_LABELS = {
    "auto": "Auto",
    "fast": "Fast",
    "expert": "Expert",
    "heavy": "Heavy",
    "weekly": "周额度",
    "image": "生图",
    "image_pro": "生图",
    "video": "视频",
    "video_720p": "视频",
}


def _enrich_grouped_accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """用本地库补齐套餐和分模式额度。管理接口里的 remaining=0 不能代表真实窗口额度。"""
    try:
        from core.grok_adapter import _connect_ro, grok_db_path
    except Exception:
        return accounts
    path = grok_db_path()
    if not path:
        return accounts
    conn = None
    try:
        conn = _connect_ro(path)
        windows: dict[str, list[str]] = {}
        for row in conn.execute(
            "SELECT account_id, mode, remaining, total FROM account_quota_windows ORDER BY account_id, mode"
        ):
            total = row["total"]
            remaining = row["remaining"]
            try:
                total_n = float(total or 0)
            except (TypeError, ValueError):
                total_n = 0
            if total_n <= 0:
                continue
            mode = str(row["mode"] or "").strip().lower()
            label = _QUOTA_MODE_LABELS.get(mode, mode or "额度")
            windows.setdefault(str(row["account_id"]), []).append(
                f"{label} {int(remaining or 0)}/{int(total_n)}"
            )
        plans: dict[str, str] = {}
        usage: dict[str, str] = {}
        billed: set[str] = set()
        billing_cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(account_billing_snapshots)")}
        pct_col = "credit_usage_percent" if "credit_usage_percent" in billing_cols else "0 AS credit_usage_percent"
        for row in conn.execute(
            f"SELECT account_id, plan_name, plan_code, {pct_col} FROM account_billing_snapshots"
        ):
            account_id = str(row["account_id"])
            billed.add(account_id)
            plan = str(row["plan_name"] or row["plan_code"] or "").strip()
            if plan:
                plans[account_id] = plan
            try:
                pct = float(row["credit_usage_percent"] or 0)
            except (TypeError, ValueError, KeyError):
                pct = 0
            usage[account_id] = f"周额度 已用 {pct:g}%"
    except Exception:
        return accounts
    finally:
        if conn is not None:
            conn.close()
    for item in accounts:
        ids = [str(item.get("web_id") or ""), str(item.get("build_id") or ""), str(item.get("id") or "")]
        lines: list[str] = []
        plan = ""
        for account_id in ids:
            if not account_id:
                continue
            if not plan and plans.get(account_id):
                plan = plans[account_id]
            for line in windows.get(account_id) or []:
                if line not in lines:
                    lines.append(line)
        web_id = str(item.get("web_id") or "")
        build_id = str(item.get("build_id") or "")
        web_lines = list(windows.get(web_id) or [])
        build_lines = list(windows.get(build_id) or [])
        if not (
            web_lines
            or build_lines
            or plans.get(web_id)
            or plans.get(build_id)
            or usage.get(web_id)
            or usage.get(build_id)
            or web_id in billed
            or build_id in billed
        ):
            continue
        web_quota = " · ".join(web_lines) if web_lines else ("额度未同步" if web_id else "未接入")
        if build_lines:
            build_quota = " · ".join(build_lines)
        elif build_id:
            bits = [plans.get(build_id) or "", usage.get(build_id) or ""]
            build_quota = " · ".join(bit for bit in bits if bit) or ("已同步" if build_id in billed else "额度未同步")
        else:
            build_quota = "未接入"
        item["plan"] = plan
        item["quota_lines"] = lines
        item["web_quota"] = web_quota
        item["build_quota"] = build_quota
        item["quota"] = f"Web {web_quota}；Build {build_quota}"
    return accounts


def _group_accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {str(item.get("id") or ""): item for item in accounts if item.get("id")}
    used: set[str] = set()
    grouped: list[dict[str, Any]] = []
    for item in accounts:
        account_id = str(item.get("id") or "")
        if not account_id or account_id in used:
            continue
        if item.get("provider") == "console":
            continue
        members = [item]
        for peer_id in item.get("linked_ids") or []:
            peer = by_id.get(str(peer_id))
            if peer and peer.get("provider") in ("web", "build") and str(peer.get("id")) not in used:
                members.append(peer)
        web = next((row for row in members if row.get("provider") == "web"), None)
        build = next((row for row in members if row.get("provider") == "build"), None)
        primary = web or build or item
        for row in members:
            used.add(str(row.get("id") or ""))
        providers = [name for name, row in (("web", web), ("build", build)) if row]
        needs_reauth = bool((web or {}).get("needs_reauth")) or not web
        status = "ok"
        if needs_reauth:
            status = "expired" if web else "warn"
        elif any(row.get("status") not in ("ok", "active", "ready") for row in members):
            status = str(primary.get("status") or "unknown")
        grouped.append({
            "id": str(primary.get("id") or ""),
            "label": str(primary.get("label") or "未命名账号"),
            "provider": "web" if web else str(primary.get("provider") or "build"),
            "providers": providers,
            "web_id": str((web or {}).get("id") or ""),
            "build_id": str((build or {}).get("id") or ""),
            "status": status,
            "enabled": all(bool(row.get("enabled")) for row in members),
            "quota": str((web or build or primary).get("quota") or "—"),
            "plan": "",
            "quota_lines": [],
            "needs_reauth": needs_reauth,
            "has_profile": bool((web or {}).get("has_profile")),
            "browser_open": bool((web or {}).get("browser_open")),
            "web_ready": bool(web) and not bool(web.get("needs_reauth")),
            "build_ready": bool(build) and not bool(build.get("needs_reauth")),
        })
    return grouped


def _cookie_value(headers: list[tuple[str, str]], name: str) -> str:
    found = ""
    for key, value in headers:
        if key.lower() != "set-cookie":
            continue
        jar = SimpleCookie()
        try:
            jar.load(value)
        except Exception:
            continue
        morsel = jar.get(name)
        if morsel is not None:
            found = str(morsel.value or "")
    return found


def _upstream_error(status: int, body: dict[str, Any], fallback: str) -> str:
    # 上游错误可能含账号标识或原始输入，只返回本地提示。
    if status == 401:
        return "管理员登录已失效"
    if status == 429:
        return "请求过于频繁，请稍后重试"
    return fallback


def _parse_sse(raw: bytes) -> tuple[str, dict[str, Any]]:
    event = ""
    data_lines: list[str] = []
    complete: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None
    text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        if line.startswith(":"):
            continue
        if not line:
            if event == "complete" and data_lines:
                complete = _json_or_empty("\n".join(data_lines).encode("utf-8"))
            elif event == "error" and data_lines:
                error_payload = _json_or_empty("\n".join(data_lines).encode("utf-8"))
            event = ""
            data_lines = []
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if event == "complete" and data_lines:
        complete = _json_or_empty("\n".join(data_lines).encode("utf-8"))
    elif event == "error" and data_lines:
        error_payload = _json_or_empty("\n".join(data_lines).encode("utf-8"))
    if error_payload is not None:
        return "error", error_payload
    if complete is not None:
        return "complete", complete
    return "", {}


class GrokAccounts:
    """每个本地管理会话一份实例。管理员令牌和刷新 Cookie 只保存在内存。"""

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        self.port = int(port)
        self._lock = threading.RLock()
        self._access_token = ""
        self._refresh_token = ""

    def dispatch(self, action: str, payload: dict) -> dict:
        data = _as_dict(payload)
        name = str(action or "").strip()
        handlers = {
            "login": self._login,
            "logout": self._logout,
            "list": self._list,
            "device-start": self._device_start,
            "device-poll": self._device_poll,
            "import": self._import,
            "toggle": self._toggle,
            "refresh": self._refresh_account,
            "enable-build": self._enable_build,
            "web-login-start": self._web_login_start,
            "web-login-poll": self._web_login_poll,
            "web-login-cancel": self._web_login_cancel,
            "build-sync": self._build_sync,
            "delete": self._delete_account,
        }
        handler = handlers.get(name)
        if handler is None:
            return _fail("未知操作")
        try:
            with self._lock:
                result = handler(data)
        except OSError:
            return _fail("无法连接 Grok 管理服务")
        except Exception:
            return _fail("Grok 账号操作失败")
        return self._sanitize_result(result, data)

    def _sanitize_result(self, result: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        secrets = [
            self._access_token,
            self._refresh_token,
            str(payload.get("password") or ""),
            str(payload.get("sso") or ""),
            str(result.get("sso") or ""),
        ]
        cleaned = dict(result)
        error = cleaned.get("error")
        if isinstance(error, str):
            text = error
            for secret in secrets:
                if secret and secret in text:
                    text = text.replace(secret, "***")
            cleaned["error"] = text
        for key in list(cleaned):
            if key.lower() in {item.lower() for item in _SECRET_KEYS}:
                cleaned.pop(key, None)
        return cleaned

    def _clear_session(self) -> None:
        self._access_token = ""
        self._refresh_token = ""

    def _http(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = _TIMEOUT,
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        conn = http.client.HTTPConnection(_HOST, self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, list(resp.getheaders()), raw
        finally:
            conn.close()

    def _json_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if extra:
            headers.update(extra)
        return headers

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = self._json_headers(extra)
        if self._access_token:
            headers["Authorization"] = "Bearer " + self._access_token
        return headers

    def _store_tokens(self, body: dict[str, Any], headers: list[tuple[str, str]]) -> bool:
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else data
        access = str(tokens.get("accessToken") or "").strip()
        if not access:
            access = _cookie_value(headers, _ACCESS_COOKIE).strip()
        refresh = _cookie_value(headers, _REFRESH_COOKIE).strip()
        if not access:
            return False
        self._access_token = access
        if refresh:
            self._refresh_token = refresh
        return True

    def _refresh_session(self) -> bool:
        if not self._refresh_token:
            self._clear_session()
            return False
        headers = self._json_headers({"Cookie": f"{_REFRESH_COOKIE}={self._refresh_token}"})
        status, resp_headers, raw = self._http(
            "POST",
            f"{_API}/auth/refresh",
            body=b"{}",
            headers=headers,
        )
        body = _json_or_empty(raw)
        if status != 200 or not self._store_tokens(body, resp_headers):
            self._clear_session()
            return False
        return True

    def _authed(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = _TIMEOUT,
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        req_headers = self._auth_headers(headers)
        status, resp_headers, raw = self._http(
            method, path, body=body, headers=req_headers, timeout=timeout
        )
        if status != 401:
            return status, resp_headers, raw
        if not self._refresh_session():
            return status, resp_headers, raw
        req_headers = self._auth_headers(headers)
        return self._http(method, path, body=body, headers=req_headers, timeout=timeout)

    def _require_login(self) -> dict[str, Any] | None:
        if self._access_token:
            return None
        return _fail("请先登录本机管理员")

    def _login(self, payload: dict[str, Any]) -> dict[str, Any]:
        password = str(payload.get("password") or "")
        if not password:
            return _fail("请输入本机管理员密码")
        body = json.dumps(
            {"username": str(payload.get("username") or _ADMIN_USERNAME), "password": password},
            ensure_ascii=False,
        ).encode("utf-8")
        status, headers, raw = self._http(
            "POST",
            f"{_API}/auth/login",
            body=body,
            headers=self._json_headers(),
        )
        parsed = _json_or_empty(raw)
        if status != 200 or not self._store_tokens(parsed, headers):
            self._clear_session()
            if status == 401:
                return _fail("管理员密码不正确")
            return _fail(_upstream_error(status, parsed, "管理员登录失败"))
        return _ok()

    def _logout(self, _payload: dict[str, Any]) -> dict[str, Any]:
        refresh = self._refresh_token
        self._clear_session()
        if not refresh:
            return _ok()
        try:
            self._http(
                "POST",
                f"{_API}/auth/logout",
                body=b"{}",
                headers=self._json_headers({"Cookie": f"{_REFRESH_COOKIE}={refresh}"}),
            )
        except OSError:
            pass
        return _ok()

    def _list(self, _payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        accounts: list[dict[str, Any]] = []
        page = 1
        total = None
        while True:
            query = urlencode({"page": page, "pageSize": _LIST_PAGE_SIZE})
            status, _headers, raw = self._authed("GET", f"{_API}/accounts?{query}")
            parsed = _json_or_empty(raw)
            if status != 200:
                return _fail(_upstream_error(status, parsed, "读取账号失败"))
            data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
            items = data.get("items") if isinstance(data.get("items"), list) else []
            for item in items:
                if isinstance(item, dict):
                    public = _public_account(item)
                    if public:
                        if public.get("provider") == "web":
                            from core.grok_web_login import manager

                            public["has_profile"] = manager().has_profile(public["id"])
                            public["browser_open"] = manager().browser_open(public["id"])
                        accounts.append(public)
            try:
                total = int(data.get("total"))
            except (TypeError, ValueError):
                total = len(accounts)
            if not items or len(accounts) >= total or page >= 50:
                break
            page += 1
        grouped = _enrich_grouped_accounts(_group_accounts(accounts))
        try:
            from core.grok_web_login import manager

            manager().cleanup_stale_profiles(
                [str(item.get("id") or "") for item in accounts if item.get("provider") == "web"]
            )
        except Exception:
            pass
        result = _ok(accounts=grouped, raw_accounts=accounts)
        result.update(self._channel_state())
        return result

    def _device_start(self, _payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        status, _headers, raw = self._authed(
            "POST",
            f"{_API}/accounts/device/start",
            body=b"{}",
        )
        parsed = _json_or_empty(raw)
        if status not in (200, 201):
            return _fail(_upstream_error(status, parsed, "启动设备登录失败"))
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        session_id = str(data.get("sessionId") or "").strip()
        user_code = str(data.get("userCode") or "").strip()
        verification_url = str(
            data.get("verificationUriComplete") or data.get("verificationUri") or ""
        ).strip()
        try:
            interval = int(data.get("intervalSeconds") or 0)
        except (TypeError, ValueError):
            interval = 0
        if not session_id or not user_code:
            return _fail("设备登录返回无效")
        return _ok(
            session_id=session_id,
            user_code=user_code,
            verification_url=verification_url,
            interval=interval if interval > 0 else 5,
        )

    def _device_poll(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        session_id = str(payload.get("session_id") or "").strip()
        if not _SESSION_RE.match(session_id):
            return _fail("设备登录会话无效")
        status, _headers, raw = self._authed(
            "POST",
            f"{_API}/accounts/device/{session_id}/poll",
            body=b"{}",
        )
        parsed = _json_or_empty(raw)
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        poll_status = str(data.get("status") or "").strip()
        if status in (200, 202) and poll_status in ("pending", ""):
            if status == 202 or poll_status == "pending":
                return _ok(status="pending")
        if status == 200 and poll_status in ("succeeded", "syncFailed"):
            return _ok(status=poll_status)
        if status in (404, 410) or poll_status in ("expired", "denied"):
            return _ok(status="expired")
        if status == 429:
            return _ok(status="pending")
        if status != 200:
            return _fail(_upstream_error(status, parsed, "设备登录轮询失败"))
        if poll_status == "pending":
            return _ok(status="pending")
        return _fail("设备登录轮询失败")

    def _import(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        provider = _normalize_provider(payload.get("provider"))
        sso = str(payload.get("sso") or "").strip()
        if provider not in ("web", "console") or not sso:
            return _fail("导入参数无效")
        path = f"{_API}/accounts/{provider}/import"
        boundary = "----PrismGateGrok" + uuid.uuid4().hex
        filename = "sso.txt"
        file_body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'
            "Content-Type: text/plain; charset=utf-8\r\n\r\n"
            f"{sso}\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        status, _headers, raw = self._authed(
            "POST",
            path,
            body=file_body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Accept": "text/event-stream",
            },
            timeout=_IMPORT_TIMEOUT,
        )
        if status == 401:
            return _fail("管理员登录已失效")
        kind, event = _parse_sse(raw)
        if kind == "error":
            return _fail("导入账号失败，请检查授权是否有效")
        if status not in (200, 201) and kind != "complete":
            return _fail(_upstream_error(status, _json_or_empty(raw), "导入账号失败"))
        if kind != "complete":
            return _fail("导入账号失败")
        created = int(event.get("created") or 0)
        updated = int(event.get("updated") or 0)
        failed = int(event.get("failed") or 0)
        if event.get("syncFailed"):
            return _fail("授权已保存，但账号同步失败，请检查账号状态")
        if failed or created + updated <= 0:
            return _fail("导入账号失败")
        return _ok(created=created, updated=updated, skipped=int(event.get("skipped") or 0))

    def _account_id(self, payload: dict[str, Any]) -> str:
        account_id = str(payload.get("id") or "").strip()
        return account_id if _ID_RE.match(account_id) else ""

    def _get_account(self, account_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        status, _headers, raw = self._authed("GET", f"{_API}/accounts/{account_id}")
        parsed = _json_or_empty(raw)
        if status != 200:
            return None, _fail(_upstream_error(status, parsed, "读取账号失败"))
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        if not data:
            return None, _fail("读取账号失败")
        return data, None

    def _toggle(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        account_id = self._account_id(payload)
        if not account_id or "enabled" not in payload:
            return _fail("账号参数无效")
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            return _fail("账号参数无效")
        targets = self._related_account_ids(account_id)
        last_error = ""
        updated = 0
        for target_id in targets:
            body = json.dumps({"enabled": enabled}).encode("utf-8")
            status, _headers, raw = self._authed(
                "PATCH",
                f"{_API}/accounts/{target_id}",
                body=body,
            )
            parsed = _json_or_empty(raw)
            if status != 200:
                last_error = _upstream_error(status, parsed, "更新账号失败")
                continue
            updated += 1
        if not updated:
            return _fail(last_error or "更新账号失败")
        return _ok()

    def _delete_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        account_id = self._account_id(payload)
        if not account_id:
            return _fail("账号参数无效")
        account, error = self._get_account(account_id)
        if error:
            return error
        provider = str((account or {}).get("provider") or "").strip()
        public = _public_account(account or {})
        web_id = account_id
        if public and public.get("provider") == "build":
            linked = [str(item) for item in (public.get("linked_ids") or [])]
            web_id = next((item for item in linked if item), account_id)
            provider = "grok_build"
        body = json.dumps({
            "provider": provider or "grok_web",
            "linkedDeleteTargets": ["grok_build"] if (provider or "grok_web") == "grok_web" else ["grok_web"],
        }).encode("utf-8")
        status, _headers, raw = self._authed(
            "DELETE",
            f"{_API}/accounts/{account_id}",
            body=body,
        )
        parsed = _json_or_empty(raw)
        if status != 200:
            return _fail(_upstream_error(status, parsed, "删除账号失败"))
        from core.grok_web_login import manager

        if public and public.get("provider") == "web":
            manager().forget_profile(account_id)
        elif web_id and web_id != account_id:
            manager().forget_profile(web_id)
        return _ok(deleted=True, account_id=account_id)

    def _refresh_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        account_id = self._account_id(payload)
        if not account_id:
            return _fail("账号参数无效")
        account, error = self._get_account(account_id)
        if error:
            return error
        targets = self._related_account_ids(account_id, account)
        refreshed = 0
        last_error = ""
        for target_id in targets:
            target = account if target_id == account_id else None
            if target is None:
                target, target_error = self._get_account(target_id)
                if target_error:
                    last_error = str(target_error.get("error") or "读取账号失败")
                    continue
            provider = _normalize_provider((target or {}).get("provider"))
            if provider == "build":
                path = f"{_API}/accounts/{target_id}/refresh-token"
                fallback = "刷新账号凭据失败"
            elif provider in ("web", "console"):
                path = f"{_API}/accounts/{target_id}/refresh-quota"
                fallback = "刷新账号额度失败"
            else:
                last_error = "账号来源无效"
                continue
            status, _headers, raw = self._authed("POST", path, body=b"{}")
            parsed = _json_or_empty(raw)
            if status != 200:
                last_error = _upstream_error(status, parsed, fallback)
                continue
            refreshed += 1
            if provider == "build":
                quota_status, _quota_headers, quota_raw = self._authed(
                    "POST",
                    f"{_API}/accounts/{target_id}/refresh-quota",
                    body=b"{}",
                )
                if quota_status not in (200, 404, 405):
                    last_error = _upstream_error(quota_status, _json_or_empty(quota_raw), "刷新账号额度失败")
        if not refreshed:
            return _fail(last_error or "刷新账号失败")
        return _ok()

    def _related_account_ids(self, account_id: str, account: dict[str, Any] | None = None) -> list[str]:
        ids = [account_id]
        public = _public_account(account or {}) if account else None
        if public is None:
            fetched, _error = self._get_account(account_id)
            public = _public_account(fetched or {}) if fetched else None
        for peer_id in (public or {}).get("linked_ids") or []:
            peer = str(peer_id or "").strip()
            if peer and peer not in ids and _ID_RE.match(peer):
                ids.append(peer)
        return ids

    def _channel_state(self) -> dict[str, Any]:
        from core.grok_adapter import CHANNEL_PREFIX, account_summary, enabled_channels
        from core.grok_channels import managed_build_enabled

        summary = account_summary()
        channels = enabled_channels()
        return {
            "channels": [CHANNEL_PREFIX[ch] for ch in channels],
            "build_enabled": "build" in channels or managed_build_enabled(),
            "key_allows": summary.get("key_allows") or {},
            "by_channel": summary.get("by_channel") or {},
        }

    def _ensure_client_key_scopes(self, channels: tuple[str, ...] | list[str]) -> dict[str, Any]:
        from core.grok_adapter import CHANNEL_PROVIDER

        wanted = []
        for channel in channels:
            provider = CHANNEL_PROVIDER.get(str(channel))
            if provider and provider not in wanted:
                wanted.append(provider)
        if "grok_web" not in wanted:
            wanted.insert(0, "grok_web")
        status, _headers, raw = self._authed("GET", f"{_API}/client-keys?page=1&pageSize=50")
        parsed = _json_or_empty(raw)
        if status != 200:
            return _fail(_upstream_error(status, parsed, "读取客户端密钥失败"))
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        items = data.get("items") if isinstance(data.get("items"), list) else []
        target = None
        for item in items:
            if isinstance(item, dict) and str(item.get("name") or "") == "PrismGate Web":
                target = item
                break
        if target is None and items and isinstance(items[0], dict):
            target = items[0]
        if not target:
            return _fail("未找到本机客户端密钥")
        key_id = str(target.get("id") or "").strip()
        if not key_id:
            return _fail("客户端密钥无效")
        current = [str(x) for x in (target.get("providerScope") or []) if str(x)]
        merged = list(dict.fromkeys(current + wanted))
        if set(merged) == set(current) and current:
            return _ok(provider_scope=merged)
        body = json.dumps({"providerScope": merged}).encode("utf-8")
        status, _headers, raw = self._authed("PATCH", f"{_API}/client-keys/{key_id}", body=body)
        parsed = _json_or_empty(raw)
        if status != 200:
            return _fail(_upstream_error(status, parsed, "更新客户端密钥范围失败"))
        return _ok(provider_scope=merged)

    def _enable_build(self, _payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        from core.grok_adapter import enabled_channels
        from core.grok_channels import enable_build

        saved = enable_build()
        scoped = self._ensure_client_key_scopes(enabled_channels())
        if not scoped.get("ok"):
            return scoped
        state = self._channel_state()
        state.update(saved)
        return _ok(**state)

    def _web_login_start(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        from core.grok_web_login import manager

        account_id = self._account_id(payload) if payload.get("id") else ""
        if payload.get("id") and not account_id:
            return _fail("账号参数无效")
        started = manager().start(account_id)
        if not started.get("ok"):
            return _fail(str(started.get("error") or "无法打开网页登录"))
        session_id = str(started.get("session_id") or "")
        return _ok(
            session_id=session_id,
            status="pending",
            account_id=started.get("account_id") or account_id,
            reused=bool(started.get("reused")),
        )

    def _web_login_poll(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        from core.grok_web_login import manager

        session_id = str(payload.get("session_id") or "").strip()
        snap = manager().snapshot(session_id)
        if snap.get("web_imported"):
            polled = {"ok": True, "status": "captured", "account_id": snap.get("account_id") or ""}
        else:
            polled = manager().poll(session_id)
        if not polled.get("ok"):
            return _fail(str(polled.get("error") or "网页登录轮询失败"))
        status = str(polled.get("status") or "")
        web_ready = bool(snap.get("web_imported"))
        account_id = str(snap.get("account_id") or polled.get("account_id") or "")
        imported = {"created": snap.get("created"), "updated": snap.get("updated")}
        if status == "captured" and not web_ready:
            token = str(polled.get("sso") or "").strip()
            before = {
                str(item.get("id") or "")
                for item in (self._list({}).get("raw_accounts") or [])
                if isinstance(item, dict) and item.get("provider") == "web"
            }
            imported = self._import({"provider": "web", "sso": token})
            if not imported.get("ok"):
                return imported
            account_id = self._resolve_web_account_id(str(polled.get("account_id") or "").strip(), before)
            if not account_id:
                return _fail("网页登录已完成，但未能识别账号")
            manager().bind(session_id, account_id, keep_open=True)
            manager().remember(
                session_id,
                web_imported=True,
                account_id=account_id,
                created=imported.get("created"),
                updated=imported.get("updated"),
            )
            web_ready = True
        elif status in ("expired", "cancelled") and not web_ready:
            return _ok(status=status)
        snap = manager().snapshot(session_id)
        device_session = str(snap.get("device_session_id") or "")
        build_ready = bool(account_id) and self._web_has_build(account_id)
        device_status = "pending"
        build_error = ""
        if web_ready and account_id and not build_ready:
            if not device_session:
                started_device = self._start_build_device_for_session(session_id, account_id)
                if started_device.get("ok"):
                    snap = manager().snapshot(session_id)
                    device_session = str(snap.get("device_session_id") or "")
                else:
                    build_error = str(started_device.get("error") or "无法开始 Build 授权")
            if device_session:
                interval = max(5, int(snap.get("interval") or 5))
                last_poll = float(snap.get("last_device_poll") or 0)
                if time.time() - last_poll >= interval:
                    manager().remember(session_id, last_device_poll=time.time())
                    device_poll = self._device_poll({"session_id": device_session})
                    device_status = str(device_poll.get("status") or "")
                    if device_poll.get("ok") and device_status in ("succeeded", "syncFailed"):
                        build_ready = self._web_has_build(account_id)
                    elif device_status == "expired":
                        manager().remember(
                            session_id,
                            device_session_id="",
                            user_code="",
                            verification_url="",
                            last_device_poll=0,
                        )
                        device_session = ""
                        build_error = "Build 授权已过期，正在重新打开授权页"
        if web_ready and build_ready:
            if account_id:
                manager().bind(session_id, account_id, keep_open=False)
            return _ok(
                status="succeeded",
                created=imported.get("created"),
                updated=imported.get("updated"),
                account_id=account_id,
                build_linked=True,
            )
        pending = _ok(
            status="pending",
            web_ready=web_ready,
            account_id=account_id,
            needs_device=bool(device_session),
            device_session_id=device_session,
            user_code=snap.get("user_code"),
            verification_url=snap.get("verification_url"),
            interval=snap.get("interval") or 5,
        )
        if build_error:
            pending["build_error"] = build_error
        return pending

    def _resolve_web_account_id(self, hinted: str, before: set[str]) -> str:
        after = [
            item for item in (self._list({}).get("raw_accounts") or [])
            if isinstance(item, dict) and item.get("provider") == "web"
        ]
        created_ids = [str(item.get("id") or "") for item in after if str(item.get("id") or "") not in before]
        if len(created_ids) == 1:
            return created_ids[0]
        if hinted and _ID_RE.match(hinted):
            return hinted
        if len(after) == 1:
            return str(after[0].get("id") or "")
        return ""

    def _web_has_build(self, web_id: str) -> bool:
        rows = [item for item in (self._list({}).get("raw_accounts") or []) if isinstance(item, dict)]
        by_id = {str(item.get("id") or ""): item for item in rows}
        item = by_id.get(str(web_id))
        if not item:
            return False
        if "build" in [str(peer) for peer in (item.get("linked_providers") or [])]:
            return True
        for peer_id in item.get("linked_ids") or []:
            peer = by_id.get(str(peer_id))
            if peer and peer.get("provider") == "build":
                return True
        return False

    def _ensure_build_for_web(self, web_id: str) -> dict[str, Any]:
        if self._web_has_build(web_id):
            return _ok(build_linked=True)
        device = self._start_build_device(web_id)
        if device.get("ok"):
            device["build_linked"] = False
            device["needs_device"] = True
            return device
        return _fail(str(device.get("error") or "Web 已接入，但同步 Build 失败"))

    def _start_build_device_for_session(self, session_id: str, web_id: str) -> dict[str, Any]:
        started = self._start_build_device(web_id)
        if not started.get("ok"):
            return started
        from core.grok_web_login import manager

        manager().remember(
            session_id,
            device_session_id=str(started.get("session_id") or ""),
            user_code=str(started.get("user_code") or ""),
            verification_url=str(started.get("verification_url") or ""),
            interval=int(started.get("interval") or 5),
            last_device_poll=0,
        )
        return started

    def _start_build_device(self, web_id: str) -> dict[str, Any]:
        started = self._device_start({})
        if not started.get("ok"):
            return started
        from core.grok_web_login import manager

        opened = manager().open_url(web_id, str(started.get("verification_url") or ""))
        if not opened.get("ok"):
            started["browser_error"] = opened.get("error")
        return started

    def _build_sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        account_id = self._account_id(payload)
        if not account_id:
            return _fail("账号参数无效")
        return self._ensure_build_for_web(account_id)

    def _convert_web_to_build(self, web_id: str) -> dict[str, Any]:
        if not _ID_RE.match(str(web_id or "")):
            return _fail("账号参数无效")
        body = json.dumps({"ids": [str(web_id)], "strategy": "missing"}).encode("utf-8")
        status, _headers, raw = self._authed(
            "POST",
            f"{_API}/accounts/web/convert-to-build",
            body=body,
            headers={"Accept": "text/event-stream"},
            timeout=_IMPORT_TIMEOUT,
        )
        if status == 401:
            return _fail("管理员登录已失效")
        kind, event = _parse_sse(raw)
        if kind == "error":
            return _fail("Web 已接入，但同步 Build 失败")
        if kind != "complete":
            return _fail(_upstream_error(status, _json_or_empty(raw), "Web 已接入，但同步 Build 失败"))
        failed = int((event or {}).get("failed") or 0)
        created = int((event or {}).get("created") or 0)
        linked = int((event or {}).get("linked") or 0)
        skipped = int((event or {}).get("skipped") or 0)
        if failed:
            return _fail("Web 已接入，但 Build 需要在浏览器中完成设备授权")
        if created + linked > 0 or skipped > 0:
            return _ok()
        return _fail("Web 已接入，但同步 Build 失败")

    def _web_login_cancel(self, payload: dict[str, Any]) -> dict[str, Any]:
        denied = self._require_login()
        if denied:
            return denied
        from core.grok_web_login import manager

        manager().cancel(str(payload.get("session_id") or "").strip())
        return _ok(status="cancelled")
