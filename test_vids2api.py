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


if __name__ == "__main__":
    unittest.main()
