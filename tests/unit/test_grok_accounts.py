# -*- coding: utf-8 -*-
"""GrokAccounts 离线测试：假上游覆盖登录、脱敏、设备登录、导入与 401 刷新。"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from core.grok_accounts import GrokAccounts

FAKE_PASSWORD = "fake-admin-pass-7788"
FAKE_SSO = "fake-sso-cookie-value-should-never-leak"
FAKE_EMAIL = "alice.secret@example.com"
ACCESS_1 = "access-token-one"
ACCESS_2 = "access-token-two"
REFRESH_1 = "refresh-token-one"
REFRESH_2 = "refresh-token-two"


class _FakeAdminHandler(BaseHTTPRequestHandler):
    password = FAKE_PASSWORD
    access_token = ACCESS_1
    refresh_token = REFRESH_1
    expire_access_once = False
    refresh_calls = 0
    login_calls = 0
    logout_calls = 0
    last_paths: list[str] = []
    last_import_provider = ""
    last_import_body = b""
    last_toggle = None
    last_refresh_path = ""
    last_delete = None
    device_polls = 0
    device_mode = "succeed"
    accounts = []

    def log_message(self, format, *args):
        return

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _json(self, status, payload, cookies=None):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def _sse(self, event, payload):
        raw = f"event: {event}\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _cookie(self, name):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return ""

    def _bearer(self):
        header = self.headers.get("Authorization") or ""
        if header.startswith("Bearer "):
            return header[7:]
        return ""

    def _require_access(self):
        token = self._bearer()
        if type(self).expire_access_once and token == ACCESS_1:
            type(self).expire_access_once = False
            self._json(401, {"error": {"code": "adminUnauthorized", "message": "管理员登录已失效"}})
            return False
        if token != type(self).access_token:
            self._json(401, {"error": {"code": "adminUnauthorized", "message": "管理员登录已失效"}})
            return False
        return True

    def do_GET(self):
        type(self).last_paths.append(self.path)
        parsed = urlparse(self.path)
        if parsed.path == "/api/admin/v1/accounts":
            if not self._require_access():
                return
            query = parse_qs(parsed.query)
            page = int((query.get("page") or ["1"])[0])
            size = int((query.get("pageSize") or ["20"])[0])
            items = list(type(self).accounts)
            start = (page - 1) * size
            chunk = items[start:start + size]
            self._json(200, {"data": {"items": chunk, "page": page, "pageSize": size, "total": len(items)}})
            return
        if parsed.path.startswith("/api/admin/v1/accounts/"):
            if not self._require_access():
                return
            account_id = parsed.path.rsplit("/", 1)[-1]
            for item in type(self).accounts:
                if str(item["id"]) == account_id:
                    self._json(200, {"data": item})
                    return
            self._json(404, {"error": {"code": "accountNotFound", "message": "账号不存在"}})
            return
        self._json(404, {"error": {"message": "missing"}})

    def do_POST(self):
        type(self).last_paths.append(self.path)
        body = self._read()
        parsed = urlparse(self.path)
        if parsed.path == "/api/admin/v1/auth/login":
            type(self).login_calls += 1
            payload = json.loads(body.decode("utf-8") or "{}")
            if payload.get("username") != "admin" or payload.get("password") != type(self).password:
                self._json(401, {"error": {"code": "invalidCredentials", "message": "管理员账号或密码错误"}})
                return
            type(self).access_token = ACCESS_1
            type(self).refresh_token = REFRESH_1
            self._json(
                200,
                {
                    "data": {
                        "admin": {"id": "1", "username": "admin"},
                        "tokens": {
                            "accessToken": ACCESS_1,
                            "accessTokenExpiresAt": "2099-01-01T00:00:00Z",
                            "refreshTokenExpiresAt": "2099-01-02T00:00:00Z",
                        },
                    }
                },
                cookies=[
                    f"grok2api_admin_access={ACCESS_1}; Path=/api/admin/v1; HttpOnly",
                    f"grok2api_admin_refresh={REFRESH_1}; Path=/api/admin/v1/auth; HttpOnly",
                ],
            )
            return
        if parsed.path == "/api/admin/v1/auth/refresh":
            type(self).refresh_calls += 1
            if self._cookie("grok2api_admin_refresh") != type(self).refresh_token:
                self._json(401, {"error": {"code": "invalidRefreshToken", "message": "刷新会话无效"}})
                return
            type(self).access_token = ACCESS_2
            type(self).refresh_token = REFRESH_2
            self._json(
                200,
                {
                    "data": {
                        "accessToken": ACCESS_2,
                        "accessTokenExpiresAt": "2099-01-01T00:00:00Z",
                        "refreshTokenExpiresAt": "2099-01-02T00:00:00Z",
                    }
                },
                cookies=[
                    f"grok2api_admin_access={ACCESS_2}; Path=/api/admin/v1; HttpOnly",
                    f"grok2api_admin_refresh={REFRESH_2}; Path=/api/admin/v1/auth; HttpOnly",
                ],
            )
            return
        if parsed.path == "/api/admin/v1/auth/logout":
            type(self).logout_calls += 1
            self._json(200, {"data": {"loggedOut": True}})
            return
        if not self._require_access():
            return
        if parsed.path == "/api/admin/v1/accounts/device/start":
            self._json(
                201,
                {
                    "data": {
                        "sessionId": "sess-demo-1",
                        "userCode": "WDJB-MJHT",
                        "verificationUri": "https://accounts.x.ai/oauth2/device",
                        "verificationUriComplete": "https://accounts.x.ai/oauth2/device?user_code=WDJB-MJHT",
                        "intervalSeconds": 5,
                    }
                },
            )
            return
        if parsed.path == "/api/admin/v1/accounts/device/sess-demo-1/poll":
            type(self).device_polls += 1
            if type(self).device_mode == "expire":
                self._json(410, {"error": {"code": "deviceLoginExpired", "message": "Device OAuth 已拒绝或过期"}})
                return
            if type(self).device_polls < 2:
                self._json(202, {"data": {"status": "pending"}})
                return
            self._json(200, {"data": {"status": "succeeded", "account": {"id": "9"}}})
            return
        if parsed.path == "/api/admin/v1/accounts/web/convert-to-build":
            self._sse("complete", {"created": 0, "linked": 0, "skipped": 0, "failed": 1, "synced": 0, "syncFailed": 0})
            return
        if parsed.path in ("/api/admin/v1/accounts/web/import", "/api/admin/v1/accounts/console/import"):
            type(self).last_import_provider = "web" if parsed.path.endswith("/web/import") else "console"
            type(self).last_import_body = body
            if FAKE_SSO.encode("utf-8") not in body:
                self._sse("error", {"code": "authImportFailed", "message": "导入账号失败"})
                return
            self._sse("complete", {"created": 1, "updated": 0, "skipped": 0, "failed": 0, "synced": 1, "syncFailed": 0})
            return
        if parsed.path.endswith("/refresh-token") or parsed.path.endswith("/refresh-quota"):
            type(self).last_refresh_path = parsed.path
            account_id = parsed.path.split("/")[-2]
            for item in type(self).accounts:
                if str(item["id"]) == account_id:
                    self._json(200, {"data": item})
                    return
            self._json(404, {"error": {"message": "账号不存在"}})
            return
        self._json(404, {"error": {"message": "missing"}})

    def do_DELETE(self):
        type(self).last_paths.append(self.path)
        body = self._read()
        if not self._require_access():
            return
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/admin/v1/accounts/"):
            account_id = parsed.path.rsplit("/", 1)[-1]
            payload = json.loads(body.decode("utf-8") or "{}") if body else {}
            type(self).last_delete = {"id": account_id, "payload": payload}
            before = len(type(self).accounts)
            type(self).accounts = [item for item in type(self).accounts if str(item.get("id")) != account_id]
            if len(type(self).accounts) == before:
                self._json(404, {"error": {"message": "账号不存在"}})
                return
            self._json(200, {"data": {"deleted": True}})
            return
        self._json(404, {"error": {"message": "missing"}})

    def do_PATCH(self):
        type(self).last_paths.append(self.path)
        body = self._read()
        if not self._require_access():
            return
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/admin/v1/accounts/"):
            payload = json.loads(body.decode("utf-8") or "{}")
            account_id = parsed.path.rsplit("/", 1)[-1]
            type(self).last_toggle = {"id": account_id, "enabled": payload.get("enabled")}
            for item in type(self).accounts:
                if str(item["id"]) == account_id:
                    item["enabled"] = bool(payload.get("enabled"))
                    self._json(200, {"data": item})
                    return
        self._json(404, {"error": {"message": "missing"}})


def _sample_accounts():
    return [
        {
            "id": "11",
            "provider": "grok_web",
            "name": "Web Alice",
            "email": FAKE_EMAIL,
            "enabled": True,
            "authStatus": "active",
            "quota": {"remaining": 18, "limit": 20, "limitKnown": True, "unit": "次", "status": "active"},
            "sso": FAKE_SSO,
        },
        {
            "id": "22",
            "provider": "grok_build",
            "name": "build-user",
            "email": "bob.secret@example.com",
            "enabled": True,
            "authStatus": "active",
            "quota": {"remaining": 0, "limit": 0, "limitKnown": False, "status": "active"},
        },
        {
            "id": "33",
            "provider": "grok_console",
            "name": "console-user",
            "email": "carol.secret@example.com",
            "enabled": False,
            "authStatus": "reauthRequired",
            "quota": {"remaining": 0, "limitKnown": False, "status": "waitingReset"},
        },
    ]


class GrokAccountsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeAdminHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._profiles = tempfile.TemporaryDirectory()
        self.addCleanup(self._profiles.cleanup)
        self._old_profiles = os.environ.get("PRISMGATE_GROK_PROFILES")
        os.environ["PRISMGATE_GROK_PROFILES"] = self._profiles.name
        self.addCleanup(self._restore_profiles)
        self._db_patch = unittest.mock.patch(
            "core.grok_adapter.grok_db_path",
            return_value=os.path.join(self._profiles.name, "missing.db"),
        )
        self._db_patch.start()
        self.addCleanup(self._db_patch.stop)
        _FakeAdminHandler.password = FAKE_PASSWORD
        _FakeAdminHandler.access_token = ACCESS_1
        _FakeAdminHandler.refresh_token = REFRESH_1
        _FakeAdminHandler.expire_access_once = False
        _FakeAdminHandler.refresh_calls = 0
        _FakeAdminHandler.login_calls = 0
        _FakeAdminHandler.logout_calls = 0
        _FakeAdminHandler.last_paths = []
        _FakeAdminHandler.last_import_provider = ""
        _FakeAdminHandler.last_import_body = b""
        _FakeAdminHandler.last_toggle = None
        _FakeAdminHandler.last_refresh_path = ""
        _FakeAdminHandler.last_delete = None
        _FakeAdminHandler.device_polls = 0
        _FakeAdminHandler.device_mode = "succeed"
        _FakeAdminHandler.accounts = _sample_accounts()
        self.client = GrokAccounts(port=self.port)

    def _restore_profiles(self):
        if self._old_profiles is None:
            os.environ.pop("PRISMGATE_GROK_PROFILES", None)
        else:
            os.environ["PRISMGATE_GROK_PROFILES"] = self._old_profiles

    def _login(self):
        result = self.client.dispatch("login", {"password": FAKE_PASSWORD})
        self.assertTrue(result.get("ok"), result)
        return result

    def _dump(self, payload):
        return json.dumps(payload, ensure_ascii=False)

    def test_login_keeps_tokens_in_memory_and_hides_secrets(self):
        result = self._login()
        dumped = self._dump(result)
        self.assertNotIn(FAKE_PASSWORD, dumped)
        self.assertNotIn(ACCESS_1, dumped)
        self.assertNotIn(REFRESH_1, dumped)
        self.assertEqual(self.client._access_token, ACCESS_1)
        self.assertEqual(self.client._refresh_token, REFRESH_1)
        bad = self.client.dispatch("login", {"password": "wrong-password"})
        self.assertFalse(bad.get("ok"))
        self.assertNotIn("wrong-password", self._dump(bad))
        self.assertNotIn(FAKE_PASSWORD, self._dump(bad))

    def test_list_requires_login_and_returns_full_account_labels(self):
        denied = self.client.dispatch("list", {})
        self.assertFalse(denied.get("ok"))
        self._login()
        result = self.client.dispatch("list", {})
        self.assertTrue(result.get("ok"), result)
        accounts = result["accounts"]
        self.assertEqual(len(accounts), 2)
        self.assertEqual([item["provider"] for item in accounts], ["web", "build"])
        self.assertEqual(accounts[0]["quota"], "剩 18/20 次")
        self.assertTrue(accounts[0]["web_ready"])
        self.assertFalse(accounts[1]["web_ready"])
        self.assertTrue(accounts[1]["build_ready"])
        self.assertEqual(accounts[0]["label"], f"Web Alice · {FAKE_EMAIL}")
        self.assertEqual(accounts[1]["label"], "build-user · bob.secret@example.com")
        dumped = self._dump({"accounts": accounts})
        self.assertNotIn("carol.secret@example.com", dumped)
        self.assertNotIn(FAKE_SSO, dumped)
        self.assertNotIn(ACCESS_1, dumped)
        self.assertTrue(all("***" not in item["label"] for item in accounts))

    def test_unauthorized_refreshes_once_then_retries(self):
        self._login()
        _FakeAdminHandler.expire_access_once = True
        result = self.client.dispatch("list", {})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(_FakeAdminHandler.refresh_calls, 1)
        self.assertEqual(self.client._access_token, ACCESS_2)
        self.assertEqual(self.client._refresh_token, REFRESH_2)
        dumped = self._dump(result)
        self.assertNotIn(ACCESS_2, dumped)
        self.assertNotIn(REFRESH_2, dumped)

    def test_refresh_failure_does_not_loop(self):
        self._login()
        _FakeAdminHandler.expire_access_once = True
        _FakeAdminHandler.refresh_token = "rotated-away"
        result = self.client.dispatch("list", {})
        self.assertFalse(result.get("ok"))
        self.assertEqual(_FakeAdminHandler.refresh_calls, 1)
        self.assertEqual(self.client._access_token, "")
        self.assertNotIn(REFRESH_1, self._dump(result))

    def test_device_login_pending_succeeded_and_expired(self):
        self._login()
        started = self.client.dispatch("device-start", {})
        self.assertTrue(started.get("ok"), started)
        self.assertEqual(started["session_id"], "sess-demo-1")
        self.assertEqual(started["user_code"], "WDJB-MJHT")
        self.assertTrue(started["verification_url"].startswith("https://accounts.x.ai/"))
        self.assertEqual(started["interval"], 5)
        pending = self.client.dispatch("device-poll", {"session_id": "sess-demo-1"})
        self.assertEqual(pending, {"ok": True, "status": "pending"})
        done = self.client.dispatch("device-poll", {"session_id": "sess-demo-1"})
        self.assertEqual(done, {"ok": True, "status": "succeeded"})
        _FakeAdminHandler.device_mode = "expire"
        expired = self.client.dispatch("device-poll", {"session_id": "sess-demo-1"})
        self.assertEqual(expired, {"ok": True, "status": "expired"})
        bad = self.client.dispatch("device-poll", {"session_id": "../etc/passwd"})
        self.assertFalse(bad.get("ok"))

    def test_import_web_and_console_rejects_build_and_hides_sso(self):
        self._login()
        web = self.client.dispatch("import", {"provider": "web", "sso": FAKE_SSO})
        self.assertTrue(web.get("ok"), web)
        self.assertEqual(_FakeAdminHandler.last_import_provider, "web")
        self.assertIn(b'name="files"', _FakeAdminHandler.last_import_body)
        console = self.client.dispatch("import", {"provider": "console", "sso": FAKE_SSO})
        self.assertTrue(console.get("ok"), console)
        self.assertEqual(_FakeAdminHandler.last_import_provider, "console")
        rejected = self.client.dispatch("import", {"provider": "build", "sso": FAKE_SSO})
        self.assertFalse(rejected.get("ok"))
        dumped = self._dump(web) + self._dump(console) + self._dump(rejected)
        self.assertNotIn(FAKE_SSO, dumped)

    def test_toggle_and_refresh_follow_provider(self):
        self._login()
        toggled = self.client.dispatch("toggle", {"id": "11", "enabled": False})
        self.assertTrue(toggled.get("ok"), toggled)
        self.assertEqual(_FakeAdminHandler.last_toggle, {"id": "11", "enabled": False})
        build = self.client.dispatch("refresh", {"id": "22"})
        self.assertTrue(build.get("ok"), build)
        self.assertTrue(any(path.endswith("/22/refresh-token") for path in _FakeAdminHandler.last_paths))
        web = self.client.dispatch("refresh", {"id": "11"})
        self.assertTrue(web.get("ok"), web)
        self.assertTrue(_FakeAdminHandler.last_refresh_path.endswith("/11/refresh-quota"))
        console = self.client.dispatch("refresh", {"id": "33"})
        self.assertTrue(console.get("ok"), console)
        self.assertTrue(_FakeAdminHandler.last_refresh_path.endswith("/33/refresh-quota"))

    def test_refresh_and_toggle_follow_linked_web_and_build(self):
        self._login()
        _FakeAdminHandler.accounts[0]["linkedAccounts"] = [{"id": "22", "provider": "grok_build"}]
        _FakeAdminHandler.accounts[1]["linkedAccounts"] = [{"id": "11", "provider": "grok_web"}]
        refreshed = self.client.dispatch("refresh", {"id": "11"})
        self.assertTrue(refreshed.get("ok"), refreshed)
        self.assertTrue(any(path.endswith("/11/refresh-quota") for path in _FakeAdminHandler.last_paths))
        self.assertTrue(any(path.endswith("/22/refresh-token") for path in _FakeAdminHandler.last_paths))
        toggled = self.client.dispatch("toggle", {"id": "11", "enabled": False})
        self.assertTrue(toggled.get("ok"), toggled)
        enabled = {str(item["id"]): item["enabled"] for item in _FakeAdminHandler.accounts}
        self.assertFalse(enabled["11"])
        self.assertFalse(enabled["22"])

    def test_logout_clears_memory_session(self):
        self._login()
        result = self.client.dispatch("logout", {})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.client._access_token, "")
        self.assertEqual(self.client._refresh_token, "")
        self.assertEqual(_FakeAdminHandler.logout_calls, 1)
        listed = self.client.dispatch("list", {})
        self.assertFalse(listed.get("ok"))

    def test_logout_does_not_close_grok_login_browser(self):
        self._login()
        with unittest.mock.patch("core.grok_web_login.manager") as manager_factory:
            result = self.client.dispatch("logout", {})
        self.assertTrue(result.get("ok"), result)
        manager_factory.assert_not_called()

    def test_unknown_action_and_thread_safety(self):
        unknown = self.client.dispatch("export", {})
        self.assertFalse(unknown.get("ok"))
        self._login()
        errors = []

        def worker():
            try:
                result = self.client.dispatch("list", {})
                if not result.get("ok"):
                    errors.append(result)
            except Exception as exc:  # pragma: no cover
                errors.append(str(exc))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])

    def test_list_paginates_beyond_first_page(self):
        self._login()
        _FakeAdminHandler.accounts = [
            {
                "id": str(index),
                "provider": "grok_web",
                "name": f"user-{index}",
                "enabled": True,
                "authStatus": "active",
                "quota": {"remaining": 1, "limitKnown": False, "status": "active"},
            }
            for index in range(1, 202)
        ]
        result = self.client.dispatch("list", {})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(len(result["accounts"]), 201)

    def test_delete_account_removes_web_and_requests_linked_build(self):
        self._login()
        result = self.client.dispatch("delete", {"id": "11"})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(_FakeAdminHandler.last_delete["id"], "11")
        self.assertEqual(_FakeAdminHandler.last_delete["payload"].get("provider"), "grok_web")
        self.assertEqual(_FakeAdminHandler.last_delete["payload"].get("linkedDeleteTargets"), ["grok_build"])
        listed = self.client.dispatch("list", {})
        ids = {str(item.get("id")) for item in listed.get("raw_accounts") or []}
        self.assertNotIn("11", ids)

    def test_convert_failure_is_not_treated_as_build_success(self):
        self._login()
        result = self.client._convert_web_to_build("11")
        self.assertFalse(result.get("ok"), result)
        self.assertIn("Build", str(result.get("error") or ""))

    def test_build_quota_shows_weekly_usage_even_without_plan_name(self):
        from core.grok_accounts import _enrich_grouped_accounts

        db_dir = tempfile.TemporaryDirectory()
        self.addCleanup(db_dir.cleanup)
        db_path = os.path.join(db_dir.name, "backend.db")
        conn = __import__("sqlite3").connect(db_path)
        conn.execute(
            "CREATE TABLE account_quota_windows (account_id INTEGER, mode TEXT, remaining INTEGER, total INTEGER)"
        )
        conn.execute(
            "CREATE TABLE account_billing_snapshots (account_id INTEGER, plan_name TEXT, plan_code TEXT, credit_usage_percent REAL)"
        )
        conn.execute(
            "INSERT INTO account_quota_windows VALUES (11, 'fast', 28, 30)"
        )
        conn.execute(
            "INSERT INTO account_billing_snapshots VALUES (22, '', '', 0)"
        )
        conn.commit()
        conn.close()
        grouped = [{
            "id": "11",
            "web_id": "11",
            "build_id": "22",
            "plan": "",
            "quota_lines": [],
        }]
        with unittest.mock.patch("core.grok_adapter.grok_db_path", return_value=db_path):
            enriched = _enrich_grouped_accounts(grouped)
        self.assertIn("Fast 28/30", enriched[0]["web_quota"])
        self.assertIn("周额度 已用 0%", enriched[0]["build_quota"])
        self.assertNotEqual(enriched[0]["build_quota"], "额度未同步")


if __name__ == "__main__":
    unittest.main()
