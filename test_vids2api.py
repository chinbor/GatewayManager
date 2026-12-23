import os
import sqlite3
import tempfile
import unittest

from core import account_probe, model_catalog


class Vids2ApiIntegrationTests(unittest.TestCase):
    def test_model_catalog_classifies_vids_models(self):
        img = model_catalog.classify_model_meta("vids2api", "vids-image")
        self.assertEqual(img["category"], "image")
        self.assertEqual(img["protocols"], ["vids_media"])

        vid = model_catalog.classify_model_meta("vids2api", "vids-video")
        self.assertEqual(vid["category"], "video")
        self.assertIn("15", vid["durations"])
        self.assertEqual(vid["protocols"], ["vids_media"])

        tts = model_catalog.classify_model_meta("vids2api", "vids-speech")
        self.assertEqual(tts["category"], "audio")
        self.assertEqual(tts["protocols"], ["vids_media"])

    def test_probe_vids2api_reads_accounts_and_quotas(self):
        with tempfile.TemporaryDirectory() as td:
            db_dir = os.path.join(td, "gateways", "Vids2API", "data")
            os.makedirs(db_dir, exist_ok=True)
            db_path = os.path.join(db_dir, "vids2api.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    CREATE TABLE accounts (
                        id INTEGER PRIMARY KEY,
                        email TEXT,
                        is_active INTEGER,
                        status TEXT,
                        quota_image_available INTEGER,
                        quota_video_available INTEGER,
                        quota_speech_available INTEGER,
                        last_error TEXT
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO accounts VALUES (1, 'demo@gmail.com', 1, 'ready', 50, 10, 30, '')"
                )
                conn.commit()
            finally:
                conn.close()

            res = account_probe._probe_vids2api(td)
            self.assertEqual(res["state"], "ok")
            self.assertEqual(res["active"], 1)
            self.assertIn("图50/视10/音30", res["summary"])

    def test_admin_auth_syncs_vids2api_db_and_toml(self):
        from core import admin_auth

        with tempfile.TemporaryDirectory() as td:
            vids_dir = os.path.join(td, "gateways", "Vids2API")
            os.makedirs(os.path.join(vids_dir, "data"), exist_ok=True)
            os.makedirs(os.path.join(vids_dir, "config"), exist_ok=True)
            db_path = os.path.join(vids_dir, "data", "vids2api.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("CREATE TABLE admin_config (id INTEGER PRIMARY KEY, username TEXT, password TEXT, updated_at TEXT)")
                conn.execute("INSERT INTO admin_config VALUES (1, 'admin', 'admin', '')")
                conn.commit()
            finally:
                conn.close()
            toml_path = os.path.join(vids_dir, "config", "setting.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[admin]\nusername = "admin"\npassword = "admin"\n')

            settings = {"admin_auth": {"username": "admin", "password": "", "local_no_auth": True, "auto_login_enabled": True}}
            ok, msg, restarted = admin_auth.apply_admin_auth_settings(
                td, settings, {"username": "boss", "password": "new_secret_123"}, restart_fn=lambda sid: (True, "ok")
            )
            self.assertTrue(ok)
            self.assertIn("vids2api", restarted)

            conn = sqlite3.connect(db_path)
            try:
                row = conn.execute("SELECT username, password FROM admin_config LIMIT 1").fetchone()
            finally:
                conn.close()
            self.assertEqual(row, ("boss", "new_secret_123"))

            st = admin_auth.get_admin_auth_state(td, settings)
            vids_gw = next(g for g in st["gateways"] if g["id"] == "vids2api")
            self.assertEqual(vids_gw["username"], "boss")
            self.assertIn(":18993", vids_gw["mode"])

    def test_vids_media_e2e_image_video_speech(self):
        import base64
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from core import model_tester

        seen_idem_keys: list[str] = []
        poll_count = {"n": 0}

        class _MockVidsHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                idem = self.headers.get("Idempotency-Key", "")
                seen_idem_keys.append(idem)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if self.path == "/v1/images/generations":
                    resp = {"created": 1, "data": [{"b64_json": base64.b64encode(b"FAKE_JPG").decode("ascii")}]}
                    raw = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path == "/v1/audio/speech":
                    wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav)))
                    self.end_headers()
                    self.wfile.write(wav)
                    return
                if self.path == "/v1/videos":
                    self.assert_mode = body.get("mode")
                    resp = {"id": "vids_demo123", "status": "generating", "content_url": ""}
                    raw = json.dumps(resp).encode("utf-8")
                    self.send_response(202)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self):
                if self.path == "/v1/videos/vids_demo123":
                    poll_count["n"] += 1
                    resp = {
                        "id": "vids_demo123",
                        "status": "completed",
                        "content_url": "/v1/vids/generations/vids_demo123/content",
                    }
                    raw = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path == "/v1/vids/generations/vids_demo123/content":
                    mp4 = b"\x00\x00\x00\x18ftypmp42DEMO_MP4"
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(mp4)))
                    self.end_headers()
                    self.wfile.write(mp4)
                    return
                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockVidsHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            services = [{"id": "vids2api", "name": "Vids2API", "port": port}]
            # 1. vids-image
            r_img = model_tester.run_model_test(
                {"service_id": "vids2api", "model": "vids-image", "prompt": "a cat", "aspect_ratio": "16:9"},
                services,
                lambda _: "test-key",
            )
            self.assertTrue(r_img["ok"], r_img)
            self.assertTrue(r_img["images"][0].startswith("data:image/jpeg;base64,"))

            # 2. vids-speech
            r_tts = model_tester.run_model_test(
                {"service_id": "vids2api", "model": "vids-speech", "prompt": "Hello world", "voice": "Puck"},
                services,
                lambda _: "test-key",
            )
            self.assertTrue(r_tts["ok"], r_tts)
            self.assertTrue(r_tts["audios"][0].startswith("data:audio/wav;base64,"))

            # 3. vids-video (202 poll -> completed -> binary download + video_media_id)
            r_vid = model_tester.run_model_test(
                {"service_id": "vids2api", "model": "vids-video", "prompt": "ocean sunset", "duration": "5", "aspect_ratio": "16:9"},
                services,
                lambda _: "test-key",
            )
            self.assertTrue(r_vid["ok"], r_vid)
            self.assertTrue(r_vid["videos"][0].startswith("data:video/mp4;base64,"))
            self.assertEqual(r_vid.get("video_media_id"), "vids_demo123")
            self.assertEqual(poll_count["n"], 1)
            self.assertEqual(len([k for k in seen_idem_keys if k]), 3)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_account_sync_push_to_vids2api_replaces_existing_and_imports_new(self):
        from unittest import mock
        from core.account_sync import AccountSyncManager

        with tempfile.TemporaryDirectory() as td:
            mgr = AccountSyncManager(
                manager_dir=td,
                workspace_dir=td,
                default_proxy_url="",
                admin_token_getter=lambda sid: "admin-tok" if sid == "vids2api" else "",
            )
            cookies = [{"name": "SID", "value": "abc", "domain": ".google.com", "path": "/"}]
            calls: list[tuple[str, str]] = []

            class _Resp:
                def __init__(self, payload: bytes):
                    self._p = payload
                def read(self):
                    return self._p
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            def fake_open(req, timeout=10):
                calls.append((req.get_method(), req.full_url))
                if req.full_url.endswith("/api/accounts"):
                    return _Resp(b'{"data":[{"id":7,"email":"u@gmail.com","is_active":false}]}')
                return _Resp(b'{"ok":true}')

            class _Opener:
                def open(self, req, timeout=10):
                    return fake_open(req, timeout=timeout)

            with mock.patch("urllib.request.build_opener", return_value=_Opener()):
                ok, msg = mgr._push_to_vids2api("u@gmail.com", cookies)
            self.assertTrue(ok, msg)
            self.assertIn("续签", msg)
            self.assertTrue(any("/api/accounts/7/replace-cookies" in u for _, u in calls))
            self.assertTrue(any("/api/accounts/7/enable" in u for _, u in calls))


    def test_is_vids2api_account_healthy(self):
        from core.account_sync import AccountSyncManager
        with tempfile.TemporaryDirectory() as td:
            db_dir = os.path.join(td, "GatewayManager", "gateways", "Vids2API", "data")
            os.makedirs(db_dir, exist_ok=True)
            db_path = os.path.join(db_dir, "vids2api.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "CREATE TABLE accounts (id INTEGER PRIMARY KEY, email TEXT, is_active INTEGER, status TEXT)"
                )
                conn.execute("INSERT INTO accounts VALUES (1, 'ok@gmail.com', 1, 'ready')")
                conn.execute("INSERT INTO accounts VALUES (2, 'bad@gmail.com', 1, 'expired')")
                conn.execute("INSERT INTO accounts VALUES (3, 'off@gmail.com', 0, 'ready')")
                conn.commit()
            finally:
                conn.close()
            mgr = AccountSyncManager(os.path.join(td, "GatewayManager"), td, "", lambda svc: "")
            self.assertTrue(mgr._is_vids2api_account_healthy("ok@gmail.com"))
            self.assertFalse(mgr._is_vids2api_account_healthy("bad@gmail.com"))
            self.assertFalse(mgr._is_vids2api_account_healthy("off@gmail.com"))
            self.assertFalse(mgr._is_vids2api_account_healthy("missing@gmail.com"))


if __name__ == "__main__":
    unittest.main()
