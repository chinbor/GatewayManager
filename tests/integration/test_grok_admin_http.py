import json
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app
from core.grok_admin_http import GrokAdminSessions


class FakeAdmin:
    def dispatch(self, action, payload):
        if action == "login":
            self.label = payload["password"]
        if action == "list":
            return {"ok": True, "accounts": [{"id": "1", "label": self.label, "raw": "sensitive"}]}
        if action == "import":
            raise RuntimeError("sensitive")
        return {"ok": True, "token": "sensitive", "status": "succeeded"}


class GrokAdminHttpTests(unittest.TestCase):
    def setUp(self):
        self.sessions = GrokAdminSessions(FakeAdmin)
        self.enterContext(patch.object(app, "_GROK_SESSIONS", self.sessions))
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.ManagerRequestHandler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def request(self, action, cookie="", payload=None, status=200, **headers):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            defaults = {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json", "Cookie": cookie}
            conn.request("POST", "/api/grok-accounts/" + action,
                         json.dumps({} if payload is None else payload), defaults | headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            body = response.read()
            self.assertNotIn(b"sensitive", body)
            return json.loads(body), response.getheader("Set-Cookie", "").split(";")[0]
        finally:
            conn.close()

    def test_origin_method_payload_and_session_guards(self):
        self.request("list", status=401)
        self.request("login", status=403, Origin="https://external.invalid")
        self.request("login", status=403, Host="external.invalid")
        self.request("login", status=415, **{"Content-Type": "text/plain"})
        self.request("login", status=400, payload=[])
        self.request("login", status=413, payload={"password": "x" * 65536})
        self.request("export", status=404)

    def test_session_isolation_expiry_and_logout(self):
        _, a = self.request("login", payload={"password": "first"})
        _, b = self.request("login", payload={"password": "second"})
        self.assertNotEqual(a, b)
        for cookie, expected in ((a, "first"), (b, "second")):
            response, _ = self.request("list", cookie)
            self.assertEqual(response["accounts"][0]["label"], expected)
        self.request("import", a, status=502)
        self.request("logout", a)
        self.request("list", a, status=401)
        self.request("list", b)
        with patch("core.grok_admin_http.time.monotonic", return_value=10**12):
            self.request("list", b, status=401)

    def test_mutations_refresh_only_grok_catalog(self):
        _, cookie = self.request("login", payload={"password": "test"})
        with patch("core.grok_admin_http.invalidate_models_cache") as invalidate:
            self.request("list", cookie)
            invalidate.assert_not_called()
            self.request("device-poll", cookie)
            invalidate.assert_called_once_with("grok2api")

    def test_auto_login_is_opt_in_and_revoked_on_settings_change(self):
        self.sessions._credentials = lambda automatic: {}
        self.request("list", payload={"auto_login": True}, status=401)
        self.sessions._credentials = lambda automatic: {"password": "managed"}
        self.request("list", status=401)
        response, cookie = self.request("list", payload={"auto_login": True})
        self.assertTrue(cookie)
        self.assertTrue(response["ok"])
        self.sessions.invalidate_all()
        self.request("list", cookie, status=401)
