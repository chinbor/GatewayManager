"""用发布包的 Grok2API 和本仓控制台实测管理员会话。仅创建临时空库。"""
import json
import secrets
import sys
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app
from core import admin_auth
from core.grok_accounts import GrokAccounts
from core.grok_admin_http import GrokAdminSessions
from gateways.Grok2API.smoke import verify_archive


def verify_admin(port, password, directory):
    managed = {}
    sessions = GrokAdminSessions(lambda: GrokAccounts(port=port), lambda auto: managed.copy())
    with patch.object(app, "_GROK_SESSIONS", sessions), ThreadingHTTPServer(
        ("127.0.0.1", 0), app.ManagerRequestHandler
    ) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()

        def post(action, cookie="", body=None, expected=200):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=8)
            try:
                conn.request("POST", "/api/grok-accounts/" + action, json.dumps(body or {}), {
                    "Content-Type": "application/json", "Cookie": cookie,
                    "Origin": f"http://127.0.0.1:{server.server_port}"})
                response = conn.getresponse()
                data = response.read()
                if response.status != expected or password.encode() in data or (
                    managed and managed["password"].encode() in data
                ):
                    raise RuntimeError(f"{action} failed, HTTP {response.status}")
                return json.loads(data), response.getheader("Set-Cookie", "").split(";")[0]
            finally:
                conn.close()
        try:
            post("list", expected=401)
            result, cookie = post("login", body={"password": password})
            assert result == {"ok": True} and cookie
            listed = post("list", cookie)[0]
            assert listed.get("ok") is True
            assert listed.get("accounts") == []
            post("list", expected=401)
            assert post("logout", cookie)[0]["ok"]
            post("list", cookie, expected=401)
            managed.update(username="prism-test-admin", password=secrets.token_urlsafe(24))
            assert admin_auth.sync_grok_admin(directory, managed)
            assert admin_auth.grok_admin_state(directory, managed)["synced"]
            assert not admin_auth.sync_grok_admin(directory, managed)
            result, cookie = post("list", body={"auto_login": True})
            assert result["ok"] and cookie
            assert post("logout", cookie)[0]["ok"]
            result, cookie = post("login", body={"password": managed["password"]})
            assert result["ok"] and cookie
            post("logout", cookie)
            print("PASS PrismGate -> Grok2API unified credentials, automatic and manual login, isolation, logout")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    verify_archive(sys.argv[1], verify_admin)
