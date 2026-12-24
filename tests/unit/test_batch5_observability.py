import base64
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from core import analytics, asset_store, diagnostics


class Batch5ObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db_path = self.tmp / "v1-tasks.db"
        self.assets_dir = self.tmp / "assets"

    def test_task_analytics_aggregates_real_rows(self):
        now = time.time()
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                """
                CREATE TABLE v1_tasks (
                    id TEXT PRIMARY KEY, kind TEXT, status TEXT, model TEXT, service TEXT,
                    prompt TEXT, created_at REAL, updated_at REAL, error TEXT, failover INTEGER
                )
                """
            )
            rows = [
                ("t1", "image", "succeeded", "gemini-3.1-flash-image", "aistudio2api", "p", now - 60, now - 55, "", 0),
                ("t2", "image", "succeeded", "muse-image-2.0", "muse2api", "p", now - 120, now - 110, "", 1),
                ("t3", "video", "failed", "omni-1.2-flash", "flow2api", "p", now - 200, now - 180, "timeout 1234567890abcdef", 0),
                ("t4", "audio", "cancelled", "lyria-4", "flowmusic2api", "p", now - 2 * 86400, now - 2 * 86400 + 5, "用户已取消", 0),
            ]
            conn.executemany("INSERT INTO v1_tasks VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            conn.commit()
        finally:
            conn.close()

        report = analytics.get_task_analytics(str(self.db_path), days=30)
        self.assertEqual(report["summary"]["today"]["total"], 3)
        self.assertEqual(report["summary"]["last_7d"]["total"], 4)
        self.assertEqual(report["by_kind"]["image"], 2)
        self.assertEqual(report["failover_succeeded"], 1)
        self.assertEqual(report["cost_status"], "unknown")
        self.assertEqual(report["top_errors"][0]["count"], 1)
        self.assertIn("<id>", report["top_errors"][0]["error"])

    def test_asset_store_save_list_resolve_and_path_guard(self):
        payload = base64.b64encode(b"fake-png-bytes").decode("ascii")
        meta = asset_store.save_data_url_asset(
            self.assets_dir,
            self.db_path,
            f"data:image/png;base64,{payload}",
            kind="image",
            task_id="task1",
            service="aistudio2api",
            model="gemini-3.1-flash-image",
        )
        items = asset_store.list_assets(self.db_path, kind="image")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], meta["id"])
        self.assertEqual(items[0]["file_size"], len(b"fake-png-bytes"))

        resolved = asset_store.resolve_asset_path(self.assets_dir, self.db_path, meta["id"])
        self.assertIsNotNone(resolved)
        path, mime = resolved
        self.assertEqual(mime, "image/png")
        self.assertEqual(path.read_bytes(), b"fake-png-bytes")
        self.assertIsNone(asset_store.resolve_asset_path(self.assets_dir, self.db_path, "../settings.json"))

    def test_diagnostics_redacts_secrets_and_emails(self):
        bundle = diagnostics.build_diagnostic_bundle(
            services=[{"id": "aistudio2api", "port": 2048}],
            runtime_cache={"aistudio2api": {"running": True}},
            queue_state={"paused": False, "queued": 0},
            lifecycle_snapshot={
                "models": {"aistudio2api/m1": {"state": "auto_disabled"}},
                "circuits": [{"service": "flow2api", "model": "v1", "remaining_sec": 30, "streak": 2,
                              "reason": "Bearer secret123 user=alice@example.com api_key=abc999 sk-1234567890abcd"}],
            },
            recent_calls=[
                {"ok": False, "time": "12:00:00", "endpoint": "/v1/videos", "service": "flow2api",
                 "model": "v1", "status": 502, "error": "failed for bob@example.com token=xyz123"}
            ],
        )
        text = str(bundle)
        self.assertNotIn("secret123", text)
        self.assertNotIn("alice@example.com", text)
        self.assertNotIn("bob@example.com", text)
        self.assertNotIn("abc999", text)
        self.assertNotIn("xyz123", text)
        self.assertNotIn("sk-1234567890abcd", text)
        self.assertEqual(bundle["lifecycle_summary"]["auto_disabled"], 1)
