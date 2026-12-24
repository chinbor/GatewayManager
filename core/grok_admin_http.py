"""本机 Grok 账号托管代理。每个控制台会话拥有独立的上游管理客户端。"""
import json
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie

from core.model_catalog import invalidate_models_cache


def _new_client():
    from core.grok_accounts import GrokAccounts
    return GrokAccounts()


class GrokAdminSessions:
    IDLE_SECONDS = 1800
    COOKIE = "pg_grok_session"
    ACTIONS = {
        "login", "logout", "list", "device-start", "device-poll", "import", "toggle", "refresh",
        "enable-build", "web-login-start", "web-login-poll", "web-login-cancel", "build-sync", "delete",
    }

    def __init__(self, factory=_new_client, credentials=None):
        self._factory = factory
        self._credentials = credentials
        self._lock = threading.Lock()
        self._sessions = {}

    def invalidate_all(self):
        with self._lock:
            self._sessions.clear()

    def _lookup(self, sid, remove=False):
        now = time.monotonic()
        with self._lock:
            for key, (_, expiry) in list(self._sessions.items()):
                if expiry <= now:
                    del self._sessions[key]
            client, _ = self._sessions.pop(sid, (None, None))
            if client and not remove:
                self._sessions[sid] = client, now + self.IDLE_SECONDS
            return client

    def _remember(self, sid, client):
        new_sid = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions.pop(sid, None)
            if len(self._sessions) >= 32:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[new_sid] = client, time.monotonic() + self.IDLE_SECONDS
        return new_sid

    def handle(self, handler, action):
        def reply(status, data, cookie=None):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            handler.send_response(status)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Cache-Control", "no-store")
            if cookie is not None:
                clear = "; Max-Age=0" if not cookie else ""
                handler.send_header("Set-Cookie", f"{self.COOKIE}={cookie}; Path=/api/grok-accounts/; HttpOnly; SameSite=Strict{clear}")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        def error(status, message):
            return reply(status, {"ok": False, "error": message})

        headers = handler.headers
        host = headers.get("Host", "").lower()
        port = handler.server.server_port
        if (host not in {f"127.0.0.1:{port}", f"localhost:{port}"}
                or headers.get("Origin") != f"http://{host}"
                or headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            return error(403, "仅允许本机控制台访问")
        if action not in self.ACTIONS:
            return error(404, "不支持的账号操作")
        if headers.get_content_type() != "application/json":
            return error(415, "只接受 JSON 请求")
        try:
            length = int(headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                return error(413, "请求长度超出限制")
            payload = json.loads(handler.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError
            cookies = SimpleCookie(headers.get("Cookie", ""))
            sid = cookies[self.COOKIE].value if self.COOKIE in cookies else ""
        except (CookieError, ValueError, RecursionError):
            return error(400, "请求格式错误")
        client = self._lookup(sid, remove=action == "logout")
        new_cookie = None
        if action == "list" and client is None and payload.get("auto_login") is True and self._credentials:
            login = self._credentials(True)
            if login:
                client = self._factory()
                if not client.dispatch("login", login).get("ok"):
                    return error(401, "统一凭据登录失败，请检查 PrismGate 后台密码设置")
                new_cookie = self._remember(sid, client)
        if action != "login" and client is None:
            return reply(401, {"ok": False, "error": "请登录本机 Grok 管理员"}, "" if action == "logout" else None)
        try:
            if action == "login":
                client = self._factory()
                credentials = self._credentials(False) if self._credentials else {}
                payload = {"username": credentials.get("username", "admin"), "password": payload.get("password")}
            result = client.dispatch(action, payload)
        except Exception:
            return reply(502, {"ok": False, "error": "无法连接 Grok2API，请检查网关状态"}, "" if action == "logout" else None)
        if action == "logout":
            return reply(200, {"ok": True}, "")
        if not result.get("ok"):
            return error(400, result.get("error") or "Grok 账号操作失败")
        if action == "login":
            return reply(200, {"ok": True}, self._remember(sid, client))
        data = {"ok": True}
        if action == "list":
            fields = (
                "id", "label", "provider", "providers", "web_id", "build_id", "status", "enabled",
                "quota", "quota_lines", "web_quota", "build_quota", "plan", "needs_reauth", "has_profile", "browser_open", "web_ready", "build_ready",
            )
            data["accounts"] = [{k: row[k] for k in fields if k in row} for row in result.get("accounts", [])]
            for key in ("channels", "build_enabled", "key_allows", "by_channel"):
                if key in result:
                    data[key] = result.get(key)
        elif action == "device-start":
            for key in ("session_id", "user_code", "verification_url", "interval"):
                data[key] = result.get(key)
        elif action == "device-poll":
            data["status"] = result.get("status")
        elif action == "web-login-start":
            data["session_id"] = result.get("session_id")
            data["status"] = result.get("status")
            data["account_id"] = result.get("account_id")
            data["reused"] = result.get("reused")
            if result.get("needs_device"):
                data["needs_device"] = True
                data["device_session_id"] = result.get("device_session_id")
                for key in ("user_code", "verification_url", "interval"):
                    data[key] = result.get(key)
            if result.get("build_error"):
                data["build_error"] = result.get("build_error")
        elif action in {"web-login-poll", "web-login-cancel"}:
            data["status"] = result.get("status")
            if result.get("web_ready") is not None:
                data["web_ready"] = result.get("web_ready")
            if result.get("build_linked") is not None:
                data["build_linked"] = result.get("build_linked")
            if result.get("needs_device"):
                data["needs_device"] = True
                data["device_session_id"] = result.get("device_session_id")
                for key in ("user_code", "verification_url", "interval"):
                    data[key] = result.get(key)
            if result.get("build_error"):
                data["build_error"] = result.get("build_error")
        elif action == "delete":
            data["deleted"] = bool(result.get("deleted"))
            data["account_id"] = result.get("account_id")
        elif action == "build-sync":
            data["build_linked"] = bool(result.get("build_linked"))
            if result.get("needs_device"):
                data["needs_device"] = True
                for key in ("session_id", "user_code", "verification_url", "interval"):
                    data[key] = result.get(key)
        elif action == "enable-build":
            for key in ("channels", "build_enabled", "key_allows", "by_channel"):
                if key in result:
                    data[key] = result.get(key)
        if action in {"toggle", "refresh", "import", "enable-build", "web-login-poll", "build-sync", "delete"} or data.get("status") in {"succeeded", "syncFailed"}:
            invalidate_models_cache("grok2api")
        return reply(200, data, new_cookie)
