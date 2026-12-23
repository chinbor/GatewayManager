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


if __name__ == "__main__":
    unittest.main()
